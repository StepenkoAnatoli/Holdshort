#!/usr/bin/env python3
"""Task-ID semantics — minting, format, entropy, and uniqueness.

What the companions imply but never specify: every host-worktree example uses
`task_id = "a3f9"` (`sr/a3f9/auth-refactor`, `.sr-worktrees/a3f9`), yet no companion
says what a task id IS — how it is minted, which strings are valid, how much
entropy it carries, or what makes two ids different tasks. This module is that
specification, executable:

  * Format: `^[0-9a-f]{4,16}$` — lowercase hex, 4 to 16 chars. The companions'
    `a3f9` is a valid 4-hex short id (illustrative short form, fine at small
    scale with the uniqueness check below, not a minting default).
  * Minting: `secrets.token_hex`, never `random`. Default 8 hex chars (32 bits
    of entropy) — enough that accidental collision is negligible once the
    uniqueness check runs, cheap enough to read on a branch name.
  * Uniqueness: an id is unique only against the live scope — the host registry,
    `git worktree list` paths, the branches under `refs/heads/sr/<id>/`, and known
    ledger task ids. `ensure_unique` retries minting (bounded, default 32 tries) and
    fails closed when the scope is exhausted or unreachable, instead of handing
    two workers the same checkout.
  * Derivation (fixed, so every host builds the same names from one id):
    branch `sr/<task-id>/<slug>` (slug sanitized, 1-64 chars, lowercase
    alnum-plus-dash), worktree path `../.sr-worktrees/<task-id>` (preferred
    outside form per host-worktree-flow flag 1; the inside form requires the
    parent checkout to ignore `.sr-worktrees/`).

Stdlib only. No network, no repo state touched — the repo scope is passed in.
"""
from __future__ import annotations

import argparse
import re
import secrets
import subprocess
import sys
from pathlib import Path

TASK_ID_RE = re.compile(r"[0-9a-f]{4,16}")  # matched whole (fullmatch): "$" also matches before a final "\n"
DEFAULT_HEX_CHARS = 8       # 32 bits per mint
DEFAULT_RETRIES = 32
MAX_SLUG = 64


def valid(task_id: str) -> bool:
    """True when `task_id` matches the specified format."""
    return bool(TASK_ID_RE.fullmatch(task_id or ""))


