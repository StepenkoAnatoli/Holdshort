#!/usr/bin/env python3
"""App-DB secrets scan — flag credential-shaped strings that land in the
Freebuff Desktop app's transcript database.

Why this exists (the hole it closes): the app persists thread transcripts in
sqlite stores under `~/.config/freebuff-desktop/projects/*/desktop-v2.db*`.
A token echoed into a chat/transcript is written there and is NOT a repo file,
so tools/check_secrets.py — whose corpus is exactly `git ls-files` — can never
see it. This check rides the same pre-commit gate (tools/run_regression.py),
so the next commit is refused while an untriaged token-shaped string sits in
those stores.

Exit codes (stop-the-line, matching check_secrets.py):
  0  clean, or every hit is in the baseline (triaged; an expired row is named on every run); never for a hit in a
     store the commit changes (--committed-tree), which no baseline entry covers
  1  NEW token-shaped hit(s) — refuse the commit; remove the leak source, or
     record the digest in the baseline after triage:
     `--update-baseline --status fixture|revoked|unproven --note "<why this one is known/acceptable>"`
  2  fail-closed — the scan corpus is incomplete: a store is unreadable,
     oversized or not a regular file (a FIFO, a device: never waited on, read_store()),
     or the baseline file is unreadable/malformed

Path resolution — ordering matters: under the pre-commit hook HOME is the
user's checkout (--user-checkout below, as the stash-based hook set HOME), so
HOME alone would resolve to the checkout and silently SKIP on every real hook
run. Order:
  1. FREEBUFF_APP_DB_DIR       explicit override (tests / other machines);
                               if set, it must be a directory or the run fails closed
  2. USERPROFILE, then HOME    -> <root>/.config/freebuff-desktop
  3. Path.home()               -> same suffix
The first directory is scanned. A machine with no app directory (CI runners,
fresh clones) exits 0 with SKIP. A default candidate before it that is there but
is not a directory (a file, a link that leads nowhere) or cannot be looked up
fails closed: it is not absent, and whether it holds a store cannot be told. So
does a directory below the root that cannot be listed, or an entry whose type cannot
be told: Path.rglob() and os.walk() pass over both, and a store below would go
unscanned, so this check walks the root itself (store_files()).

Where it looks (tools/run_regression.py chooses; the pre-commit hook names the
user's checkout):
  * default: the order above, from the environment the check was started with.
  * --user-checkout DIR: the user's checkout, as the stash-based pre-commit hook
    ran this check there: DIR is HOME, and relative paths in FREEBUFF_APP_DB_DIR
    and USERPROFILE are taken from DIR. The check itself still runs where it
    was started (tools/user_checkout.py).
  * --committed-tree DIR [--user-checkout CHECKOUT]: the commit, in DIR, a
    checkout of the staged tree (the stash-based hook's HOME held the staged tree
    too). Each app-root candidate the --user-checkout run considers (resolved as it
    resolves them, CHECKOUT defaulting to DIR; also with CHECKOUT as the home where
    USERPROFILE names another, and without FREEBUFF_APP_DB_DIR, so the default
    <home>/.config/freebuff-desktop is always read) is looked up as the filesystem
    would in CHECKOUT with the commit in it (tools/user_checkout.py locate(): the
    commit's entries, a link the commit holds refused wherever the lookup meets it, as a
    checkout with core.symlinks=false holds it as a file of its target's text, other links
    followed, `..` after them, CHECKOUT by any name). Every one that
    is a directory there, whether the commit changes it or not, is listed as that
    checkout held it (the commit's entries and the checkout's own), and each store
    below it is decided on its own: one the commit changes (an entry of the commit on
    its way, and the working tree's lookup does not end at the same entry) is
    scanned, and one the commit holds as a link, or reaches through one, fails closed;
    one it does not change is left to the
    --user-checkout run only where that run's own scan lists it (the root it selects,
    walked as it walks it), and is scanned here otherwise: that run may read another
    root (the commit can make another default root the first directory, and
    FREEBUFF_APP_DB_DIR or USERPROFILE can name another). A candidate the commit
    changes into anything but a directory fails closed, as the machine's run does: an
    explicit FREEBUFF_APP_DB_DIR in any such state (not there, a link that leads
    nowhere, a file, unreadable), a default one where something is there (a file, a
    link that leads nowhere) or the lookup fails. SKIP when no store is left to scan
    here. A hit in a store the commit changes is new whatever the baseline holds: the
    baseline triages a string at rest in the machine's own store, not one the commit
    would put in the repository (the credential check keeps its `commit:` findings
    apart alike), and --update-baseline does not record it.

Matching: stores are binary; each file is decoded latin-1 (1 char == 1 byte,
lossless) so the audited str patterns from tools/check_secrets.py can be
reused and every reported offset is a true byte offset.

Output discipline: only class, byte offset and a sha256 DIGEST of a hit are
printed — never the value — so triaging a leak cannot echo the secret into yet
another transcript.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import errno
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO_ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))
import check_secrets as cs  # noqa: E402  (reuse the audited pattern definitions)
import spawn_worker  # noqa: E402  (_open_lock())
import user_checkout  # noqa: E402

APP_DIR_ENV = "FREEBUFF_APP_DB_DIR"
# With --user-checkout, relative paths in these are taken from the checkout.
RELATIVE_FROM_CHECKOUT = (APP_DIR_ENV, "USERPROFILE")
STORE_GLOB = "desktop-v2.*"
BASELINE_DEFAULT = TOOLS / "app_db_secrets_baseline.json"
LOCK_WAIT_S = 60  # how long a run that writes the baseline waits for the one before it
_WINDOWS = os.name == "nt"
READ_WAIT_S, REPLACE_WAIT_S = 2, 10  # how long either is tried again on Windows (_while_shared())
MAX_BYTES = 512 * 1024 * 1024  # a store bigger than this is fail-closed, not skipped

# The keys told by their own prefix. `check_secrets.py`'s matchers that go by a name before the value (key-assignment,
# bearer-token, NAMED_PATTERNS) are deliberately NOT reused here: on opaque transcript blobs they produce triage noise,
# and this check must stay fail-closed but precise.
REUSED_FROM_CHECK_SECRETS = ("anthropic-key", "openai-style-key", "generic-sk-key")
PATTERNS: list[tuple[str, re.Pattern[str]]] = cs.PROVIDER_PATTERNS + [
    p for p in cs.PATTERNS if p[0] in REUSED_FROM_CHECK_SECRETS
]


class FailClosed(Exception):
    """The scan corpus is incomplete — never report this as clean."""


def candidate_app_dirs(env: dict | None = None) -> list[Path]:
    """App-root candidates in resolution order (deduplicated), from `env` (default os.environ)."""
    env = env if env is not None else os.environ
    cands: list[Path] = []
    override = env.get(APP_DIR_ENV)
    if override:
        cands.append(Path(override))
    for var in ("USERPROFILE", "HOME"):
        root = env.get(var)
        if root:
            cands.append(Path(root) / ".config" / "freebuff-desktop")
    try:
        cands.append(Path.home() / ".config" / "freebuff-desktop")
    except (RuntimeError, ValueError):
        pass
    seen: set[str] = set()
    out: list[Path] = []
    for c in cands:
        key = str(c).lower() if os.name == "nt" else str(c)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _named(what: str) -> str:
    """user_checkout.what_is_at()'s answer, for a message."""
    return {"missing": "not there", "file": "a file", "dir": "a directory"}.get(what, what)


def resolve_app_dir() -> Path | None:
    """The first candidate that is a directory; None when no candidate is there (the machine has no app store).
    FREEBUFF_APP_DB_DIR, when set, is the only candidate and must be a directory. A default candidate before the
    first directory that is there but is not one (a file, a link that leads nowhere) or cannot be looked up fails
    closed: whether it holds a store cannot be told, and it is not absent."""
    cands = candidate_app_dirs()
    if os.environ.get(APP_DIR_ENV):
        override = cands[0]
        what = user_checkout.what_is_at(override)
        if what != "dir":
            raise FailClosed(f"{APP_DIR_ENV}={override} is set but is not a directory "
                             f"({_named(what)})")
        return override
    for c in cands:
        what = user_checkout.what_is_at(c)
        if what == "dir":
            return c
        if what != "missing":
            raise FailClosed(f"the app root {c} is {_named(what)}, not a directory: whether it holds a store cannot be "
                             "told; remove it or make it the app's directory")
    return None


def store_files(app_dir: Path, strict: bool = False) -> list[Path]:
    """Every desktop-v2.* store under the app root (sorted, deterministic): what Path.rglob(STORE_GLOB) finds,
    descending into directories, not into links to them, where DirEntry.is_dir(follow_symlinks=False) is true:
    on Windows into a junction too, as the commit's walk does (user_checkout.files_below()). With `strict` (this
    check's own run), the walk is this
    check's own: a directory below the root that cannot be listed, or an entry in it whose type cannot be told
    (DirEntry.is_dir() fails), fails closed. Path.rglob() and os.walk() pass over both, taking the entry for a
    file, and a store below it would go unscanned. It takes a name for a store as Path.rglob() does
    (user_checkout.name_matches(), as the commit's walk does: case folded on Windows). A directory that is one
    above it in the walk (user_checkout.cycle(): a junction back up) fails closed the first time it is met; the
    walk went round it until the system refused a lookup through too many links (GPT review of ec2a8f0, R22-F2).
    The watcher (tools/watch_app_db_secrets.py) calls it without only once this has failed, for the stores it can
    still find."""
    if not strict:
        return sorted(app_dir.rglob(STORE_GLOB))
    found: list[Path] = []
    todo: list[tuple[Path, dict]] = [(app_dir, {})]
    while todo:
        directory, above = todo.pop()
        try:
            here = user_checkout.walk_identity(directory)
            looped = user_checkout.cycle(directory, here, above)
            if looped is not None:
                raise FailClosed(f"{looped.strerror}: whether a store is below it cannot be told")
            with os.scandir(directory) as listed:
                entries = list(listed)
        except OSError as e:
            raise FailClosed(f"{directory} below the app root cannot be listed ({e.strerror or e}): a store in it "
                             "would go unscanned") from e
        below = above if here is None else {**above, here: directory}
        for entry in entries:
            path = directory / entry.name
            if user_checkout.name_matches(entry.name, STORE_GLOB):
                found.append(path)
            try:
                into = entry.is_dir(follow_symlinks=False)
            except OSError as e:
                raise FailClosed(f"{path} below the app root cannot be looked up ({e.strerror or e}): whether a "
                                 "store is below it cannot be told") from e
            if into:
                todo.append((path, below))
    return sorted(found)