def mint(n_hex_chars: int = DEFAULT_HEX_CHARS) -> str:
    """Mint one candidate id with `secrets` entropy (4-16 hex chars)."""
    if not 4 <= n_hex_chars <= 16 or n_hex_chars % 2:
        raise ValueError(f"n_hex_chars must be an even number in 4..16, got {n_hex_chars}")
    return secrets.token_hex(n_hex_chars // 2)


def slugify(text: str) -> str:
    """Branch-slug form of an objective: lowercase alnum runs joined by one dash."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:MAX_SLUG] or "task"


def branch_for(task_id: str, slug: str) -> str:
    if not valid(task_id):
        raise ValueError(f"invalid task id {task_id!r}")
    s = slugify(slug)
    return f"sr/{task_id}/{s}"


def worktree_path_outside(main_root: Path, task_id: str) -> Path:
    """Preferred outside form: sibling of the main checkout (never nested content)."""
    if not valid(task_id):
        raise ValueError(f"invalid task id {task_id!r}")
    return main_root.parent / ".sr-worktrees" / task_id


class ScopeUnreachable(RuntimeError):
    """The uniqueness scope could not be read — fail closed, do not mint blind."""


# git writes paths and ref names as the raw bytes the filesystem and the ref store hold. Decoding them with the
# locale codec and strict errors (text=True) raised UnicodeDecodeError on a legitimate repository: any non-ASCII
# path or branch under an ASCII locale (LC_ALL=C with PYTHONUTF8=0), and a path whose bytes are not UTF-8 under
# every locale. The filesystem encoding with surrogateescape is how Python itself decodes a path (os.fsdecode):
# it never raises, and the str maps back to the same bytes, so it compares equal to what Path and os.listdir give.
GIT_PATH_TEXT = {"encoding": sys.getfilesystemencoding(), "errors": "surrogateescape"}


# git's output is split on git's own terminators, as raw bytes, before any name is decoded. Text mode turned a "\r"
# inside a path into "\n"; str.splitlines() also split at "\x0b", "\x0c", "\x1c"-"\x1e", "\x85", "\u2028" and
# "\u2029"; and .strip() removed the whitespace a name may begin or end with ("repo ", " notes.md"). A path or ref
# may hold any of these, so each changed the name it was compared with. git ends a line with "\n" alone, on Windows
# too (it sets its standard streams to binary mode).
def git_path(out: bytes) -> str:
    """The one path or ref git printed on a line of its own (`rev-parse --show-toplevel`): its "\\n" removed."""
    return (out[:-1] if out.endswith(b"\n") else out).decode(**GIT_PATH_TEXT)


def git_lines(out: bytes) -> list[str]:
    """Each "\\n"-terminated line of git's output (`worktree list --porcelain`), decoded as a path."""
    return [line.decode(**GIT_PATH_TEXT) for line in out.split(b"\n")]


def git_records(out: bytes) -> list[str]:
    """Each NUL-terminated record of git's `-z` output, decoded as a path; only empty records are dropped."""
    return [record.decode(**GIT_PATH_TEXT) for record in out.split(b"\0") if record]


def git_ref_names(out: bytes, prefix: str = "refs/heads/") -> list[str]:
    """The names `for-each-ref --format=%(refname)` lists under `prefix`, the prefix removed. Each line is one full
    ref name (a ref name holds no "\\n"), in a fixed format no config changes. `git branch` is human output: a
    repository's color.branch or color.ui (always) wraps each name in color escapes, and column.ui (always) puts
    several names on one line. for-each-ref's pattern also matches the refs below it (refs/heads/x matches
    refs/heads/x/y): a caller compares each name exactly."""
    return [line[len(prefix):] for line in git_lines(out) if line.startswith(prefix)]


# A name git may also read as an object id: 4 hex digits (its shortest abbreviation) to 64 (a full SHA-256 id).
HEX_NAME = re.compile(r"[0-9a-fA-F]{4,64}")
# A full object id as git prints it (SHA-1 or SHA-256).
OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# Special revision names, which git reads outside refs/ before any ref (gitrevisions(7)): HEAD, the pseudo-refs
# (FETCH_HEAD, ORIG_HEAD, MERGE_HEAD, ...; AUTO_MERGE and the other root refs git writes), and another worktree's
# HEAD or per-worktree refs by the worktree's name. None is a base or a merge commit a caller names: each is refused,
# whatever refs exist, and the caller names the ref in full or gives the commit id.
SPECIAL_REVISION = re.compile(r"HEAD|[A-Z_-]*_HEAD|AUTO_MERGE|BISECT_EXPECTED_REV|MERGE_AUTOSTASH|NOTES_MERGE_PARTIAL"
                              r"|NOTES_MERGE_REF|(?:main-worktree|worktrees/[^/]+)/.+")


def _one_reading(name: str, run) -> tuple[str, str]:
    """(the one reading of `name`, the object id it names); see unambiguous_revision."""
    if run("check-ref-format", "--allow-onelevel", name).returncode != 0:
        raise ValueError(f"{name!r} is not a ref name or a commit id: name the ref, or give the commit id")
    if SPECIAL_REVISION.fullmatch(name):
        raise ValueError(f"{name!r} is a special revision name, which git reads outside refs/: name the ref in full, "
                         f"or give the commit id")
    candidates = ([name] if name.startswith("refs/") else []) + [
        f"refs/{name}", f"refs/tags/{name}", f"refs/heads/{name}", f"refs/remotes/{name}", f"refs/remotes/{name}/HEAD"]
    listed = run("for-each-ref", "--format=%(refname)", *candidates)
    if listed.returncode != 0:
        raise ValueError(f"{name!r} cannot be looked up: for-each-ref failed (exit {listed.returncode}): "
                         f"{listed.stderr.decode(**GIT_PATH_TEXT).strip()}")
    refs = set(git_lines(listed.stdout))  # a pattern also lists the refs below it: only exact names count
    readings = [ref for ref in candidates if ref in refs]
    if HEX_NAME.fullmatch(name):
        objects = run("rev-parse", f"--disambiguate={name}")
        if objects.returncode != 0:
            raise ValueError(f"{name!r} cannot be looked up: rev-parse --disambiguate failed "
                             f"(exit {objects.returncode}): {objects.stderr.decode(**GIT_PATH_TEXT).strip()}")
        readings += [oid for oid in git_lines(objects.stdout) if oid]
    if len(readings) > 1:
        shown = ", ".join(readings[:4]) + (", ..." if len(readings) > 4 else "")
        raise ValueError(f"{name!r} is ambiguous ({shown}): name the ref in full")
    # git's own reading of the name, which takes a file of that name in its directory before every ref: it must be
    # the one reading found, or there is none to give.
    own = run("rev-parse", "--verify", "--quiet", name)
    if not readings:
        if own.returncode == 0:
            raise ValueError(f"{name!r} names a file in the git directory, not a ref or a commit: name the ref in "
                             f"full, or give the commit id")
        raise ValueError(f"{name!r} names no ref or commit")
    reading = readings[0]
    found = run("rev-parse", "--verify", "--quiet", reading)
    oid = git_path(found.stdout) if found.returncode == 0 else ""
    if not OBJECT_ID.fullmatch(oid):
        raise ValueError(f"{name!r} cannot be read: rev-parse {reading} failed (exit {found.returncode})")
    if own.returncode != 0 or git_path(own.stdout) != oid:
        raise ValueError(f"{name!r} is ambiguous (a file in the git directory, {reading}): name the ref in full")
    return reading, oid


def unambiguous_revision(name: str, run) -> str:
    """`name`, a revision a caller gave (a --base, a merge commit), as it is to be handed to git: the full name of the
    one ref, or the full id of the one object, that it names.

    git reads a name as the first of these that exists (gitrevisions(7)): a file `name` in its own directory (HEAD,
    FETCH_HEAD, ORIG_HEAD and the other special revision names live there), `name` itself when it is a full ref name,
    refs/<name>, refs/tags/<name>, refs/heads/<name>, refs/remotes/<name>, refs/remotes/<name>/HEAD. A hex name is
    also an object id, read before the refs when it is a full id and after them when abbreviated. So a tag `main`
    stood in for the branch main, and a tag named as a commit's abbreviated id for that commit. Raises ValueError,
    naming the readings, when `name` has more than one: a full id that is also a ref's name is refused too, and so is
    a name git reads otherwise than as the one ref found (a file .git/main stood in for refs/heads/main). Also when
    `name` is a special revision name (SPECIAL_REVISION), whatever refs exist; when it names nothing, or nothing but
    a file in the git directory; when it is a revision expression (`main~1`), whose names git reads the same way;
    or when git cannot list the refs. `run(*args)` runs git and returns its CompletedProcess, stdout and stderr as
    bytes."""
    return _one_reading(name, run)[0]


def revision_commit(name: str, run) -> str:
    """The full id of the commit `name` names, read once (unambiguous_revision names the one reading): an annotated
    tag is peeled to its commit, which `rev-parse --verify` alone does not do (it gives the tag object, which no
    merge-base equals). Raises ValueError as unambiguous_revision does, and when the object is no commit (a tree,
    a blob, a tag of either)."""
    reading, oid = _one_reading(name, run)
    peeled = run("rev-parse", "--verify", "--quiet", f"{oid}^{{commit}}")
    commit = git_path(peeled.stdout) if peeled.returncode == 0 else ""
    if not OBJECT_ID.fullmatch(commit):
        raise ValueError(f"{name!r} names no commit ({reading} is {oid})")
    return commit


def collect_taken(repo_root: Path, registry_ids: set[str] | None = None,
                  ledger_ids: set[str] | None = None) -> set[str]:
    """Task ids already in use: registry + ledger + live worktrees/branches.

    Worktree entries named exactly `<hex>` under `.sr-worktrees`, and branches
    under `sr/<hex>/`, count as taken. Anything unreadable raises
    ScopeUnreachable instead of returning a partial set.
    """
    taken: set[str] = set(registry_ids or set()) | set(ledger_ids or set())
    try:
        wt = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=repo_root,
                            capture_output=True, timeout=60)
        if wt.returncode != 0:
            raise ScopeUnreachable(f"git worktree list failed: {wt.stderr.decode(**GIT_PATH_TEXT).strip()}")
        for line in git_lines(wt.stdout):
            if line.startswith("worktree "):
                name = Path(line[len("worktree "):]).name
                if valid(name):
                    taken.add(name)
        br = subprocess.run(["git", "for-each-ref", "--format=%(refname)", "refs/heads/sr/"], cwd=repo_root,
                            capture_output=True, timeout=60)
        if br.returncode != 0:
            raise ScopeUnreachable(f"git for-each-ref failed: {br.stderr.decode(**GIT_PATH_TEXT).strip()}")
        for name in git_ref_names(br.stdout):
            parts = name.split("/")
            if len(parts) >= 3 and parts[0] == "sr" and valid(parts[1]):
                taken.add(parts[1])
    except OSError as e:
        raise ScopeUnreachable(f"git unavailable ({e})") from e
    return taken