class StoreGone(FailClosed):
    """A store that is not there when it is opened: removed after it was listed."""


class StoreTooBig(FailClosed):
    """A store over the size this check reads."""


def read_store(path: Path, max_bytes: int) -> bytes:
    """The bytes of the store at `path` (links followed), read from one open file that is a regular file of at most
    `max_bytes`. Opened without waiting (O_NONBLOCK: a FIFO with no writer, a device), then checked on the open
    file itself (fstat), so what is checked is what is read, and read no further than `max_bytes`. Anything else
    fails closed: not there (StoreGone), not a regular file, over the size, unreadable."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as e:
        raise StoreGone(f"{path} cannot be opened ({e})") from e
    except OSError as e:
        raise FailClosed(f"{path} is unreadable ({e}) — close the app and retry") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FailClosed(f"{path} is not a regular file ({stat.filemode(st.st_mode)}): a store is a file, "
                             "and this is not read")
        if st.st_size > max_bytes:
            raise StoreTooBig(f"{path} is {st.st_size} bytes (> {max_bytes}) — refusing to skip it silently")
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, min(1 << 20, max_bytes + 1 - total))
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise StoreTooBig(f"{path} grew past {max_bytes} bytes while it was read — refusing to skip it "
                                  "silently")
    except OSError as e:
        raise FailClosed(f"{path} is unreadable ({e}) — close the app and retry") from e
    finally:
        os.close(fd)


def scan_store(path: Path) -> list[tuple[str, int, str]]:
    """(class, byte offset, sha256 of what tells the credential, check_secrets.credential_matches()) for one store (read_store()). Value never returned."""
    text = read_store(path, MAX_BYTES).decode("latin-1")  # lossless bytes<->chars: offsets are byte offsets
    return [(name, start, hashlib.sha256(what.encode("latin-1")).hexdigest())
            for name, start, what in cs.credential_matches(text, PATTERNS)]


# A row of the baseline passes one exact string, wherever it stands in a store of the machine: its key is the digest of
# the whole string. The class adds nothing to that, and the store's path is not recorded, as this file is public and a
# path names a project. What a row says, by its status, which also sets how long it stands before every run
# asks for it to be triaged again:
#   fixture   a string our own tests build
#   revoked   a credential that was revoked; the text is still in the store
#   unproven  no record that it was revoked: it may still be valid. Every run of this check that meets it says so.
ROW_KEYS = {"class", "status", "triaged", "expires", "note"}
LIFETIME_DAYS = {"fixture": 366, "revoked": 366, "unproven": 90}
# 8 hex digits name a digest: a note that says which one is a live credential's tells a reader which to look for
NAMES_A_DIGEST = re.compile(r"[0-9A-Fa-f]{8}")


def _check_row(digest: str, row) -> None:
    """ValueError where a row is not one that new_row() makes."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("a key is not a sha256 digest in small letters")
    name = f"row {digest[:8]}"
    if not isinstance(row, dict) or set(row) != ROW_KEYS or not all(isinstance(v, str) for v in row.values()):
        raise ValueError(f"{name} must hold exactly the texts {', '.join(sorted(ROW_KEYS))}")
    if row["status"] not in LIFETIME_DAYS:
        raise ValueError(f"{name}: status must be one of {', '.join(LIFETIME_DAYS)}")
    try:
        # fromisoformat() alone also takes 20270325 and 2027-W12-4, which sort after every date written as asked for
        if not all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row[k]) for k in ("triaged", "expires")):
            raise ValueError
        triaged, expires = (datetime.date.fromisoformat(row[k]) for k in ("triaged", "expires"))
    except ValueError:
        raise ValueError(f"{name}: triaged and expires must be dates (YYYY-MM-DD)") from None
    if not 0 <= (expires - triaged).days <= LIFETIME_DAYS[row["status"]]:
        raise ValueError(f"{name}: expires must be at most {LIFETIME_DAYS[row['status']]} days after triaged")
    _check_note(row["note"], f"{name}: ")


def _check_note(note: str, where: str = "") -> None:
    if NAMES_A_DIGEST.search(note):
        raise ValueError(f"{where}a note must not hold 8 hex digits in a row: it may name a digest")


def _today() -> datetime.date:
    return datetime.date.today()


def _expired(row: dict[str, str]) -> bool:
    return _today() > datetime.date.fromisoformat(row["expires"])


def new_row(name: str, status: str, note: str) -> dict[str, str]:
    today = _today()
    return {"class": name, "status": status, "triaged": today.isoformat(),
            "expires": (today + datetime.timedelta(days=LIFETIME_DAYS[status])).isoformat(), "note": note}


def _while_shared(act, wait_s: float):
    """What act() returns, tried again for `wait_s` while Windows refuses it: there a file that another process holds open
    cannot be replaced, and one that is being replaced cannot be opened. Both last a moment. The readers of the baseline
    take no lock. Elsewhere act() is run once: neither happens there."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            return act()
        except PermissionError:
            if not _WINDOWS or time.monotonic() >= deadline:
                raise
        time.sleep(0.05)


def _read_baseline(path: Path) -> str | None:
    """The baseline's text, or None where it is shown that no file is there. Any other failure to look is raised: taken for
    no baseline, it would have an update write one without the rows there are. Path.is_file() is not asked, as it says no
    for some of them (a link loop; from Python 3.14 on, every one)."""
    try:
        there = stat.S_ISREG(os.stat(path).st_mode)
    except NotADirectoryError:
        return None
    except FileNotFoundError as e:
        # Python gives this for a network share that went away too (Windows errors 53 and 67)
        if getattr(e, "winerror", None) not in (None, 2, 3):
            raise
        return None
    return path.read_text(encoding="utf-8") if there else None


def load_baseline(path: Path) -> dict[str, dict[str, str]]:
    """Every row of the baseline, expired ones too: a date never refuses a commit (expired_warnings()). A row that is not whole
    fails closed, as a baseline that cannot be read does."""
    try:
        text = _while_shared(lambda: _read_baseline(path), READ_WAIT_S)
        if text is None:
            return {}
        digests = json.loads(text).get("digests", {})
        if not isinstance(digests, dict):
            raise ValueError("'digests' must be an object")
        for digest, row in digests.items():
            _check_row(digest, row)
        return digests
    except Exception as e:  # malformed baseline must fail closed, not disable checks
        raise FailClosed(f"baseline {path} is unreadable/malformed: {e}") from e


def save_baseline(path: Path, digests: dict[str, dict[str, str]]) -> None:
    doc = {
        "note": ("Triaged token-shaped strings in the Freebuff app DB stores, keyed by the sha256 of the string, never "
                 "the string. Each row has a status (fixture, revoked, unproven) and expires; see "
                 "docs/STORE_CLEANUP_AFTER_ROTATION.md. Add one after triage only: --update-baseline --status ... "
                 "--note \"...\""),
        "digests": {k: digests[k] for k in sorted(digests)},
    }
    for digest, row in digests.items():
        _check_row(digest, row)
    # written beside the baseline and moved over it once complete: a failed write leaves the triage record as it was
    text = json.dumps(doc, indent=2) + "\n"
    _replace_shared(path, lambda: _replace_atomically(path, lambda fh: fh.write(text)))


def _replace_shared(path: Path, replace) -> None:
    """replace(), which replaces the baseline at `path`, tried again as _while_shared() does."""
    try:
        _while_shared(replace, REPLACE_WAIT_S)
    except PermissionError as e:
        if not _WINDOWS:
            raise
        raise FailClosed(f"the baseline {path} cannot be replaced ({e}): does another program hold it open? Nothing was "
                         "written") from e


def unproven_warnings(baseline: dict[str, dict[str, str]], met: set[str]) -> list[str]:
    """How many unproven strings are among those `met` in the stores; the exit code does not change."""
    unproven = [baseline[d] for d in met & set(baseline) if baseline[d]["status"] == "unproven"]
    return [f"{len(unproven)} baselined string(s) in these stores may be valid credentials (no record that they were "
            "revoked). Revoke them: docs/STORE_CLEANUP_AFTER_ROTATION.md"] if unproven else []


def expired_warnings(baseline: dict[str, dict[str, str]]) -> list[str]:
    """Every expired row, by the start of its digest, on every run, with a store to read or none; the exit code does not
    change."""
    said = []
    for digest, row in sorted(baseline.items()):
        if _expired(row):
            what = "not proven revoked" if row["status"] == "unproven" else f"recorded as {row['status']}, not looked at"
            said.append(f"EXPIRED ROW {digest[:8]} ({row['class']}): {what} since {row['triaged']}, expired "
                        f"{row['expires']}; triage it (--update-baseline --row {digest[:8]} --status ...)")
    return said


def _warn(warnings: list[str]) -> None:
    for said in warnings:
        _say(f"app_db_secrets: WARNING — {said}")


@contextlib.contextmanager
def _baseline_lock(path: Path):
    """Held from the reading of the baseline to its replacement: of two runs that read it at the same time, the one that
    wrote last dropped the other's rows. A lock of the operating system on a file beside the baseline, which stays there
    (a waiter could hold a removed one); a holder that is killed lets it go."""
    target = Path(os.path.realpath(path))
    lock = target.parent / f".{target.name}.lock"
    try:
        held = spawn_worker._open_lock(lock, getattr(os, "O_NOFOLLOW", 0))
    except OSError as e:
        raise FailClosed(f"the lock of the baseline {lock} cannot be opened ({e}); nothing was written") from e
    with held:      # its end lets the lock go
        fd = held.fileno()
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                    raise FailClosed(f"the baseline cannot be locked ({lock}: {e}); nothing was written") from e
                if time.monotonic() >= deadline:
                    raise FailClosed(f"the baseline is still locked by another run after {LOCK_WAIT_S} s ({lock}); "
                                     "nothing was written") from e
            time.sleep(0.05)
        yield


def _replace_atomically(path: Path, write, *, newline: str | None = None) -> None:
    """Replace path whole or not at all. Through a symlink: the file replaced is the one path resolves to, the file
    every reader of path sees (an in-place write followed the link too), and the link is left as it was. write(fh)
    fills a temporary file in that file's directory (so os.replace is one rename on one filesystem); it is flushed and
    fsynced, given the file's permission bits (a new file gets the umask's default, as open() would give it), and
    only then moved over the file. On any failure the temporary file is removed and the file is left byte for byte as
    it was, where writing in place had already truncated it. A file with more than one hard link is refused before
    anything is written: replacing it would leave its other names with the old content. Text is UTF-8, and a lone
    surrogate is written as its \\udcXX escape (backslashreplace). On Windows os.replace fails while another process
    holds the file open without delete sharing; it is then left as it was and the error raised."""
    target = Path(os.path.realpath(path))
    try:
        st = os.stat(target)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    else:
        if st.st_nlink > 1:
            raise OSError(f"{target} has {st.st_nlink} hard links: replacing it would leave the other names with the "
                          "old content, so it is not written")
        mode = stat.S_IMODE(st.st_mode)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with open(fd, "w", encoding="utf-8", errors="backslashreplace", newline=newline) as fh:
            write(fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def parse_args(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(
        description="Scan the Freebuff Desktop app stores for credential-shaped strings.")
    ap.add_argument("--db-dir", type=Path, default=None,
                    help=f"app root to scan (overrides {APP_DIR_ENV})")
    ap.add_argument("--baseline", type=Path, default=BASELINE_DEFAULT,
                    help=f"baseline allowlist (default: {BASELINE_DEFAULT.name})")
    ap.add_argument("--update-baseline", action="store_true",
                    help="record the digests of all current hits, then exit 0 (use after triage)")
    ap.add_argument("--note", default="", help="why the hits are known (never a digest), for --update-baseline")
    ap.add_argument("--row", action="append", default=[], metavar="DIGEST",
                    help="with --update-baseline: triage this row again (at least 8 digits of its digest; may be given "
                         "more than once) and scan nothing. It gets new dates, and --status and --note where given")
    ap.add_argument("--status", choices=tuple(LIFETIME_DAYS), default=None,
                    help="what the hits of an --update-baseline run are: strings our tests build, revoked credentials, "
                         "or neither proven (default); it decides how long the rows hold")
    ap.add_argument("--user-checkout", type=Path, default=None,
                    help="audit this checkout of the user's as the stash-based pre-commit hook "
                         "ran this check there (HOME, and relative paths in the environment); "
                         "the check itself runs where it was started")
    ap.add_argument("--committed-tree", type=Path, default=None,
                    help="scan the commit checked out in this directory: every store below each app "
                         "root the --user-checkout run considers, looked up as that checkout (default: "
                         "this directory) held it with this commit in it (a link the commit holds, "
                         "wherever the lookup meets it, fails closed, its target unread; other links "
                         "followed); a store the commit does not change is left to that run where "
                         "that run's own scan reads it, and scanned here otherwise")
    args = ap.parse_args(argv)
    if args.committed_tree is not None and args.db_dir is not None:
        ap.error("--committed-tree reads the app roots a --user-checkout run considers")
    if args.row and (not args.update_baseline or args.committed_tree is not None):
        ap.error("--row goes with --update-baseline, and not with --committed-tree")
    try:
        _check_note(args.note)
    except ValueError as e:
        ap.error(str(e))
    return args


def committed_app_dirs(tree: Path, checkout: Path) -> list[tuple[Path, "user_checkout.Location"]]:
    """Each app root the --user-checkout run may read that the stash-based hook's checkout held as a directory,
    with where it is: every candidate_app_dirs() entry, for each of user_checkout.readings() (the environment as
    adopt() left it, without USERPROFILE, and without FREEBUFF_APP_DB_DIR: the default
    <home>/.config/freebuff-desktop is always looked at in the commit), looked up as that checkout held it
    (user_checkout.locate()). A root is listed whether or not the commit changes it: an unchanged directory can
    still lead to a store the commit changes, so committed_stores() decides store by store. Where
    FREEBUFF_APP_DB_DIR is set only it is a candidate of that reading, as for the machine. A root the commit
    changes that is not a directory fails closed: FREEBUFF_APP_DB_DIR in any such state, as the machine's run
    does; a default root that is there but is not a directory (a file, a link that leads nowhere) or cannot be
    looked up, as resolve_app_dir() does on the machine. A default root that is not there is skipped. A root the
    commit does not change is the --user-checkout run's to judge."""
    found: list[tuple[Path, user_checkout.Location]] = []
    for env in user_checkout.readings(RELATIVE_FROM_CHECKOUT):
        cands = candidate_app_dirs(env)
        explicit = bool(env.get(APP_DIR_ENV))
        for cand in cands[:1] if explicit else cands:
            loc = user_checkout.locate(cand, checkout, tree)
            if loc.state == "present" and loc.kind == "dir":
                if all(str(cand) != str(c) for c, _ in found):
                    found.append((cand, loc))
                continue
            if not user_checkout.changes(cand, loc, checkout):
                continue
            if explicit:
                raise FailClosed(f"{APP_DIR_ENV} names {user_checkout.shown(cand, checkout)}, which in the commit "
                                 f"is {user_checkout.describe(loc)}, not a directory")
            if loc.state != "missing":
                raise FailClosed(f"the app root {user_checkout.shown(cand, checkout)} in the commit is "
                                 f"{user_checkout.describe(loc)}, not a directory: whether it holds a store "
                                 "cannot be told")
    return found