def ensure_unique(taken: set[str], n_hex_chars: int = DEFAULT_HEX_CHARS,
                  retries: int = DEFAULT_RETRIES) -> str:
    """Mint an id absent from `taken`; fail closed after `retries` collisions."""
    for _ in range(max(retries, 1)):
        cand = mint(n_hex_chars)
        if cand not in taken:
            return cand
    raise ScopeUnreachable(f"could not mint a fresh id after {retries} tries "
                           f"({len(taken)} taken) — scope exhausted, refusing blind reuse")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Mint and validate Holdshort host task ids.")
    ap.add_argument("--mint", action="store_true", help="print one fresh id (checked against --repo scope)")
    ap.add_argument("--validate", default=None, help="exit 0 iff the value is a valid task id")
    ap.add_argument("--branch", nargs=2, metavar=("TASK_ID", "SLUG"), help="print the branch name derivation")
    ap.add_argument("--n-chars", type=int, default=DEFAULT_HEX_CHARS)
    ap.add_argument("--repo", type=Path, default=None, help="repo root for the uniqueness scope")
    args = ap.parse_args(argv)
    if args.validate is not None:
        print("valid" if valid(args.validate) else "invalid")
        return 0 if valid(args.validate) else 1
    if args.branch is not None:
        try:
            print(branch_for(args.branch[0], args.branch[1]))
        except ValueError as e:
            print(f"task_ids: {e}", file=sys.stderr)
            return 2
        return 0
    if args.mint:
        try:
            taken = collect_taken(args.repo, set(), set()) if args.repo else set()
            print(ensure_unique(taken, args.n_chars))
        except (ScopeUnreachable, ValueError) as e:
            print(f"task_ids: FAIL-CLOSED — {e}", file=sys.stderr)
            return 2
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