def machine_stores() -> set[str]:
    """The stores the --user-checkout run scans, by the names it reads them at: store_files() of the app root
    resolve_app_dir() selects, in the environment adopt() leaves (the same as that run's), walked as that run
    walks it. Empty where it selects none, and where its scan cannot be established (it fails closed: its root, or
    a directory below it, cannot be read): then no store is taken as read by that run, and every store is scanned
    here, while that run refuses the commit on its own. A failure never makes a store count as read."""
    try:
        app_dir = resolve_app_dir()
        return set() if app_dir is None else {str(s) for s in store_files(app_dir, strict=True)}
    except FailClosed:
        return set()


def committed_stores(tree: Path, checkout: Path, app_dirs: list[tuple[Path, "user_checkout.Location"]],
                     machine: set[str]) -> list[tuple[Path, bool, Path]]:
    """(where to read it, whether the commit changes it, the app root it is below) for every desktop-v2.* store below each of `app_dirs` as
    the stash-based hook's checkout held it (user_checkout.files_below()), where its lookup ends
    (user_checkout.locate()), decided store by store. One the commit changes (user_checkout.changes(): an entry of
    the commit on its way, and the working tree's lookup does not end at the same entry) is scanned here, below a
    root the commit changes or not. One it does not change is left to the --user-checkout run only where that
    run's own scan reads it: its name is among `machine` (machine_stores()), and the working tree's lookup of that
    name ends where this one does. Otherwise it is scanned here too: that run reads another root (the commit makes
    another default root the first directory, or FREEBUFF_APP_DB_DIR or USERPROFILE names another), and a store
    neither run reads would go unscanned. One to scan here that cannot be read fails closed, as scan_store()
    does."""
    stores: list[tuple[Path, bool, Path]] = []
    for cand, _loc in app_dirs:
        try:
            names = user_checkout.files_below(cand, checkout, tree, STORE_GLOB)
        except OSError as e:
            raise FailClosed(f"{user_checkout.shown(cand, checkout)} in the commit cannot be listed ({e})") from e
        for name in names:
            loc = user_checkout.locate(name, checkout, tree)
            changed = user_checkout.changes(name, loc, checkout)
            if not changed and str(name) in machine:
                continue
            if loc.state != "present":
                raise FailClosed(f"{user_checkout.shown(name, checkout)} in the commit is "
                                 f"{user_checkout.describe(loc)}: the store cannot be read")
            if all(loc.path != path for path, _, _ in stores):
                stores.append((loc.path, changed, cand))
            elif changed:
                stores = [(path, mine or path == loc.path, root) for path, mine, root in stores]
    return stores


def record(args, hits: list[tuple[str, str]]) -> int:
    """A row for each of the `hits` (class, digest) that has none; how many. A row that is there is left as it is,
    expired or not: what was found out about one string says nothing of another (triage_rows()). The baseline is read
    again here: the scan took its time, and another run may have written it since."""
    with _baseline_lock(args.baseline):
        baseline = load_baseline(args.baseline)
        new: dict[str, dict[str, str]] = {}
        for name, digest in hits:
            if digest not in baseline:
                new.setdefault(digest, new_row(name, args.status or "unproven", args.note))
        save_baseline(args.baseline, {**baseline, **new})
    return len(new)


def triage_rows(args) -> int:
    """--row: new dates for each row named, and the status and the note where given."""
    with _baseline_lock(args.baseline):
        baseline = load_baseline(args.baseline)
        done: dict[str, dict[str, str]] = {}
        for named in args.row:
            found = [d for d in baseline if re.fullmatch(r"[0-9a-f]{8,64}", named) and d.startswith(named)]
            if len(found) != 1:
                raise FailClosed(f"--row {named!r} names {len(found)} rows of {args.baseline}, not one (8 to 64 small hex "
                                 "digits); nothing was written")
            old = baseline[found[0]]
            done[found[0]] = new_row(old["class"], args.status or old["status"], args.note or old["note"])
        save_baseline(args.baseline, {**baseline, **done})
    for digest, row in sorted(done.items()):
        _say(f"app_db_secrets: row {digest[:8]} ({row['class']}) triaged: {row['status']} until {row['expires']}")
    _warn(expired_warnings({**baseline, **done}))
    return 0


def run_committed(args) -> int:
    """--committed-tree: scan every store committed_stores() finds. A store the commit changes is the commit's, and
    every hit in it is new: a baseline entry triages a string at rest in the machine's own store, never one the
    commit would put in the repository (as the credential check's `commit:` subjects), so --update-baseline does not
    record one either. A store the commit does not change is the machine's, read here only because the run on the
    user's checkout does not read it: against the baseline."""
    tree = args.committed_tree
    checkout = args.user_checkout if args.user_checkout is not None else tree
    if not tree.is_absolute() or not tree.is_dir():
        raise FailClosed(f"--committed-tree {str(tree)!r} is not an absolute path to a directory")
    try:
        user_checkout.adopt(checkout, RELATIVE_FROM_CHECKOUT)
    except ValueError as e:
        raise FailClosed(str(e)) from e
    baseline = load_baseline(args.baseline)
    _warn(expired_warnings(baseline))
    app_dirs = committed_app_dirs(tree, checkout)
    stores = committed_stores(tree, checkout, app_dirs, machine_stores())
    if not stores:
        _say(f"app_db_secrets: SKIP — the commit in {tree} holds no {STORE_GLOB} store where this "
              f"check reads that the run on the user's checkout does not read "
              f"({', '.join(user_checkout.shown(c, checkout) for c, _ in app_dirs) or 'no app root'})")
        return 0
    hits = [(s, mine, root, n, o, d) for s, mine, root in stores for n, o, d in scan_store(s)]
    new_hits = [h for h in hits if h[1] or h[5] not in baseline]
    if not args.update_baseline:
        _warn(unproven_warnings(baseline, {h[5] for h in hits if not h[1]}))
    if new_hits and (not args.update_baseline or any(mine for _s, mine, *_ in new_hits)):
        _say(f"app_db_secrets: {len(new_hits)} NEW token-shaped hit(s) with the commit in {tree} — "
              "DO NOT COMMIT until triaged:")
        for store, mine, _root, name, offset, digest in new_hits[:20]:
            whose = "" if mine else " (not the commit's: the run on the user's checkout reads another app root)"
            _say(f"  {store}{whose}: {name} @0x{offset:x} sha256={digest[:16]}...")
        if len(new_hits) > 20:
            _say(f"  ... and {len(new_hits) - 20} more")
        if any(mine for _s, mine, *_ in new_hits):
            _say("  take the store out of the commit (a baseline entry does not cover a store the commit holds)")
        for root in dict.fromkeys(root for _s, mine, root, *_ in new_hits if not mine):
            _say("  triage: remove the leak source; if the string is known/acceptable, run")
            _say(f"          python tools/check_app_db_secrets.py --db-dir {str(root)!r} --update-baseline "
                  "--status ... --note \"...\"")
        return 1
    if args.update_baseline:
        added = record(args, [(name, digest) for *_, name, _offset, digest in hits])
        _say(f"app_db_secrets: baseline updated — {added} digest(s) recorded in {args.baseline}")
        return 0
    _say(f"app_db_secrets: the commit in {tree} is clean ({len(stores)} store(s))")
    return 0


def _say(text: str = "", **kw) -> None:
    """print() that cannot crash on the console's encoding. Under an ASCII locale with Python's UTF-8 mode off
    (LC_ALL=C, PYTHONUTF8=0) stdout is ASCII, and a non-ASCII character raised UnicodeEncodeError out of print(),
    so the tool died with a traceback instead of returning its exit code. A line the stream can hold prints
    unchanged; one it cannot is written with backslash escapes for what it cannot hold. A control character or a line
    break, which a path may hold, is written so too: it would forge a line of the report."""
    text = re.sub("[\x00-\x1f\x7f-\x9f\u2028\u2029]", lambda c: ascii(c[0])[1:-1], text)
    stream = kw.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, getattr(stream, "errors", None) or "strict")
        except UnicodeEncodeError:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text, **kw)


def run(args) -> int:
    try:
        if args.row:
            return triage_rows(args)
        if args.committed_tree is not None:
            return run_committed(args)
        else:
            if args.user_checkout is not None:
                try:
                    user_checkout.adopt(args.user_checkout, RELATIVE_FROM_CHECKOUT)
                except ValueError as e:
                    raise FailClosed(str(e)) from e
            if args.db_dir is not None:
                os.environ[APP_DIR_ENV] = str(args.db_dir)
            baseline = load_baseline(args.baseline)
            _warn(expired_warnings(baseline))
            app_dir = resolve_app_dir()
        if app_dir is None:
            _say("app_db_secrets: SKIP — no Freebuff app dir on this machine "
                 "(expected on CI runners and fresh clones)")
            return 0
        stores = store_files(app_dir, strict=True)
        if not stores:
            _say(f"app_db_secrets: SKIP — {app_dir} has no {STORE_GLOB} stores")
            return 0
        new_hits: list[tuple[Path, str, int, str]] = []
        baselined = 0
        met: list[tuple[str, str]] = []
        for store in stores:
            for name, offset, digest in scan_store(store):
                met.append((name, digest))
                if digest in baseline:
                    baselined += 1
                else:
                    new_hits.append((store, name, offset, digest))
        if args.update_baseline:
            _warn(unproven_warnings(baseline, {digest for _, digest in met}))
            added = record(args, met)
            _say(f"app_db_secrets: baseline updated — {added} digest(s) recorded in {args.baseline}")
            left = len({digest for _, digest in met}) - added
            if left:
                _say(f"app_db_secrets: {left} string(s) that have a row already were left as they were; triage one with "
                     "--row (docs/STORE_CLEANUP_AFTER_ROTATION.md)")
            return 0
        _warn(unproven_warnings(baseline, {digest for _, digest in met}))
        if new_hits:
            _say(f"app_db_secrets: {len(new_hits)} NEW token-shaped hit(s) — DO NOT COMMIT "
                 f"until triaged (app dir: {app_dir}):")
            for store, name, offset, digest in new_hits[:20]:
                _say(f"  {store}: {name} @0x{offset:x} sha256={digest[:16]}...")
            if len(new_hits) > 20:
                _say(f"  ... and {len(new_hits) - 20} more")
            _say("  triage: remove the leak source; if the string is known/acceptable, run")
            _say("          python tools/check_app_db_secrets.py --update-baseline --status ... --note \"...\"")
            return 1
        _say(f"app_db_secrets: clean (0 new hits; {baselined} baselined in "
             f"{len(stores)} store(s), app dir: {app_dir})")
        return 0
    except FailClosed as e:
        _say(f"app_db_secrets: FAIL-CLOSED — {e}", file=sys.stderr)
        return 2


def main() -> int:
    # A name from the filesystem or the environment can hold a byte that is no character (os.fsdecode()'s
    # surrogates); it is shown escaped (`\udcff`), where a strict UTF-8 output would stop the check.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    return run(parse_args())


if __name__ == "__main__":
    sys.exit(main())
