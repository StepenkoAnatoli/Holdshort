#!/usr/bin/env python3
"""Tests for tools/check_credential_hygiene.py — the credential-store hygiene gate.

Invariants under test (each one is a real failure mode, observed or reasoned about):
  C1.  a non-Windows platform has no Windows Credential Manager: the surface is N/A and
       token-presence judgements are SKIPPED, never guessed (CI runners must stay green).
  C2.  a consistent machine (hosts.yml + matching keyring targets + intact GCM helper)
       is clean.
  C3.  keyring gh tokens with no hosts.yml are ORPHANED (exit 1) and the fix names each
       exact target — this was the live state of this machine at check introduction.
  C4.  a `git:` store entry the effective helper chain no longer reads is STALE (exit 1);
       the same entry with the generic `manager` helper intact is clean.
  C5.  a token for an account hosts.yml does not list is STALE; a hosts.yml entry with no
       recorded accounts does NOT produce a false positive for a named token.
  C6.  a hosts.yml host with no stored token and no inline token is STALE; an inline
       oauth_token is reported as information, never as a finding.
  C7.  .git-credentials entries whose host's chain lacks `store` are STALE (exit 1); when
       `store` IS the helper the file is informational only — and the credential value is
       never echoed into stdout/stderr.
  C8.  a malformed .git-credentials line is reported by line number, without echoing it.
  C9.  an unrecognized hosts.yml fails CLOSED (exit 2) — a misread hosts.yml must not
       hide an orphan.
  C10. a malformed baseline fails CLOSED (exit 2) instead of silently disabling triage.
  C11. --update-baseline records subjects (never values) and the next run is clean.
  C12. the hook's `export HOME=<repo root>` cannot hide the user's real credential
       config: USERPROFILE wins, so a decoy HOME config must not make a stale entry look
       reachable.
  C13. a UTF-16 store listing (what a redirected Windows console tool can emit) parses.
  C14. chain semantics match gitcredentials(7): an empty helper value resets the
       accumulated list, file order applies, and another URL's section does not leak in.
  C15. a file under ~/.secrets (e.g. router-key-file) is flagged as
       plaintext-credential-file (exit 1) by NAME ONLY — fixture key material is
       piece-assembled and never echoed into stdout/stderr.
  C16. a missing ~/.secrets dir is clean (expected on CI runners and fresh machines).
  C17. a baselined plaintext-file entry is clean; --update-baseline records the
       subject (never any content).
  C18. a --secrets-dir override pointing at a non-directory fails CLOSED (exit 2).
  C21. git_env() itself: HOME is pinned to USERPROFILE where it is set, and git given that
       environment reads <USERPROFILE>/.gitconfig, not the HOME the hook set; without
       USERPROFILE it keeps HOME (under the hook, the user's checkout).
  C22. --committed-tree audits only what a commit puts at home-relative paths: a legacy
       custody folder fails CLOSED (exit 2), a .git-credentials line and a .secrets/holdshort
       entry are committed-credential findings (exit 1) whatever helper is configured, and
       nothing about the machine is judged (a legacy folder in the real home does not count).
       git runs to find the config files git reads; without it the run fails CLOSED. It takes
       no other surface but --user-checkout, and only an absolute directory. (break test of
       d8f143e) no baseline entry covers a credential the commit holds, its `commit:` subject
       included, and --update-baseline records none.
  C23. --user-checkout DIR audits DIR as the home, with git config read as git reads it in
       DIR (its local config) and relative paths in the environment taken from DIR, while
       the check runs elsewhere; only an absolute directory is accepted.
  C24. --committed-tree TREE --user-checkout CHECKOUT reads the commit where the CHECKOUT run
       reads, for every location inside CHECKOUT (GPT review of b8a9f7b, F2): a gh config dir
       named relatively in GH_CONFIG_DIR or XDG_CONFIG_HOME, and a git config file. A
       malformed hosts.yml or an unreadable git config file in the commit fails CLOSED while
       the working tree's copy is fine; an inline token is a finding that a machine baseline
       entry does not silence; locations outside CHECKOUT are the machine run's alone, and
       naming one does not take the commit's default places (.config/gh, .gitconfig) out.
  C25. the gh config dir is resolved in gh's own order (go-gh pkg/config ConfigDir()):
       GH_CONFIG_DIR, $XDG_CONFIG_HOME/gh, %APPDATA%/GitHub CLI on Windows only, then
       <home>/.config/gh. XDG wins over APPDATA, and APPDATA means nothing off Windows.
  C26. git_config_files() chooses the files git reads as git does (GPT review of c96bda5, F3),
       checked against git's own --show-origin: GIT_CONFIG_NOSYSTEM as git reads a boolean (a
       value git refuses fails CLOSED), an empty GIT_CONFIG_GLOBAL or GIT_CONFIG_SYSTEM naming
       no file, an empty XDG_CONFIG_HOME falling back to HOME, GIT_CONFIG_SYSTEM normalized; a
       trailing slash or last `.` (GPT review of fe30970, F2); relative names, from git's working
       directory (GPT review of a0790ed, F2).
  C27. in the commit, what is not there (missing, a link that leads nowhere) is not read, as
       git and gh skip it, and what is there but is not a file fails CLOSED (GPT review of
       c96bda5, F4): a .gitconfig, hosts.yml or .git-credentials that is a directory; the legacy
       folder as a dangling link; a .secrets/holdshort file. The machine's hosts.yml too.
  C28. where a link the commit holds leads a location to a place outside the commit that the
       working tree does not lead to (.git-credentials to a file elsewhere, .config/gh or
       .secrets/holdshort to a directory elsewhere), the commit's run fails CLOSED: what is there
       is not the commit's to judge, and the run on the checkout reads another place. Where the
       working tree holds the same link, the run on the checkout reads it, and the commit's
       does not.
  C29. (GPT review of 21880ae, F1) the repository's own config is found whatever its directory's name
       holds (a --separate-git-dir whose name holds a newline or ends in a space: each directory
       asked for on its own, read as bytes), and what it includes is checked in the commit; a
       checkout git finds no repository in fails CLOSED.
  C30. (GPT's invariant on 21880ae: discovery completeness) the machine's secrets dir that is
       a link loop cannot be looked up and fails CLOSED; it is not "no secrets dir". One that
       is not there, or a link that leads nowhere, is still clean.
  C31. (GPT review of 25a0222, F3; of fe30970, F1) the system config file git is built with
       is named by its path wherever git reads one: the origin of its entries, the file git
       names where it cannot read it and nothing is there, or, where it holds no entries,
       `git var GIT_CONFIG_SYSTEM`. Every other answer fails CLOSED (unreadable, malformed, a
       listing not recognized, a key git would not print, git's unread-file words with an exit
       other than 128, an older git that cannot name an empty file), and only a path is kept for
       the next call. git's own words, and the keys it prints, are matched against the git that
       runs the tests. (GPT review of bfd0080, F1) git's message shows a control byte as `?` and
       is cut at GIT_MESSAGE_MAX bytes: a name with a `?`, or a message that long, is asked of git
       var and taken only as git shows it there and normal; an older git fails CLOSED. How git
       shows a name, and where it cuts, are matched against the git that runs the tests.
  C32. (the class of GPT's F3 on 25a0222) the legacy custody folder that cannot be looked up
       (a link loop on the way) fails CLOSED, with an explicit --secrets-dir elsewhere too;
       os.path.lexists() took it for no folder.
  C33. (GPT review of fe30970, F1) the system config file is looked up in the commit wherever
       git reads it, whatever the machine's copy holds: through a link into the checkout, where
       the working tree's file is empty or not there and the commit's is malformed, the commit
       is refused; a well-formed one is read in the commit. (GPT review of bfd0080, F1) the same
       with a carriage return, a control byte or a `?` in the file's path; an older git fails
       CLOSED there.
  C34. (GPT review of fe30970, F2) a home .gitconfig the commit links to `plain.txt/` or
       `plain.txt/.`, with plain.txt a file, is not there to git (ENOTDIR): the commit is not
       refused for what plain.txt holds. A link to plain.txt itself is read, and refused. The
       same for GIT_CONFIG_GLOBAL naming `plain.txt/` or `plain.txt/.`. (GPT review of a0790ed)
       F1: include names Path takes for one (`plain.txt/`, `plain.txt`) are visited as two, in
       either order; F2: relative GIT_CONFIG_GLOBAL and GIT_CONFIG_SYSTEM values through
       --user-checkout, taken from the checkout as git takes them. Each compared with git's own
       outcome in a directory holding the commit. (GPT review of 8d198f8, F1) a GIT_CONFIG_SYSTEM
       whose failed normalization leaves part of a UTF-8 character: the outcome is git's.
  C35. (GPT review of a0790ed, F2) git_normalized() is git's normalize_path_copy(): for each
       value, relative and absolute, the path git names where it cannot read the system file,
       climbing paths (which git leaves as its buffer holds them) included. (GPT review of
       8d198f8, F1) compared as bytes, with UTF-8 characters and bytes that are none. (GPT review
       of bfd0080, F2) git's message is compared as git shows a name; and where the port names a
       file, a file made there is read by git, which names it as it is (-z), control bytes too.
       (GPT review of d8f143e, F3) all 90 such cases qualify, and off macOS all 90 are read.
  C36. (GPT review of 8d198f8, F1, same class) a config file whose name is no UTF-8 is shown
       escaped where the output is strict UTF-8, not a traceback; a malformed one is refused.
  C37. (GPT review of bfd0080, same class as F1) config_entries() reads git's -z listing: a
       value holding a newline is one entry (it read as more, here a helper no file sets), and
       a key whose subsection holds `=` is whole; a valueless key is left out, as before. (GPT
       review of 51ce402, F1) a record git does not write (a key with no section, an empty
       key, a file or blob with no name) fails closed, in both listings, and no refusal shows
       what git printed, as a key or value can hold a credential. (GPT review of d8f143e, F1)
       so does a command line or standard input with a name, where git writes none. (GPT review
       of d8f143e, F2) a key git cuts at a NUL in a quoted subsection fails closed where the cut
       key is not in git's key form, and is read as git lists it where it is.
  C38. (break test of 51ce402) a config file this user may not read is judged as git judges it:
       a global, XDG or GIT_CONFIG_GLOBAL file the commit links to one is skipped, as git skips
       it (it was refused); a system file behind a directory this user may not search, and an
       include of an unreadable file, are refused, as git dies there (the system file was
       passed), GIT_CONFIG_SYSTEM's and the one git is built with alike. Each compared with
       git's own outcome; the same files readable are read.
  C39. (GPT review of 7133cc0, R20-F2) git_normalized() ports Git for Windows' build too: `\\` a
       separator, a drive prefix (any first character) or a UNC root the root, each separator
       written `/`; on every platform, against values worked by hand from its source. A value
       that is no Unicode text, or that leaves a name that is no UTF-8, is refused there.
  C40. (GPT review of 7133cc0, R20-F2) on Windows, git_normalized() against Git for Windows'
       own answer, as C35 on POSIX: the name git gives where it cannot read the file, and the
       file git reads where the port names one in the case's directory (run by the Windows
       CI job; skipped elsewhere).
  C41. (the Windows CI job, 12d943b) a git config file in the commit holding a byte that is no
       UTF-8 is read as git reads it: a Latin-1 user.name passes, where Windows' strict
       os.fsdecode() stopped the check with a traceback; an include of a path that is no UTF-8
       is skipped where nothing is there on POSIX, and fails closed on Windows, which takes a
       name as UTF-8 alone.
  C42. (GPT review of 0298984, R21-F1) a lookup user_checkout.locate() refuses as one it does
       not model (Windows: a verbatim name, a reparse point outside the checkout) is never
       left to the run on the user's checkout, with no entry of the commit on the way or one:
       at gh's hosts file, at .git-credentials and at a git config file, the commit's run
       fails CLOSED, where it read clean over a token or a broken config the commit holds.
       The refusal is injected, on every platform; C43 makes it natively on Windows.
  C44. (GPT review of ec2a8f0, R22-F1) an entry of the commit's `.secrets/holdshort` whose own
       lookup fails is never taken for the working tree's: the entries were sorted by who holds
       them without asking whether the lookup succeeded, so one refused as "checkout" or
       "machine" dropped out, and where the directory is the working tree's as well
       (same_place()) the commit's run read clean over the key file the commit holds. It fails
       CLOSED. The refusal is injected, on every platform; C45 makes it natively on Windows.
  C45. (same) natively: a key file the commit holds in `.secrets/holdshort` under a name shaped
       like a short 8.3 name (`KEY~1.PEM`), which locate() refuses in the checkout, fails CLOSED;
       on every platform since GPT's review of 162c1b6 (R27-F2), as a checkout anywhere may be on
       a FAT or NTFS volume.
  C46. (break test of 4b9b2dc) a checkout on a file system that gives no inode (0, as some
       Windows file systems do): locate() knew the checkout by (device, inode) alone, took the
       root for it, found nothing of the commit below it, and the commit's run read clean over
       the key file the commit holds in `.secrets/holdshort`. Every lookup there is refused, so
       the run fails CLOSED, and no two entries are the same entry (_same_entry()). The inode
       is taken away at user_checkout's `os`, on every platform.
  C47. (break test of 4b9b2dc) an include path that begins with a separator (`/x`, `\\x`) is kept
       as it is on every Python version, as git takes it for absolute: with Windows' os.path on
       Python 3.13 and later (where ntpath.isabs("/x") is False) include_target() joined it below
       the including file's directory, where git does not look, so a broken file the commit
       holds where git does look went unjudged; 3.10 to 3.12 kept it. Windows' path rules are put
       in at check_credential_hygiene's `os`, this Python's own and 3.13's alike.

Every fixture is a temp dir; the real credential store and the real hosts.yml are never
read (cmdkey is never executed, APPDATA/HOME/USERPROFILE all point into the fixture, for
calls made in this process too: setUp points HOME and USERPROFILE at an empty one).
Fixture token values are piece-assembled so this tracked file never trips
tools/check_secrets.py itself, and no test ever prints a credential-shaped value.
"""
from __future__ import annotations

import contextlib
import errno
import importlib.util
import io
import json
import locale
import ntpath
import os
import random
import re
import string
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "check_credential_hygiene.py"

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location("git_env", REPO / "tools" / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

# Registered in sys.modules: @dataclass resolves the defining module through it
# (exec_module without registration fails on Python 3.14+).
spec = importlib.util.spec_from_file_location("cch", TOOL)
cch = importlib.util.module_from_spec(spec)
sys.modules["cch"] = cch
spec.loader.exec_module(cch)

# Two pieces: the literal in this file is never a full token shape.
FAKE_PAT = "ghp_" + "A1b2C3d4E5" * 4


def apfs_refused(e: OSError) -> bool:
    """Whether `e` is macOS's refusal of a name that is no UTF-8, which APFS does not take (EILSEQ, "Illegal byte
    sequence", as macOS CI shows it): the one failure the tests that make such names allow, and then only for a
    name that is no UTF-8. Anything else, on any system, is raised by the caller."""
    if sys.platform != "darwin" or e.errno != errno.EILSEQ or e.filename is None:
        return False
    try:
        os.fsencode(e.filename).decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def link_refused(e: OSError) -> bool:
    """Whether `e`, raised by os.symlink(), says this host makes no link: Windows grants this account no right to
    one (ERROR_PRIVILEGE_NOT_HELD, 1314), or a POSIX file system or system call makes none (EPERM, EOPNOTSUPP,
    ENOSYS, as symlink(2) gives them). The one failure a test that needs a link skips on; anything else (EIO,
    ENOSPC, EEXIST, EACCES, ...) is no want of links, and is raised by the caller (GPT review of 4c257ce,
    R42-F2)."""
    if sys.platform == "win32":
        return getattr(e, "winerror", None) == 1314
    return e.errno in {errno.EPERM, errno.ENOSYS, *(getattr(errno, n) for n in ("EOPNOTSUPP", "ENOTSUP")
                                                    if hasattr(errno, n))}


def listing(*entries: tuple[str, str]) -> str:
    """A cmdkey-style listing (target, user) with the real block structure."""
    blocks = []
    for target, user in entries:
        block = (f"    Target: LegacyGeneric:target={target}\n"
                 "    Type: Generic \n")
        if user:
            block += f"    User: {user}\n"
        block += "    Local machine persistence\n    \n"
        blocks.append(block)
    return "\n  Currently stored credentials:\n  \n" + "".join(blocks)


def gh_dir(tmp: Path, hosts_yml: str | None = None) -> Path:
    d = tmp / "ghcfg"
    d.mkdir(exist_ok=True)
    if hosts_yml is not None:
        (d / "hosts.yml").write_text(hosts_yml, encoding="utf-8")
    return d


def gitconfig(tmp: Path, content: str, name: str = "fixture-gitconfig") -> Path:
    p = tmp / name
    p.write_text(content, encoding="utf-8")
    return p


def env_for(tmp: Path, *, gitconfig_path: Path | None = None, home_dir: Path | None = None,
            home_config: str | None = None, extra: dict | None = None) -> dict:
    """Fixture env: git config scopes, user home, and APPDATA all inside the temp dir."""
    empty = tmp / "empty-gitconfig"
    if not empty.exists():
        empty.write_text("", encoding="utf-8")
    home = home_dir or (tmp / "userhome")
    home.mkdir(exist_ok=True)
    if home_config is not None:
        (home / ".gitconfig").write_text(home_config, encoding="utf-8")
    env = dict(os.environ)
    env["GIT_CONFIG_SYSTEM"] = str(empty)
    if gitconfig_path is not None:
        env["GIT_CONFIG_GLOBAL"] = str(gitconfig_path)
    else:
        env.pop("GIT_CONFIG_GLOBAL", None)
    env["USERPROFILE"] = str(home)
    env["HOME"] = str(home)
    env["APPDATA"] = str(tmp / "appdata-with-no-gh")
    env.pop("GH_CONFIG_DIR", None)
    env.pop("XDG_CONFIG_HOME", None)    # gh reads $XDG_CONFIG_HOME/gh first: not the caller's
    env.update(extra or {})
    return env


def run_cli(tmp: Path, env: dict, *args: str):
    base = ["--baseline", str(tmp / "baseline.json")]
    if "--store-listing" not in args:
        store = tmp / "empty-store-listing.txt"
        store.write_text(listing(), encoding="utf-8")
        base += ["--store-listing", str(store)]
    return subprocess.run([sys.executable, str(TOOL), *base, *args],
                          capture_output=True, text=True, timeout=120, env=env)


def relative(path) -> str:
    """`path` relative to the working directory, where a relative path can name it there. On Windows none can where
    the two are on different drives (the Windows CI job: the checkout on D:, the temporary directory on C:), and a
    relative path from the path's grandparent stands in: the case refuses a name for being relative alone."""
    try:
        return os.path.relpath(path)
    except ValueError:
        return os.path.relpath(path, Path(path).parent.parent)


def git_access_errno(path: str) -> int:
    """0 where git's lookup of `path` finds something, else the errno it gets. On POSIX, as os.stat() looks it up. On
    Windows, as the C runtime's _waccess() does, which Git for Windows' access() calls (compat/mingw.c
    mingw_access()): os.stat() took `glob/` (glob a file) for nothing there, where _waccess() answers EINVAL and git
    stops, "fatal: unable to access '...glob/': Invalid argument" (the Windows CI job, 8a41240)."""
    if sys.platform == "win32":
        import ctypes
        crt = ctypes.CDLL("ucrtbase", use_errno=True)
        ctypes.set_errno(0)
        return 0 if crt._waccess(ctypes.c_wchar_p(path), 4) == 0 else ctypes.get_errno()
    try:
        os.stat(path)
    except OSError as e:
        return e.errno
    return 0


def os_name(text: str) -> str:
    """`text`'s UTF-8 bytes (a surrogate standing for the byte it escapes) as the OS hands such a name back to
    Python, os.fsdecode()'s: `text` itself where the file system encoding is UTF-8, surrogate escapes where it is
    ASCII (LC_ALL=C with PYTHONUTF8=0, the locale main's #204 runs every check in), in which Python cannot name a
    character other than ASCII. The same bytes on disk, and to git, either way."""
    return os.fsdecode(text.encode("utf-8", "surrogateescape"))


def _names_text() -> bool:
    """Whether this Python names a file with characters other than ASCII: not where the file system encoding is
    ASCII. Python on Windows always does (UTF-8), so a case that stands in for Git for Windows needs it."""
    try:
        os.fsencode("\u00e9")
    except UnicodeEncodeError:
        return False
    return True


NAMES_TEXT = _names_text()


def shown(text: str) -> str:
    """`text` as the check writes it on this locale's console, where it escapes what the console cannot hold
    (main(): errors="backslashreplace"), and as text=True reads it back."""
    console = locale.getpreferredencoding(False)
    return text.encode(console, "backslashreplace").decode(console)


@contextlib.contextmanager
def disk_full_on_write(nth: int = 1, keep: int = 64):
    """Files open as usual, but the nth text-mode file opened for writing puts down only its first `keep` characters,
    flushes them and raises ENOSPC: an offline stand-in for a disk that fills part-way through a write."""
    real_open = io.open
    opened = [0]

    class Failing:
        def __init__(self, fh):
            self._fh = fh

        def write(self, text):
            self._fh.write(text[:keep])
            self._fh.flush()
            raise OSError(errno.ENOSPC, "No space left on device (injected)")

        def __getattr__(self, name):
            return getattr(self._fh, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()
            return False

    def failing_open(file, mode="r", *args, **kwargs):
        fh = real_open(file, mode, *args, **kwargs)
        if any(m in mode for m in "wax") and "b" not in mode:
            opened[0] += 1
            if opened[0] == nth:
                return Failing(fh)
        return fh

    with mock.patch("builtins.open", failing_open), mock.patch("io.open", failing_open):
        yield


def _can_symlink() -> bool:
    """Whether this host makes a file symlink: Windows needs a privilege (or Developer Mode) for one."""
    with tempfile.TemporaryDirectory() as d:
        try:
            os.symlink(os.path.join(d, "target"), os.path.join(d, "link"))
        except (OSError, NotImplementedError):
            return False
        return os.path.islink(os.path.join(d, "link"))


NEEDS_SYMLINKS = unittest.skipUnless(_can_symlink(), "this host cannot make a symlink (Windows without the privilege "
                                                     "or Developer Mode)")


class CredentialHygiene(unittest.TestCase):

    def setUp(self):
        # Calls made in this process (C1's inspect()) read the home from os.environ: point it
        # at an empty fixture, so the caller's home never decides a result. Under the hook
        # that home is the gate's checkout, so a commit staging .secrets/smart-router made
        # C1 fail closed in place of the check that judges the commit.
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        patched = mock.patch.dict(os.environ, {"HOME": home.name, "USERPROFILE": home.name})
        patched.start()
        self.addCleanup(patched.stop)

    # C1 -------------------------------------------------------------------
    def test_c1_non_windows_surface_is_na_and_token_presence_not_guessed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp, "github.com:\n    user: U\n    oauth_token: !!!\n")
            (entries, desc, available, hosts, _hdesc, creds, malformed, config,
             _secrets, _secrets_desc) = cch.inspect(
                store_path=None, gh_config_override=d, credentials_file=tmp / "none",
                platform="linux", config=[])
            self.assertFalse(available)
            self.assertEqual(entries, [])
            self.assertIn("N/A", desc)
            findings, _info, _other = cch.hygiene_findings(
                entries, available, hosts, creds, malformed, config)
        self.assertEqual(findings, [],
                         "a surface that does not exist must not be judged as 'no token'")

    # C2 -------------------------------------------------------------------
    def test_c2_consistent_machine_is_clean(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp, "github.com:\n    user: U\n    oauth_token: !!!\n")
            lst = tmp / "listing.txt"
            lst.write_text(listing(("gh:github.com:U", "U"), ("gh:github.com:", ""),
                                   ("git:https://example.com", "U")), encoding="utf-8")
            cfg = gitconfig(tmp, "[credential]\n\thelper = manager\n")
            r = run_cli(tmp, env_for(tmp, gitconfig_path=cfg),
                        "--store-listing", str(lst), "--gh-config-dir", str(d))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("clean (0 new findings", r.stdout)

    # C3 -------------------------------------------------------------------
    def test_c3_orphaned_gh_keyring_tokens(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp)          # exists, but no hosts.yml — the live state on 10-12
            lst = tmp / "listing.txt"
            lst.write_text(listing(("gh:github.com:U", "U"), ("gh:github.com:", "")),
                           encoding="utf-8")
            r = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                        "--gh-config-dir", str(d), "--credentials-file", str(tmp / "none"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("orphaned-gh-keyring-token: gh:github.com:U", r.stdout)
        self.assertIn("orphaned-gh-keyring-token: gh:github.com:", r.stdout)
        self.assertIn("no hosts.yml", r.stdout)
        self.assertIn('cmdkey /delete:"gh:github.com:U"', r.stdout)

    # C4 -------------------------------------------------------------------
    def test_c4_stale_git_entry_vs_intact_manager_chain(self):
        reset = ("[credential]\n\thelper = manager\n"
                 '[credential "https://example.com"]\n\thelper =\n\thelper = other-helper\n')
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_text(listing(("git:https://example.com", "U")), encoding="utf-8")
            stale = run_cli(tmp, env_for(tmp, gitconfig_path=gitconfig(tmp, reset)),
                            "--store-listing", str(lst), "--gh-config-dir", str(d))
            reachable = run_cli(
                tmp, env_for(tmp, gitconfig_path=gitconfig(
                    tmp, "[credential]\n\thelper = manager\n", name="keep.cfg")),
                "--store-listing", str(lst), "--gh-config-dir", str(d))
        self.assertEqual(stale.returncode, 1, stale.stdout + stale.stderr)
        self.assertIn("stale-git-credential: git:https://example.com", stale.stdout)
        self.assertIn("other-helper", stale.stdout)
        self.assertEqual(reachable.returncode, 0, reachable.stdout + reachable.stderr)
        self.assertIn("clean", reachable.stdout)

    # C5 -------------------------------------------------------------------
    def test_c5_account_not_listed_is_stale_but_empty_users_is_not_a_false_positive(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            lst = tmp / "listing.txt"
            lst.write_text(listing(("gh:github.com:Bob", "Bob")), encoding="utf-8")
            listed = gh_dir(tmp, "github.com:\n    user: Alice\n    oauth_token: !!!\n")
            r = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                        "--gh-config-dir", str(listed))
            no_users = gh_dir(tmp, "github.com:\n    oauth_token: !!!\n")
            r2 = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                         "--gh-config-dir", str(no_users))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("stale-gh-keyring-token: gh:github.com:Bob", r.stdout)
        self.assertEqual(r2.returncode, 0,
                         "a hosts.yml without recorded accounts must not condemn named tokens")
        self.assertIn("clean", r2.stdout)

    # C6 -------------------------------------------------------------------
    def test_c6_hosts_entry_without_token_is_stale_and_inline_token_is_info(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            lst = tmp / "listing.txt"
            lst.write_text(listing(("MicrosoftAccount:target=SSO_POP_User", "u")),
                           encoding="utf-8")
            no_token = gh_dir(tmp, "github.com:\n    user: U\n    oauth_token: !!!\n")
            r = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                        "--gh-config-dir", str(no_token), "--credentials-file", str(tmp / "none"))
            inline = gh_dir(tmp, "github.com:\n    user: U\n    oauth_token: " + FAKE_PAT + "\n")
            r2 = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                         "--gh-config-dir", str(inline), "--credentials-file", str(tmp / "none"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("stale-hosts-entry: hosts.yml:github.com", r.stdout)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("inline oauth_token", r2.stdout)
        for out in (r2.stdout, r2.stderr):
            self.assertNotIn(FAKE_PAT, out, "hosts.yml token values must never be echoed")

    # C7 -------------------------------------------------------------------
    def test_c7_plaintext_store_entries_and_no_value_echo(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "userhome"
            home.mkdir()
            (home / ".git-credentials").write_text(
                f"https://user:{FAKE_PAT}@example.com\n", encoding="utf-8")
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_text(listing(), encoding="utf-8")
            no_store = run_cli(tmp, env_for(tmp, home_dir=home, gitconfig_path=gitconfig(
                tmp, "[credential]\n\thelper = manager\n")),
                "--store-listing", str(lst), "--gh-config-dir", str(d))
            with_store = run_cli(tmp, env_for(tmp, home_dir=home, gitconfig_path=gitconfig(
                tmp, "[credential]\n\thelper = store\n", name="store.cfg")),
                "--store-listing", str(lst), "--gh-config-dir", str(d))
        self.assertEqual(no_store.returncode, 1, no_store.stdout + no_store.stderr)
        self.assertIn("stale-plaintext-credential: store-file:example.com", no_store.stdout)
        self.assertEqual(with_store.returncode, 0, with_store.stdout + with_store.stderr)
        self.assertIn("in use for example.com", with_store.stdout)
        for r in (no_store, with_store):
            for out in (r.stdout, r.stderr):
                self.assertNotIn(FAKE_PAT, out, "the store file's value must never be echoed")

    # C8 -------------------------------------------------------------------
    def test_c8_malformed_store_line_reported_by_number_without_echo(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "userhome"
            home.mkdir()
            (home / ".git-credentials").write_text(f"example.com:{FAKE_PAT}\n", encoding="utf-8")
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_text(listing(), encoding="utf-8")
            r = run_cli(tmp, env_for(tmp, home_dir=home),
                        "--store-listing", str(lst), "--gh-config-dir", str(d))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("store-file:line-1", r.stdout)
        for out in (r.stdout, r.stderr):
            self.assertNotIn(FAKE_PAT, out)

    # C9 -------------------------------------------------------------------
    def test_c9_unrecognized_hosts_yml_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp, "this line has no trailing colon and is not a host key\n")
            lst = tmp / "listing.txt"
            lst.write_text(listing(), encoding="utf-8")
            r = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                        "--gh-config-dir", str(d))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # C10 ------------------------------------------------------------------
    def test_c10_malformed_baseline_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "baseline.json").write_text("{ this is not json", encoding="utf-8")
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_text(listing(), encoding="utf-8")
            r = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                        "--gh-config-dir", str(d))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # C11 ------------------------------------------------------------------
    def test_c11_update_baseline_records_subjects_not_values(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_text(listing(("gh:github.com:U", "U"),
                                   ("git:https://example.com", "U")), encoding="utf-8")
            env = env_for(tmp)
            args = ("--store-listing", str(lst), "--gh-config-dir", str(d))
            first = run_cli(tmp, env, *args)
            self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
            upd = run_cli(tmp, env, *args, "--update-baseline", "--note", "unit-test triage")
            self.assertEqual(upd.returncode, 0, upd.stdout + upd.stderr)
            again = run_cli(tmp, env, *args)
            doc = json.loads((tmp / "baseline.json").read_text(encoding="utf-8"))
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("baselined", again.stdout)
        self.assertIn("gh:github.com:U", doc["entries"])
        self.assertIn("git:https://example.com", doc["entries"])
        self.assertEqual(doc["last_update_note"], "unit-test triage")
        self.assertNotIn(FAKE_PAT, json.dumps(doc))

    # C12 ------------------------------------------------------------------
    def test_c12_decoy_home_config_cannot_hide_a_stale_entry(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            real = tmp / "realhome"
            decoy = tmp / "hook-home"
            decoy.mkdir()
            # the decoy (a hook's HOME=<repo root>) would make the entry reachable
            (decoy / ".gitconfig").write_text("[credential]\n\thelper = manager\n",
                                              encoding="utf-8")
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_text(listing(("git:https://example.com", "U")), encoding="utf-8")
            # the real user config resets helpers for this URL: unreachable
            env = env_for(tmp, home_dir=real,
                          home_config='[credential "https://example.com"]\n\thelper =\n'
                                      "\thelper = other-helper\n",
                          extra={"HOME": str(decoy)})
            r = run_cli(tmp, env, "--store-listing", str(lst), "--gh-config-dir", str(d))
        self.assertEqual(r.returncode, 1,
                         "USERPROFILE's config must decide, not the hook-exported HOME")
        self.assertIn("stale-git-credential: git:https://example.com", r.stdout)

    # C13 ------------------------------------------------------------------
    def test_c13_utf16_store_listing_parses(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_bytes(listing(("gh:github.com:U", "U")).encode("utf-16"))
            r = run_cli(tmp, env_for(tmp), "--store-listing", str(lst),
                        "--gh-config-dir", str(d))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("orphaned-gh-keyring-token: gh:github.com:U", r.stdout)

    # C14 ------------------------------------------------------------------
    def test_c14_chain_reset_semantics(self):
        E = cch.ConfigEntry
        reset = [E("file:sys", "credential.helper", "manager"),
                 E("file:user", "credential.https://github.com.helper", ""),
                 E("file:user", "credential.https://github.com.helper", "gh-helper")]
        self.assertEqual(cch.helper_chain("https://github.com", reset), ["gh-helper"])
        self.assertEqual(cch.helper_chain("https://example.com", reset), ["manager"])
        self.assertEqual(cch.helper_chain("http://github.com", reset), ["manager"])

        both = [E("f", "credential.helper", "manager"),
                E("f", "credential.https://github.com.helper", "extra")]
        self.assertEqual(cch.helper_chain("https://github.com", both), ["manager", "extra"])

        other_url = [E("f", "credential.https://gist.github.com.helper", "y")]
        self.assertEqual(cch.helper_chain("https://github.com", other_url), [],
                         "another URL's section must not leak into this chain")

        kinds = [cch.helper_kind(h) for h in
                 ["manager", "!/path/git-credential-manager", "store", "git-credential-store",
                  "!'C:\\Program Files\\GitHub CLI\\gh.exe' auth git-credential"]]
        self.assertEqual(kinds, ["manager", "manager", "store", "store", "gh"])


    # C15 ------------------------------------------------------------------
    def test_c15_secrets_dir_file_flagged_by_name_only(self):
        # Three pieces: no literal in this file is ever a full key shape.
        fake = "sk-ant-" + "fake0123456789" + "abcdef0123"
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "userhome"
            home.mkdir()
            secrets = home / cch.SECRETS_DIR_NAME
            secrets.mkdir(parents=True)
            (secrets / "router-key-file").write_text(f"ROUTER_FIXTURE_KEY={fake}\n",
                                                 encoding="utf-8")
            env = env_for(tmp, home_dir=home)
            r = run_cli(tmp, env)
            blob = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, blob)
        self.assertIn("plaintext-credential-file: plaintext-file:router-key-file", r.stdout)
        self.assertNotIn(fake, blob,
                         "the gate must never echo file contents (names only)")

    # C16 ------------------------------------------------------------------
    def test_c16_missing_secrets_dir_is_clean(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = env_for(tmp)  # userhome has no .secrets dir
            r = run_cli(tmp, env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("clean (0 new findings", r.stdout)

    # C17 ------------------------------------------------------------------
    def test_c17_baselined_plaintext_entry_and_update_records_subject(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "userhome"
            (home / cch.SECRETS_DIR_NAME).mkdir(parents=True)
            (home / cch.SECRETS_DIR_NAME / "router-key-file").write_text("placeholder\n",
                                                           encoding="utf-8")
            env = env_for(tmp, home_dir=home)
            first = run_cli(tmp, env)
            self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
            upd = run_cli(tmp, env, "--update-baseline", "--note", "unit-test triage")
            self.assertEqual(upd.returncode, 0, upd.stdout + upd.stderr)
            again = run_cli(tmp, env)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            doc = json.loads((tmp / "baseline.json").read_text(encoding="utf-8"))
        self.assertIn("plaintext-file:router-key-file", doc["entries"])
        self.assertIn("plaintext-credential-file",
                      doc["entries"]["plaintext-file:router-key-file"])

    # C18 ------------------------------------------------------------------
    def test_c18_secrets_override_not_a_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            notdir = tmp / "not-a-dir"
            notdir.write_text("x", encoding="utf-8")
            r = run_cli(tmp, env_for(tmp), "--secrets-dir", str(notdir))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # C19 ------------------------------------------------------------------
    def test_c19_legacy_custody_folder_fails_closed_without_being_read(self):
        # ADR-0003: keys left in the pre-rename folder must not pass as "no secrets dir"
        fake = "FAKE-LEGACY-KEY-0123456789"
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = env_for(tmp)
            legacy = tmp / "userhome" / ".secrets" / "smart-router"
            legacy.mkdir(parents=True)
            (legacy / "plain.key").write_text(fake, encoding="utf-8")
            r = run_cli(tmp, env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("FAIL-CLOSED", r.stderr)
            self.assertIn("legacy custody folder", r.stderr)
            self.assertNotIn(fake, r.stdout + r.stderr, "the legacy folder is detected, never read")
            # after the CHANGELOG move the same machine is judged on the new folder
            legacy.rename(legacy.parent / "holdshort")
            moved = run_cli(tmp, env)
        self.assertNotIn("legacy custody folder", moved.stdout + moved.stderr)
        self.assertIn("plain.key", moved.stdout, moved.stdout + moved.stderr)

    # C20 ------------------------------------------------------------------
    def test_c20_legacy_custody_folder_fails_closed_with_explicit_secrets_dir(self):
        # an explicit --secrets-dir must not hide keys left in the pre-rename folder
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = env_for(tmp)
            legacy = tmp / "userhome" / ".secrets" / "smart-router"
            legacy.mkdir(parents=True)
            (legacy / "plain.key").write_text("FAKE-LEGACY-KEY-0123456789", encoding="utf-8")
            new = tmp / "userhome" / ".secrets" / "holdshort"
            r = run_cli(tmp, env, "--secrets-dir", str(new))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("legacy custody folder", r.stderr)

    # C21 ------------------------------------------------------------------
    def test_c21_git_env_takes_userprofile_as_home_where_it_is_set(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            profile, hook_home = tmp / "profile", tmp / "hook-home"
            for home, label in ((profile, "profile"), (hook_home, "hook-home")):
                home.mkdir()
                (home / ".gitconfig").write_text(f"[probe]\n\twhere = {label}\n", encoding="utf-8")
            base = {k: v for k, v in os.environ.items()
                    if not k.startswith("GIT_") and k not in ("USERPROFILE", "XDG_CONFIG_HOME")}
            base["GIT_CONFIG_NOSYSTEM"] = "1"
            for given, home, label in (({**base, "HOME": str(hook_home), "USERPROFILE": str(profile)},
                                        profile, "profile"),
                                       ({**base, "HOME": str(hook_home)}, hook_home, "hook-home")):
                with self.subTest(userprofile="USERPROFILE" in given):
                    saved = dict(os.environ)
                    try:
                        os.environ.clear()
                        os.environ.update(given)
                        env = cch.git_env()
                    finally:
                        os.environ.clear()
                        os.environ.update(saved)
                    self.assertEqual(env["HOME"], str(home))
                    read = subprocess.run(["git", "config", "--get", "probe.where"], cwd=tmp, env=env,
                                          capture_output=True, text=True, timeout=60)
                    self.assertEqual(read.stdout.strip(), label, read.stderr)


    # C22 ------------------------------------------------------------------
    def test_c22_committed_tree_audits_only_the_commit(self):
        def committed(tmp, tree, env, *extra):
            return subprocess.run([sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                                   "--committed-tree", str(tree), *extra],
                                  capture_output=True, text=True, timeout=120, env=env)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store = gitconfig(tmp, "[credential]\n\thelper = store\n")
            env = env_for(tmp, gitconfig_path=store)
            # the real home holds a legacy folder: machine state, not the commit's
            (tmp / "userhome" / ".secrets" / "smart-router").mkdir(parents=True)
            tree = tmp / "tree"
            # the checkout (here the tree itself) is a git repository, as every checkout the hook names is: git
            # finds the files git reads there (the repository's config, and what it includes); without git the
            # run cannot tell what the commit changes there, and fails closed
            subprocess.run(["git", "init", "-q", str(tree)], env=env, check=True)
            blind = committed(tmp, tree, {**env, "PATH": str(tmp / "no-programs")})
            self.assertEqual(blind.returncode, 2, blind.stdout + blind.stderr)
            self.assertIn("could not run", blind.stderr)
            clean = committed(tmp, tree, env)
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            self.assertIn("committed tree", clean.stdout)

            (tree / ".git-credentials").write_text(f"https://someone:{FAKE_PAT}@github.com\n",
                                                   encoding="utf-8")
            (tree / ".secrets" / "holdshort").mkdir(parents=True)
            (tree / ".secrets" / "holdshort" / "router-key-file").write_text(FAKE_PAT, encoding="utf-8")
            found = committed(tmp, tree, env)
            self.assertEqual(found.returncode, 1, found.stdout + found.stderr)
            self.assertIn("committed-credential: commit:store-file:github.com", found.stdout)
            self.assertIn("committed-credential: commit:plaintext-file:router-key-file", found.stdout)
            self.assertNotIn(FAKE_PAT, found.stdout + found.stderr)
            # break test of d8f143e: no baseline entry covers a credential the commit holds, not even one naming
            # its `commit:` subject (under the hook the baseline is the commit's own, so one added beside the
            # credential passed it), and --update-baseline records none and leaves the baseline as it was
            held = json.dumps({"entries": {"commit:store-file:github.com": "class=committed-credential",
                                           "commit:plaintext-file:router-key-file": "class=committed-credential"}})
            (tmp / "baseline.json").write_text(held, encoding="utf-8")
            covered = committed(tmp, tree, env)
            self.assertEqual(covered.returncode, 1, covered.stdout + covered.stderr)
            self.assertIn("committed-credential: commit:store-file:github.com", covered.stdout)
            self.assertIn("committed-credential: commit:plaintext-file:router-key-file", covered.stdout)
            (tmp / "baseline.json").unlink()
            recorded = committed(tmp, tree, env, "--update-baseline", "--note", "triaged")
            self.assertEqual(recorded.returncode, 1, recorded.stdout + recorded.stderr)
            self.assertFalse((tmp / "baseline.json").exists(), "--update-baseline wrote no baseline")
            self.assertEqual(committed(tmp, tree, env).returncode, 1, "the next run still finds both")

            (tree / ".secrets" / "smart-router").mkdir()
            legacy = committed(tmp, tree, env)
            self.assertEqual(legacy.returncode, 2, legacy.stdout + legacy.stderr)
            self.assertIn("legacy custody folder .secrets/smart-router is in the commit", legacy.stderr)

            for extra in (["--secrets-dir", str(tmp)],
                          ["--store-listing", str(tmp / "x")], ["--credentials-file", str(tmp / "x")],
                          ["--gh-config-dir", str(tmp)]):
                with self.subTest(extra=extra[0]):
                    self.assertEqual(committed(tmp, tree, env, *extra).returncode, 2)
            relative = subprocess.run([sys.executable, str(TOOL), "--committed-tree", "tree"], cwd=tmp,
                                      capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(relative.returncode, 2, relative.stdout + relative.stderr)

    # C23 ------------------------------------------------------------------
    def test_c23_user_checkout_is_the_home_and_the_git_config_context(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = env_for(tmp)
            env.pop("USERPROFILE")              # POSIX: HOME decides
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, elsewhere = tmp / "checkout", tmp / "elsewhere"
            elsewhere.mkdir()
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            subprocess.run(["git", "config", "credential.helper", "store"], cwd=checkout, env=env, check=True)
            (checkout / ".git-credentials").write_text("https://someone:x@example.invalid\n",
                                                       encoding="utf-8")

            def run(*extra, cwd=elsewhere, home=None):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                     "--store-listing", str(tmp / "listing.txt"), *extra],
                    cwd=cwd, capture_output=True, text=True, timeout=120,
                    env={**env, "HOME": str(home)} if home else env)

            (tmp / "listing.txt").write_text(listing(), encoding="utf-8")
            done = run("--user-checkout", str(checkout))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn(".git-credentials is in use for example.invalid", done.stdout)
            # the same home with git config read elsewhere: the local helper is not there
            stale = run(home=checkout)
            self.assertEqual(stale.returncode, 1, "precondition: the local config decides\n" + stale.stdout)

            (checkout / "rel-gh").mkdir()
            (checkout / "rel-gh" / "hosts.yml").write_text("- not gh's layout\n", encoding="utf-8")
            env["GH_CONFIG_DIR"] = "rel-gh"
            gh = run("--user-checkout", str(checkout))
            self.assertEqual(gh.returncode, 2, gh.stdout + gh.stderr)
            self.assertIn("unrecognized hosts.yml structure", gh.stderr)
            del env["GH_CONFIG_DIR"]

            for bad in ("checkout", str(tmp / "missing")):
                with self.subTest(user_checkout=bad):
                    refused = run("--user-checkout", bad, cwd=tmp)
                    self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                    self.assertIn("not an absolute path to a directory", refused.stderr)


    # C24 ------------------------------------------------------------------
    def test_c24_the_commit_is_read_where_the_user_checkout_run_reads(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")              # POSIX: HOME decides
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            for d in (tree, machine):
                d.mkdir()
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            baseline = tmp / "baseline.json"
            baseline.write_text(json.dumps({"entries": {"hosts-token:github.com": "triaged on the machine"}}),
                                encoding="utf-8")

            def committed(**extra_env):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(baseline), "--user-checkout", str(checkout),
                     "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120, env={**env, **extra_env})

            def hosts(root: Path, rel: str, text: str) -> None:
                (root / rel).mkdir(parents=True, exist_ok=True)
                (root / rel / "hosts.yml").write_text(text, encoding="utf-8")

            token = f"github.com:\n    oauth_token: {FAKE_PAT}\n    user: someone\n"
            fine = "github.com:\n    user: someone\n"
            for rel, extra_env in ((".config/gh", {}), ("rel-gh", {"GH_CONFIG_DIR": "rel-gh"}),
                                   ("xdg/gh", {"XDG_CONFIG_HOME": "xdg"})):
                with self.subTest(gh=rel):
                    hosts(checkout, rel, fine)          # the working tree's copy has been corrected
                    hosts(tree, rel, "- not gh's layout\n")
                    bad = committed(**extra_env)
                    self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
                    self.assertIn("unrecognized hosts.yml structure", bad.stderr)
                    hosts(tree, rel, token)
                    found = committed(**extra_env)
                    self.assertEqual(found.returncode, 1, found.stdout + found.stderr)
                    self.assertIn("committed-credential: commit:hosts-token:github.com", found.stdout)
                    self.assertNotIn(FAKE_PAT, found.stdout + found.stderr)
                    hosts(tree, rel, fine)
                    clean = committed(**extra_env)
                    self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
                    self.assertIn(f"{rel}/hosts.yml", clean.stdout)
            # a gh config dir outside the checkout is machine state: the commit has nothing there
            hosts(machine, "gh", "- not gh's layout\n")
            outside = committed(GH_CONFIG_DIR=str(machine / "gh"))
            self.assertEqual(outside.returncode, 0, outside.stdout + outside.stderr)
            # and it does not take the commit's default one out of the audit
            hosts(tree, ".config/gh", token)
            floor = committed(GH_CONFIG_DIR=str(machine / "gh"))
            self.assertEqual(floor.returncode, 1, floor.stdout + floor.stderr)
            self.assertIn("committed-credential: commit:hosts-token:github.com", floor.stdout)
            hosts(tree, ".config/gh", fine)

            for rel, extra_env in ((".gitconfig", {}), (".config/git/config", {}),
                                   ("conf/global", {"GIT_CONFIG_GLOBAL": "conf/global"})):
                with self.subTest(git_config=rel):
                    (checkout / rel).parent.mkdir(parents=True, exist_ok=True)
                    (checkout / rel).write_text("[user]\n\tname = fine\n", encoding="utf-8")
                    (tree / rel).parent.mkdir(parents=True, exist_ok=True)
                    (tree / rel).write_text("[unclosed\n", encoding="utf-8")
                    bad = committed(**extra_env)
                    self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
                    self.assertIn(f"{rel} in the commit cannot be read as git config", bad.stderr)
                    (tree / rel).write_text("[user]\n\tname = fine\n", encoding="utf-8")
                    clean = committed(**extra_env)
                    self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            # a GIT_CONFIG_GLOBAL outside the checkout does not take the commit's ~/.gitconfig out
            (tree / ".gitconfig").write_text("[unclosed\n", encoding="utf-8")
            (machine / "global").write_text("", encoding="utf-8")
            floor = committed(GIT_CONFIG_GLOBAL=str(machine / "global"))
            self.assertEqual(floor.returncode, 2, floor.stdout + floor.stderr)
            self.assertIn(".gitconfig in the commit cannot be read as git config", floor.stderr)

    # C25 ------------------------------------------------------------------
    def test_c25_gh_config_dir_in_ghs_own_order(self):
        resolve = cch.resolve_gh_config_dir
        full = {"GH_CONFIG_DIR": "/g", "XDG_CONFIG_HOME": "/x", "APPDATA": "/a", "USERPROFILE": "/u", "HOME": "/h"}
        for platform in ("nt", "posix"):
            with self.subTest(platform=platform):
                self.assertEqual(resolve(None, full, platform), Path("/g"))
                env = {k: v for k, v in full.items() if k != "GH_CONFIG_DIR"}
                self.assertEqual(resolve(None, env, platform), Path("/x") / "gh")
                env.pop("XDG_CONFIG_HOME")
                self.assertEqual(resolve(None, env, platform),
                                 Path("/a") / "GitHub CLI" if platform == "nt" else Path("/u") / ".config" / "gh")
                env.pop("APPDATA")
                self.assertEqual(resolve(None, env, platform), Path("/u") / ".config" / "gh")
                self.assertEqual(resolve(Path("/o"), full, platform), Path("/o"))

    # C26 ------------------------------------------------------------------
    def test_c26_git_s_own_choice_of_config_files(self):
        """GPT review of c96bda5, F3: GIT_CONFIG_NOSYSTEM is a boolean as git reads one, and GIT_CONFIG_GLOBAL,
        GIT_CONFIG_SYSTEM and XDG_CONFIG_HOME select files as git selects them. Checked against git itself: the
        files git reads (its --show-origin), or git refusing to run, for each environment."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            files = {"system": tmp / "sys" / "config", "global": tmp / "glob", "home": tmp / "home" / ".gitconfig",
                     "home-xdg": tmp / "home" / ".config" / "git" / "config", "xdg": tmp / "xdg" / "git" / "config"}
            for name, f in files.items():
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(f"[marker]\n\t{name.replace('-', '')} = 1\n", encoding="utf-8")
            base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "XDG_CONFIG_HOME"}
            base["HOME"] = str(tmp / "home")
            envs = [{}, {"GIT_CONFIG_GLOBAL": ""}, {"GIT_CONFIG_GLOBAL": str(files["global"])},
                    {"XDG_CONFIG_HOME": ""}, {"XDG_CONFIG_HOME": str(tmp / "xdg")},
                    {"GIT_CONFIG_SYSTEM": ""}, {"GIT_CONFIG_SYSTEM": str(tmp / "sys" / ".." / "sys" / "config")}]
            # GPT review of fe30970, F2: a trailing slash or a last `.` requires a directory, and git skips the file
            for tail in ("/", "/.", "//"):
                envs += [{"GIT_CONFIG_GLOBAL": str(files["global"]) + tail},
                         {"GIT_CONFIG_SYSTEM": str(files["system"]) + tail},
                         {"XDG_CONFIG_HOME": str(tmp / "xdg") + tail}]
            # GPT review of a0790ed, F2: relative names, from git's working directory. GIT_CONFIG_GLOBAL is opened as
            # it is (`nothere/..` fails at nothere); GIT_CONFIG_SYSTEM is normalized first (`nothere/..` is taken
            # out), except where it climbs above its start (then opened as it is)
            for value in ("glob", "glob/", "glob/.", "glob//", "nothere/../glob", "sys/../glob", "./glob"):
                envs.append({"GIT_CONFIG_GLOBAL": value})
            for value in ("sys/config", "sys/config/", "sys/config/.", "nothere/../sys/config", "x/./../sys/config",
                          "./sys//config", "sys/..", ".", f"nothere/../../{tmp.name}/sys/config",
                          f"sys/../../{tmp.name}/sys/config", f"../{tmp.name}/sys/config"):
                envs.append({"GIT_CONFIG_SYSTEM": value})
            for value in ("xdg", "xdg/", "xdg/.", "nothere/../xdg"):
                envs.append({"XDG_CONFIG_HOME": value})
            for value in ("0", "1", "true", "FALSE", "", "yes", "Off", "0x0", "0x1", "010", "00", "-1", "1k", " 2",
                          "08", "2g", "3000000000", "bogus", "1x"):
                envs.append({"GIT_CONFIG_SYSTEM": str(files["system"]), "GIT_CONFIG_NOSYSTEM": value})
            for extra in envs:
                env = {**base, **extra}
                with self.subTest(env=extra):
                    # -z: unquoted. Without it Git for Windows quotes an origin that holds `\` (the XDG file under a
                    # HOME of `C:\...`), which the oracle read as another name (the Windows CI job, 12d943b).
                    git = subprocess.run(["git", "config", "--list", "--show-origin", "-z"], env=env, cwd=tmp,
                                         capture_output=True, timeout=60)
                    said = (git.stdout + git.stderr).decode("utf-8", "replace")
                    try:
                        mine = [os.path.join(tmp, f) for f in cch.git_config_files(env)]
                    except cch.FailClosed:
                        self.assertEqual(git.returncode, 128, said)
                        continue
                    # Each name looked up as git looks it up (wrapper.c access_or_die()): nothing there (ENOENT,
                    # ENOTDIR) is skipped, any other failure stops git. On POSIX `glob/` is ENOTDIR where glob is a
                    # file; on Windows it is EINVAL, and `glob/.` is glob (the Windows job).
                    there, stops = set(), []
                    for f in mine:
                        failed = git_access_errno(f)
                        if failed and failed not in (errno.ENOENT, errno.ENOTDIR):
                            stops.append(f)
                        elif not failed:
                            there.add(Path(os.path.realpath(f)))
                    if stops:
                        self.assertEqual(git.returncode, 128, f"{stops}: {said}")
                        continue
                    self.assertEqual(git.returncode, 0, said)
                    read = {Path(os.path.realpath(os.path.join(tmp, os.fsdecode(origin[len(b"file:"):]))))
                            for origin in git.stdout.split(b"\0")[0::2] if origin.startswith(b"file:")}
                    self.assertEqual(there, {f for f in read if f.is_relative_to(tmp)})

    # C27 ------------------------------------------------------------------
    def test_c27_there_but_not_readable_is_not_absent(self):
        """GPT review of c96bda5, F4: what is not there is skipped as gh and git skip it; what is there but is not a
        file (a directory) fails closed, as they would. A link the commit holds there, even one that leads nowhere,
        fails closed too: a checkout with core.symlinks=false holds it as a file of its target's text (break test of
        a03f4bb, H2; C64)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, machine = tmp / "checkout", tmp / "machine"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            machine.mkdir()

            def committed(tree: Path):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            for n, (rel, make, expected, says) in enumerate((
                    (".gitconfig", lambda f: f.mkdir(), 2, "git cannot read it as config"),
                    (".gitconfig", lambda f: os.symlink("nowhere", f), 2, "is a link in the commit"),
                    (".config/gh/hosts.yml", lambda f: f.mkdir(), 2, "not a file gh can read"),
                    (".config/gh/hosts.yml", lambda f: os.symlink("nowhere", f), 2, "is a link in the commit"),
                    (".git-credentials", lambda f: f.mkdir(), 2, "not a file git's credential store can read"),
                    (".git-credentials", lambda f: os.symlink("nowhere", f), 2, "is a link in the commit"),
                    (".secrets/smart-router", lambda f: f.mkdir(), 2, "legacy custody folder"),
                    (".secrets/smart-router", lambda f: os.symlink("nowhere", f), 2, "is a link in the commit"),
                    (".secrets/holdshort", lambda f: f.write_text("x\n", encoding="utf-8"), 2,
                     "exists but is not a directory"))):
                with self.subTest(rel=rel, expected=expected):
                    tree = tmp / f"tree-{n}"
                    (tree / rel).parent.mkdir(parents=True)
                    make(tree / rel)
                    done = committed(tree)
                    self.assertEqual(done.returncode, expected, done.stdout + done.stderr)
                    self.assertIn(says, done.stderr)
            # the machine's own hosts.yml as a directory fails closed too
            (tmp / "gh" / "hosts.yml").mkdir(parents=True)
            run = subprocess.run([sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                                  "--gh-config-dir", str(tmp / "gh")], capture_output=True, text=True,
                                 timeout=120, env=env)
            self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
            self.assertIn("is there but is not a file", run.stderr)

    # C28 ------------------------------------------------------------------
    def test_c28_a_place_the_commit_leads_elsewhere_fails_closed(self):
        """A link in the commit that leads a location outside the commit: what is there is the machine's, which the
        commit's run cannot judge as the commit's. The commit's run refused it where the working tree leads
        elsewhere (user_checkout.elsewhere()), and left it to the run on the checkout where the working tree held
        the same link. A link the commit holds is now refused wherever a lookup meets it, the same link in the
        working tree or not, its target never shown: a checkout with core.symlinks=false holds it as a file of its
        target's text (break test of a03f4bb, H2; C64)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, machine, outside = tmp / "checkout", tmp / "machine", tmp / "outside"
            for d in (machine, outside / "gh", outside / "keys"):
                d.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            (outside / "creds").write_text("https://someone:not-a-real-token@example.com\n", encoding="utf-8")
            (outside / "gh" / "hosts.yml").write_text("github.com:\n    user: someone\n", encoding="utf-8")
            (outside / "keys" / "a.key").write_text("x\n", encoding="utf-8")

            def committed(tree: Path):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            for n, (rel, target) in enumerate(((".git-credentials", outside / "creds"),
                                               (".config/gh", outside / "gh"),
                                               (".secrets/holdshort", outside / "keys"))):
                with self.subTest(rel=rel, working_tree="no such link"):
                    tree = tmp / f"tree-{n}"
                    (tree / rel).parent.mkdir(parents=True)
                    os.symlink(target, tree / rel)
                    done = committed(tree)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(f"{checkout / rel} is a link in the commit", done.stderr)
                    self.assertNotIn("not-a-real-token", done.stdout + done.stderr)
                    self.assertNotIn(str(target), done.stdout + done.stderr)
                with self.subTest(rel=rel, working_tree="the same link"):
                    (checkout / rel).parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(target, checkout / rel)
                    try:
                        done = committed(tree)
                        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                        self.assertIn(f"{checkout / rel} is a link in the commit", done.stderr)
                        self.assertNotIn(str(target), done.stdout + done.stderr)
                    finally:
                        os.unlink(checkout / rel)

    # C29 ------------------------------------------------------------------
    @unittest.skipIf(sys.platform == "win32", "a path holding a newline is POSIX only")
    def test_c29_the_repository_s_config_is_found_whatever_its_name_holds(self):
        """GPT review of 21880ae, F1: the repository's git and common directories are asked for one at a time and
        read as bytes, only git's line ending taken off, so a --separate-git-dir whose name holds a newline, or
        ends in a space, still names its config, and what that config includes is checked in the commit. A checkout git
        finds no repository in fails closed: its config files cannot be listed, which is not "none"."""
        # (git cannot use a --separate-git-dir whose name ends in a newline: it trims the .git file it leaves in
        # the checkout; a name ending in a space it keeps)
        for n, admin_name in enumerate(("admin\nwith a newline", "admin ending in a space ")):
            with self.subTest(git_dir=admin_name), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env = env_for(tmp)
                env.pop("USERPROFILE")
                env["HOME"] = str(tmp / "caller-home")
                (tmp / "caller-home").mkdir()
                checkout, machine = tmp / "checkout", tmp / "machine"
                machine.mkdir()
                subprocess.run(["git", "init", "-q", "--separate-git-dir", str(tmp / admin_name), str(checkout)],
                               env=env, check=True)
                # relative to the including file as git names it: <git dir>/../checkout/conf/frag
                subprocess.run(["git", "-C", str(checkout), "config", "include.path", "../checkout/conf/frag"],
                               env=env, check=True)
                (checkout / "conf").mkdir()
                (checkout / "conf" / "frag").write_text("[core]\n\tabbrev = 12\n", encoding="utf-8")
                read = subprocess.run(["git", "-C", str(checkout), "config", "core.abbrev"], env=env,
                                      capture_output=True, text=True)
                self.assertEqual(read.stdout.strip(), "12", "precondition: git reads the fragment " + read.stderr)

                def committed(tree: Path, where: Path = checkout):
                    return subprocess.run(
                        [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                         str(where), "--committed-tree", str(tree)],
                        cwd=machine, capture_output=True, text=True, timeout=120, env=env)

                tree = tmp / "tree"
                (tree / "conf").mkdir(parents=True)
                (tree / "conf" / "frag").write_text("[unclosed\n", encoding="utf-8")
                broken = committed(tree)
                self.assertEqual(broken.returncode, 2, broken.stdout + broken.stderr)
                self.assertIn("cannot be read as git config", broken.stderr)
                (tree / "conf" / "frag").write_text("[core]\n\tabbrev = 9\n", encoding="utf-8")
                # git in the hook's checkout of the commit reads the working tree's fragment by that path (C68)
                unseen = committed(tree)
                self.assertEqual(unseen.returncode, 2, unseen.stdout + unseen.stderr)
                self.assertIn("conf/frag in the commit is read by git by its path in the checkout", unseen.stderr)
                (tree / "conf" / "frag").write_text("[core]\n\tabbrev = 12\n", encoding="utf-8")
                fine = committed(tree)
                self.assertEqual(fine.returncode, 0, fine.stdout + fine.stderr)
                self.assertIn("conf/frag in the commit", fine.stdout)
                nowhere = tmp / "no-repository"
                nowhere.mkdir()
                lost = committed(tree, nowhere)
                self.assertEqual(lost.returncode, 2, lost.stdout + lost.stderr)
                self.assertIn("git finds no repository in", lost.stderr)

    # C30 ------------------------------------------------------------------
    def test_c30_a_secrets_dir_that_cannot_be_looked_up_is_not_absent(self):
        """Discovery completeness (GPT's invariant on 21880ae): Path.exists() takes a link loop for nothing there,
        so the machine's .secrets/holdshort as a loop read as "no secrets dir", and any key files were never
        listed. It fails closed now; not there, or a link that leads nowhere, is still clean. On every platform:
        Windows has links, loops among them, and the test was skipped there whole, the absent and dangling cases
        with the loop, on an assumption no run had checked (GPT review of 0298984, R21-F3). A secrets dir below a
        loop too, which Windows reports as nothing there (the Windows CI job on 4e857cb, C32's class)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")

            def run(secrets: Path):
                return subprocess.run([sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                                       "--secrets-dir", str(secrets)], capture_output=True, text=True,
                                      timeout=120, env=env)

            os.symlink("loop", tmp / "loop")
            for below in (tmp / "loop", tmp / "loop" / "holdshort"):   # Windows: below a loop is "not there"
                with self.subTest(secrets=str(below.relative_to(tmp))):
                    looped = run(below)
                    self.assertEqual(looped.returncode, 2, looped.stdout + looped.stderr)
                    self.assertIn("cannot be looked up", looped.stderr)
            os.symlink("nowhere", tmp / "dangling")
            for gone in (tmp / "absent", tmp / "dangling"):
                with self.subTest(secrets=gone.name):
                    done = run(gone)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn("no .secrets/holdshort dir at", done.stdout)

    # C31 ------------------------------------------------------------------
    def test_c31_the_system_config_is_named_or_the_check_fails_closed(self):
        """GPT review of 25a0222, F3: builtin_system_config() took every nonzero git answer for no system file, and
        kept that answer. GPT review of fe30970, F1: it also gave no path where git lists no entry, or names a file
        that is not there, so the commit's view never looked the file up. It names the path wherever git reads a
        system file; every other answer fails closed and is asked again."""
        # the caller's GIT_CONFIG_NOSYSTEM turns off what git is asked here (the coordinator's break test of 0463bff, F2)
        caller = {k: v for k, v in os.environ.items() if k != "GIT_CONFIG_NOSYSTEM"}
        with mock.patch.dict(os.environ, caller, clear=True), tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            # break test of 43b032e, H4: tracing on, which writes to stderr before git's words
            env = {"PATH": os.environ.get("PATH", ""), "LANGUAGE": "de", "LC_ALL": "de_DE.UTF-8", "GIT_TRACE": "1",
                   "GIT_TRACE_SETUP": "2", "GIT_TRACE2": "1", "GIT_TRACE2_EVENT": "1"}
            gone, there, other = tmp / "gitconfig", tmp / "present", tmp / "other"
            there.write_text("[a]\n\tb = c\n", encoding="utf-8")
            other.write_text("", encoding="utf-8")

            def answer(code, out=b"", err=b""):
                return subprocess.CompletedProcess(["git"], code, out, err)

            def unread(path, why):
                return answer(128, err=b"fatal: unable to read config file '" + os.fsencode(path) + b"': " + why + b"\n")

            def listed(*pairs):
                return answer(0, b"".join(b"file:" + os.fsencode(f) + b"\0" + e + b"\0" for f, e in pairs))

            nothing = answer(0)
            found = [("listed", [listed((there, b"a.b\nc"))], str(there)),
                     ("listed twice", [listed((there, b"a.b\nc"), (there, b"a.d\ne"))], str(there)),
                     # GPT review of a0790ed, F3: keys as git prints them, a subsection as written, no value
                     ("keys as git prints them", [listed((there, b"a.Sub Sect.ion.b-2\nc"), (there, b"old.style.k"),
                                                         (there, b"x-1.y\nmulti\nline"))], str(there)),
                     ("not there", [unread(gone, b"No such file or directory")], str(gone)),
                     ("below a file", [unread(there / "gitconfig", b"Not a directory")], str(there / "gitconfig")),
                     ("no entries, named by git var", [nothing, answer(0, os.fsencode(other) + b"\n")], str(other))]
            # GPT review of bfd0080, F1: git's message shows each control byte as `?` and is cut at 4095 bytes,
            # so a name with a `?` in it, or a message at that length, is asked of git var; an older git fails closed
            older = answer(129, err=b"usage: git var (-l | <variable>)\n")
            cr = os.fsencode(tmp / "et\rc" / "gitconfig")
            shown = cch.git_shown(cr)
            long = os.fsencode(tmp)     # a name git's message cuts, in components a filesystem takes
            while len(long) < cch.GIT_MESSAGE_MAX - 40:
                long += b"/" + b"x" * max(1, min(200, cch.GIT_MESSAGE_MAX - 41 - len(long)))
            cut = (b"fatal: unable to read config file '" + long + b"': No such file or directory")[:cch.GIT_MESSAGE_MAX - 1]
            self.assertEqual(shown.count(b"?"), 1)
            self.assertTrue(cut.startswith(b"fatal: unable to read config file '" + long + b"': "),
                            "the message is cut in git's words, after the name")
            # git var names it; whether anything is there is then asked of the system. Linux looks a name this long
            # up (nothing there). macOS cannot (a path there stops at 1024 bytes: ENAMETOOLONG), and a name that
            # cannot be looked up is not taken for nothing there, so there the check fails closed
            long_case = ("a message cut at git's length, named by git var",
                         [answer(128, err=cut + b"\n"), answer(0, long + b"\n")])
            try:
                os.stat(long)
                looked_up = None
            except OSError as e:
                looked_up = e.errno
            if sys.platform.startswith("linux"):
                self.assertEqual(looked_up, errno.ENOENT, "Linux looks the name up")
            long_gone = looked_up in (errno.ENOENT, errno.ENOTDIR)
            # On Windows the name starts with a drive (`C:\\...`), and a name git var gives is taken only where it
            # starts with `/` (_system_config_unread()): the check fails closed there (the Windows CI job, 8a41240)
            if long_gone and sys.platform != "win32":
                found.append((*long_case, os.fsdecode(long)))
            if sys.platform != "win32":
                found += [("a control byte, named by git var", [unread(os.fsdecode(shown), b"No such file or directory"),
                                                                 answer(0, cr + b"\n")], os.fsdecode(cr)),
                          ("a `?`, named by git var", [unread(os.fsdecode(shown), b"No such file or directory"),
                                                        answer(0, shown + b"\n")], os.fsdecode(shown))]
                os.symlink(tmp / "nowhere", tmp / "dangling")
                found.append(("a link that leads nowhere", [unread(tmp / "dangling", b"No such file or directory")],
                              str(tmp / "dangling")))
            refused = [("there but unreadable", [unread(there, b"Permission denied")]),
                       ("a directory", [unread(tmp, b"Is a directory")]),
                       ("malformed", [answer(128, err=b"fatal: bad config line 3 in file " + os.fsencode(there) + b"\n")]),
                       ("no access", [answer(128, err=b"fatal: unable to access '" + os.fsencode(there) + b"': Permission denied\n")]),
                       ("more than git's one line", [answer(128, err=b"warning: x\n" + unread(gone, b"No such file").stderr)]),
                       ("a line after git's", [answer(128, err=unread(gone, b"No such file").stderr + b"error: y\n")]),
                       ("not a file", [answer(0, b"command line:\0a.b\nc\0")]),
                       ("an empty first origin", [answer(0, b"\0a.b\nc\0")]),
                       ("file: with no path", [answer(0, b"file:\0a.b\nc\0")]),
                       ("two files", [listed((there, b"a.b\nc"), (other, b"a.d\ne"))]),
                       ("an origin with no entry", [answer(0, b"file:" + os.fsencode(there) + b"\0")]),
                       ("no NUL at the end", [answer(0, b"file:" + os.fsencode(there) + b"\0a.b\nc")]),
                       ("an origin after the last entry",
                        [answer(0, listed((there, b"a.b\nc")).stdout + b"file:" + os.fsencode(there))]),
                       ("an empty entry", [listed((there, b""))]),
                       # GPT review of a0790ed, F3: an entry whose key git would not print, and git's unread-file
                       # words with another exit than git's fatal 128
                       ("a key with no section", [listed((there, b"ab\nc"))]),
                       ("a key with no name", [listed((there, b"a.\nc"))]),
                       ("a name starting with a digit", [listed((there, b"a.1b\nc"))]),
                       ("a section not lowercased", [listed((there, b"A.b\nc"))]),
                       ("a section with a space", [listed((there, b"a b.c\nd"))]),
                       ("git's words with exit 1", [answer(1, err=unread(gone, b"No such file or directory").stderr)]),
                       ("no entries, an older git", [nothing, answer(129, err=b"usage: git var (-l | <variable>)\n")]),
                       ("no entries, git var fails", [nothing, answer(128, err=b"fatal: bad config line 1 in file x\n")]),
                       ("no entries, git var names a file but fails", [nothing, answer(1, os.fsencode(other) + b"\n")]),
                       ("no entries, git var names nothing there", [nothing, answer(0, os.fsencode(gone) + b"\n")]),
                       # each names, but for the one thing refused, a file that is there
                       ("no entries, git var ends no line", [nothing, answer(0, os.fsencode(other) + b"x")]),
                       ("no entries, git var names a relative path",
                        [nothing, answer(0, os.fsencode(relative(other)) + b"\n")]),
                       ("no entries, git var names nothing", [nothing, answer(0, b"\n")]),
                       # GPT review of bfd0080, F1: a name git's message may not show as it is
                       ("a control byte, an older git", [unread(os.fsdecode(shown), b"No such file"), older]),
                       ("a `?`, an older git", [unread(os.fsdecode(shown), b"No such file"), older]),
                       ("a message cut at git's length, an older git", [answer(128, err=cut + b"\n"), older]),
                       ("a control byte, git var names another file",
                        [unread(os.fsdecode(shown), b"No such file"), answer(0, os.fsencode(gone) + b"\n")]),
                       ("a control byte, git var names a path that is not normal",
                        [unread(os.fsdecode(cch.git_shown(cr.replace(b"/gitconfig", b"/../gitconfig"))), b"No such file"),
                         answer(0, cr.replace(b"/gitconfig", b"/../gitconfig") + b"\n")]),
                       ("a control byte, git var names a path with a repeated /",
                        [unread(os.fsdecode(cch.git_shown(cr.replace(b"/gitconfig", b"//gitconfig"))), b"No such file"),
                         answer(0, cr.replace(b"/gitconfig", b"//gitconfig") + b"\n")]),
                       ("a control byte, git var fails", [unread(os.fsdecode(shown), b"No such file"),
                                                          answer(128, err=b"fatal: bad config line 1 in file x\n")]),
                       ("a control byte, git var names a relative path",
                        [unread(os.fsdecode(shown), b"No such file"), answer(0, b"et\rc/gitconfig\n")]),
                       ("a message cut in the name", [answer(128, err=(
                           b"fatal: unable to read config file '" + long + b"x" * 100 + b"': No such file or directory"
                       )[:cch.GIT_MESSAGE_MAX - 1] + b"\n")])]
            if not long_gone:
                refused.append((long_case[0] + ", which the system cannot look up", long_case[1]))
            elif sys.platform == "win32":
                refused.append((long_case[0] + ", a Windows path", long_case[1]))
            for label, answers, expected in found:
                with self.subTest(label), mock.patch.object(cch, "_BUILTIN_SYSTEM", []), \
                        mock.patch.object(cch.subprocess, "run", side_effect=answers) as run:
                    self.assertEqual(cch.builtin_system_config(env), expected)
                    self.assertEqual(cch.builtin_system_config(env), expected)
                    self.assertEqual(run.call_count, len(answers), "a path is kept")
                    for call in run.call_args_list:
                        asked = call.kwargs["env"]
                        self.assertEqual((asked["LC_ALL"], "LANGUAGE" in asked), ("C", False), "git's own words")
                        self.assertEqual({k: v for k, v in asked.items() if k.startswith("GIT_TRACE")},
                                         {"GIT_TRACE2": "0", "GIT_TRACE2_EVENT": "0", "GIT_TRACE2_PERF": "0"},
                                         "nothing traced before git's words")
                    if len(answers) == 2:
                        self.assertEqual(run.call_args.args[0], ["git", "var", "GIT_CONFIG_SYSTEM"])
                        self.assertEqual(run.call_args.kwargs["env"]["GIT_CONFIG_GLOBAL"], os.devnull)
            if sys.platform != "win32":
                there_cr = os.fsencode(there).replace(b"present", b"pre\rsent")
                Path(os.fsdecode(there_cr)).write_text("[a]\n\tb = c\n", encoding="utf-8")
                refused.append(("a control byte, named by git var, there",
                                [unread(os.fsdecode(cch.git_shown(there_cr)), b"Permission denied"),
                                 answer(0, there_cr + b"\n")]))
            else:
                refused = [r for r in refused if "a control byte" not in r[0] and "`?`" not in r[0]]
            for label, answers in refused:
                with self.subTest(label), mock.patch.object(cch, "_BUILTIN_SYSTEM", []) as kept, \
                        mock.patch.object(cch.subprocess, "run", side_effect=answers * 2) as run:
                    for _ in range(2):
                        with self.assertRaises(cch.FailClosed) as said:
                            cch.builtin_system_config(env)
                    self.assertEqual((run.call_count, kept), (2 * len(answers), []), "a failure is not kept")
                    if label == "no entries, an older git":
                        self.assertIn("git 2.42", str(said.exception))
            for label, runs in (("git could not run", [subprocess.TimeoutExpired("git", 60)]),
                                ("git var could not run", [nothing, OSError(errno.ENOENT, "no git")])):
                with self.subTest(label), mock.patch.object(cch, "_BUILTIN_SYSTEM", []) as kept, \
                        mock.patch.object(cch.subprocess, "run", side_effect=runs):
                    with self.assertRaises(cch.FailClosed):
                        cch.builtin_system_config(env)
                    self.assertEqual(kept, [])
            # the words matched are git's own: the git that runs the tests, listing a system file that is not there,
            # and naming one with git var (git 2.42 and later), or refusing the name as an older git does; asked as
            # the check asks it (git_words_env()), with tracing on where the caller has it
            real = subprocess.run(["git", "config", "--system", "--list", "--show-origin", "--no-includes", "-z"],
                                  env=cch.git_words_env({**os.environ, "GIT_CONFIG_SYSTEM": str(gone),
                                                         "GIT_TRACE": "1", "GIT_TRACE2": "1"}),
                                  capture_output=True, timeout=60)
            self.assertEqual(real.returncode, 128, real.stdout)
            said = cch.UNREAD_CONFIG.match(real.stderr)
            self.assertIsNotNone(said, real.stderr)
            self.assertEqual(Path(os.fsdecode(said.group(1))), gone)
            # GPT review of bfd0080, F1: and the name in it as git shows it (each control byte but TAB and LF as `?`),
            # in a message git cuts at GIT_MESSAGE_MAX bytes, its LF included
            if sys.platform != "win32":
                odd = os.fsencode(tmp) + bytes(range(1, 32)) + b"\x7f?\x80\xc3\xa9\xff/gitconfig"
                for name, whole in ((odd, True), (os.fsencode(tmp) + (b"/" + b"y" * 200) * 21, False)):
                    with self.subTest("git's message", whole=whole):
                        real = subprocess.run(["git", "config", "--system", "--list", "--show-origin", "--no-includes",
                                               "-z"], env=cch.git_words_env({**os.environ,
                                                                             "GIT_CONFIG_SYSTEM": os.fsdecode(name)}),
                                              capture_output=True, timeout=60)
                        self.assertEqual(real.returncode, 128, real.stdout)
                        if whole:
                            said = cch.UNREAD_CONFIG.match(real.stderr)
                            self.assertIsNotNone(said, real.stderr)
                            self.assertEqual(said.group(1), cch.git_shown(name))
                            self.assertLess(len(real.stderr), cch.GIT_MESSAGE_MAX)
                        else:
                            self.assertEqual(len(real.stderr), cch.GIT_MESSAGE_MAX, real.stderr[-80:])
                            self.assertTrue(real.stderr.endswith(b"\n"))
            # and the keys as git prints them: sections and names lowercased, a subsection as written, no value
            keys = tmp / "keys"
            # (break test of 51ce402) and an empty section before a subsection, which git prints as `.Sub Ject.name`
            keys.write_text('[Core]\n\tBare\n[Remote "Up.Stream x"]\n\tURL-2 = a\n[old.Style]\n\tk = multi\\nline\n'
                            '[ "Sub Ject"]\n\tname = v\n[.]\n\tn = w\n', encoding="utf-8")
            real = subprocess.run(["git", "config", "--system", "--list", "--show-origin", "--no-includes", "-z"],
                                  env={**os.environ, "GIT_CONFIG_SYSTEM": str(keys), "LC_ALL": "C"},
                                  capture_output=True, timeout=60)
            self.assertEqual(real.returncode, 0, real.stderr)
            # as git names it: normalized (git_normalized()), with `/` on Windows (the Windows CI job, 8a41240)
            self.assertEqual(cch._system_config_listed(real.stdout), cch.git_normalized(str(keys)), real.stdout)
            self.assertIn(b"\0.Sub Ject.name\nv\0", real.stdout)
            var = subprocess.run(["git", "var", "GIT_CONFIG_SYSTEM"], capture_output=True, timeout=60,
                                 env={**os.environ, "GIT_CONFIG_SYSTEM": str(other), "LC_ALL": "C",
                                      "GIT_CONFIG_GLOBAL": os.devnull})
            if var.returncode == 129:
                self.assertTrue(var.stderr.startswith(b"usage: git var"), var.stderr)
            else:
                self.assertEqual((var.returncode, Path(os.fsdecode(var.stdout[:-1])), var.stdout[-1:]),
                                 (0, other, b"\n"), var.stderr)

    # C32 ------------------------------------------------------------------
    def test_c32_a_legacy_folder_that_cannot_be_looked_up_is_not_absent(self):
        """Discovery completeness, the class of GPT's F3 on 25a0222: os.path.lexists() answers False where the
        lookup fails, so a legacy custody folder behind a link loop read as no folder, and with --secrets-dir
        elsewhere nothing else looked at the home's .secrets. It fails closed now; nothing there is still clean.
        On every platform: it was skipped on Windows on an assumption no run had checked (GPT review of 0298984,
        R21-F3), and there it failed (the Windows CI job on 4e857cb): Windows reports a folder below a loop as
        nothing there, so nothing there is now taken only where what is above it can be looked up."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            elsewhere = tmp / "elsewhere" / "holdshort"
            os.symlink(".secrets", tmp / "userhome" / ".secrets")
            looped = run_cli(tmp, env, "--secrets-dir", str(elsewhere))
            self.assertEqual(looped.returncode, 2, looped.stdout + looped.stderr)
            self.assertIn("whether the legacy custody folder", looped.stderr)
            # the Windows CI job on 4e857cb: Windows reports the folder below the loop as nothing there (ENOENT),
            # where POSIX reports ELOOP, and the check read no folder; here with os.lstat() answering as Windows does
            legacy = tmp / "userhome" / ".secrets" / "smart-router"
            real_lstat = os.lstat

            def windows(path, *args, **kwargs):
                if Path(os.fspath(path)) == legacy:
                    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), os.fspath(path))
                return real_lstat(path, *args, **kwargs)

            with mock.patch.object(os, "lstat", windows), self.assertRaises(cch.FailClosed) as told:
                cch.refuse_legacy_secrets_dir(tmp / "userhome")
            self.assertIn("whether the legacy custody folder", str(told.exception))
            (tmp / "userhome" / ".secrets").unlink()
            with mock.patch.object(os, "lstat", windows):
                cch.refuse_legacy_secrets_dir(tmp / "userhome")        # nothing above it fails: no folder
            clean = run_cli(tmp, env, "--secrets-dir", str(elsewhere))
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)

    # C33 ------------------------------------------------------------------
    def test_c33_the_system_config_is_looked_up_in_the_commit_whatever_the_machine_holds(self):
        """GPT review of fe30970, F1: the system config file git is built with was looked up in the commit only
        where the machine's copy held entries. Through a link into the checkout, where the working tree's file is
        empty or not there and the commit's is malformed, the commit's file was never read. Real git answers, as a
        git built with that file answers: only git config --system and git var are given it, as GIT_CONFIG_SYSTEM,
        which builtin_system_config() otherwise clears. GPT review of bfd0080, F1: where the file is not there, git
        names it only in its message, which shows a control byte as `?`, so a path holding a carriage return was
        kept as another path and the commit's file was never read. git var names it as it is (git 2.42 and later);
        an older git fails closed. The plain name `etc` on every platform (GPT review of 0298984, R21-F3: the
        test was skipped on Windows whole, though Windows has links); the names holding a carriage return, a
        control byte or `?` only where a file name can hold one, which Windows refuses."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, home = tmp / "checkout", tmp / "tree", tmp / "home"
            for d in (tree, home):
                d.mkdir()
            environ = {"PATH": os.environ.get("PATH", ""), "HOME": str(home),
                       **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP") if k in os.environ}}
            subprocess.run(["git", "init", "-q", str(checkout)], env=environ, check=True)
            real_run = subprocess.run
            builtin = Path()

            def built_with(args, *more, **kwargs):
                if args[1:3] == ["var", "GIT_CONFIG_SYSTEM"] or "--system" in args:
                    kwargs["env"] = {**kwargs["env"], "GIT_CONFIG_SYSTEM": str(builtin)}
                return real_run(args, *more, **kwargs)

            older = real_run(["git", "var", "GIT_CONFIG_SYSTEM"], capture_output=True, timeout=60,
                             env={**environ, "GIT_CONFIG_SYSTEM": str(tmp / "none"), "LC_ALL": "C"}).returncode == 129

            def committed():
                with mock.patch.dict(os.environ, environ, clear=True), mock.patch.object(cch, "_BUILTIN_SYSTEM", []), \
                        mock.patch.object(cch.subprocess, "run", side_effect=built_with):
                    return cch.committed_git_config(tree, checkout)

            for etc in ("etc",) if sys.platform == "win32" else ("etc", "et\rc", "et\x01c", "et?c"):
                (tmp / etc).mkdir()
                builtin = tmp / etc / "gitconfig"
                os.symlink(checkout / "sys.cfg", builtin)
                for working in ("empty", "not there"):
                    with self.subTest(etc=etc, working=working):
                        if working == "empty":
                            (checkout / "sys.cfg").write_text("", encoding="utf-8")
                        elif (checkout / "sys.cfg").exists():
                            (checkout / "sys.cfg").unlink()
                        (tree / "sys.cfg").write_text("[unclosed\n", encoding="utf-8")
                        with self.assertRaises(cch.FailClosed) as refused:
                            committed()
                        if older and (working == "empty" or etc != "etc"):
                            # an empty file, or a name git's message may not show as it is: this git cannot name it
                            self.assertIn("git 2.42", str(refused.exception))
                            (tree / "sys.cfg").write_text("[core]\n\tabbrev = 9\n", encoding="utf-8")
                            with self.assertRaises(cch.FailClosed):
                                committed()
                            continue
                        self.assertIn("cannot be read as git config", str(refused.exception))
                        self.assertIn(str(builtin), str(refused.exception))
                        (tree / "sys.cfg").write_text("[core]\n\tabbrev = 9\n", encoding="utf-8")
                        # git in the hook's checkout of the commit reads the working tree's file through the link
                        # (C68): refused while the working tree holds it otherwise, read once it holds the commit's
                        with self.assertRaises(cch.FailClosed) as unseen:
                            committed()
                        self.assertIn("holds no file there" if working == "not there"
                                      else "holds it differently from the commit", str(unseen.exception))
                        (checkout / "sys.cfg").write_text("[core]\n\tabbrev = 9\n", encoding="utf-8")
                        self.assertEqual([r for r in committed() if "in the commit" in r],
                                         [f"{builtin} in the commit"])

    # C34 ------------------------------------------------------------------
    @unittest.skipIf(sys.platform == "win32", "the links are POSIX links")
    def test_c34_a_link_to_a_file_with_a_trailing_slash_is_not_there(self):
        """GPT review of fe30970, F2: the commit's .gitconfig as a link to `plain.txt/` (or `plain.txt/.`), with
        plain.txt a file that is not config, was read as plain.txt and refused; git skips it (ENOTDIR). The link to
        plain.txt itself is read, and refused; a link to a directory is refused as before. GPT review of a0790ed:
        F1, an include of `plain.txt/` before one of plain.txt made the second a repeat of the first (the visit's
        identity was the Path), so plain.txt was never read; F2, a relative GIT_CONFIG_GLOBAL lost its suffix when
        taken from the checkout, and a relative GIT_CONFIG_SYSTEM was taken from it before git's normalization.
        GPT review of 8d198f8, F1: that normalization, where it fails, leaves bytes, not characters. The commit's
        .gitconfig as a link, to whatever target, is now refused before its target is read (break test of a03f4bb,
        H2; C64): a checkout with core.symlinks=false holds it as a file of its target's text."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, machine = tmp / "checkout", tmp / "machine"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            machine.mkdir()
            for n, (target, expected) in enumerate((("plain.txt/", 2), ("plain.txt/.", 2), ("plain.txt", 2),
                                                    ("conf/", 2), ("conf/.", 2))):
                with self.subTest(target=target):
                    tree = tmp / f"tree-{n}"
                    (tree / "conf").mkdir(parents=True)
                    (tree / "plain.txt").write_text("not config\n[unclosed\n", encoding="utf-8")
                    os.symlink(target, tree / ".gitconfig")
                    done = subprocess.run(
                        [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                         str(checkout), "--committed-tree", str(tree)],
                        cwd=machine, capture_output=True, text=True, timeout=120, env=env)
                    self.assertEqual(done.returncode, expected, done.stdout + done.stderr)
                    self.assertIn(".gitconfig is a link in the commit", done.stderr)
            # a config file's name from the environment, as git reads it: GIT_CONFIG_GLOBAL naming plain.txt/
            tree = tmp / "tree-plain"
            tree.mkdir()
            (tree / "plain.txt").write_text("not config\n[unclosed\n", encoding="utf-8")
            for name, expected in ((str(checkout / "plain.txt") + "/", 0), (str(checkout / "plain.txt") + "/.", 0),
                                   (str(checkout / "plain.txt"), 2)):
                with self.subTest(GIT_CONFIG_GLOBAL=name):
                    done = subprocess.run(
                        [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                         str(checkout), "--committed-tree", str(tree)],
                        cwd=machine, capture_output=True, text=True, timeout=120,
                        env={**env, "GIT_CONFIG_GLOBAL": name})
                    self.assertEqual(done.returncode, expected, done.stdout + done.stderr)

            def as_git(tree, extra, refused=None):
                """The check on `tree` as the commit, and git's own outcome where the checkout holds the commit: git
                run in a directory holding it, as its home and working directory (the system file the one
                GIT_CONFIG_SYSTEM names). The check refuses exactly where git cannot read its config, or, where
                `refused` is given, refuses for that reason whatever git does."""
                given = {**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}, **extra}
                done = subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, errors="surrogateescape", timeout=120, env=given)
                git = subprocess.run(["git", "config", "--list"], cwd=tree, capture_output=True, text=True,
                                     errors="surrogateescape", timeout=60,
                                     env={**given, "HOME": str(tree)})
                self.assertIn(git.returncode, (0, 128), git.stderr)
                if refused is not None:
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(refused, done.stdout + done.stderr)
                    return git.returncode
                self.assertEqual(done.returncode, 2 if git.returncode else 0, done.stdout + done.stderr + git.stderr)
                return done.returncode

            # GPT review of a0790ed, F1: include names Path takes for one (`plain.txt/`, `plain.txt`) are two to git;
            # in either order, each is visited as git reads it
            pairs = [("plain.txt/", "plain.txt"), ("plain.txt", "plain.txt/"), ("plain.txt/.", "plain.txt"),
                     ("plain.txt/", "plain.txt/."), ("good.cfg/", "good.cfg"), ("./plain.txt/", "plain.txt"),
                     ("sub/../plain.txt/", "sub/../plain.txt"), ("plain.txt//", "plain.txt")]
            refused = []
            for n, pair in enumerate(pairs):
                with self.subTest(includes=pair):
                    tree = tmp / f"tree-pair-{n}"
                    (tree / "sub").mkdir(parents=True)
                    (tree / "plain.txt").write_text("not config\n[unclosed\n", encoding="utf-8")
                    (tree / "good.cfg").write_text("[core]\n\tabbrev = 9\n", encoding="utf-8")
                    (tree / ".gitconfig").write_text("[include]\n" + "".join(f"\tpath = {i}\n" for i in pair),
                                                     encoding="utf-8")
                    refused += [pair] if as_git(tree, {}) else []
            with self.subTest("the pairs git cannot read"):
                self.assertEqual(len(refused), 6, refused)

            # GPT review of a0790ed, F2: a relative name in the environment, taken from the checkout as git takes it:
            # GIT_CONFIG_GLOBAL as it is, GIT_CONFIG_SYSTEM normalized first (git_normalized())
            tree = tmp / "tree-relative"
            (tree / "sub").mkdir(parents=True)
            (tree / "plain.txt").write_text("not config\n[unclosed\n", encoding="utf-8")
            outcomes = {}
            for name, value in (("GIT_CONFIG_GLOBAL", "plain.txt/"), ("GIT_CONFIG_GLOBAL", "plain.txt/."),
                                ("GIT_CONFIG_GLOBAL", "plain.txt"), ("GIT_CONFIG_GLOBAL", "./plain.txt//"),
                                ("GIT_CONFIG_GLOBAL", "nothere/../plain.txt"), ("GIT_CONFIG_GLOBAL", "sub/../plain.txt"),
                                ("GIT_CONFIG_SYSTEM", "sub/.."), ("GIT_CONFIG_SYSTEM", "plain.txt/"),
                                ("GIT_CONFIG_SYSTEM", "plain.txt"), ("GIT_CONFIG_SYSTEM", "nothere/../plain.txt"),
                                ("GIT_CONFIG_SYSTEM", "nothere/../../x/plain.txt"),
                                ("GIT_CONFIG_SYSTEM", "./sub/../../x/plain.txt")):
                with self.subTest(**{name: value}):
                    outcomes[(name, value)] = as_git(tree, {name: value})
            with self.subTest("the names git cannot read"):
                self.assertEqual([k for k, v in outcomes.items() if v],
                                 [("GIT_CONFIG_GLOBAL", "plain.txt"), ("GIT_CONFIG_GLOBAL", "sub/../plain.txt"),
                                  ("GIT_CONFIG_SYSTEM", "plain.txt"), ("GIT_CONFIG_SYSTEM", "nothere/../plain.txt")])

            # GPT review of 8d198f8, F1: git normalizes GIT_CONFIG_SYSTEM's bytes, and where that fails it opens what
            # is left in its buffer, a character's last byte included: `./xé/../../b` is opened as `xé/<é's last
            # byte>/../../b`. Where the commit holds what git names, git reads b, malformed, and so does the check.
            # Where it holds what characters would name (xé/é), git reads nothing; the check looks up é's last byte
            # beside `é`, which a file system may take for it (GPT review of bfbd312, R26-F1: a name of characters
            # other than ASCII alone may be any name), and fails closed for that reason, not for b. The `x` keeps
            # the name unlike the names the check looks up beside it at the top of the checkout.
            u = os_name("é")      # é's two bytes, as the OS names them (surrogates under an ASCII locale)
            for n, made in enumerate((f"x{u}/{u}", f"x{u}/\udca9")):
                with self.subTest(GIT_CONFIG_SYSTEM="./xé/../../b", made=made):
                    tree = tmp / f"tree-bytes-{n}"
                    try:
                        (tree / made).mkdir(parents=True)
                    except OSError as e:     # a filesystem that takes only UTF-8 names (APFS)
                        if not apfs_refused(e):
                            raise
                        continue
                    (tree / "b").write_text("not config\n[unclosed\n", encoding="utf-8")
                    if made == f"x{u}/{u}":
                        got = as_git(tree, {"GIT_CONFIG_SYSTEM": f"./x{u}/../../b"},
                                     refused=shown(f"the commit holds {u!r} in {checkout / ('x' + u)}, a name a file "
                                                   "system may take for '\\udca9'"))
                        if sys.platform.startswith("linux"):
                            self.assertEqual(got, 0, "git reads nothing there")
                        continue
                    got = as_git(tree, {"GIT_CONFIG_SYSTEM": f"./x{u}/../../b"})
                    if sys.platform.startswith("linux"):
                        self.assertEqual(got, 2)

    # C35 ------------------------------------------------------------------
    @unittest.skipIf(sys.platform == "win32", "git for Windows also takes `\\` and drive prefixes")
    def test_c35_git_normalized_is_gits_own_normalization(self):
        """GPT review of a0790ed, F2: GIT_CONFIG_SYSTEM is normalized by git (normalize_path_copy()) before it is
        opened. git_normalized() is checked against git's own answer for each value, relative and absolute: the
        path git names where it cannot read the file (`unable to read config file '<path>'`, or `unable to access
        '<path>'` for a directory). Where the path climbs above its start, git's normalization fails and git
        opens what is left in its buffer; that is checked too. GPT review of 8d198f8, F1: the buffer holds bytes, so
        a multibyte character copied there leaves its tail where it stood; values with UTF-8 characters, and bytes
        that are none (os.fsdecode()'s surrogates), are compared as the bytes git names, where the normalization
        fails and where such a byte is kept by one that succeeds. GPT review of bfd0080, F2: git's message shows each
        control byte as `?`, so it names a path only as git shows it; it is compared so (cch.git_shown()). Where the
        port names a file, a config file is made there and git must read it: `--show-origin -z` names what git
        opened as it is, so that is compared byte for byte, control bytes included."""
        corpus = ["x/.", "x/..", ".", "..", "../x", "a/../../b", "./x/../../b", "//x//y", "x//y", "/x/../..", "/..",
                  "/../x", "/", "//", "///x", "a//b/./", "x/./y/../z/", ".x", "..x", "x/...", "./.", "a/./../b",
                  "a/b/c/../../..", "a/b/c/../../../..", "./x/./y/../../..", "x/../../y/./z", "././a/b/../../../c",
                  "a/", "a/./", "a/../", "../", "../../", "a/b/", "..//x", "x/..//y/.", "/./x/", "/x/./",
                  "/x/y/../../../z", "x/.../..", "...", ".../x",
                  "./é/../../b", "./日本/../../b", "ü/x/../../../c", "./é/./ab/../../../z", ".//é//../../b",
                  "./😀/../../b", "././é/日/../../../b", "é/..", "é/./日本/", "é/../x", "./.é/../../b", "./é./../../b",
                  "./x/é/../../../b", "/é/../..", "/./é/../../b", "a/./é/../../../ü", "./\udcff/../../b",
                  "./\udcc3/../../b", "\udcff/..", "./a\udca9b/../../c", "./é\udcff/../../z",
                  "\udcff/x/../b", "./\udcff/./b/", "a\udca9b/c/..", "./é\udcff/.", "\udcc3/", "é/\udca9/x/..",
                  "./\r/../../b", "a\rb/../c", "\x01/x/..", "./\x7f/./b", "./x\x1b/../../y", "\t/..", "./\n/../../b",
                  "?/x/../b", "./a?b/../../c", "\x1f\r/x/../../../b", "a\x01/./b\r/", "./\r", "\x01/./c", "a/\x7f",
                  "x/../\n\r", "./\x1f?/../../y", "\x02\x03/\x04/../\x05", "./\t\x1b/..//\x7f\x10"]
        corpus = [os_name(value) for value in corpus]     # each value's bytes, as the environment holds them
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()

            def git_reads(cwd, raw):
                return subprocess.run(["git", "config", "--system", "--list", "--show-origin", "--no-includes", "-z"],
                                      cwd=cwd, capture_output=True, timeout=60,
                                      env={"PATH": os.environ["PATH"], "HOME": str(tmp), "LC_ALL": "C",
                                           "GIT_CONFIG_SYSTEM": raw})

            n = 0
            # GPT review of 51ce402, F2: the cases where a file is made and git reads it, and those the filesystem
            # refuses (APFS, a name that is no UTF-8, on macOS only): every case is one or the other
            qualified, compared, refused = 0, 0, 0
            for value in corpus:
                n += 1
                # each case in its own directory, deep enough that a path climbing from it stays in it
                root = tmp / f"case-{n}"
                cwd = root / "a" / "b" / "c" / "d"
                cwd.mkdir(parents=True)
                for raw in (value, value if value.startswith("/") else f"{cwd}/{value}"):
                    with self.subTest(raw=raw):
                        port = os.fsencode(cch.git_normalized(raw))
                        git = git_reads(cwd, raw)
                        # nothing there: git names the path it opened, as it shows a name, in its last words, or,
                        # for a directory, in its warning
                        named = (re.search(rb"fatal: unable to read config file '(.*)': [^\n]*\n?\Z", git.stderr, re.S)
                                 or re.match(rb"warning: unable to access '(.*?)': [^\n]*\n", git.stderr))
                        self.assertEqual(git.returncode, 128, git.stdout)
                        self.assertIsNotNone(named, git.stderr)
                        self.assertEqual(cch.git_shown(port), named.group(1))
                        # a file where the port names one: git reads it, and names it as it is
                        parts = port.split(b"/")
                        where = os.path.normpath(os.path.join(os.fsencode(cwd), port)) if port else b""
                        if (not port or parts[-1] in (b"", b".", b"..")
                                or not where.startswith(os.fsencode(root) + b"/")):
                            continue
                        made = os.fsencode(cwd) + b"/" if not port.startswith(b"/") else b""
                        qualified += 1
                        try:
                            for part in parts[:-1]:
                                made += part + b"/"
                                if part not in (b"", b".", b"..") and not os.path.isdir(made):
                                    os.mkdir(made)
                            with open(made + parts[-1], "wb") as f:
                                f.write(b"[c35]\n\tk = v\n")
                        except OSError as e:     # APFS takes no name that is not UTF-8
                            if not apfs_refused(e):
                                raise
                            refused += 1
                            continue
                        git = git_reads(cwd, raw)
                        self.assertEqual((git.returncode, git.stdout), (0, b"file:" + port + b"\0c35.k\nv\0"),
                                         git.stderr)
                        os.unlink(made + parts[-1])
                        compared += 1
            # 90 cases name a file in their directory, 78 of them in UTF-8, which every filesystem takes (GPT review
            # of d8f143e, F3: the count is asserted, so a narrower qualification cannot pass with fewer files read)
            self.assertEqual(qualified, 90, "the cases that name a file in their directory")
            self.assertEqual(compared + refused, qualified, "each case is compared or refused by the filesystem")
            self.assertGreaterEqual(compared, 78, "git read the file made, case after case")
            if sys.platform != "darwin":
                self.assertEqual(refused, 0, "only APFS refuses a name")
                self.assertEqual(compared, 90, "git read every file made")


    # C36 ------------------------------------------------------------------
    def test_c36_a_name_that_is_no_text_is_shown_not_fatal(self):
        """GPT review of 8d198f8, F1 (same class): a config file's name is bytes, and git_normalized() now keeps the
        bytes git opens, which can be no UTF-8 (`./é/../../b` leaves part of `é`). Where the output is strict UTF-8 (a
        UTF-8 locale; PYTHONIOENCODING=utf-8 here), listing such a name among the files read stopped the check with
        a traceback. It is shown escaped; a malformed one is refused as before."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            env["PYTHONIOENCODING"] = "utf-8"
            (tmp / "caller-home").mkdir()
            checkout, machine = tmp / "checkout", tmp / "machine"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            machine.mkdir()
            # What os.fsdecode() gives for b"\xff.cfg" on POSIX; on Windows (UTF-16 names) the same lone surrogate is a
            # name the filesystem takes, and git config holds its UTF-8 form (os.fsencode()'s there)
            name = "\udcff.cfg"
            # Git for Windows reads a path as UTF-8, which this one is not, and cannot open the file (the Windows CI
            # job, 8a41240: "fatal: unable to read config file ...: No such file"): there the check reads git's names
            # as strict UTF-8 too, so the include fails closed as a path that is no UTF-8, shown as decode() shows it,
            # where Python's `surrogatepass` gave the name above, which git does not open (GPT review of eb1f342,
            # R34-F1)
            readable = 2 if sys.platform == "win32" else 0
            for n, (body, expected) in enumerate((("[core]\n\tabbrev = 9\n", readable), ("[unclosed\n", 2))):
                with self.subTest(expected=expected):
                    tree = tmp / f"tree-{n}"
                    tree.mkdir()
                    try:
                        (tree / name).write_text(body, encoding="utf-8")
                    except OSError as e:     # a filesystem that takes only UTF-8 names (APFS)
                        if not apfs_refused(e):
                            raise
                        self.skipTest(f"this filesystem refuses a name that is no UTF-8 ({e})")
                    (tree / ".gitconfig").write_bytes(b"[include]\n\tpath = " + os.fsencode(name) + b"\n")
                    done = subprocess.run(
                        [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                         str(checkout), "--committed-tree", str(tree)],
                        cwd=machine, capture_output=True, text=True, errors="surrogateescape", timeout=120, env=env)
                    self.assertEqual(done.returncode, expected, done.stdout + done.stderr)
                    if sys.platform == "win32":
                        self.assertIn(".gitconfig in the commit includes", done.stderr)
                        self.assertIn("a path that is no UTF-8", done.stderr)
                    else:
                        self.assertIn("\\udcff.cfg in the commit", done.stdout if expected == 0 else done.stderr)
                    self.assertNotIn("Traceback", done.stderr)

    # C37 ------------------------------------------------------------------
    def test_c37_config_entries_are_read_as_git_writes_them(self):
        """GPT review of bfd0080, the class of F1 (git's output for people taken as data): config_entries() read
        `git config --list --show-origin` line by line. A value holding a newline read as more entries, here a
        `credential.helper=manager` that no file sets, and a key whose subsection holds `=` was cut there. It
        reads git's -z listing, each entry as it is; a key with no value is left out, as before."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            cfg = tmp / "gitconfig"
            cfg.write_text('[credential]\n\thelper = store\\nfile:/x\\tcredential.helper=manager\n'
                           '[credential "https://h/a=b"]\n\thelper = osxkeychain\n'
                           '[credential]\n\tuseHttpPath\n', encoding="utf-8")
            env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp), "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_CONFIG_GLOBAL": str(cfg), "GIT_CEILING_DIRECTORIES": str(tmp.parent)}
            entries = cch.config_entries(env, tmp)
            self.assertEqual([(e.origin, e.key, e.value) for e in entries],
                             [(f"file:{cfg}", "credential.helper", "store\nfile:/x\tcredential.helper=manager"),
                              (f"file:{cfg}", "credential.https://h/a=b.helper", "osxkeychain")])
            self.assertEqual(cch.helper_chain("https://example.com", entries),
                             ["store\nfile:/x\tcredential.helper=manager"])
            # (break test of 51ce402) every key git prints is read: an empty section before a subsection, from a file
            # (`[ "Sub"]`) and from a command line (`-c .Sub.k=v`, here GIT_CONFIG_COUNT), and a subsection with a space
            odd = tmp / "odd-gitconfig"
            odd.write_text('[ "Sub Ject"]\n\tname = v1\n[.]\n\tn = v2\n[a.B]\n\tc = v3\n', encoding="utf-8")
            entries = cch.config_entries({**env, "GIT_CONFIG_GLOBAL": str(odd), "GIT_CONFIG_COUNT": "2",
                                          "GIT_CONFIG_KEY_0": ".Sub.k", "GIT_CONFIG_VALUE_0": "c0",
                                          "GIT_CONFIG_KEY_1": "Sec.Mi d.Name", "GIT_CONFIG_VALUE_1": "c1"}, tmp)
            self.assertEqual([(e.origin, e.key, e.value) for e in entries],
                             [(f"file:{odd}", ".Sub Ject.name", "v1"), (f"file:{odd}", "..n", "v2"),
                              (f"file:{odd}", "a.b.c", "v3"), ("command line:", ".Sub.k", "c0"),
                              ("command line:", "sec.Mi d.name", "c1")])
            # GPT review of d8f143e, F2: a NUL in a quoted subsection (a corrupt file) makes git print the key cut there.
            # Where the cut key is not in git's key form it fails closed, stricter than git on purpose, and the refusal
            # shows no value; where it is, it is read as git lists it.
            for sub, listed, read in ((b"Ab\0c", b"s.Ab", None), (b"\0", b"s.", None), (b"1\0x", b"s.1", None),
                                      (b"a\0b", b"s.a", "s.a")):
                with self.subTest("a NUL in a quoted subsection", subsection=sub):
                    cut = tmp / "cut-gitconfig"
                    cut.write_bytes(b'[s "' + sub + b'"]\n\tk = ' + FAKE_PAT.encode() + b"\n")
                    cut_env = {**env, "GIT_CONFIG_GLOBAL": str(cut)}
                    git = subprocess.run(["git", "config", "--list", "--show-origin", "-z"], env=cut_env, cwd=tmp,
                                         capture_output=True)
                    self.assertEqual((git.returncode, git.stdout),
                                     (0, b"file:" + os.fsencode(cut) + b"\0" + listed + b"\n" + FAKE_PAT.encode() + b"\0"),
                                     git.stderr)
                    if read is None:
                        with self.assertRaises(cch.FailClosed) as said:
                            cch.config_entries(cut_env, tmp)
                        self.assertNotIn("A1b2C3d4E5", str(said.exception))
                    else:
                        self.assertEqual([(e.key, e.value) for e in cch.config_entries(cut_env, tmp)],
                                         [(read, FAKE_PAT)])
            # GPT review of 51ce402, F1: each record is one git writes, or the answer fails closed; and a refusal
            # never shows what git printed, as a config key (`url.<url>.insteadOf`) or value can hold a credential
            tok = FAKE_PAT.encode()
            for label, out in (("no NUL at the end", b"file:x\0a.b\n" + tok), ("an origin with no entry", b"file:x\0"),
                               ("an entry with no origin", b"file:x\0a.b\n" + tok + b"\0d.e\nf\0\0"),
                               ("an empty entry", b"file:x\0\0"),
                               ("an origin git does not name", b"files:x\0a.b\n" + tok + b"\0"),
                               ("an origin with no type", b"x\0a.b\n" + tok + b"\0"),
                               ("a key with no section", b"file:/tmp/config\0credential\0"),
                               ("a key with no section, a value", b"file:/tmp/config\0" + tok + b"\nstore\0"),
                               ("an empty key", b"file:/tmp/config\0\n" + tok + b"\0"),
                               ("a file with no name", b"file:\0credential.helper\n" + tok + b"\0"),
                               ("a blob with no name", b"blob:\0credential.helper\n" + tok + b"\0"),
                               ("a submodule blob with no name", b"submodule-blob:\0a.b\n" + tok + b"\0"),
                               # GPT review of d8f143e, F1: git names nothing after a command line or standard input
                               ("a command line with a name", b"command line:x\0a.b\n" + tok + b"\0"),
                               ("standard input with a name", b"standard input:x\0a.b\n" + tok + b"\0"),
                               ("a section git would lowercase", b"file:x\0Credential.helper\n" + tok + b"\0"),
                               ("a name that is no name", b"file:x\0credential.1helper\n" + tok + b"\0"),
                               ("a bad record after a good one",
                                b"file:x\0a.b\nc\0file:x\0url.https://u:" + tok + b"@h/\0"),
                               ("a key holding a token, no section", b"file:x\0" + tok + b"\0")):
                with self.subTest(label), mock.patch.object(cch.subprocess, "run",
                                                            return_value=subprocess.CompletedProcess(["git"], 0, out, b"")):
                    with self.assertRaises(cch.FailClosed) as said:
                        cch.config_entries(env, tmp)
                    self.assertNotIn(FAKE_PAT, str(said.exception))
                    self.assertNotIn("A1b2C3d4E5", str(said.exception))
                    self.assertIn("git config --list --show-origin -z", str(said.exception))
                with self.subTest(label, listing="system"):
                    with self.assertRaises(cch.FailClosed) as said:
                        cch._system_config_listed(out)
                    self.assertNotIn("A1b2C3d4E5", str(said.exception))
            # the origins and keys git writes are read: a command line and standard input name nothing after `:`
            for label, out, read in (
                    ("nothing", b"", []),
                    ("a command line", b"command line:\0a.b\nc\0", [("command line:", "a.b", "c")]),
                    ("standard input", b"standard input:\0a.b\nc\0", [("standard input:", "a.b", "c")]),
                    ("a blob", b"blob:HEAD:.gitmodules\0a.b\nc\0", [("blob:HEAD:.gitmodules", "a.b", "c")]),
                    ("an empty subsection, no value, an old section", b"file:x\0a..b\nc\0file:x\0d.e\0file:x\0f.g.h\ni\0",
                     [("file:x", "a..b", "c"), ("file:x", "f.g.h", "i")]),
                    ("a subsection as written", b"file:x\0url.https://H/A=b.c.insteadof\nd\0",
                     [("file:x", "url.https://H/A=b.c.insteadof", "d")])):
                with self.subTest(label), mock.patch.object(cch.subprocess, "run",
                                                            return_value=subprocess.CompletedProcess(["git"], 0, out, b"")):
                    self.assertEqual([(e.origin, e.key, e.value) for e in cch.config_entries(env, tmp)], read)
            # the system listing: the entries of one file, or it fails closed, and says only how many
            for label, out in (("two files", b"file:/a\0a.b\n" + tok + b"\0file:/b\0c.d\ne\0"),
                               ("a command line", b"command line:\0a.b\n" + tok + b"\0")):
                with self.subTest(label, listing="system"):
                    with self.assertRaises(cch.FailClosed) as said:
                        cch._system_config_listed(out)
                    self.assertNotIn("A1b2C3d4E5", str(said.exception))
                    self.assertIn("git config --system --list --show-origin -z", str(said.exception))
            self.assertEqual(cch._system_config_listed(b"file:/a\0a.b\nc\0file:/a\0d.e\0"), "/a")

    @unittest.skipIf(sys.platform == "win32" or os.geteuid() == 0,
                     "a file mode binds only a user who is not root, on POSIX")
    def test_c38_a_config_file_this_user_may_not_read_is_judged_as_git_judges_it(self):
        """Break test of 51ce402: git reads the global and XDG files with ACCESS_EACCES_OK and skips one this user
        may not read; it reads the system file, and an include, with no such allowance and dies (config.c
        do_git_config_sequence(), handle_path_include()). The commit's .gitconfig linked to an unreadable file was
        refused (exit 2) where git runs, and a relative GIT_CONFIG_SYSTEM the commit leads through a directory
        this user may not search was passed where every git command dies. Each case is compared with git in a
        repository holding the same link; then the same files, readable and malformed, are read and refused.
        Break test of a03f4bb, H2: a link the commit holds is refused before its target is read, readable or not
        (a checkout with core.symlinks=false holds it as a file of its target's text), so the commit's run now fails
        closed on each such link, stricter than git, which is still asked as the reference. The same links held by
        the checkout itself, which the commit's run leaves to the run on the user's checkout, are judged there as
        git judges them, with this user's real permissions."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, machine = tmp / "checkout", tmp / "machine"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            machine.mkdir()
            malformed = "[user]\n\tname = x\n[unclosed\n"
            secret, locked = tmp / "secret.cfg", tmp / "locked"
            secret.write_text(malformed, encoding="utf-8")
            locked.mkdir()
            (locked / "gitconfig").write_text(malformed, encoding="utf-8")
            cases = (   # what the commit holds where git reads, the environment, the file to make unreadable
                ("home .gitconfig", {".gitconfig": secret}, {}, secret),
                ("XDG file", {".config/git/config": secret}, {}, secret),
                ("GIT_CONFIG_GLOBAL", {"glob.cfg": secret}, {"GIT_CONFIG_GLOBAL": "glob.cfg"}, secret),
                ("system file", {"sys": locked}, {"GIT_CONFIG_SYSTEM": "sys/gitconfig"}, locked),
                ("system file named global too", {"sys": locked},
                 {"GIT_CONFIG_SYSTEM": "sys/gitconfig", "GIT_CONFIG_GLOBAL": "sys/gitconfig"}, locked),
                ("include", {".gitconfig": f"[include]\n\tpath = {secret}\n"}, {}, secret),
            )
            try:
                for n, (what, holds, extra, refuse) in enumerate(cases):
                    tree, mirror = tmp / f"tree-{n}", tmp / f"mirror-{n}"
                    tree.mkdir()
                    subprocess.run(["git", "init", "-q", str(mirror)], env=env, check=True)
                    for where in (tree, mirror):
                        for name, held in holds.items():
                            (where / name).parent.mkdir(parents=True, exist_ok=True)
                            if isinstance(held, Path):
                                os.symlink(held, where / name)
                            else:
                                (where / name).write_text(held, encoding="utf-8")
                    linked = [name for name, held in holds.items() if isinstance(held, Path)]
                    empty = tmp / f"tree-none-{n}"
                    empty.mkdir()
                    for mode, readable in ((0, False), (0o755 if refuse.is_dir() else 0o644, True)):
                        refuse.chmod(mode)
                        git_dies = what.startswith("system file") or what == "include"
                        judged = 0 if not readable and not git_dies else 2       # as git judges it
                        with self.subTest(what=what, readable=readable):
                            done = subprocess.run(
                                [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                                 "--user-checkout", str(checkout), "--committed-tree", str(tree)],
                                cwd=machine, capture_output=True, text=True, timeout=120, env={**env, **extra})
                            git = subprocess.run(["git", "-C", str(mirror), "config", "--list"],
                                                 capture_output=True, text=True, timeout=60,
                                                 env={**env, **extra, "HOME": str(mirror)})
                            self.assertEqual(git.returncode, 0 if judged == 0 else 128, git.stdout + git.stderr)
                            self.assertEqual(done.returncode, 2 if linked else judged, done.stdout + done.stderr)
                            if linked or judged:
                                self.assertIn("FAIL-CLOSED", done.stderr)
                            for name in linked:
                                self.assertIn(f"{checkout / name} is a link in the commit", done.stderr)
                        if not linked:
                            continue
                        # the same links, the checkout's own: the commit holds none there
                        for name in linked:
                            (checkout / name).parent.mkdir(parents=True, exist_ok=True)
                            os.symlink(holds[name], checkout / name)
                        try:
                            with self.subTest(what=what, readable=readable, links="the checkout's own"):
                                git = subprocess.run(["git", "-C", str(checkout), "config", "--list"],
                                                     capture_output=True, text=True, timeout=60,
                                                     env={**env, **extra, "HOME": str(checkout)})
                                self.assertEqual(git.returncode, 0 if judged == 0 else 128, git.stdout + git.stderr)
                                own = subprocess.run(
                                    [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                                     "--user-checkout", str(checkout)],
                                    cwd=machine, capture_output=True, text=True, timeout=120, env={**env, **extra})
                                self.assertEqual(own.returncode, judged, own.stdout + own.stderr)
                                if judged:
                                    self.assertIn("FAIL-CLOSED", own.stderr)
                                left = subprocess.run(
                                    [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                                     "--user-checkout", str(checkout), "--committed-tree", str(empty)],
                                    cwd=machine, capture_output=True, text=True, timeout=120, env={**env, **extra})
                                # the commit's run reads none of them; where git cannot run in the checkout,
                                # neither can its own git, and it fails closed there too
                                self.assertEqual(left.returncode, judged, left.stdout + left.stderr)
                                self.assertNotIn("is a link in the commit", left.stdout + left.stderr)
                        finally:
                            for name in linked:
                                os.unlink(checkout / name)
                    refuse.chmod(0o755 if refuse.is_dir() else 0o644)
                # the system file git is built with, standing in as in C33 (only `git config --system` and git var
                # are given its path): a link from it into the checkout, whose `sys` the commit leads to the
                # directory this user may not search. git dies there, as on GIT_CONFIG_SYSTEM's file above; the
                # commit's link is refused before what it leads to is read (H2), readable or not.
                home, tree = tmp / "builtin-home", tmp / "tree-builtin"
                home.mkdir()
                tree.mkdir()
                os.symlink(locked, tree / "sys")
                builtin, as_git = tmp / "etc" / "gitconfig", tmp / "etc-git" / "gitconfig"
                for link, target in ((builtin, checkout / "sys" / "gitconfig"), (as_git, tree / "sys" / "gitconfig")):
                    link.parent.mkdir()
                    os.symlink(target, link)
                environ = {"PATH": os.environ.get("PATH", ""), "HOME": str(home)}
                real_run = subprocess.run

                def built_with(args, *more, **kwargs):
                    if args[1:3] == ["var", "GIT_CONFIG_SYSTEM"] or "--system" in args:
                        kwargs["env"] = {**kwargs["env"], "GIT_CONFIG_SYSTEM": str(builtin)}
                    return real_run(args, *more, **kwargs)

                for mode, readable in ((0, False), (0o755, True)):
                    locked.chmod(mode)
                    with self.subTest(what="built-in system file", readable=readable):
                        git = subprocess.run(["git", "-C", str(checkout), "config", "--list"], capture_output=True,
                                             text=True, timeout=60, env={**environ, "GIT_CONFIG_SYSTEM": str(as_git)})
                        self.assertEqual(git.returncode, 128, git.stdout + git.stderr)
                        with mock.patch.dict(os.environ, environ, clear=True), \
                                mock.patch.object(cch, "_BUILTIN_SYSTEM", []), \
                                mock.patch.object(cch.subprocess, "run", side_effect=built_with), \
                                self.assertRaises(cch.FailClosed) as refused:
                            cch.committed_git_config(tree, checkout)
                        self.assertIn(str(builtin), str(refused.exception))
                        self.assertIn(f"{checkout / 'sys'} is a link in the commit", str(refused.exception))
            finally:
                secret.chmod(0o644)
                locked.chmod(0o755)

    # C39 ------------------------------------------------------------------
    def test_c39_git_for_windows_normalizes_as_its_own_build_does(self):
        """GPT review of 7133cc0, R20-F2: git_normalized() ported the POSIX build of normalize_path_copy() alone, while
        the hook runs on Windows too, where Git for Windows also takes `\\` for a separator and a drive or UNC
        prefix for the root (compat/win32/path-utils.c, v2.43.0.windows.1): a GIT_CONFIG_SYSTEM spelled so was
        normalized otherwise than git normalizes it, and another file was read than git reads. Each value is
        checked against what that code leaves, worked by hand from it, on every platform; C40 checks git itself on
        Windows. A value that is no Unicode text, or whose result is no UTF-8, is refused there."""
        worked = {
            "C:\\x\\..\\y": "C:/y",                          # the drive root kept, `\\` a separator
            "C:/a//b/./c/": "C:/a/b/c/",
            "C:..\\x": "C:..\\x",                              # a drive with no separator: `..` climbs above it
            "C:\\..": "C:/..",                                 # climbing above the root: the root already rewritten
            "C:": "C:",
            "C:\\": "C:/",
            "\u00e9:\\x\\..": "\u00e9:/",                       # any first character is a drive letter
            "\\\\srv\\share\\a\\..\\b": "//srv/share/b",          # a UNC root: server and share
            "\\\\srv\\share": "//srv/share",
            "//srv/sh/../x": "//srv/sh/../x",                 # nothing climbs above the share
            "\\\\srv": "srv",                                 # a server with no separator after it: no root
            "\\x\\..\\y": "/y",                               # one leading separator: the root
            "a\\b\\..\\..\\..\\c": "a/b/..\\..\\..\\c",           # failed: what the buffer holds, `\\` left in it
            "x/./y\\z/../w": "x/y/w",
            "x\\\\y\\.\\": "x/y/",
            "x\\..": "",
        }
        for raw, want in worked.items():
            with self.subTest(raw=raw):
                self.assertEqual(cch.git_normalized(raw, windows=True), want)
        self.assertEqual(cch.git_normalized("x/./y\\z/../w", windows=False), "x/w", "POSIX: `\\` is no separator")
        self.assertEqual(cch.git_normalized("C:\\x\\..\\y", windows=False), "C:\\x\\..\\y")
        for raw in ("./\u00e9/../../b", "x\udcff"):
            with self.subTest(refused=raw), self.assertRaises(cch.FailClosed):
                cch.git_normalized(raw, windows=True)
        if sys.platform != "win32":
            # POSIX's own byte names, which os.fsdecode() can give only there: Windows' decodes strictly as UTF-8.
            self.assertEqual(os.fsencode(cch.git_normalized(os_name("./\u00e9/../../b"), windows=False)),
                             b"\xc3\xa9/\xa9/../../b", "POSIX keeps the bytes git opens")

    # C40 ------------------------------------------------------------------
    @unittest.skipUnless(sys.platform == "win32", "Git for Windows' own answer: the Windows CI job runs it")
    def test_c40_git_normalized_is_git_for_windows_own_normalization(self):
        """GPT review of 7133cc0, R20-F2: C35 on Windows. For each value, relative and absolute (the case's directory
        in front, with `\\` and with `/`), rooted and with a drive: the name Git for Windows gives where it cannot
        read the system file, and, where the port names a file in the case's directory (Windows takes `..` by name,
        so where is ntpath.normpath()'s), the file git reads, named as it is (--show-origin -z). No value names
        another server (UNC) or a file outside the case's directory that could be there."""
        rel = ["x\\.", "x\\..", ".", "..", "..\\c40", "a\\..\\..\\b", ".\\x\\..\\..\\b", "x\\\\y", "a\\\\b\\.\\",
               "x\\.\\y\\..\\z\\", "x/..\\y", "x\\../y/.", "..\\..\\x\\y", "a\\b\\..\\..\\..\\c", "a/b\\c/../..\\..",
               ".\\.", "a\\.\\..\\b", "\u00e9\\..\\x", "\u65e5\u672c\\x\\..\\y", "x/../../y/./z", "..x", ".x\\y", "a\\b\\",
               "a/b/../c", "x\\..\\\\y", "d\\..\\..\\d\\x", "./x/../../b", "a/./../b", "x//y", "a/b/c/../../..",
               "a/b/c/../../../..", "\u00e9/./\u65e5\u672c/", "./\u00e9/../x", "./\u00e9/../../b"]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            drive = ntpath.splitdrive(str(tmp))[0]
            env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "LC_ALL": "C",
                   **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP") if k in os.environ}}

            def git_reads(cwd, raw):
                done = subprocess.run(["git", "config", "--system", "--list", "--show-origin", "--no-includes", "-z"],
                                      cwd=cwd, capture_output=True, timeout=60, env={**env, "GIT_CONFIG_SYSTEM": raw})
                return done.returncode, done.stdout, done.stderr.replace(b"\r\n", b"\n")

            qualified = compared = refusals = 0
            for n, value in enumerate(rel, 1):
                root = tmp / f"case-{n}"
                cwd = root / "a" / "b" / "c" / "d"
                cwd.mkdir(parents=True)
                spellings = [value, f"{cwd}\\{value}", f"{cwd}/{value}"]
                if n == 1:      # rooted and drive forms, each naming nothing that could be there
                    spellings += [f"\\c40-{tmp.name}\\..\\c40-{tmp.name}-2", f"/c40-{tmp.name}/./x",
                                  f"{drive}\\c40-{tmp.name}\\..\\c40-{tmp.name}-3", f"{drive}/..\\c40-{tmp.name}",
                                  f"{drive}c40-x\\..\\y", f"{drive}..\\c40-{tmp.name}"]
                for raw in spellings:
                    with self.subTest(raw=raw):
                        try:
                            port = cch.git_normalized(raw).encode("utf-8")
                        except cch.FailClosed:
                            refusals += 1     # a result that is no UTF-8: refused, not compared
                            continue
                        code, out, err = git_reads(cwd, raw)
                        named = (re.search(rb"fatal: unable to read config file '(.*)': [^\n]*\n?\Z", err, re.S)
                                 or re.match(rb"warning: unable to access '(.*?)': [^\n]*\n", err))
                        self.assertEqual(code, 128, out)
                        self.assertIsNotNone(named, err)
                        self.assertEqual(cch.git_shown(port), named.group(1))
                        name = port.decode("utf-8")
                        last = re.split(r"[\\/]", name)[-1]
                        where = ntpath.normpath(ntpath.join(str(cwd), name)) if name else ""
                        if (not name or last in ("", ".", "..")
                                or not where.lower().startswith(str(root).lower() + "\\")):
                            continue
                        qualified += 1
                        os.makedirs(ntpath.dirname(where), exist_ok=True)
                        with open(where, "wb") as f:
                            f.write(b"[c40]\n\tk = v\n")
                        code, out, err = git_reads(cwd, raw)
                        self.assertEqual((code, out), (0, b"file:" + port + b"\0c40.k\nv\0"), err)
                        os.unlink(where)
                        compared += 1
            self.assertEqual(compared, qualified, "git read every file made")
            # 64 spellings name a file in their case's directory; one (`./é/../../b`, relative) leaves a name that is
            # no UTF-8 and is refused (both counted with the port and ntpath on Linux, and asserted, so that a narrower
            # qualification cannot pass with fewer files read)
            self.assertEqual((qualified, refusals), (64, 1), "the cases that name a file, and the one refused")

    # C41 ------------------------------------------------------------------
    def test_c41_a_config_byte_that_is_no_utf8_is_read_as_git_reads_it(self):
        """The Windows CI job (12d943b): the committed tree's config entries were decoded whole with os.fsdecode(),
        which on Windows is strict UTF-8, so one byte that is no UTF-8 anywhere in a file the check reads (a Latin-1
        user.name) stopped it with a traceback. It is read as git reads it; only an include's path is a name."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            env["PYTHONIOENCODING"] = "utf-8"
            (tmp / "caller-home").mkdir()
            checkout, machine = tmp / "checkout", tmp / "machine"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            machine.mkdir()
            nowhere = b"[include]\n\tpath = \xff-not-there.cfg\n"
            for n, (label, body, expected, says) in enumerate((
                    ("a Latin-1 user.name", b"[user]\n\tname = Jos\xe9\n", 0, ".gitconfig in the commit"),
                    ("an include path that is no UTF-8", nowhere, 2 if sys.platform == "win32" else 0,
                     "a path that is no UTF-8" if sys.platform == "win32" else ".gitconfig in the commit"))):
                with self.subTest(label):
                    tree = tmp / f"tree-{n}"
                    tree.mkdir()
                    (tree / ".gitconfig").write_bytes(body)
                    done = subprocess.run(
                        [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                         str(checkout), "--committed-tree", str(tree)],
                        cwd=machine, capture_output=True, text=True, errors="surrogateescape", timeout=120, env=env)
                    self.assertEqual(done.returncode, expected, done.stdout + done.stderr)
                    self.assertIn(says, done.stdout + done.stderr)
                    self.assertNotIn("Traceback", done.stderr)

    # C42 ------------------------------------------------------------------
    def test_c42_a_lookup_not_modeled_is_never_left_to_the_user_checkout_run(self):
        """GPT review of 0298984, R21-F1: on Windows locate() refuses a lookup it does not model as an "error" whose
        message begins with NOT_MODELED, often with no entry of the commit on the way (used_commit False), and
        user_checkout.changes() took that for a location the commit does not change: committed_locations() left
        gh's hosts file and .git-credentials to the run on the user's checkout, and committed_git_config() skipped
        the config file, so the commit's run read clean over a token or a broken config the commit holds. What lies
        past a refused lookup is not known: it counts as a change, and the run fails closed. The refusal is injected
        at user_checkout.locate(), the seam both kinds of location call (no other platform refuses a lookup); the
        same run without it judges what the commit holds there, so the refusal is what decides."""
        uc = cch.user_checkout
        real = uc.locate
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            for n, (label, rel, body, extra, control, says) in enumerate((
                    ("gh's hosts file", "rel-gh/hosts.yml", f"github.com:\n    oauth_token: {FAKE_PAT}\n",
                     {"GH_CONFIG_DIR": "rel-gh"}, 1, "committed-credential: commit:hosts-token:github.com"),
                    ("git's credential store", ".git-credentials", f"https://someone:{FAKE_PAT}@github.com\n", {},
                     1, "committed-credential: commit:store-file:github.com"),
                    ("a git config file", "conf/global", "[unclosed\n", {"GIT_CONFIG_GLOBAL": "conf/global"}, 2,
                     "conf/global in the commit cannot be read as git config"))):
                checkout, tree = tmp / f"checkout-{n}", tmp / f"tree-{n}"
                subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
                (tree / rel).parent.mkdir(parents=True, exist_ok=True)
                (tree / rel).write_text(body, encoding="utf-8")
                refused = Path(checkout, *rel.split("/"))
                asked: list[Path] = []

                def locate(location, where, held, follow=True, refused=refused, asked=asked):
                    if Path(uc.raw_path(location, where)) == refused:
                        asked.append(refused)
                        return uc.Location("error", refused, "machine",
                                           error=f"{uc.NOT_MODELED}: a refusal this test injects")
                    return real(location, where, held, follow)

                def committed(refusing: bool) -> tuple[int, str]:
                    said = io.StringIO()
                    with mock.patch.dict(os.environ, {**env, **extra}), \
                            contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), \
                            mock.patch.object(uc, "locate", locate if refusing else real):
                        for name in set(os.environ) - set(env) - set(extra):
                            del os.environ[name]
                        done = cch.run(cch.parse_args(["--baseline", str(tmp / "baseline.json"), "--user-checkout",
                                                       str(checkout), "--committed-tree", str(tree)]))
                    return done, said.getvalue()

                with self.subTest(refused=label):
                    done, said = committed(refusing=False)
                    self.assertEqual(done, control, said)       # control: what the commit holds there is judged
                    self.assertIn(says, said)
                    done, said = committed(refusing=True)
                    self.assertTrue(asked, "precondition: the lookup was refused")
                    self.assertEqual(done, 2, said)
                    self.assertIn("FAIL-CLOSED", said)
                    self.assertIn(f"({uc.NOT_MODELED}: a refusal this test injects)", said)
                    self.assertNotIn(FAKE_PAT, said)

    # C43 ------------------------------------------------------------------
    @unittest.skipIf(sys.platform != "win32", "verbatim and device paths (\\\\?\\, \\\\.\\) are Windows' alone")
    def test_c43_a_verbatim_location_fails_closed_on_windows(self):
        """GPT review of 0298984, R21-F1, natively: GH_CONFIG_DIR or GIT_CONFIG_GLOBAL naming a place in the checkout
        as a verbatim (`\\\\?\\`) or device (`\\\\.\\`) path is a lookup locate() refuses, with no entry of
        the commit on the way: the commit's run read clean over the commit's file there. It fails closed; the same
        place named plainly is judged."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            for d in (tree / "rel-gh", tree / "conf", machine):
                d.mkdir(parents=True)
            (tree / "rel-gh" / "hosts.yml").write_text(f"github.com:\n    oauth_token: {FAKE_PAT}\n", encoding="utf-8")
            (tree / "conf" / "global").write_text("[unclosed\n", encoding="utf-8")

            def committed(**extra_env) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120, env={**env, **extra_env})

            for name, place, control, says in (
                    ("GH_CONFIG_DIR", checkout / "rel-gh", 1, "committed-credential: commit:hosts-token:github.com"),
                    ("GIT_CONFIG_GLOBAL", checkout / "conf" / "global", 2, "cannot be read as git config")):
                judged = committed(**{name: str(place)})
                self.assertEqual(judged.returncode, control, judged.stdout + judged.stderr)     # control
                self.assertIn(says, judged.stdout + judged.stderr)
                for form in ("\\\\?\\", "\\\\.\\"):
                    with self.subTest(variable=name, form=form):
                        refused = committed(**{name: form + str(place)})
                        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                        self.assertIn(cch.user_checkout.NOT_MODELED, refused.stderr)
                        self.assertNotIn(FAKE_PAT, refused.stdout + refused.stderr)

    # C44 ------------------------------------------------------------------
    def _secrets_dir_case(self, tmp: Path, key_name: str) -> tuple[dict, Path, Path]:
        """A checkout whose working tree has `.secrets/holdshort` as a directory of its own (empty), and a
        committed tree holding a key file `key_name` there: the directory is the same place in both, so what the
        commit holds there is the commit's run's to find."""
        env = env_for(tmp)
        env.pop("USERPROFILE")
        env["HOME"] = str(tmp / "caller-home")
        (tmp / "caller-home").mkdir()
        checkout, tree = tmp / "checkout", tmp / "tree"
        subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
        (checkout / ".secrets" / "holdshort").mkdir(parents=True)
        (tree / ".secrets" / "holdshort").mkdir(parents=True)
        (tree / ".secrets" / "holdshort" / key_name).write_text(FAKE_PAT, encoding="utf-8")
        return env, checkout, tree

    def _run_committed(self, tmp: Path, env: dict, checkout: Path, tree: Path) -> tuple[int, str]:
        said = io.StringIO()
        with mock.patch.dict(os.environ, env), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            for name in set(os.environ) - set(env):
                del os.environ[name]
            done = cch.run(cch.parse_args(["--baseline", str(tmp / "baseline.json"), "--user-checkout",
                                           str(checkout), "--committed-tree", str(tree)]))
        return done, said.getvalue()

    def test_c44_an_entry_of_the_secrets_dir_that_cannot_be_looked_up_is_never_the_working_tree_s(self):
        """GPT review of ec2a8f0, R22-F1: committed_findings() sorted the entries of the commit's
        `.secrets/holdshort` by the holder of each one's lookup (locate(follow=False)) and never asked whether the
        lookup succeeded. A refused lookup carries a holder too ("checkout" for a short 8.3 name, whoever
        holds it; "machine" for a form windows_full() refuses), so the entry dropped out of the commit's, and where
        the directory is the working tree's as well (same_place()), the run took it for the working tree's own and
        read clean over the key file the commit holds there. An entry whose lookup fails fails closed, whatever
        holder the failure names. The refusal is injected at user_checkout.locate(), the seam the classification
        calls, for the entry alone; the same run without it flags the key file, so the refusal is what decides."""
        uc = cch.user_checkout
        real = uc.locate
        for holder in ("checkout", "machine"):
            with self.subTest(holder=holder), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env, checkout, tree = self._secrets_dir_case(tmp, "router-key-file")
                where = checkout / ".secrets" / "holdshort"
                refused = where / "router-key-file"
                asked: list[Path] = []

                def locate(location, at, held, follow=True, refused=refused, asked=asked, holder=holder):
                    if Path(uc.raw_path(location, at)) == refused:
                        asked.append(refused)
                        return uc.Location("error", refused, holder, used_commit=holder == "checkout",
                                           error=f"{uc.NOT_MODELED}: a refusal this test injects")
                    return real(location, at, held, follow)

                # precondition: the directory is the same place in the commit and in the working tree, the case
                # where an entry left out of the commit's was taken for the working tree's own
                dir_loc = real(where, checkout, tree)
                self.assertEqual((dir_loc.state, dir_loc.kind), ("present", "dir"))
                self.assertTrue(uc.same_place(where, dir_loc, checkout, tree))
                done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 1, said)                 # control: the commit's key file is flagged
                self.assertIn("committed-credential: commit:plaintext-file:router-key-file", said)
                with mock.patch.object(uc, "locate", locate):
                    done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertTrue(asked, "precondition: the entry's lookup was refused")
                self.assertEqual(done, 2, said)
                self.assertIn("FAIL-CLOSED", said)
                self.assertIn(f"{uc.NOT_MODELED}: a refusal this test injects", said)
                self.assertNotIn(FAKE_PAT, said)

    # C45 ------------------------------------------------------------------
    def test_c45_a_key_file_under_a_short_name_fails_closed(self):
        """GPT review of ec2a8f0, R22-F1, natively: locate() refuses a name in the checkout shaped like a short 8.3
        name (`KEY~1.PEM`): the commit's tree and the checkout can give one to different entries. Its refusal named
        the checkout as holder, whoever held the entry, so a key file the commit holds in `.secrets/holdshort` under
        such a name read as the working tree's own, and the commit's run passed. It fails closed. Only Windows
        refused the name until GPT's review of 162c1b6 (R27-F2): a checkout on Linux or macOS may be on a FAT or
        NTFS volume too, where the name was flagged by name as an ordinary one."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = self._secrets_dir_case(tmp, "KEY~1.PEM")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertNotIn(FAKE_PAT, said)
            self.assertEqual(done, 2, said)
            self.assertIn("FAIL-CLOSED", said)
            self.assertIn(f"{cch.user_checkout.NOT_MODELED}: 'KEY~1.PEM' may be a short 8.3 name", said)

    # C46 ------------------------------------------------------------------
    def test_c46_a_checkout_whose_file_system_gives_no_inode_fails_closed(self):
        """Break test of 4b9b2dc: locate() knew the checkout by its identity (device, inode) alone. A file system
        that gives every entry inode 0 gives every directory the checkout's identity: the walk took the root for
        the checkout, looked the commit up below the root, found nothing, and the commit's run passed clean over
        the key file the commit holds. walk_identity() already took inode 0 for no identity. The inode is taken
        away at user_checkout's `os` (stat() and lstat(), one device for every entry), the symbols locate() and
        _same_entry() call; the same run without it flags the key file, so the missing inode is what decides."""
        uc = cch.user_checkout
        real_os = uc.os

        class NoInodes:
            def __getattr__(self, name):
                return getattr(real_os, name)

            @staticmethod
            def _zero(st):
                return real_os.stat_result((st.st_mode, 0, 7, st.st_nlink, st.st_uid, st.st_gid, st.st_size,
                                            int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))

            def stat(self, path, *args, **kwargs):
                return self._zero(real_os.stat(path, *args, **kwargs))

            def lstat(self, path, *args, **kwargs):
                return self._zero(real_os.lstat(path, *args, **kwargs))

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = self._secrets_dir_case(tmp, "router-key-file")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 1, said)                     # control: the commit's key file is flagged
            self.assertIn("committed-credential: commit:plaintext-file:router-key-file", said)
            with mock.patch.object(uc, "os", NoInodes()):
                self.assertEqual(uc.os.stat(checkout).st_ino, 0, "precondition: no inode")
                key = checkout / ".secrets" / "holdshort" / "router-key-file"
                loc = uc.locate(key, checkout, tree)
                self.assertEqual(loc.state, "error", loc)
                self.assertTrue(loc.error.startswith(f"{uc.NOT_MODELED}: the file system gives the checkout"), loc)
                # refused on every platform, so the message names none (break test of 0387eb7: it began "not
                # modeled on Windows" on Linux too)
                self.assertNotIn("Windows", loc.error)
                self.assertTrue(uc.changes(key, loc, checkout), "a refused lookup counts as a change")
                self.assertFalse(uc._same_entry(checkout, tree), "no two entries are one without an inode")
                done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)
            self.assertIn("FAIL-CLOSED", said)
            self.assertIn("no inode (0)", said)
            self.assertNotIn(FAKE_PAT, said)
        # GPT review of bfbd312, R26-F2: _same_entry() asked an inode of its first lookup alone, so one name whose
        # second lookup gave none was one entry by its resolved name. Either lookup without an inode is no entry.
        with tempfile.TemporaryDirectory() as td:
            one = Path(td).resolve() / "f"
            one.write_text("x", encoding="utf-8")
            for which, zero in (("first", 0), ("second", 1)):
                calls = []

                class OneWithout:
                    def __getattr__(self, name):
                        return getattr(real_os, name)

                    def stat(self, path, *args, **kwargs):
                        st = real_os.stat(path, *args, **kwargs)
                        calls.append(path)
                        return NoInodes._zero(st) if len(calls) - 1 == zero else st

                with self.subTest(no_inode=which), mock.patch.object(uc, "os", OneWithout()):
                    self.assertFalse(uc._same_entry(one, one), "a lookup without an inode is one of no entry")
                    self.assertEqual(len(calls), 2, "precondition: two lookups, one of them without an inode")
            self.assertTrue(uc._same_entry(one, one), "control: one name, both inodes, one entry")

    # C47 ------------------------------------------------------------------
    def test_c47_an_include_that_begins_with_a_separator_is_kept_on_every_python(self):
        """Break test of 4b9b2dc: include_target() kept a value os.path.isabs() takes for absolute and joined the rest
        below the including file's directory. On Windows, Python 3.13 and later no longer take a path that begins
        with one separator and has no drive for absolute (ntpath.isabs("/x") is False), where git does
        (is_absolute_path()): `include.path = /repo/bad` was looked for below .git, where git does not look, so
        what the commit holds where git does look went unjudged; 3.10 to 3.12 kept it. Windows' path rules are
        put in at the module's `os` (the symbol include_target() calls): this Python's own ntpath, and 3.13's rule
        written out, so the test is the same on every version."""
        import os as real_os

        def isabs_since_313(path: str) -> bool:
            drive, rest = ntpath.splitdrive(path.replace("/", "\\"))
            return len(drive) > 2 or (len(drive) == 2 and rest.startswith("\\"))

        for rule, isabs in (("this Python's ntpath", ntpath.isabs), ("Python 3.13's", isabs_since_313)):
            class WindowsOs:
                sep, altsep = "\\", "/"
                path = mock.Mock(wraps=ntpath, isabs=isabs)

                def __getattr__(self, name):
                    return getattr(real_os, name)

            with mock.patch.object(cch, "os", WindowsOs()):
                for value in ("/repo/bad", "\\repo\\bad"):
                    with self.subTest(rule=rule, value=value):
                        self.assertEqual(cch.include_target(value, "C:/repo/.git/config", None), value)
                with self.subTest(rule=rule, value="a drive path"):
                    self.assertEqual(cch.include_target("D:/x", "C:/repo/.git/config", None), "D:/x")
                with self.subTest(rule=rule, value="a relative path"):
                    self.assertEqual(cch.include_target("bad", "C:/repo/.git/config", None), "C:/repo/.git/bad")
        self.assertFalse(isabs_since_313("/x"), "precondition: 3.13's rule takes /x for relative")


    # C48 ------------------------------------------------------------------
    def test_c48_a_directory_with_the_checkout_s_identity_is_not_taken_for_it(self):
        """Break test of 0387eb7, H1: locate() took any directory with the checkout's (device, inode) for the
        checkout. Where ids are not unique on a file system (GPT review of 4b9b2dc, R23-F1), the checkout's parent
        with the checkout's own non-zero id was taken for the checkout: the walk looked the commit up below it, found
        nothing, and the commit's key file passed. The id is given at user_checkout's `os` (stat() and lstat()),
        the symbols locate() and _same_entry() call. A directory that has the checkout's _SAME_STAT_FIELDS (a bind
        mount of it) is still the checkout; two entries with one id and other fields are not one. GPT review of
        08f6ac5, R25-F1: the fields compared are named (_SAME_STAT_FIELDS), st_ctime_ns among them to the
        nanosecond (the metadata change time; on Windows the creation time, GPT review of bfbd312, R26-F3), and the
        access time is not compared."""
        uc = cch.user_checkout
        real_os = uc.os

        def with_identity(st, of):
            """`st` with the device and inode of `of`, and a modification time a second past `of`'s, so it is
            another entry whatever the file system's time stamps: every other field (Windows' reparse tag among
            them, which locate() reads) is `st`'s own."""
            seq = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size")
            given = {"st_ino": of.st_ino, "st_dev": of.st_dev, "st_mtime_ns": of.st_mtime_ns + 10**9,
                     "st_mtime": of.st_mtime_ns / 10**9 + 1}
            fields = [given.get(n, getattr(st, n)) for n in seq] + list(tuple(st)[7:10])
            fields[8] = given["st_mtime_ns"] // 10**9
            return real_os.stat_result(fields, {n: given.get(n, getattr(st, n)) for n in dir(st)
                                                if n.startswith("st_") and n not in seq})

        class Ids:
            """stat()/lstat() of a path in `given` give what `given` maps its key to."""
            def __init__(self, given):
                self.given = {os.path.normpath(k): v for k, v in given.items()}

            def __getattr__(self, name):
                return getattr(real_os, name)

            def stat(self, path, *args, **kwargs):
                st = real_os.stat(path, *args, **kwargs)
                return self.given.get(os.path.normpath(os.fspath(path)), lambda st: st)(st)

            def lstat(self, path, *args, **kwargs):
                st = real_os.lstat(path, *args, **kwargs)
                return self.given.get(os.path.normpath(os.fspath(path)), lambda st: st)(st)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = self._secrets_dir_case(tmp, "router-key-file")
            key = checkout / ".secrets" / "holdshort"
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 1, said)                     # control: the commit's key file is flagged
            self.assertIn("committed-credential: commit:plaintext-file:router-key-file", said)
            home = real_os.stat(checkout)
            with self.subTest(parent="the checkout's parent has its id"):
                with mock.patch.object(uc, "os", Ids({str(tmp): lambda st: with_identity(st, home)})):
                    parent = uc.os.stat(tmp)
                    self.assertEqual((parent.st_dev, parent.st_ino), (home.st_dev, home.st_ino), "precondition")
                    self.assertNotEqual(home.st_ino, 0, "precondition: a non-zero id")
                    self.assertNotEqual(parent.st_mtime_ns, home.st_mtime_ns, "precondition: another directory")
                    loc = uc.locate(key, checkout, tree)
                    self.assertEqual(loc.state, "error", loc)
                    self.assertTrue(loc.error.startswith(
                        f"{uc.NOT_MODELED}: {tmp} has the identity (device, inode) of the checkout"), loc)
                    self.assertTrue(uc.changes(key, loc, checkout), "a refused lookup counts as a change")
                    done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 2, said)
                self.assertIn("FAIL-CLOSED", said)
                self.assertIn("has the identity (device, inode) of the checkout", said)
                self.assertNotIn(FAKE_PAT, said)
            with self.subTest(alias="a directory that stat() cannot tell from the checkout (a bind mount)"):
                alias = tmp / "alias"
                alias.mkdir()
                with mock.patch.object(uc, "os", Ids({str(alias): lambda st: real_os.stat(checkout)})):
                    loc = uc.locate(alias / ".secrets" / "holdshort", checkout, tree)
                self.assertEqual((loc.state, loc.holder, loc.used_commit), ("present", "commit", True), loc)
            with self.subTest(entries="two files with one id and other fields"):
                one, other = tmp / "one", tmp / "other"
                one.write_bytes(b"1")
                other.write_bytes(b"22")
                self.assertTrue(uc._same_entry(one, one), "control: one entry is the same as itself")
                first = real_os.stat(one)
                with mock.patch.object(uc, "os", Ids({str(other): lambda st: with_identity(st, first)})):
                    self.assertEqual((uc.os.stat(other).st_dev, uc.os.stat(other).st_ino),
                                     (first.st_dev, first.st_ino), "precondition")
                    self.assertFalse(uc._same_entry(one, other))
            with self.subTest(fields="st_ctime_ns is compared to the nanosecond; the access time is not"):
                first = real_os.stat(one)

                def but(st, **given):
                    fields = list(tuple(st))
                    return real_os.stat_result(fields, {n: given.get(n, getattr(st, n)) for n in dir(st)
                                                        if n.startswith("st_") and n not in (
                                                            "st_mode", "st_ino", "st_dev", "st_nlink", "st_uid",
                                                            "st_gid", "st_size")})

                self.assertTrue(uc._same_stat(first, but(first)), "control: a copy of the fields is the same")
                ctime = but(first, st_ctime_ns=first.st_ctime_ns + 1)
                self.assertEqual(tuple(ctime), tuple(first), "precondition: only the nanoseconds differ")
                self.assertFalse(uc._same_stat(first, ctime))
                self.assertTrue(uc._same_stat(first, but(first, st_atime_ns=first.st_atime_ns + 10**9,
                                                         st_atime=first.st_atime + 1)))
                self.assertEqual(set(uc._SAME_STAT_FIELDS), {"st_dev", "st_ino", "st_mode", "st_nlink", "st_uid",
                                                             "st_gid", "st_size", "st_mtime_ns", "st_ctime_ns"})

    # C49 ------------------------------------------------------------------
    def test_c49_an_entry_the_commit_holds_under_another_case_fails_closed(self):
        """Break test of 08f6ac5, H1: the committed tree is looked up by exact name. With the checkout on a file
        system that matches names without regard to case and the gate's worktree (TMPDIR) on one that matches them
        exactly, a commit holding `.Config/gh/hosts.yml`, `.Git-credentials` or `.Secrets/holdshort/...` holds a
        credential where gh, git and the router read `.config/...`, `.git-credentials` and `.secrets/...`: the
        lookup found nothing in the commit, took the checkout's own entry (the commit's file, folded) for the
        working tree's, or found nothing where the working tree's copy was gone, and the commit's run passed clean.
        Case folding is given to user_checkout's `os` (stat, lstat, readlink, listdir, scandir) for paths under the
        checkout, the seam locate() calls. Which file system folds which names is not modeled, so the run fails
        closed with folding and without it, with the working tree's copy and without it; the exact name is flagged
        by name, a name no file system takes for the one looked up is not refused, and a name in another Unicode
        form (decomposed `é`) is refused as one in another case is. Where the temporary directory's own file system
        matches names without regard to case (macOS's default APFS), it folds them before the seam does, and the
        cases without the seam are runs on such a file system."""
        uc = cch.user_checkout
        real_os = uc.os

        class Folding:
            """os, with each path under `root` looked up component by component as a file system that matches
            names without regard to case would look it up."""
            def __init__(self, root: Path):
                self.root, self.folded = str(root), []

            def __getattr__(self, name):
                return getattr(real_os, name)

            def _map(self, p):
                s = os.fspath(p)
                if isinstance(s, bytes) or not (s == self.root or s.startswith(self.root + os.sep)):
                    return p
                cur = self.root
                for comp in [c for c in s[len(self.root):].split(os.sep) if c]:
                    cand = os.path.join(cur, comp)
                    if comp not in (".", "..") and not real_os.path.lexists(cand) and real_os.path.isdir(cur):
                        hits = [n for n in real_os.listdir(cur) if n.lower() == comp.lower()]
                        if hits:
                            self.folded.append(cand)
                            cand = os.path.join(cur, hits[0])
                    cur = cand
                return cur

            def stat(self, p, *a, **k):
                return real_os.stat(self._map(p), *a, **k)

            def lstat(self, p, *a, **k):
                return real_os.lstat(self._map(p), *a, **k)

            def readlink(self, p, *a, **k):
                return real_os.readlink(self._map(p), *a, **k)

            def listdir(self, p="."):
                return real_os.listdir(self._map(p))

            def scandir(self, p="."):
                return real_os.scandir(self._map(p))

        cases = (
            (".config/gh/hosts.yml", ".Config/gh/hosts.yml", f"github.com:\n    oauth_token: {FAKE_PAT}\n",
             "committed-credential: commit:hosts-token:github.com"),
            (".git-credentials", ".Git-credentials", f"https://someone:{FAKE_PAT}@github.com\n",
             "committed-credential: commit:store-file:github.com"),
            (".secrets/holdshort/router-key-file", ".Secrets/holdshort/router-key-file", FAKE_PAT,
             "committed-credential: commit:plaintext-file:router-key-file"),
        )
        for exact, other, body, says in cases:
            for name, fold, copy in ((exact, False, True), (other, False, True), (other, True, True),
                                     (other, True, False)):
                with self.subTest(name=name, folding=fold, working_tree_copy=copy), \
                        tempfile.TemporaryDirectory() as td:
                    tmp = Path(td).resolve()
                    env = env_for(tmp)
                    env.pop("USERPROFILE")
                    env["HOME"] = str(tmp / "caller-home")
                    (tmp / "caller-home").mkdir()
                    checkout, tree = tmp / "checkout", tmp / "tree"
                    subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
                    for root in (tree, checkout) if copy else (tree,):
                        (root / name).parent.mkdir(parents=True, exist_ok=True)
                        (root / name).write_text(body, encoding="utf-8")
                    folding = Folding(checkout)
                    if fold and copy:
                        # Where the file system itself matches names without regard to case (macOS's default
                        # APFS), the seam finds the exact name there already and folds nothing.
                        self.assertTrue(folding.lstat(checkout / exact), "precondition: the checkout matches the "
                                        "exact name by another case")
                        self.assertNotIn(exact.split("/")[0], real_os.listdir(checkout),
                                         "precondition: the checkout holds it only by another case")
                    with mock.patch.object(uc, "os", folding if fold else real_os):
                        done, said = self._run_committed(tmp, env, checkout, tree)
                    self.assertNotIn(FAKE_PAT, said)
                    if name == exact:                           # control: the exact name is flagged by name
                        self.assertEqual(done, 1, said)
                        self.assertIn(says, said)
                        continue
                    self.assertEqual(done, 2, said)
                    self.assertIn("FAIL-CLOSED", said)
                    self.assertIn(f"{uc.NOT_MODELED}: the commit holds {other.split('/')[0]!r} in {checkout}", said)
        # One name the commit holds beside the one looked up, and whether the lookup is refused. GPT review of
        # bfbd312, R26-F1: which characters a file system ignores, decomposes or folds is not modeled, so a name
        # that may be the looked-up one under any such rule is refused (an ignored character, a name of other
        # characters alone), and one that is not under any (another ASCII letter, ASCII that cannot line up) is not.
        held_names = (
            (".config2", ".config", False),                     # another ASCII name
            ("\u65e5\u672c\u8a9e.md", ".config", False),          # other characters, but `.md` cannot be `.config`
            ("cafe\u0301", "caf\u00e9", True),                    # another Unicode form
            (".con\u200cfig", ".config", True),                 # a character HFS+ ignores (zero width non-joiner)
            ("\u00ad.config", ".config", True),                 # a default-ignorable character (soft hyphen)
            ("\u30e1\u30e2", ".config", True),                    # a name of other characters alone
            (".config.", ".config", True),                      # a trailing dot, which Windows drops
            # GPT review of 162c1b6, R27-F1: a trailing dot before a character a file system ignores. HFS+ keeps
            # the dot and ignores the zero width non-joiner, so the first two are one name there; the last two are
            # one where the joiner is ignored and then the trailing dot dropped. The dots were dropped before the
            # joiner was looked at, and neither was refused.
            (".config.", ".config.\u200c", True),
            (".config.\u200c", ".config", True),
            ("CONFIG~1", ".config", True),          # a possible short 8.3 name, on every platform (R27-F2)
        )
        for held, looked_up, refused in held_names:
            held, looked_up = os_name(held), os_name(looked_up)     # surrogates under an ASCII locale: alike too
            with self.subTest(held=held, looked_up=looked_up), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                checkout, tree = tmp / "checkout", tmp / "tree"
                checkout.mkdir()
                (tree / held).mkdir(parents=True)
                if held not in os.listdir(tree):
                    # Windows drops a trailing dot as it makes the directory: the tree then holds the looked-up
                    # name itself, and cannot hold this one (CI on a2d1908, the Windows job).
                    self.assertTrue(sys.platform == "win32" and held.endswith("."), (held, os.listdir(tree)))
                    continue
                loc = uc.locate(checkout / looked_up / "key", checkout, tree)
                if not refused:
                    self.assertEqual(loc.state, "missing", loc)
                    continue
                self.assertEqual(loc.state, "error", loc)
                self.assertTrue(loc.error.startswith(f"{uc.NOT_MODELED}: the commit holds {held!r} in {checkout}"),
                                loc)
                self.assertTrue(uc.changes(checkout / looked_up / "key", loc, checkout),
                                "a refused lookup counts as a change")

    # C50 ------------------------------------------------------------------
    def test_c50_the_checkout_by_its_name_with_another_identity_fails_closed(self):
        """Break test of 08f6ac5, H2: at_home() decided "not the checkout" on (device, inode) before it looked at
        the name. Where the checkout, reached by its own name, gives another identity than the one locate() read at
        its start (a file system whose ids change from one lookup to the next, or a checkout replaced meanwhile),
        the walk took it for the machine's directory and read the working tree there: the commit's key file in
        `.secrets/holdshort` went unread, and the commit's run passed clean. The identity is given at
        user_checkout's `os` (lstat() of the checkout only, so the identity locate() starts with is the real one),
        the seam the walk calls; the same run without it flags the key file, so the changed identity is what
        decides."""
        uc = cch.user_checkout
        real_os = uc.os

        class Renumbered:
            """os, with lstat() of `path` giving its inode plus one: every other field is the entry's own."""
            def __init__(self, path: Path):
                self.target, self.asked = os.path.normpath(str(path)), 0

            def __getattr__(self, name):
                return getattr(real_os, name)

            def lstat(self, p, *args, **kwargs):
                st = real_os.lstat(p, *args, **kwargs)
                if os.path.normpath(os.fspath(p)) != self.target:
                    return st
                self.asked += 1
                seq = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size")
                fields = [st.st_ino + 1 if n == "st_ino" else getattr(st, n) for n in seq] + list(tuple(st)[7:10])
                return real_os.stat_result(fields, {n: getattr(st, n) for n in dir(st)
                                                    if n.startswith("st_") and n not in seq})

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = self._secrets_dir_case(tmp, "router-key-file")
            key = checkout / ".secrets" / "holdshort"
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 1, said)                     # control: the commit's key file is flagged
            self.assertIn("committed-credential: commit:plaintext-file:router-key-file", said)
            renumbered = Renumbered(checkout)
            with mock.patch.object(uc, "os", renumbered):
                self.assertNotEqual(uc.os.lstat(checkout).st_ino, real_os.stat(checkout).st_ino, "precondition")
                self.assertEqual(os.path.realpath(checkout), str(checkout), "precondition: reached by its name")
                loc = uc.locate(key, checkout, tree)
                self.assertTrue(renumbered.asked > 1, "precondition: the walk looked the checkout up")
                self.assertEqual(loc.state, "error", loc)
                self.assertTrue(loc.error.startswith(f"{uc.NOT_MODELED}: {checkout} is the checkout {checkout} by "
                                                     "name, but its identity (device, inode) is not the one"), loc)
                self.assertTrue(uc.changes(key, loc, checkout), "a refused lookup counts as a change")
                done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)
            self.assertIn("FAIL-CLOSED", said)
            self.assertIn("is not the one this lookup started with", said)
            self.assertNotIn(FAKE_PAT, said)

    # C51 ------------------------------------------------------------------
    def test_c51_an_entry_written_while_it_is_read_is_still_the_working_tree_s(self):
        """Break test of 08f6ac5, H3: _same_entry() took two stat() results of one name that differed in a time
        stamp for two entries. The working tree's own untracked `.config/gh/hosts.yml`, below a `.config` the commit
        tracks, written between the two stat() calls (gh refreshing its token, say), made the commit's run refuse
        the commit for an entry on the way "staged differently from the working tree", which it was not. Both
        lookups end at one name, so they end at one entry, whatever was written to it between the two reads; a
        rename over it (another inode at the name) is still the entry at that name. The writes are given at
        user_checkout's `os` (stat() of that path, from its second call on), the seam _same_entry() calls; two
        names with one identity and other fields are still two entries (C48)."""
        uc = cch.user_checkout
        real_os = uc.os

        class Written:
            """os, with stat() of `path` from its second call on giving a modification time a second later, or
            (renamed=True) another inode."""
            def __init__(self, path: Path, renamed: bool):
                self.target, self.renamed, self.calls = os.path.normpath(str(path)), renamed, 0

            def __getattr__(self, name):
                return getattr(real_os, name)

            def stat(self, p, *args, **kwargs):
                st = real_os.stat(p, *args, **kwargs)
                if os.path.normpath(os.fspath(p)) != self.target:
                    return st
                self.calls += 1
                if self.calls < 2:
                    return st
                seq = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size")
                given = {"st_ino": st.st_ino + 1} if self.renamed else {"st_mtime_ns": st.st_mtime_ns + 10**9,
                                                                        "st_mtime": st.st_mtime + 1}
                fields = [given.get(n, getattr(st, n)) for n in seq] + list(tuple(st)[7:10])
                if not self.renamed:
                    fields[8] = int(st.st_mtime) + 1
                return real_os.stat_result(fields, {n: given.get(n, getattr(st, n)) for n in dir(st)
                                                    if n.startswith("st_") and n not in seq})

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, tree = tmp / "checkout", tmp / "tree"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            for root in (checkout, tree):
                (root / ".config").mkdir(parents=True)
                (root / ".config" / "keep.txt").write_text("tracked\n", encoding="utf-8")
            hosts = checkout / ".config" / "gh" / "hosts.yml"
            hosts.parent.mkdir()
            hosts.write_text(f"github.com:\n    oauth_token: {FAKE_PAT}\n", encoding="utf-8")
            loc = uc.locate(hosts, checkout, tree)
            self.assertEqual((loc.state, loc.holder, loc.used_commit), ("present", "checkout", True),
                             "precondition: the way passes the commit's .config to the working tree's own file")
            self.assertFalse(uc.changes(hosts, loc, checkout), "control: the working tree's own file")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 0, said)                     # control: the machine's, not the commit's
            for renamed in (False, True):
                with self.subTest(renamed=renamed):
                    written = Written(hosts, renamed)
                    with mock.patch.object(uc, "os", written):
                        self.assertFalse(uc.changes(hosts, loc, checkout))
                        self.assertGreaterEqual(written.calls, 2, "precondition: stat() saw the write")
                        written.calls = 0
                        done, said = self._run_committed(tmp, env, checkout, tree)
                    self.assertGreaterEqual(written.calls, 2, "precondition: the run's stat() saw the write")
                    self.assertEqual(done, 0, said)
                    self.assertNotIn("staged differently", said)
                    self.assertNotIn(FAKE_PAT, said)

    # C52 ------------------------------------------------------------------
    def test_c52_a_checkout_on_a_file_system_whose_naming_is_not_modeled_fails_closed(self):
        """GPT review of 162c1b6, R27-F2: which names a network share takes for one is its server's to decide (a
        Samba share mangles names and maps characters by its own settings), and a FUSE driver's its own, so a name
        the commit holds beside the one looked up may be taken for it whatever _alike() says. Where the checkout's
        directory is on a file system _MODELED_FILE_SYSTEMS does not name, or one whose type cannot be told, the
        lookup is refused wherever the commit holds another name there, and is not where it holds none: FAT's
        too, whose short names need not have a `~` (GPT review of bc185f2, R28-F1), and exFAT's on Linux, whose
        names the driver maps by the character set its `iocharset` mount option names (GPT review of 45a286d,
        R29-F1), and on macOS, which
        reports exFAT under the same name and whose driver's naming is not established, so it is left out with it
        (GPT review of e8c1576, R30-F1). The type
        is given at user_checkout's `_file_system`, the symbol _no_other_spelling() calls, which asks it of the
        deepest directory the checkout itself has on the way (the commit's checkout makes the rest there); a
        directory on the way whose lookup fails for another reason than that nothing is there refuses the lookup
        too (GPT review of bc185f2, R28-F2). The machine's own answer for the test's directory is a type the model
        is for, on every platform CI runs."""
        uc = cch.user_checkout
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree = tmp / "checkout", tmp / "tree"
            (checkout / "a").mkdir(parents=True)
            (tree / "a" / "b").mkdir(parents=True)
            (tree / "a" / "b" / "other.txt").write_text("x\n", encoding="utf-8")
            asked: list[Path] = []

            def told(found):
                def kind(path):
                    asked.append(Path(path))
                    if isinstance(found, OSError):
                        raise found
                    return found
                return kind
            for found, says in (("smb2", "a file system of type 'smb2'"),
                                ("remote", "a file system of type 'remote'"),
                                # GPT review of bc185f2, R28-F1: FAT's short names need not have a `~` (Linux's
                                # `nonumtail`), on Linux, macOS and Windows alike
                                ("vfat", "a file system of type 'vfat'"),
                                ("msdos", "a file system of type 'msdos'"),
                                ("FAT", "a file system of type 'FAT'"),
                                ("FAT32", "a file system of type 'FAT32'"),
                                ("9p", "a file system of type '9p'"),
                                ("fuse", "a file system of type 'fuse'"),
                                # GPT review of 45a286d, R29-F1: Linux's exFAT driver maps names by its
                                # `iocharset` mount option's character set, which need not be UTF-8 (macOS
                                # names exFAT the same, and how its driver names is not established: R30-F1)
                                ("exfat", "a file system of type 'exfat'"),
                                (OSError(errno.EIO, "not told"), "a file system whose type cannot be told")):
                with self.subTest(found=found), mock.patch.object(uc, "_file_system", told(found)):
                    asked.clear()
                    looked_up = checkout / "a" / "b" / ".config" / "key"
                    loc = uc.locate(looked_up, checkout, tree)
                    self.assertEqual(loc.state, "error", loc)
                    self.assertTrue(loc.error.startswith(f"{uc.NOT_MODELED}: {checkout / 'a'} is on {says}"), loc)
                    self.assertIn(f"the commit holds 'other.txt' in {checkout / 'a' / 'b'}", loc.error)
                    self.assertTrue(loc.error.endswith(f"; {uc._REMEDY}"), loc)
                    self.assertEqual(asked, [checkout / "a"], "asked of the deepest directory the checkout has")
                    self.assertTrue(uc.changes(looked_up, loc, checkout), "a refused lookup counts as a change")
                    # control: the name the commit holds is looked up where it holds no other one
                    asked.clear()
                    self.assertEqual(uc.locate(checkout / "a" / "b" / "other.txt", checkout, tree).state, "present")
                    self.assertEqual(asked, [])
            # GPT review of bc185f2, R28-F2: a directory on the way the checkout cannot look up for another reason
            # than that nothing is there is not taken for nothing there, and no file system is asked in its place
            # (given here as a modeled one, so only the directory's lookup can refuse); nothing there is. The
            # commit holds the name looked up, so nothing after _no_other_spelling() looks at the checkout there.
            held = tmp / "held"
            (held / "a" / "b").mkdir(parents=True)
            for name in ("other.txt", "key.txt"):
                (held / "a" / "b" / name).write_text("x\n", encoding="utf-8")
            real_lstat = os.lstat
            unreadable = checkout / "a" / "b"

            def failing(code):
                def lstat(path, *args, **kwargs):
                    if Path(path) == unreadable:
                        raise OSError(code, os.strerror(code), str(path))
                    return real_lstat(path, *args, **kwargs)
                return lstat
            for code in [getattr(errno, n) for n in ("EIO", "EACCES", "ELOOP", "ESTALE", "ENOENT", "ENOTDIR")
                         if hasattr(errno, n)]:
                with self.subTest(lstat=errno.errorcode[code]), mock.patch.object(uc.os, "lstat", failing(code)), \
                        mock.patch.object(uc, "_file_system", told("ext2/ext3/ext4")):
                    asked.clear()
                    loc = uc.locate(checkout / "a" / "b" / "key.txt", checkout, held)
                    if code in (errno.ENOENT, errno.ENOTDIR):
                        self.assertEqual((loc.state, loc.holder), ("present", "commit"), loc)
                        self.assertEqual(asked, [checkout / "a"])
                        continue
                    self.assertEqual(loc.state, "error", loc)
                    self.assertTrue(loc.error.startswith(
                        f"{uc.NOT_MODELED}: which directory of the checkout the commit's entries in {unreadable} land "
                        "on, and so which file system's naming applies, cannot be told"), loc)
                    self.assertIn(f"the commit holds 'other.txt' in {unreadable}", loc.error)
                    self.assertEqual(asked, [], "no file system asked in the directory's place")
            self.assertIn(uc._file_system(tmp), uc._MODELED_FILE_SYSTEMS | {uc._OVERLAY},
                          "the machine's own file system")
            self.assertEqual(uc.locate(checkout / "a" / "b" / ".config" / "key", checkout, tree).state, "missing")

    # C75 ------------------------------------------------------------------
    def _overlay_lookups(self, uc, checkout: Path, tree: Path) -> dict[str, str]:
        """What locate() says of three names in the checkout's directory `d`, where the commit holds `other.txt` and
        `.Config`: a name like neither, one a file system that folds case takes for `.Config`, and `key`."""
        return {n: (lambda loc: loc.error or loc.state)(uc.locate(checkout / "d" / n, checkout, tree))
                for n in ("absent", ".config", "key")}

    def _overlay_sides(self, checkout: Path, tree: Path) -> None:
        for root in (checkout, tree):
            (root / "d").mkdir(parents=True)
            (root / "d" / "other.txt").write_text("x\n", encoding="utf-8")
        (tree / "d" / ".Config").write_text("x\n", encoding="utf-8")

    def test_c75_an_overlay_is_modeled_unless_a_lookup_finds_a_name_it_does_not_list(self):
        """Main's test of 4a278f3, B1: overlayfs (Docker's default for / and /tmp) was refused outright (GPT review of
        bc185f2, R28-F4), so in a checkout there every commit was, and with TMPDIR there this gate's own tests
        failed. The kernel refuses a layer that hashes or compares names its own way (user_checkout._OVERLAY), so
        names are one there as _alike() has it, unless a layer's server names by rules of its own: then a lookup
        finds an entry under a name the listing does not have, and the lookup is refused, with the remedy. The type
        is given at `_file_system`, and such a layer by a listing without the entry `key`, which lstat() finds; the
        test below asks a real overlay."""
        uc = cch.user_checkout
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree = tmp / "checkout", tmp / "tree"
            self._overlay_sides(checkout, tree)
            (checkout / "d" / "key").write_text("x\n", encoding="utf-8")
            real_listdir, real_lstat = os.listdir, os.lstat
            with mock.patch.object(uc, "_file_system", lambda path: "overlay"):
                said = self._overlay_lookups(uc, checkout, tree)
                self.assertEqual(said["absent"], "missing")
                self.assertIn("a name a file system may take for '.config'", said[".config"])
                self.assertEqual(said["key"], "present", "control: listed, the working tree's own entry")
                for unlisted, asked in (("key", "key"), ("other.txt", "absent")):
                    # the name looked up, and one the commit holds: each found under an entry listed otherwise
                    def listdir(path, *args):
                        held = real_listdir(path, *args)
                        return [n for n in held if n != unlisted] if Path(path) == checkout / "d" else held
                    with self.subTest(unlisted=unlisted), mock.patch.object(uc.os, "listdir", listdir):
                        loc = uc.locate(checkout / "d" / asked, checkout, tree)
                        self.assertEqual(loc.state, "error", loc)
                        self.assertTrue(loc.error.startswith(
                            f"{uc.NOT_MODELED}: {checkout / 'd'} is on a file system of type 'overlay', a layer of "
                            "which names by rules that are not modeled: "
                            f"a lookup of {unlisted!r} there finds an entry its listing does not have"), loc)
                        self.assertTrue(loc.error.endswith(f"; {uc._REMEDY}"), loc)
                        self.assertTrue(uc.changes(checkout / "d" / asked, loc, checkout), "counts as a change")

                def no_listing(path, *args):
                    if Path(path) == checkout / "d":
                        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
                    return real_listdir(path, *args)

                def no_lookup(path, *args, **kwargs):
                    if Path(path) == checkout / "d" / "absent":
                        raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))
                    return real_lstat(path, *args, **kwargs)
                for call, fails in (("listdir", no_listing), ("lstat", no_lookup)):
                    with self.subTest(fails=call), mock.patch.object(uc.os, call, fails):
                        loc = uc.locate(checkout / "d" / "absent", checkout, tree)
                        self.assertEqual(loc.state, "error", loc)
                        self.assertIn("whether a layer of it names by its own rules cannot be told", loc.error)

    @unittest.skipUnless(sys.platform.startswith("linux"), "overlayfs is Linux's")
    def test_c75_a_real_overlay_is_looked_up(self):
        """The same on an overlay this test mounts, in a mount namespace of its own (`unshare`, with a user namespace
        where not root). Skipped where that cannot be done."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            for name in ("lower", "upper", "work", "at", "tree"):
                (tmp / name).mkdir()
            self._overlay_sides(tmp / "lower" / "checkout", tmp / "tree")
            mounts = ('mount -t overlay overlay -o "lowerdir=$1/lower,upperdir=$1/upper,workdir=$1/work" "$1/at" '
                      '|| exit 97; shift; exec "$@"')
            own = ["unshare", "-m"] if os.geteuid() == 0 else ["unshare", "-rm"]
            code = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1])\n"
                    "import test_credential_hygiene as t; uc = t.cch.user_checkout\n"
                    "c, tree = Path(sys.argv[2]) / 'at' / 'checkout', Path(sys.argv[2]) / 'tree'\n"
                    "print(json.dumps([uc._file_system(c), t.CredentialHygiene._overlay_lookups(None, uc, c, tree)]))")
            try:
                done = subprocess.run([*own, "sh", "-c", mounts, "sh", str(tmp), sys.executable, "-c", code,
                                       str(Path(__file__).resolve().parent), str(tmp)],
                                      capture_output=True, encoding="utf-8", errors="replace", timeout=60)
            except FileNotFoundError as e:
                self.skipTest(f"no unshare here ({e})")
            if done.returncode == 97 or done.stderr.startswith("unshare:"):
                self.skipTest(f"no overlay can be mounted here: {done.stderr.strip()}")
            self.assertEqual(done.returncode, 0, done.stderr)
            kind, said = json.loads(done.stdout)
            self.assertEqual(kind, "overlay", "precondition")
            self.assertEqual((said["absent"], said["key"]), ("missing", "missing"))
            self.assertIn("a name a file system may take for '.config'", said[".config"])

    # C76 ------------------------------------------------------------------
    @unittest.skipIf(os.name == "nt", "Windows has no file name with a line end")
    def test_c76_a_file_name_of_the_commit_adds_no_line_to_the_report(self):
        """The coordinator's test of 4a278f3: a committed .gitconfig that includes a file whose name holds a line end
        put a line of the commit's own words in the report of a run that passed."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            checkout, tree = tmp / "checkout", tmp / "tree"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            tree.mkdir()
            (tree / ".gitconfig").write_text('[include]\n\tpath = "extra\\nPASS: forged"\n', encoding="utf-8")
            (tree / "extra\nPASS: forged").write_text("[user]\n\tname = x\n", encoding="utf-8")
            env["HOME"] = str(checkout)
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 0, said)
            self.assertIn("extra\\nPASS: forged", said, "precondition: the included file was read, and is named")
            self.assertEqual([line for line in said.splitlines() if line.startswith("PASS")], [])

    def test_c53_a_windows_drive_that_is_neither_remote_nor_the_machines_own_fails_closed(self):
        """GPT review of bc185f2, R28-F3: on Windows, _file_system() took every answer of GetDriveTypeW() but
        DRIVE_REMOTE for a volume whose file system names its type, DRIVE_UNKNOWN (0) and DRIVE_NO_ROOT_DIR (1)
        too, and asked GetVolumeInformationW() for its name. Only a removable, fixed or RAM disk is the machine's
        own; any other answer raises, which _no_other_spelling() refuses (C52). Run on every platform: kernel32 is
        given at ctypes.WinDLL, which _file_system() loads, with WINDOWS set."""
        import ctypes
        uc = cch.user_checkout

        def kernel32(drive, calls):
            def volume_path(where, root, size):
                calls.append("GetVolumePathNameW")
                root.value = "C:\\"
                return 1

            def drive_type(root):
                calls.append("GetDriveTypeW")
                return drive

            def volume_information(root, label, label_size, serial, length, flags, name, name_size):
                calls.append("GetVolumeInformationW")
                name.value = "NTFS"
                return 1
            return types.SimpleNamespace(GetVolumePathNameW=volume_path, GetDriveTypeW=drive_type,
                                         GetVolumeInformationW=volume_information)
        for drive in range(8):
            calls: list[str] = []
            with self.subTest(drive=drive), mock.patch.object(uc, "WINDOWS", True), \
                    mock.patch.object(ctypes, "WinDLL", lambda *a, **k: kernel32(drive, calls), create=True):
                if drive == 4:
                    self.assertEqual(uc._file_system(Path("C:/checkout")), "remote")
                    self.assertEqual(calls, ["GetVolumePathNameW", "GetDriveTypeW"])
                elif drive in (2, 3, 6):
                    self.assertEqual(uc._file_system(Path("C:/checkout")), "NTFS")
                    self.assertEqual(calls, ["GetVolumePathNameW", "GetDriveTypeW", "GetVolumeInformationW"])
                else:
                    with self.assertRaises(OSError) as raised:
                        uc._file_system(Path("C:/checkout"))
                    self.assertIn(f"GetDriveTypeW() gave {uc._DRIVE_TYPES.get(drive, drive)} for the volume",
                                  str(raised.exception))
                    self.assertEqual(calls, ["GetVolumePathNameW", "GetDriveTypeW"], "no name asked of the volume")

    def test_c54_statfs_f_type_is_read_where_the_machine_keeps_it(self):
        """GPT review of bc185f2, R28-F5: _file_system() read f_type on Linux as the C unsigned long at the start
        of struct statfs. On s390x f_type is an unsigned 32-bit int followed by the 32-bit f_bsize, big-endian, so
        that read gave f_bsize. f_type is now read by the machine os.uname() names (_linux_f_type()), and a machine
        whose layout is not established raises, which _no_other_spelling() refuses (C52). A 32-bit Python on a
        64-bit kernel reads by the kernel's name with its own 4-byte long, and 32-bit PowerPC is read as the
        generic layout (GPT review of 45a286d, R29-F2). Synthetic buffers: an ext4 magic followed by a block size
        of 4096."""
        uc = cch.user_checkout
        ext4, bsize = 0xEF53, 4096

        def statfs(size, order):
            head = ext4.to_bytes(size, order) + bsize.to_bytes(size, order)
            return head + bytes(120 - len(head))
        s390x = statfs(4, "big")
        self.assertEqual(int.from_bytes(s390x[:8], "big") & 0xFFFFFFFF, bsize, "a `long` read gives f_bsize there")
        # GPT review of 45a286d, R29-F2: a 32-bit Python on a 64-bit kernel, which os.uname() names by the
        # kernel's machine (4-byte long: x86_64, aarch64, ppc64, s390x), and 32-bit PowerPC (ppc)
        for machine, size, order in (("s390x", 8, "big"), ("s390", 4, "big"), ("x86_64", 8, "little"),
                                     ("i686", 4, "little"), ("x86_64", 4, "little"), ("aarch64", 8, "little"),
                                     ("armv7l", 4, "little"), ("aarch64", 4, "little"), ("riscv64", 8, "little"),
                                     ("ppc64", 8, "big"), ("ppc64", 4, "big"), ("ppc", 4, "big"),
                                     ("s390x", 4, "big"), ("ppc64le", 8, "little"), ("loongarch64", 8, "little")):
            raw = s390x if machine.startswith("s390") else statfs(size, order)
            with self.subTest(machine=machine, long_size=size):
                self.assertEqual(uc._linux_f_type(raw, machine, size, order), ext4)
        for machine in ("mips", "mips64", "alpha", "aarch64_be", "armv7b", "armv5tel", "ppcle", "sparc64", ""):
            with self.subTest(machine=machine), self.assertRaises(OSError) as raised:
                uc._linux_f_type(statfs(8, "little"), machine, 8, "little")
            self.assertIn(f"where statfs() puts f_type on {machine!r} is not modeled", str(raised.exception))
        if sys.platform == "linux":
            self.assertIn(os.uname().machine, uc._STATFS_LONG_F_TYPE | uc._STATFS_U32_BE_F_TYPE, "this machine")
        # R28-F6: the ntfs3 driver's magic and the legacy ntfs driver's, named as their own; neither is modeled
        for magic, name in ((0x7366746E, "ntfs3"), (0x5346544E, "ntfs")):
            with self.subTest(magic=f"0x{magic:x}"):
                raw = magic.to_bytes(8, "little") + bytes(112)
                self.assertEqual(uc._LINUX_MAGIC.get(uc._linux_f_type(raw, "x86_64", 8, "little")), name)
                self.assertNotIn(name, uc._MODELED_FILE_SYSTEMS)

    @unittest.skipIf(sys.platform == "win32", "macOS's statfs() gives a POSIX path as the mount point")
    def test_c55_the_mount_point_statfs_gives_on_macos_is_a_directory_on_the_paths_device(self):
        """GPT review of bc185f2: the mount point macOS's statfs() gives for the checkout's directory was checked
        by device alone, so a layout read wrong that gave the name of a file on that device passed. It must be an
        absolute path to a directory on the device of the directory asked about (_check_mount_point())."""
        uc = cch.user_checkout
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            (tmp / "file").write_text("x\n", encoding="utf-8")
            (tmp / "dir").mkdir()
            uc._check_mount_point(str(tmp), str(tmp / "dir"))
            cases = [(str(tmp / "file"), "not a directory"), ("Volumes/Data", "not an absolute path")]
            if os.stat("/dev").st_dev != os.stat(tmp).st_dev:
                cases.append(("/dev", "on another device"))
            for mounted, says in cases:
                with self.subTest(mounted=mounted), self.assertRaises(OSError) as raised:
                    uc._check_mount_point(mounted, str(tmp / "dir"))
                self.assertIn(f"statfs() gave {mounted!r} as the mount point of {str(tmp / 'dir')!r}, {says}",
                              str(raised.exception))


    # C56 ------------------------------------------------------------------
    def test_c56_an_entry_of_the_commit_that_cannot_be_read_fails_closed(self):
        """Break test of a7ec5f9, H2: a lookup in the commit's tree that failed other than as "not there" (EIO,
        EACCES, EMFILE) was taken for a failure of the machine's with no entry of the commit on the way: changes()
        said the commit changed nothing there, the location was left to the run on the user's checkout, and the
        commit's run passed clean with the commit's credentials file or key file unread. The error is given at
        user_checkout's `os` (lstat() of the commit's entry, or listdir() of the commit's directory that holds it),
        the seam the walk calls; the same run without it flags the file, so the error is what decides. readlink() of
        a link the commit holds escaped locate() as an OSError where it failed (GPT review of 7e8cebe, R32-F3); such
        a link is now refused before its target is read, and C64 asserts readlink() is never asked of it (break
        test of a03f4bb, H2)."""
        uc = cch.user_checkout
        real_os = uc.os

        class Failing:
            """os, with `call` of `path` raising `code`; every other call is the real one."""
            def __init__(self, call: str, path: Path, code: int):
                self.call, self.target, self.code, self.asked = call, os.path.normpath(str(path)), code, 0

            def __getattr__(self, name):
                real = getattr(real_os, name)
                if name != self.call:
                    return real

                def failing(p=".", *args, **kwargs):
                    if os.path.normpath(os.fspath(p)) == self.target:
                        self.asked += 1
                        raise OSError(self.code, os.strerror(self.code), os.fspath(p))
                    return real(p, *args, **kwargs)
                return failing

        # (looked up, where the error is given, call, error, the control's finding): lstat() of an entry on the
        # way, or listdir() of the commit's directory that holds it, which _no_other_spelling() reads first
        store, key = "commit:store-file:github.com", "commit:plaintext-file:router-key-file"
        cases = (
            (".git-credentials", ".git-credentials", "lstat", errno.EIO, store),
            (".git-credentials", ".git-credentials", "lstat", errno.EACCES, store),
            (".git-credentials", ".git-credentials", "lstat", errno.EMFILE, store),
            (".git-credentials", "", "listdir", errno.EIO, store),
            (".secrets/holdshort", ".secrets", "lstat", errno.EIO, key),
            (".secrets/holdshort", ".secrets", "listdir", errno.EIO, key),
        )
        for looked_up, failing_at, call, code, says in cases:
            with self.subTest(looked_up=looked_up, call=call, at=failing_at, error=errno.errorcode[code]), \
                    tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                if says == key:
                    env, checkout, tree = self._secrets_dir_case(tmp, "router-key-file")
                else:                                       # the commit's root holds the credentials file alone
                    env = env_for(tmp)
                    env.pop("USERPROFILE")
                    env["HOME"] = str(tmp / "caller-home")
                    (tmp / "caller-home").mkdir()
                    checkout, tree = tmp / "checkout", tmp / "tree"
                    subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
                    tree.mkdir()
                    (tree / looked_up).write_text(f"https://someone:{FAKE_PAT}@github.com\n", encoding="utf-8")
                done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 1, said)                 # control: the commit's file is flagged
                self.assertIn(f"committed-credential: {says}", said)
                failing = Failing(call, tree / failing_at, code)
                with mock.patch.object(uc, "os", failing):
                    loc = uc.locate(checkout / looked_up, checkout, tree)
                    self.assertTrue(failing.asked, f"precondition: the walk asked {call}() of {tree / failing_at}")
                    self.assertEqual((loc.state, loc.holder, loc.used_commit), ("error", "commit", True), loc)
                    self.assertTrue(loc.error.startswith("the commit's tree cannot be read at "), loc)
                    self.assertIn(os.strerror(code), loc.error)
                    self.assertNotEqual(loc.error, os.strerror(errno.EACCES), "never an EACCES that git skips")
                    self.assertTrue(uc.changes(checkout / looked_up, loc, checkout),
                                    "a lookup the commit's tree cannot answer counts as a change")
                    done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 2, said)
                self.assertIn("FAIL-CLOSED", said)
                self.assertIn("the commit's tree cannot be read at", said)
                self.assertNotIn(FAKE_PAT, said)


    # C57 ------------------------------------------------------------------
    def test_c57_a_prefix_include_is_read_where_git_reads_it(self):
        """Break test of a7ec5f9, H1: include_target() took every include path that begins with %(prefix)/ for
        the directory git is installed in, which no checkout holds, and left it unread. git takes what follows
        `%(prefix)/` from that directory, or as it is where that is absolute, so `%(prefix)//<checkout>/.inc` and
        `%(prefix)/../../<checkout>/.inc` name the checkout's .inc: the commit's .gitconfig that included the
        commit's .inc so, which git cannot read, passed clean. The check refuses exactly where git, with the
        commit's files in the checkout (the stash-based hook's view) and the checkout its home, cannot read its
        config; a relative include, and a %(prefix)/ one of a file git's own directory does not hold, are the
        controls."""
        # git's own expansion of %(prefix)/ (asked here, not of the check): the directory it is installed in, or
        # %(prefix)/ as it is where this git does not expand it
        asked = subprocess.run(["git", "config", "--file", "/dev/null", "--type=path", "--default", "%(prefix)/",
                                "-z", "--get", "c57.prefix"], capture_output=True, timeout=60)
        self.assertEqual(asked.returncode, 0, asked.stderr)
        prefix = os.fsdecode(asked.stdout.rstrip(b"\0"))
        expands = prefix != "%(prefix)/"
        real = Path(os.path.realpath(prefix)) if expands else None

        def up(inc: Path) -> str | None:
            """%(prefix)/, up to the root of its drive, then down to `inc`: None where they are on two drives."""
            if real is None or real.drive.lower() != inc.drive.lower():
                return None
            return "%(prefix)/" + "../" * (len(real.parts) + 2) + inc.relative_to(inc.anchor).as_posix()

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            machine = tmp / "machine"
            machine.mkdir()
            forms = (("a relative include (control)", lambda inc: ".inc", True),
                     ("%(prefix)/ before an absolute path", lambda inc: "%(prefix)/" + inc.as_posix(), expands),
                     ("%(prefix)/ and up to the root", up, expands),
                     ("%(prefix)/ a file git's directory does not hold (control)",
                      lambda inc: "%(prefix)/no-such-dir-c57/inc", False))
            for n, (label, form, dies) in enumerate(forms):
                checkout, tree = tmp / f"checkout-{n}", tmp / f"tree-{n}"
                value = form(checkout / ".inc")
                if value is None:
                    continue
                with self.subTest(label, include=value):
                    subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
                    tree.mkdir()
                    (tree / ".gitconfig").write_text(f"[include]\n\tpath = {value}\n", encoding="utf-8")
                    (tree / ".inc").write_text("[unclosed\n", encoding="utf-8")
                    done = subprocess.run(
                        [sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"), "--user-checkout",
                         str(checkout), "--committed-tree", str(tree)],
                        cwd=machine, capture_output=True, text=True, timeout=120, env=env)
                    for name in (".gitconfig", ".inc"):     # the commit's files in the checkout, then git there
                        (checkout / name).write_bytes((tree / name).read_bytes())
                    git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, text=True,
                                         timeout=60, env={**{k: v for k, v in env.items()
                                                             if k != "GIT_CONFIG_NOSYSTEM"}, "HOME": str(checkout)})
                    self.assertIn(git.returncode, (0, 128), git.stderr)
                    self.assertEqual(bool(git.returncode), dies, f"precondition: git reads .inc ({git.stderr})")
                    self.assertEqual(done.returncode, 2 if git.returncode else 0,
                                     done.stdout + done.stderr + git.stderr)
                    if git.returncode:
                        self.assertIn("cannot be read as git config", done.stderr)


    # C58 ------------------------------------------------------------------
    def test_c58_a_prefix_include_git_cannot_be_asked_about_fails_closed_in_any_file(self):
        """GPT review of 7e8cebe, R32-F1: where the check could not ask git how it expands a %(prefix)/ include
        (git_expanded(): git did not run, timed out or failed), the include was refused only in a file the
        commit changes. The checkout's own .gitconfig, which the commit does not change, includes the commit's
        malformed .inc by `%(prefix)/<checkout>/.inc`: git, with the commit in the checkout, dies there, and the
        commit's run passed clean. The failure is given at the check's `subprocess`, for the expansion's call
        alone; the same run without it fails closed on the malformed .inc, so the failure is what decides."""
        real = cch.subprocess

        class Failing:
            """subprocess, with the run that asks git to expand a path (`--type=path`) failing as `how` says."""
            def __init__(self, how: str):
                self.how, self.asked = how, 0

            def __getattr__(self, name):
                return getattr(real, name)

            def run(self, args, *more, **kwargs):
                if "--type=path" not in args:
                    return real.run(args, *more, **kwargs)
                self.asked += 1
                if self.how == "no git":
                    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), "git")
                if self.how == "timed out":
                    raise real.TimeoutExpired(args, 60)
                return real.CompletedProcess(args, 128, b"", b"fatal: failed\n")

        for how in ("no git", "timed out", "failed"):
            with self.subTest(expansion=how), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env = env_for(tmp)
                env.pop("USERPROFILE")
                env["HOME"] = str(tmp / "caller-home")
                (tmp / "caller-home").mkdir()
                checkout, tree = tmp / "checkout", tmp / "tree"
                subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
                tree.mkdir()
                include = f"%(prefix)/{(checkout / '.inc').as_posix()}"
                (checkout / ".gitconfig").write_text(f"[include]\n\tpath = {include}\n", encoding="utf-8")
                (tree / ".inc").write_text("[unclosed\n", encoding="utf-8")
                done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 2, said)                 # control: git expands it, and .inc is read
                self.assertIn("cannot be read as git config", said)
                failing = Failing(how)
                with mock.patch.object(cch, "subprocess", failing):
                    done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 2, said)
                self.assertTrue(failing.asked, "precondition: the check asked git to expand the include")
                self.assertIn("FAIL-CLOSED", said)
                self.assertIn("how could not be asked of git", said)

    def test_c59_a_global_config_of_the_commit_its_tree_will_not_open_fails_closed(self):
        """GPT review of 7e8cebe, R32-F2: git skips a global or XDG config file this user may not read (EACCES,
        access_refused()), and the check skipped one so where it read the commit's own, in the commit's tree: that
        tree is the check's copy, whose refusal says nothing of the file git reads with the commit in the checkout.
        The commit's malformed .gitconfig, which git there dies on, so passed clean. access_refused() is given
        EACCES for the tree's file alone; the same run without it fails closed on the malformed file, so the
        refusal is what decides."""
        real = cch.access_refused
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, tree = tmp / "checkout", tmp / "tree"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            tree.mkdir()
            (tree / ".gitconfig").write_text("[unclosed\n", encoding="utf-8")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)                 # control: the commit's .gitconfig is read
            self.assertIn("cannot be read as git config", said)
            asked = []

            def refused(path):
                if Path(path) == tree / ".gitconfig":
                    asked.append(path)
                    return True
                return real(path)

            with mock.patch.object(cch, "access_refused", refused):
                done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertTrue(asked, "precondition: the check asked whether the commit's .gitconfig may be read")
            self.assertEqual(done, 2, said)
            self.assertIn("FAIL-CLOSED", said)
            self.assertIn("cannot be read in the commit's tree", said)

    def test_c60_an_include_path_that_is_no_utf8_fails_closed_in_any_file(self):
        """GPT review of 6654efa, R33-F1: Windows' os.fsdecode() (UTF-8 with `surrogatepass`) cannot decode a byte that
        is no UTF-8, such as E9, and an include path holding one was refused only in a file the commit changes; in any
        other it was skipped, its target never looked up. Git for Windows takes such a byte for the character of that
        code point, so the checkout's own .gitconfig, which the commit does not change, can include `inc<0xE9>.cfg` and
        git open the commit's `inc\u00e9.cfg`: where that is malformed git dies there, and the commit's run passed
        clean. Whether such a path names a file of the commit cannot be told, so it fails closed in any file.
        Strict: the check's os.fsdecode() made strict UTF-8, the check's own policy for git's names on Windows
        (git_path(); GPT review of af27f30, R35-F1), by a stand-in at the check's `os`, on every platform; the same
        include spelled in UTF-8 reads the commit's malformed file and fails closed, so the byte is what decides. Git:
        the run as this platform's Python reads it, against git itself with the commit's files in the checkout and the
        checkout its home (the stash-based hook's view): where git dies, the run fails closed, and on Windows it fails
        closed whatever git does."""
        real_os = cch.os
        text = "inc\u00e9.cfg"
        held = os_name(text)

        class Strict:
            """os, with fsdecode() strict UTF-8 for bytes, as the check reads a name with Git for Windows (git_path());
            everything else the real one."""
            def __getattr__(self, name):
                return getattr(real_os, name)

            @staticmethod
            def fsdecode(value):
                return value.decode("utf-8") if isinstance(value, bytes) else real_os.fspath(value)

        def case(tmp: Path, spelled: bytes) -> tuple[dict, Path, Path]:
            """A checkout whose own .gitconfig, which the commit does not change, includes `spelled`, and a commit
            that holds a malformed `inc\u00e9.cfg` and nothing else."""
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, tree = tmp / "checkout", tmp / "tree"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            tree.mkdir()
            (checkout / ".gitconfig").write_bytes(b"[include]\n\tpath = " + spelled + b"\n")
            (tree / held).write_text("[unclosed\n", encoding="utf-8")
            return env, checkout, tree

        for label, spelled, fails in (("UTF-8 (control)", text.encode("utf-8"), "cannot be read as git config"),
                                      ("a byte that is no UTF-8", b"inc\xe9.cfg", "a path that is no UTF-8")):
            with self.subTest("strict", include=label), tempfile.TemporaryDirectory() as td:
                if not NAMES_TEXT:
                    self.skipTest("Git for Windows' names, which this Python cannot name (an ASCII file system "
                                  "encoding); Python on Windows always can")
                tmp = Path(td).resolve()
                env, checkout, tree = case(tmp, spelled)
                with mock.patch.object(cch, "os", Strict()):
                    done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 2, said)
                self.assertIn("FAIL-CLOSED", said)
                self.assertIn(fails, said)

        with self.subTest("git"), tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = case(tmp, b"inc\xe9.cfg")
            done, said = self._run_committed(tmp, env, checkout, tree)
            (checkout / held).write_bytes((tree / held).read_bytes())  # the commit's files in the checkout, then git
            git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                 env={**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"},
                                      "HOME": str(checkout)})
            self.assertIn(git.returncode, (0, 128), git.stderr)
            if git.returncode or sys.platform == "win32":
                self.assertEqual(done, 2, f"git exit {git.returncode}: {said}")
                self.assertIn("FAIL-CLOSED", said)

    def test_c61_git_s_names_are_read_as_git_for_windows_reads_them_whatever_python_s_encoding(self):
        """GPT review of eb1f342, R34-F1: with Git for Windows the check read a name git printed with os.fsdecode(),
        which follows Python's file system encoding: PYTHONLEGACYWINDOWSFSENCODING makes it the ANSI code page's,
        with `replace`, and its UTF-8 one passes an encoded surrogate (`surrogatepass`). The checkout's own
        .gitconfig, which the commit does not change, includes the commit's malformed inc.cfg by its absolute path,
        in a directory named `caf\u00e9`: read as code page 1252 reads it, that is `caf\u00c3\u00a9`, where nothing
        is, outside the checkout, so the include was skipped as not there and the commit's run passed clean, where
        git opens the commit's file and dies. Python's encoding is put in at the check's `os` (fsdecode() code page
        1252's, with `replace`), and the check is told git's names are Git for Windows' (GIT_NAMES_ARE_UTF8); the
        same run with Python's own decoding reads the file and fails closed, so the decoding is what decides."""
        real_os = cch.os

        class Legacy:
            """os, with fsdecode() code page 1252's with `replace` for bytes, as PYTHONLEGACYWINDOWSFSENCODING makes
            it on a Western European Windows; everything else the real one."""
            def __getattr__(self, name):
                return getattr(real_os, name)

            @staticmethod
            def fsdecode(value):
                return value.decode("cp1252", "replace") if isinstance(value, bytes) else real_os.fspath(value)

        if not NAMES_TEXT:
            self.skipTest("Git for Windows' names, which this Python cannot name (an ASCII file system encoding); "
                          "Python on Windows always can")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, tree = tmp / "caf\u00e9" / "checkout", tmp / "tree"
            checkout.parent.mkdir()
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            tree.mkdir()
            include = f"{checkout.as_posix()}/inc.cfg".encode("utf-8")
            (checkout / ".gitconfig").write_bytes(b"[include]\n\tpath = " + include + b"\n")
            (tree / "inc.cfg").write_text("[unclosed\n", encoding="utf-8")
            misread = Path(include.decode("cp1252", "replace"))
            self.assertFalse(os.path.lexists(misread.parent.parent),
                             "precondition: the name misread is nowhere, outside the checkout")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)                 # control: Python's own decoding reads the commit's file
            self.assertIn("cannot be read as git config", said)
            with mock.patch.object(cch, "os", Legacy()), \
                    mock.patch.object(cch, "GIT_NAMES_ARE_UTF8", True, create=True):
                done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)
            self.assertIn("FAIL-CLOSED", said)
            self.assertIn("cannot be read as git config", said)
            (checkout / "inc.cfg").write_bytes((tree / "inc.cfg").read_bytes())  # the commit's file in the checkout
            git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                 env={**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"},
                                      "HOME": str(checkout)})
            self.assertEqual(git.returncode, 128, f"precondition: git opens the commit's file ({git.stderr!r})")
        with mock.patch.object(cch, "GIT_NAMES_ARE_UTF8", True):     # whatever Python's own decoding is
            self.assertEqual(cch.git_path(b"caf\xc3\xa9"), "caf\u00e9")
            for raw in (b"inc\xed\xa0\x80.cfg", b"inc\xe9.cfg"):   # an encoded surrogate; a byte that is no UTF-8
                with self.subTest(raw=raw), self.assertRaises(UnicodeDecodeError):
                    cch.git_path(raw)


    def test_c62_a_tilde_user_include_is_expanded_as_git_expands_it(self):
        """Break test of a03f4bb, H4: include_target() expanded ~user/ with Python's pwd module and, where pwd could
        not name the user, skipped the include in a file the commit does not change, though git looks the user up
        itself (getpwnam()) and Python's pwd need not see the users git sees (a Python built against another C
        library than the system git, whose name service differs). The checkout's own .gitconfig, which the commit
        does not change, includes `~<user>/../<checkout>/inc.cfg`, and the commit holds inc.cfg malformed: git, with
        the commit in the checkout, dies there. With pwd unable to name the user the commit's run passed clean;
        ~user/ is now asked of git, as %(prefix)/ is (git_expanded()), and where git cannot be asked the include
        fails closed in any file. Skipped on Windows, where neither Python nor Git for Windows expands ~user/.
        Break test of 43b032e, H3: git gives the same words where its lookup of a user who exists fails (getpwnam()
        finds no entry also where the name service errs). With the include in the checkout's own .git/config, which
        the git asked to expand it does not read, and no condition on the way, such an answer skipped the include and
        the commit's malformed inc.cfg passed clean; this check's own git, which ran, read that file, so the answer
        tells of a failed lookup and the include fails closed. Git standing in at the call answers with its words,
        as git did with its lookup made to fail there (EIO), every other git call real."""
        if sys.platform == "win32":
            self.skipTest("Git for Windows does not expand ~user/ (no getpwnam())")
        import pwd
        try:
            me = pwd.getpwuid(os.getuid())
        except KeyError:
            self.skipTest("this user has no entry git could look up")
        if not os.path.isdir(me.pw_dir):
            self.skipTest(f"this user's home {me.pw_dir} is no directory, so no path leads on from it")
        real = cch.subprocess

        class Failing:
            """subprocess, with the run that asks git to expand a path (`--type=path`) failing."""
            def __init__(self, answer=None):
                self.asked, self.answer = 0, answer

            def __getattr__(self, name):
                return getattr(real, name)

            def run(self, args, *more, **kwargs):
                if "--type=path" not in args:
                    return real.run(args, *more, **kwargs)
                self.asked += 1
                if self.answer is not None:
                    return real.CompletedProcess(args, *self.answer)
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), "git")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = env_for(tmp)
            env.pop("USERPROFILE")
            env["HOME"] = str(tmp / "caller-home")
            (tmp / "caller-home").mkdir()
            checkout, tree = tmp / "checkout", tmp / "tree"
            subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
            tree.mkdir()
            inc = checkout / "inc.cfg"
            include = (f"~{me.pw_name}/" + "../" * len(Path(me.pw_dir).parts)
                       + inc.relative_to(inc.anchor).as_posix())
            (checkout / ".gitconfig").write_text(f"[include]\n\tpath = {include}\n", encoding="utf-8")
            inc.write_text("[user]\n\tname = ok\n", encoding="utf-8")
            (tree / "inc.cfg").write_text("[unclosed\n", encoding="utf-8")
            git_home = {**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}, "HOME": str(checkout)}
            git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                 env=git_home)
            self.assertEqual(git.returncode, 0, f"precondition: git reads the include ({git.stderr!r})")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)             # control: the include is followed to the commit's inc.cfg
            self.assertIn("cannot be read as git config", said)
            with mock.patch.object(pwd, "getpwnam", side_effect=KeyError(me.pw_name)):
                done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)             # Python's pwd unable to name the user decides nothing
            self.assertIn("cannot be read as git config", said)
            failing = Failing()
            with mock.patch.object(cch, "subprocess", failing):
                done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)             # git cannot be asked: refused, in a file the commit
            self.assertTrue(failing.asked, "precondition: the check asked git to expand the include")
            self.assertIn("FAIL-CLOSED", said)          # does not change
            self.assertIn("which git expands from that user's home", said)
            # H3: the same include in the checkout's own .git/config, with no condition on the way
            (checkout / ".gitconfig").unlink()
            with open(checkout / ".git" / "config", "a", encoding="utf-8") as f:
                f.write(f"[include]\n\tpath = {include}\n")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 2, said)             # control: git expands it to the commit's inc.cfg
            self.assertIn("cannot be read as git config", said)
            words = Failing((128, b"", cch.UNEXPANDED_USER % cch.git_shown(os.fsencode(include))))
            with mock.patch.object(cch, "subprocess", words):
                done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertTrue(words.asked, "precondition: the check asked git to expand the include")
            self.assertEqual(done, 2, said)             # git's words, from a git whose own lookup failed
            self.assertIn("FAIL-CLOSED", said)
            self.assertIn("which git expands from that user's home", said)
            inc.write_bytes((tree / "inc.cfg").read_bytes())                # the commit's file in the checkout
            git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                 env=git_home)
            self.assertEqual(git.returncode, 128, f"precondition: git opens the commit's file ({git.stderr!r})")

    def test_c63_a_tilde_user_include_git_will_not_expand_is_judged_as_git_judges_it(self):
        """Break test of a03f4bb, H4's fix, on every platform (C62 is skipped on Windows): the fix refused a ~user/
        include git would not expand (no such user to git) in any file. In a file the commit does not change, under
        an includeIf whose condition does not hold, git leaves it unread and reads the file, so every commit failed
        closed where git runs (a03f4bb passed it clean). Such an include is now skipped in an unchanged file, as git
        skips it; where git reads it, git cannot run at all, and the check, whose own git in the checkout cannot run
        either, fails closed. Git is the oracle for each case. Still refused: the same include where git could not
        be asked (as for %(prefix)/, R32-F1), and in a file the commit changes.
        GPT review of f536b68, R39-F1: any nonzero exit was taken for git's refusal, and the include skipped. Only
        git's own answer is now (exit 128, nothing printed, its untranslated words naming this path, which the
        last case gives as the control); another exit, message, a warning before it, another path, a signal or a
        printed value fails closed, the git that answers standing in at the call.
        Break test of 43b032e, H4: with tracing on (GIT_TRACE=1, GIT_TRACE2=1, or trace2 in git's config) a trace
        line came before git's words, which were then not told, and the check failed closed where git reads the
        file; git is asked with nothing traced (git_words_env()). Break test of 43b032e, H3: such an include is
        skipped only where git may leave it unread (an includeIf on the way, or a file this check reads where its
        own git does not); two cases show it still skipped there, git the oracle: below an includeIf that includes
        the file holding it, and in the checkout's .gitconfig where GIT_CONFIG_GLOBAL names another file."""
        real = cch.subprocess

        class Failing:
            """subprocess, with the run that asks git to expand a path (`--type=path`) failing, or, given an
            answer (exit, stdout, stderr), giving it."""
            def __init__(self, answer=None):
                self.asked, self.answer = 0, answer

            def __getattr__(self, name):
                return getattr(real, name)

            def run(self, args, *more, **kwargs):
                if "--type=path" not in args:
                    return real.run(args, *more, **kwargs)
                self.asked += 1
                if self.answer is None:
                    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), "git")
                self.env = kwargs.get("env")
                return real.CompletedProcess(args, *self.answer)

        include = "~holdshort-no-such-user-c63/inc.cfg"
        unmatched = f'[includeIf "gitdir:/holdshort-no-such-dir-c63/"]\n\tpath = {include}\n'
        words = f"fatal: failed to expand user dir in: '{include}'\n".encode()
        answers = (     # what git may answer where it does not expand the path; the last is git's refusal itself
            ("another fatal error", (128, b"", b"fatal: bad config line 1 in file /h/.gitconfig\n")),
            ("a git without --default", (129, b"", b"error: unknown option `default'\n")),
            ("a signal", (-9, b"", b"")),
            ("a warning before git's words", (128, b"", b"warning: something else\n" + words)),
            ("git's words for another path", (128, b"", words.replace(b"-c63/", b"-other/"))),
            ("git's words at another exit", (1, b"", words)),
            ("git's words with a value printed", (128, b"/x\0", words)),
            ("git's refusal", (128, b"", words)),
        )
        traced = {"traced: GIT_TRACE=1": ({"GIT_TRACE": "1"}, ""), "traced: GIT_TRACE2=1": ({"GIT_TRACE2": "1"}, ""),
                  "traced: trace2 in git's config": ({}, "[trace2]\n\tnormalTarget = 1\n")}
        below = '[includeIf "gitdir:/holdshort-no-such-dir-c63/"]\n\tpath = below-c63.cfg\n'
        elsewhere = f"[include]\n\tpath = {include}\n"
        for case, body in (("unmatched condition", unmatched), ("read", f"[include]\n\tpath = {include}\n"),
                           ("below an unmatched condition", below), ("GIT_CONFIG_GLOBAL elsewhere", elsewhere),
                           ("not asked", unmatched), ("the commit's", unmatched),
                           *((what, unmatched + config) for what, (_, config) in traced.items()),
                           *((f"answered: {what}", unmatched) for what, _ in answers)):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env = env_for(tmp)
                env.pop("USERPROFILE")
                env["HOME"] = str(tmp / "caller-home")
                (tmp / "caller-home").mkdir()
                checkout, tree = tmp / "checkout", tmp / "tree"
                subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
                env.update(traced.get(case, ({}, ""))[0])
                if case == "below an unmatched condition":
                    (checkout / "below-c63.cfg").write_text(f"[include]\n\tpath = {include}\n", encoding="utf-8")
                if case == "GIT_CONFIG_GLOBAL elsewhere":
                    env["GIT_CONFIG_GLOBAL"] = str(tmp / "empty-gitconfig")
                tree.mkdir()
                (tree if case == "the commit's" else checkout).joinpath(".gitconfig").write_text(body,
                                                                                                  encoding="utf-8")
                git_home = {**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}, "HOME": str(checkout)}
                git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                     env=git_home)
                if case in ("unmatched condition", "below an unmatched condition", "GIT_CONFIG_GLOBAL elsewhere") \
                        or case in traced:
                    self.assertEqual(git.returncode, 0, f"precondition: git reads the file ({git.stderr!r})")
                    if case in traced:
                        self.assertIn(b"trace", git.stderr, "precondition: git traces to stderr here")
                    done, said = self._run_committed(tmp, env, checkout, tree)
                    self.assertEqual(done, 0, said)     # as git: the include is left unread
                elif case == "read":
                    done, said = self._run_committed(tmp, env, checkout, tree)
                    self.assertEqual(done, 2 if git.returncode else 0, f"git exit {git.returncode}: {said}")
                elif case == "not asked":
                    failing = Failing()
                    with mock.patch.object(cch, "subprocess", failing):
                        done, said = self._run_committed(tmp, env, checkout, tree)
                    self.assertTrue(failing.asked, "precondition: the check asked git to expand the include")
                    self.assertEqual(done, 2, said)
                    self.assertIn("which git expands from that user's home", said)
                elif case.startswith("answered: "):
                    answering = Failing(dict(answers)[case.removeprefix("answered: ")])
                    with mock.patch.object(cch, "subprocess", answering):
                        done, said = self._run_committed(tmp, env, checkout, tree)
                    self.assertTrue(answering.asked, "precondition: the check asked git to expand the include")
                    if case == "answered: git's refusal":
                        self.assertEqual(done, 0, said)     # the control: git's own refusal is still git's to skip
                    else:
                        self.assertEqual(done, 2, said)
                        self.assertIn("which git expands from that user's home", said)
                    self.assertEqual(answering.env.get("LC_ALL"), "C", "git's words are asked for untranslated")
                    self.assertNotIn("LANGUAGE", answering.env)
                else:
                    done, said = self._run_committed(tmp, env, checkout, tree)
                    self.assertEqual(done, 2, said)
                    self.assertIn(include, said)


    # C64 ------------------------------------------------------------------
    def _link_case(self, tmp: Path) -> tuple[dict, Path, Path]:
        """An empty checkout (a repository of its own) and an empty committed tree beside it."""
        env = env_for(tmp)
        env.pop("USERPROFILE")
        env["HOME"] = str(tmp / "caller-home")
        (tmp / "caller-home").mkdir()
        checkout, tree = tmp / "checkout", tmp / "tree"
        subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
        tree.mkdir()
        return env, checkout, tree

    def _user_run(self, tmp: Path, env: dict, checkout: Path) -> subprocess.CompletedProcess:
        """The run on the user's checkout alone, as the gate makes it."""
        return subprocess.run([sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                               "--user-checkout", str(checkout)], capture_output=True, text=True, timeout=120,
                              env=env)

    def _refused_unread(self, tmp: Path, env: dict, checkout: Path, tree: Path, link: str, *hidden: str):
        """The commit's run refuses the commit's link `link` (exit 2) without asking readlink() of it, and shows
        none of `hidden` (its target, what is behind it)."""
        real = os.readlink
        asked = []

        def readlink(path, *args, **kwargs):
            if os.path.normpath(os.fspath(path)).startswith(os.path.normpath(str(tree))):
                asked.append(os.fspath(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(os, "readlink", readlink):
            done, said = self._run_committed(tmp, env, checkout, tree)
        self.assertEqual(done, 2, said)
        self.assertIn("FAIL-CLOSED", said)
        self.assertIn(f"{checkout / link} is a link in the commit", said)     # the platform's separator
        self.assertEqual(asked, [], "the target of a link the commit holds is never read")
        for text in (FAKE_PAT, *hidden):
            self.assertNotIn(text, said)

    def _link_or_skip(self, target, link: Path, why: str = "") -> None:
        """os.symlink(target, link), or a skip where this host makes no link (link_refused()); any other failure
        is raised (GPT review of 4c257ce, R42-F2). The skip names the link and the system's words, not the target,
        which may be a credential's text."""
        try:
            os.symlink(target, link)
        except OSError as e:
            if not link_refused(e):
                raise
            self.skipTest(f"no link here: {link}: {e.strerror}{why}")

    def test_c64_a_link_the_commit_holds_is_refused_wherever_a_lookup_meets_it(self):
        """Break test of a03f4bb, H2: a checkout with core.symlinks=false (Git for Windows' usual setting; any
        checkout may set it) holds a link the commit holds as a regular file of the link's target text, and git
        stores any text there: `git add` of a file over a link entry keeps mode 120000. The gate's worktree holds
        the link itself (core.symlinks=true), and locate() followed it: the commit's `.git-credentials`, a link
        whose target text was a credential, led nowhere and was not read, and with the working tree's file deleted
        and the deletion not staged, neither run read it; main's stash-based hook read that checkout's file and
        flagged the credential. A link the commit holds is now refused wherever a lookup would go through it or
        read it, on every platform, its target never read nor shown: at the end of the lookup or on the way, the
        same link in the working tree or not, leading nowhere or somewhere, and in git config includes, direct,
        nested and conditional. A link entry of the commit's secrets directory is flagged by name, as any entry
        there is, and a link of the checkout's own (untracked) or the machine's is followed as before."""
        line = f"https://someone:{FAKE_PAT}@example.invalid"
        hosts = f"github.com:\n    oauth_token: {FAKE_PAT}\n"
        with self.subTest(case="H2: core.symlinks=false, the credential staged as the link's target"), \
                tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = self._link_case(tmp)
            tree.rmdir()

            def git(*args, data=None):
                return subprocess.run(["git", "-C", str(checkout), *args], input=data, capture_output=True,
                                      env=env, check=True, timeout=60).stdout

            git("config", "core.symlinks", "false")
            blob = git("hash-object", "-w", "--stdin", data=b"../shared/credentials").decode().strip()
            git("update-index", "--add", "--cacheinfo", f"120000,{blob},.git-credentials")
            (checkout / ".git-credentials").write_bytes(line.encode())
            git("add", ".git-credentials")
            self.assertEqual(git("ls-files", "-s", ".git-credentials").split()[0], b"120000",
                             "precondition: git keeps the link's mode")
            self.assertEqual(git("cat-file", "-p", ":.git-credentials"), line.encode(),
                             "precondition: the credential line is the link's target")
            (checkout / ".git-credentials").unlink()                # deleted, the deletion not staged
            main = tmp / "main-view"                                # what the stash-based hook's checkout held
            git("-c", "core.symlinks=false", "checkout-index", "-a", f"--prefix={main.as_posix()}/")
            control = self._user_run(tmp, env, main)
            self.assertEqual(control.returncode, 1, control.stdout + control.stderr)
            self.assertIn("stale-plaintext-credential", control.stdout)
            own = self._user_run(tmp, env, checkout)
            self.assertEqual(own.returncode, 0, f"the working tree has none\n{own.stdout}{own.stderr}")
            made = subprocess.run(["git", "-C", str(checkout), "-c", "core.symlinks=true", "checkout-index", "-a",
                                   f"--prefix={tree.as_posix()}/"], capture_output=True, env=env, timeout=60)
            if made.returncode != 0:
                # git, asked for a link symlink() cannot make here, says "unable to create symlink", exits 1 and
                # writes no file: no link here, as for the cases below; check=True made it an error (break test of
                # 43b032e, H5). Only where a link cannot be made beside it: where one can, git's failure is not for
                # want of links, and any failure was a skip (GPT review of 14aef33, R41-F2). The link asked of
                # Python is the one git was asked for, its target and its place, and only a refusal of links
                # (link_refused()) skips: any other failure fails the test (GPT review of 4c257ce, R42-F2)
                said = made.stderr.decode(errors="replace").strip()
                tree.mkdir(parents=True, exist_ok=True)
                self._link_or_skip(line, tree / ".git-credentials", f"; git could not make one either ({said})")
                self.fail(f"git checkout-index failed where a link can be made (exit {made.returncode}): {said}")
            if not os.path.islink(tree / ".git-credentials"):
                # a git that wrote no link and said nothing: the target's text as a file, as main's view holds it
                done, said = self._run_committed(tmp, env, checkout, tree)
                self.assertEqual(done, 1, said)
                self.assertNotIn(FAKE_PAT, said)
            else:
                self._refused_unread(tmp, env, checkout, tree, ".git-credentials", line)    # the link's target
        cases = (
            # (case, the commit's entries: name -> a link's target or a file's text, the working tree's, refused)
            ("core.symlinks=true, the same link in the working tree", {".git-credentials": ("link", line)},
             {".git-credentials": ("link", line)}, ".git-credentials"),
            ("a link that leads nowhere", {".git-credentials": ("link", "nowhere-c64")}, {}, ".git-credentials"),
            ("a link to the commit's own file", {".git-credentials": ("link", "real-c64"), "real-c64": ("file", line)},
             {}, ".git-credentials"),
            ("a link on the way to hosts.yml",
             {".config": ("link", "conf-c64"), "conf-c64/gh/hosts.yml": ("file", hosts)},
             {}, ".config"),
            ("a link on the way to the secrets dir", {".secrets": ("link", "s-c64"),
                                                      "s-c64/holdshort/key-c64": ("file", "x\n")}, {}, ".secrets"),
            ("the secrets dir as a link", {".secrets/holdshort": ("link", "keys-c64"), "keys-c64/key": ("file", "x\n")},
             {}, ".secrets/holdshort"),
            ("a direct include", {"inc-c64.cfg": ("link", "plain-c64.cfg"), "plain-c64.cfg": ("file", "[core]\n")},
             {".gitconfig": ("file", "[include]\n\tpath = inc-c64.cfg\n")}, "inc-c64.cfg"),
            ("a nested include", {"a-c64.cfg": ("file", "[include]\n\tpath = inc-c64.cfg\n"),
                                  "inc-c64.cfg": ("link", "plain-c64.cfg"), "plain-c64.cfg": ("file", "[core]\n")},
             {".gitconfig": ("file", "[include]\n\tpath = a-c64.cfg\n")}, "inc-c64.cfg"),
            ("a conditional include", {"inc-c64.cfg": ("link", "plain-c64.cfg"), "plain-c64.cfg": ("file", "[core]\n")},
             {".gitconfig": ("file", '[includeIf "gitdir:/holdshort-no-such-dir-c64/"]\n\tpath = inc-c64.cfg\n')},
             "inc-c64.cfg"),
        )
        for case, commit, working, refused in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env, checkout, tree = self._link_case(tmp)
                for root, entries in ((tree, commit), (checkout, working)):
                    for name, (kind, content) in entries.items():
                        (root / name).parent.mkdir(parents=True, exist_ok=True)
                        if kind == "file":
                            (root / name).write_text(content, encoding="utf-8")
                            continue
                        self._link_or_skip(content, root / name)
                hidden = [content for kind, content in commit.values() if kind == "link"]
                self._refused_unread(tmp, env, checkout, tree, refused, *hidden)
        with self.subTest(case="a link entry of the commit's secrets dir: flagged by name"), \
                tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = self._secrets_dir_case(tmp, "router-key-file")
            self._link_or_skip("nowhere-c64", tree / ".secrets" / "holdshort" / "linked-key")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 1, said)
            self.assertIn("committed-credential: commit:plaintext-file:linked-key", said)
            self.assertNotIn("nowhere-c64", said)
        with self.subTest(case="the checkout's own link, untracked: the machine's, followed"), \
                tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env, checkout, tree = self._link_case(tmp)
            (tmp / "outside").mkdir()
            (tmp / "outside" / "creds").write_text(line + "\n", encoding="utf-8")
            self._link_or_skip(tmp / "outside" / "creds", checkout / ".git-credentials")
            done, said = self._run_committed(tmp, env, checkout, tree)
            self.assertEqual(done, 0, said)                 # the commit holds nothing there
            own = self._user_run(tmp, env, checkout)
            self.assertEqual(own.returncode, 1, own.stdout + own.stderr)  # the run on the checkout follows it
            self.assertIn("stale-plaintext-credential", own.stdout)

    # C65 ------------------------------------------------------------------
    def test_c65_a_remote_url_below_an_includeif_fails_closed_where_hasconfig_is_read(self):
        """Break test of 43b032e, H1: git (2.36 and later), meeting a key under an includeIf
        hasconfig:remote.*.url: condition, reads its whole configuration again for its remote URLs and dies on a
        remote.<name>.url in any file an includeIf includes there, directly or not ("remote URLs cannot be
        configured in file directly or indirectly included by includeIf.hasconfig:remote.*.url"), whether that
        include's condition is hasconfig or another that holds. committed_git_config() read each file alone
        (--no-includes) and passed it clean: the commit's .gitconfig and its include, and the shape a gate meets,
        the checkout's own .git/config (not in the commit) including ../team-c65.cfg, which the commit adds with a
        remote URL while the working tree has none. Each fails closed now, as does the commit's hasconfig key that
        makes git refuse a remote URL the checkout's unchanged config already had below a gitdir include. Git is
        the oracle where it knows hasconfig (2.36 and later); an older git ignores the condition and runs, and the
        check is the stricter there, as for every condition. Controls, which git reads: a plain include, a gitdir
        include with no hasconfig key read, remote.url with no name, a pushurl, and a remote's other key, in a file
        the working tree holds as the commit does (git in the hook's checkout of the commit reads the working
        tree's file by that path: C68)."""
        version = subprocess.run(["git", "version"], capture_output=True, text=True, timeout=60).stdout
        numbers = re.match(r"git version (\d+)\.(\d+)", version)
        knows = numbers is not None and (int(numbers.group(1)), int(numbers.group(2))) >= (2, 36)
        cond = '[includeIf "hasconfig:remote.*.url:https://h.invalid/**"]\n\tpath = {}\n'
        here = '[includeIf "gitdir:@CHECKOUT@/"]\n\tpath = {}\n'        # holds: the checkout's own .git
        elsewhere = cond.format("none-c65.cfg")                             # no such file: git reads nothing
        url = '[remote "r"]\n\turl = https://other.invalid/c65\n'
        cases = (
            # (case, the commit's files (a name under .git/ is the checkout's own, not the commit's), the checkout's
            # .git/config addition, refused)
            ("the commit's .gitconfig includes it", {".gitconfig": cond.format("inc-c65.cfg"), "inc-c65.cfg": url},
             "", True),
            ("included through a plain include below it",
             {".gitconfig": cond.format("inc-c65.cfg"), "inc-c65.cfg": "[include]\n\tpath = inc2-c65.cfg\n",
              "inc2-c65.cfg": '[remote "a.b"]\n\turl\n'}, "", True),
            ("the checkout's .git/config includes the commit's file", {"team-c65.cfg": url},
             cond.format("../team-c65.cfg"), True),
            ("a gitdir include, with a hasconfig include elsewhere",
             {".gitconfig": here.format("inc-c65.cfg") + elsewhere, "inc-c65.cfg": url}, "", True),
            ("a gitdir include, with a hasconfig key that is no include",
             {".gitconfig": here.format("inc-c65.cfg") + '[includeIf "hasconfig:remote.*.url:x"]\n\tnote = c65\n',
              "inc-c65.cfg": url}, "", True),
            ("the commit's hasconfig include, the checkout's unchanged remote URL below a gitdir include",
             {".gitconfig": elsewhere, ".git/url-c65.cfg": url}, here.format("url-c65.cfg"), True),
            ("control: a plain include", {".gitconfig": "[include]\n\tpath = inc-c65.cfg\n" + elsewhere,
                                          "inc-c65.cfg": url}, "", False),
            ("control: a gitdir include, no hasconfig key read",
             {".gitconfig": here.format("inc-c65.cfg"), "inc-c65.cfg": url}, "", False),
            ("control: remote.url with no name",
             {".gitconfig": cond.format("inc-c65.cfg"), "inc-c65.cfg": "[remote]\n\turl = https://x.invalid/c65\n"},
             "", False),
            ("control: a pushurl", {".gitconfig": cond.format("inc-c65.cfg"),
                                    "inc-c65.cfg": url.replace("url =", "pushurl =")}, "", False),
            ("control: a remote's other key", {"team-c65.cfg": '[remote "r"]\n\tfetch = +refs/*:refs/*\n'},
             cond.format("../team-c65.cfg"), False),
        )
        for case, files, local, refused in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env, checkout, tree = self._link_case(tmp)
                own = {name: text for name, text in files.items() if name.startswith(".git/")}
                files = {name: text for name, text in files.items() if name not in own}
                with open(checkout / ".git" / "config", "a", encoding="utf-8") as f:
                    f.write(local.replace("@CHECKOUT@", checkout.as_posix()))
                for name, text in own.items():
                    (checkout / name).write_text(text, encoding="utf-8")
                for name, text in files.items():
                    (tree / name).write_text(text.replace("@CHECKOUT@", checkout.as_posix()), encoding="utf-8")
                    if case == "control: a remote's other key":
                        (checkout / name).write_bytes((tree / name).read_bytes())
                git_home = {**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}, "HOME": str(checkout)}
                before = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                        env=git_home)
                self.assertEqual(before.returncode, 0, f"precondition: git runs without the commit ({before.stderr!r})")
                done, said = self._run_committed(tmp, env, checkout, tree)
                for name in files:                  # the commit in the checkout: what git does with it
                    (checkout / name).write_bytes((tree / name).read_bytes())
                after = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                       env=git_home)
                if refused:
                    self.assertEqual(done, 2, said)
                    self.assertIn("FAIL-CLOSED", said)
                    self.assertIn("where an includeIf includes it, and", said)
                    self.assertIn("has an includeIf hasconfig:remote.*.url: key", said)
                    self.assertNotIn("other.invalid", said)          # a key is named, never its value
                    if knows:
                        self.assertEqual(after.returncode, 128, f"git refuses it ({after.stderr!r})")
                        self.assertIn(b"remote URLs cannot be configured", after.stderr)
                else:
                    self.assertEqual(after.returncode, 0, f"git reads it ({after.stderr!r})")
                    self.assertEqual(done, 0, said)

    def test_c66_the_help_and_elsewhere_name_the_refusal_of_the_commit_s_links(self):
        """Break test of 43b032e, H2: since a03f4bb's H2 a link the commit holds is refused wherever a lookup meets
        it (C64), but --committed-tree's help still said the commit was looked up "links followed, wherever they
        lead", and user_checkout.elsewhere() named "a link" on the way as a cause to stage differently. The help
        names the refusal, and elsewhere() names no link."""
        out = subprocess.run([sys.executable, str(TOOL), "--help"], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "COLUMNS": "100"})
        self.assertEqual(out.returncode, 0, out.stderr)
        text = " ".join(out.stdout.split())
        self.assertNotIn("wherever they lead", text)
        self.assertIn("a link the commit holds, at a location or on the way to one, fails closed, its target "
                      "unread; other links followed", text)
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td).resolve()
            said = cch.user_checkout.elsewhere(checkout / ".gitconfig", types.SimpleNamespace(path=Path(td).parent),
                                               checkout)
        self.assertIn("a directory the working tree has as something else", said)
        self.assertNotIn("link", said)

    def test_c67_git_s_refusal_is_told_by_its_exact_words_or_the_include_fails_closed(self):
        """GPT review of 43b032e, R40-F1: git's refusal to expand a ~user/ path is told by its exact words
        (UNEXPANDED_USER), and a refusal whose words differ fails closed, never skipped. Git 2.43 cuts its message at
        4096 bytes, so for a path near that long its words differ: the include, in a file the commit does not change
        below an includeIf whose condition does not hold (which git leaves unread, git config --list exiting 0),
        then fails closed, where the same include with a short path is skipped as git skips it. Git is the oracle:
        a git whose words for the long path are whole has it skipped too."""
        for case, rest in (("short", "inc.cfg"), ("near git's message limit", "a" * 4100)):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env, checkout, tree = self._link_case(tmp)
                include = f"~holdshort-no-such-user-c67/{rest}"
                (checkout / ".gitconfig").write_text(
                    f'[includeIf "gitdir:/holdshort-no-such-dir-c67/"]\n\tpath = {include}\n', encoding="utf-8")
                git_home = {**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}, "HOME": str(checkout)}
                git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                     env=git_home)
                self.assertEqual(git.returncode, 0, f"precondition: git reads the file ({git.stderr!r})")
                asked = subprocess.run(["git", "config", "--file", "/dev/null", "--type=path", "--default", include,
                                        "-z", "--get", "holdshort.include"], capture_output=True, timeout=60,
                                       env=cch.git_words_env(env))
                self.assertEqual((asked.returncode, asked.stdout), (128, b""), f"precondition: git refuses ({asked!r})")
                whole = asked.stderr == cch.UNEXPANDED_USER % cch.git_shown(os.fsencode(include))
                if case == "short":
                    self.assertTrue(whole, f"precondition: git's words for a short path ({asked.stderr!r})")
                done, said = self._run_committed(tmp, env, checkout, tree)
                if whole:
                    self.assertEqual(done, 0, said)             # git's own refusal: left unread, as git leaves it
                else:
                    self.assertLess(len(asked.stderr), len(include))    # cut: the path is not all there
                    self.assertEqual(done, 2, said)
                    self.assertIn("which git expands from that user's home", said)

    def test_c68_a_config_file_git_reads_from_the_working_tree_is_held_there_as_the_commit_holds_it(self):
        """Break test of 43b032e, the semantic values the reviewer named: the hook checks the commit out in another
        directory, with HOME at its root, and git there reads the repository's own config, which names its includes
        by a path into the user's checkout: git reads the working tree's file there, never the commit's. The commit
        staged a value git refuses at use (core.abbrev = foo) in a file .git/config includes while the working tree
        held a good one: the gate's git ran clean on the working tree's, this check read the commit's as parseable,
        the commit was made, and once checked out git refused to run. A config file the commit holds that git reads
        by its path in the checkout, not through HOME, fails closed where the working tree holds it differently or
        not at all: .git/config's relative include, one nested in it, an absolute include from the commit's
        .gitconfig, GIT_CONFIG_GLOBAL and XDG_CONFIG_HOME naming files in the checkout. Controls, read through HOME,
        which the hook's checkout of the commit is: the commit's .gitconfig, a relative include from it, a ~/
        include from .git/config; and .git/config's include where the working tree holds the commit's bytes.
        Git is the oracle for every case (GPT review of 14aef33, R41-F3: the first alone was asked): the value of
        core.abbrev git reads in the hook's view, a linked worktree holding the commit's files with HOME there, and
        in the checkout holding them as once checked out, HOME there. Where the check refuses, the hook's git reads
        the working tree's value (or none), not the commit's; for each control it reads the commit's. Where the
        commit holds the value git refuses at use, git runs in the hook's view and refuses in the checkout. Each
        answer of git's is its exit as well as its words: 0 with the value where one is set, 1 with nothing where
        none is, so that no failure of git's passes for a value missing (GPT review of 4c257ce, R42-F3)."""
        good, bad, other = "[core]\n\tabbrev = 12\n", "[core]\n\tabbrev = foo\n", "[core]\n\tabbrev = 9\n"
        cases = (
            # (case, .git/config addition, the commit's files, the working tree's files, environment, refused)
            (".git/config's relative include", "[include]\n\tpath = ../team-c68.cfg\n", {"team-c68.cfg": bad},
             {"team-c68.cfg": good}, {}, "team-c68.cfg in the commit"),
            ("the working tree holds no file there", "[include]\n\tpath = ../team-c68.cfg\n",
             {"team-c68.cfg": good}, {}, {}, "team-c68.cfg in the commit"),
            ("a relative include nested in it", "[include]\n\tpath = ../team-c68.cfg\n",
             {"team-c68.cfg": "[include]\n\tpath = more-c68.cfg\n", "more-c68.cfg": bad},
             {"team-c68.cfg": "[include]\n\tpath = more-c68.cfg\n", "more-c68.cfg": good}, {},
             "more-c68.cfg in the commit"),
            ("an absolute include from the commit's .gitconfig", "",
             {".gitconfig": "[include]\n\tpath = @CHECKOUT@/abs-c68.cfg\n", "abs-c68.cfg": other},
             {"abs-c68.cfg": good}, {}, "abs-c68.cfg in the commit"),
            ("GIT_CONFIG_GLOBAL names a file in the checkout", "", {"global-c68.cfg": other},
             {"global-c68.cfg": good}, {"GIT_CONFIG_GLOBAL": "@CHECKOUT@/global-c68.cfg"},
             "global-c68.cfg in the commit"),
            ("XDG_CONFIG_HOME names a directory in the checkout", "", {"xdg-c68/git/config": other},
             {"xdg-c68/git/config": good}, {"XDG_CONFIG_HOME": "@CHECKOUT@/xdg-c68"}, "config in the commit"),
            ("control: the working tree holds the commit's bytes", "[include]\n\tpath = ../team-c68.cfg\n",
             {"team-c68.cfg": other}, {"team-c68.cfg": other}, {}, None),
            ("control: the commit's .gitconfig", "", {".gitconfig": other}, {".gitconfig": good}, {}, None),
            ("control: a relative include from the commit's .gitconfig", "",
             {".gitconfig": "[include]\n\tpath = rel-c68.cfg\n", "rel-c68.cfg": other}, {"rel-c68.cfg": good}, {},
             None),
            ("control: a ~/ include from .git/config", "[include]\n\tpath = ~/home-c68.cfg\n",
             {"home-c68.cfg": other}, {"home-c68.cfg": good}, {}, None),
        )
        for case, local, committed, working, extra, refused in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env, checkout, tree = self._link_case(tmp)
                at = checkout.as_posix()
                env.update({name: value.replace("@CHECKOUT@", at) for name, value in extra.items()})
                with open(checkout / ".git" / "config", "a", encoding="utf-8") as f:
                    f.write(local)
                for where, files in ((tree, committed), (checkout, working)):
                    for name, text in files.items():
                        (where / name).parent.mkdir(parents=True, exist_ok=True)
                        (where / name).write_text(text.replace("@CHECKOUT@", at), encoding="utf-8")
                done, said = self._run_committed(tmp, env, checkout, tree)
                if refused is None:
                    self.assertEqual(done, 0, said)
                else:
                    self.assertEqual(done, 2, said)
                    self.assertRegex(said, re.escape(refused) + r"(, which [^,]+ includes,)? is read by git by its "
                                           r"path in the checkout, not through HOME")
                    self.assertIn("holds no file there" if not working else "holds it differently from the commit",
                                  said)
                    self.assertNotIn("abbrev", said)                    # the file is named, never what it holds
                # git, the oracle: the value it reads as in the hook (a linked worktree holding the commit's files,
                # HOME there), then in the checkout holding them as once checked out
                git = {k: v.replace("@CHECKOUT@", at) for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}
                wt = tmp / "wt"
                subprocess.run(["git", "-C", str(checkout), "-c", "user.name=c68", "-c", "user.email=c68@invalid",
                                "commit", "-q", "--allow-empty", "-m", "c68"], env=git, check=True, timeout=60)
                subprocess.run(["git", "-C", str(checkout), "worktree", "add", "-q", "--detach", str(wt)],
                               env=git, check=True, timeout=60)

                def abbrev(where: Path) -> subprocess.CompletedProcess:
                    return subprocess.run(["git", "config", "--get", "core.abbrev"], cwd=where, capture_output=True,
                                          timeout=60, env={**git, "HOME": str(where)})

                def held(files: dict) -> str:
                    """The core.abbrev value `files` hold, or none."""
                    found = [m.group(1) for text in files.values() for m in [re.search(r"abbrev = (\S+)", text)] if m]
                    return found[0] if found else ""

                def answer(value: str) -> tuple[int, str]:
                    """What `git config --get` answers where `value` is set (exit 0 and the value) or none is
                    (exit 1, nothing)."""
                    return (0, value) if value else (1, "")

                for name, text in committed.items():
                    (wt / name).parent.mkdir(parents=True, exist_ok=True)
                    (wt / name).write_text(text.replace("@CHECKOUT@", at), encoding="utf-8")
                gate = abbrev(wt)
                self.assertEqual((gate.returncode, gate.stdout.decode().strip()),
                                 answer(held(working) if refused else held(committed)),
                                 f"the hook's git reads the {'working tree' if refused else 'commit'}'s value "
                                 f"({gate.stderr!r})")
                if bad in committed.values():
                    runs = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=wt, capture_output=True,
                                          timeout=60, env={**git, "HOME": str(wt)})
                    self.assertEqual(runs.returncode, 0, f"git in the worktree runs ({runs.stderr!r})")
                for name, text in committed.items():
                    (checkout / name).parent.mkdir(parents=True, exist_ok=True)
                    (checkout / name).write_text(text.replace("@CHECKOUT@", at), encoding="utf-8")
                after = abbrev(checkout)
                self.assertEqual((after.returncode, after.stdout.decode().strip()), answer(held(committed)),
                                 f"git reads the commit's value once it is checked out ({after.stderr!r})")
                if refused is not None:
                    self.assertNotEqual(gate.stdout, after.stdout, "the hook's git did not read the commit's file")
                if bad in committed.values():
                    stops = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=checkout, capture_output=True,
                                           timeout=60, env={**git, "HOME": str(checkout)})
                    self.assertEqual(stops.returncode, 128, f"git refuses the commit's value ({stops.stderr!r})")
                    self.assertIn(b"core.abbrev", stops.stderr)

    def test_c69_a_config_worktree_git_does_not_read_is_read_as_a_file_git_leaves_unread(self):
        """GPT review of 14aef33, R41-F1: repository_config_files() lists <git dir>/config.worktree whether git reads
        it or not, and git reads it only where the repository's common config file itself sets
        extensions.worktreeConfig true (an include, the global file or -c set nothing there). H3's fix (break test of
        43b032e) took every repository file for one git always reads, so a ~user/ include git will not expand, in the
        checkout's config.worktree with the extension off, refused the commit (rc 2) where git, which leaves that
        file unread, runs. The file is still read, but where git says the extension is off (worktree_config_read())
        as a file git may leave unread, as an include under a condition that does not hold is. Git is the oracle for
        each case: `git config --list` in the checkout exits 0 with the extension unset, false, last set false, or
        set only in an include or the global file, and the check passes; with it true, or last set true, git cannot
        run and the check fails closed. Each case asserts that the check still asked git to expand the include.
        GPT review of 4c257ce, R42-F1: git honours the extension only where the same file sets
        core.repositoryformatversion other than -1 (read_repository_format() clears the format otherwise). With the
        extension true and the version not set, or -1, git leaves config.worktree unread and the check passes; with
        version 1, the control, git reads it and the check fails closed.
        Break test of 4ef0c36, H3: in the controls the check's own git reads config.worktree first and dies on the
        include, and the check fails closed before it asks worktree_config_read() (asked 0 times), so a
        worktree_config_read() that always answered False passed them. Each case now asks it directly, as the check
        asks it (the common config file as git names it, in the case's environment), and its answer must be git's:
        unread where git runs, read where git dies on the include."""
        real = cch.subprocess
        include = "~holdshort-no-such-user-c69/inc.cfg"

        class Asked:
            """subprocess, recording each run that asks git to expand a path (`--type=path`)."""
            def __init__(self):
                self.paths: list[list[str]] = []

            def __getattr__(self, name):
                return getattr(real, name)

            def run(self, args, *more, **kwargs):
                if "--type=path" in args:
                    self.paths.append([str(arg) for arg in args])
                return real.run(args, *more, **kwargs)

        on = "[extensions]\n\tworktreeConfig = true\n"
        cases = (
            # (case, .git/config addition, files beside .git/config, the global file, git reads config.worktree)
            ("extension unset", "", {}, None, False),
            ("extension false", "[extensions]\n\tworktreeConfig = false\n", {}, None, False),
            ("last set false", "[extensions]\n\tworktreeConfig = true\n\tworktreeConfig = false\n", {}, None,
             False),
            ("set in an include alone", "[include]\n\tpath = ext-c69.cfg\n", {"ext-c69.cfg": on}, None, False),
            ("set in the global file alone", "", {}, on, False),
            ("format version not set", on, {}, None, False),
            ("format version -1", on, {}, None, False),
            ("control: extension true", on, {}, None, True),
            ("control: last set true", "[extensions]\n\tworktreeConfig = false\n\tworktreeConfig = true\n", {},
             None, True),
            ("control: format version 1", on, {}, None, True),
        )
        # the version each case gives core.repositoryformatversion in place of git init's 0 (None: none at all)
        versions = {"format version not set": None, "format version -1": "-1", "control: format version 1": "1"}
        for case, local, beside, global_config, read in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env = env_for(tmp)
                env.pop("USERPROFILE")
                env["HOME"] = str(tmp / "caller-home")
                (tmp / "caller-home").mkdir()
                checkout, tree = tmp / "checkout", tmp / "tree"
                subprocess.run(["git", "init", "-q", str(checkout)], env=env, check=True)
                tree.mkdir()
                if global_config is not None:
                    (tmp / "global-c69.cfg").write_text(global_config, encoding="utf-8")
                    env["GIT_CONFIG_GLOBAL"] = str(tmp / "global-c69.cfg")
                with open(checkout / ".git" / "config", "a", encoding="utf-8") as f:
                    f.write(local)
                if case in versions:
                    config = (checkout / ".git" / "config").read_text(encoding="utf-8")
                    self.assertIn("\trepositoryformatversion = 0\n", config, "precondition: git init's version")
                    version = versions[case]
                    config = config.replace("\trepositoryformatversion = 0\n",
                                            "" if version is None else f"\trepositoryformatversion = {version}\n")
                    (checkout / ".git" / "config").write_text(config, encoding="utf-8")
                for name, text in beside.items():
                    (checkout / ".git" / name).write_text(text, encoding="utf-8")
                (checkout / ".git" / "config.worktree").write_text(f"[include]\n\tpath = {include}\n",
                                                                     encoding="utf-8")
                git_home = {**{k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}, "HOME": str(checkout)}
                git = subprocess.run(["git", "config", "--list"], cwd=checkout, capture_output=True, timeout=60,
                                     env=git_home)
                asked = Asked()
                with mock.patch.object(cch, "subprocess", asked):
                    done, said = self._run_committed(tmp, env, checkout, tree)
                with mock.patch.dict(os.environ, env):
                    for name in set(os.environ) - set(env):
                        del os.environ[name]
                    if not read:
                        self.assertEqual(cch.repository_config_files(checkout, cch.git_env())[0], ".git/config",
                                         "precondition: the common config file as git names it")
                    answered = cch.worktree_config_read(".git/config", checkout)
                self.assertIs(answered, read, f"worktree_config_read() answers as git reads config.worktree (git "
                                              f"exit {git.returncode}: {git.stderr!r})")
                if not read:
                    self.assertEqual(git.returncode, 0, f"precondition: git leaves config.worktree unread "
                                                        f"({git.stderr!r})")
                    self.assertTrue(any(include in args for args in asked.paths),
                                    f"precondition: the check read config.worktree and asked git to expand its "
                                    f"include ({asked.paths})")
                    self.assertEqual(done, 0, said)     # as git: the file, and the include in it, left unread
                    continue
                if sys.platform != "win32":
                    self.assertEqual(git.returncode, 128, f"precondition: git reads config.worktree and cannot "
                                                          f"expand its include ({git.stderr!r})")
                self.assertEqual(done, 2 if git.returncode else 0, f"git exit {git.returncode}: {said}")

    def test_c70_a_config_file_the_working_tree_holds_with_crlf_line_ends_is_held_as_the_commit_holds_it(self):
        """Break test of 4ef0c36, H1: working_tree_differs() (C68) compared bytes. Under core.autocrlf=true (Git for
        Windows' default) the working tree holds a text file's lines ending in CRLF where the commit, and the hook's
        checkout of it (core.autocrlf=false, core.eol=lf), hold LF: every commit of a
        checkout whose .git/config includes a tracked config file was refused, the file "held differently from the
        commit", though git reads the same values from both, and neither remedy the refusal named could be met
        (staging takes the CRLF off again, a checkout puts it back). git's config reader reads CRLF as LF, so the
        comparison now takes each CRLF for LF on both sides. Git makes the working tree's file (a checkout with
        core.autocrlf=true) and is the oracle: `git config --list -z` of the working tree's file is that of the
        commit's, and the check passes. Control: the working tree's file, checked out alike, holding another value,
        which git reads otherwise, is still refused.

        Break test of c89759a, H1: those two cases gave the same answers where only the working tree's CRLF was taken
        for LF, and where every CR was dropped (a pass for a file git reads otherwise), so they did not pin the rule.
        Two more tell those two apart. The hook's checkout ends the commit's lines in CRLF, where the working tree holds
        LF: the commit adds an eol=crlf attribute the working tree's checkout was not made under, and git checks the
        file out with it (checkout-index under the hook's core.autocrlf=false and core.eol=lf); the check passes.
        Control: the commit's value holds a lone CR, which git reads as a space (`1 2`, which it refuses for
        core.abbrev), where the working tree's holds 12; still refused. git's own listing is the oracle in each. (Break
        test of 46390f2, H3: an eol=crlf attribute both checkouts read can end the lines as in the third case too, where
        the working tree's copy was written before it, or by an editor writing LF: `git add` does not rewrite it.)

        GPT review of 99331a9, R45-F1: a rule that dropped every CR from the working tree's file, and took only CRLF
        for LF in the commit's, passed all four. The mirror of the last control does not: the working tree's file
        holds a lone CR in a value, where the commit's holds the value without it; still refused. The value is a key
        of its own, not core.abbrev, so that the check's own git, which reads the working tree's file through the
        include, does not die on it before the comparison is made.

        Break test of 46390f2, H2: a rule that took a lone CR for a line end (as bytes.splitlines() and Python's
        universal newlines do), on both sides or on either one, passed all five: in each case with a lone CR, the other
        copy's value held no line end there either. Two more cases tell those apart: one copy's value holds a lone CR
        where the other's holds LF, which git reads as a space, not a line end (`team.name=1  mail = 2` against
        `team.name=1` and `team.mail=2`); still refused, either way round.

        Break test of 05fd206, H3: nor did the seven pin the rule. A rule that read a lone CR as a blank on both sides
        passed them all, where git keeps a CR inside quotes (`name = "1\\r2"` lists `1\\r2`, `"1 2"` lists `1 2`). C74
        pins the rule against git's own reading of a generated corpus."""
        lf = b"[core]\n\tabbrev = 9\n"
        for case, working, made, commit, refused in (
                ("the commit's lines, ending in CRLF", "9", "autocrlf", lf, False),
                ("control: CRLF and a value of its own", "12", "autocrlf", lf, True),
                ("the hook's checkout ending the commit's lines in CRLF, the working tree LF", "9", "attribute", None,
                 False),
                ("control: a lone CR in the commit's value, which git reads as a space", "12", "plain",
                 b"[core]\n\tabbrev = 1\r2\n", True),
                ("control: a lone CR in the working tree's value, which git reads as a space",
                 "9\n[team]\n\tname = 1\r2", "plain", b"[core]\n\tabbrev = 9\n[team]\n\tname = 12\n", True),
                ("control: a lone CR in the working tree's value where the commit's holds LF",
                 "9\n[team]\n\tname = 1\r\tmail = 2", "plain",
                 b"[core]\n\tabbrev = 9\n[team]\n\tname = 1\n\tmail = 2\n", True),
                ("control: a lone CR in the commit's value where the working tree's holds LF",
                 "9\n[team]\n\tname = 1\n\tmail = 2", "plain",
                 b"[core]\n\tabbrev = 9\n[team]\n\tname = 1\r\tmail = 2\n", True)):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                tmp = Path(td).resolve()
                env, checkout, tree = self._link_case(tmp)
                git = {k: v for k, v in env.items() if k != "GIT_CONFIG_NOSYSTEM"}
                with open(checkout / ".git" / "config", "a", encoding="utf-8") as f:
                    f.write("[core]\n\tautocrlf = true\n" if made == "autocrlf" else "")
                    f.write("[include]\n\tpath = ../team-c70.cfg\n")
                (checkout / "team-c70.cfg").write_bytes(f"[core]\n\tabbrev = {working}\n".encode())
                if made == "attribute":
                    (checkout / ".gitattributes").write_bytes(b"team-c70.cfg text eol=crlf\n")
                    subprocess.run(["git", "-C", str(checkout), "add", ".gitattributes"], env=git, check=True,
                                   capture_output=True, timeout=60)
                subprocess.run(["git", "-C", str(checkout), "add", "team-c70.cfg"], env=git, check=True,
                               capture_output=True, timeout=60)
                if made == "autocrlf":
                    (checkout / "team-c70.cfg").unlink()
                    subprocess.run(["git", "-C", str(checkout), "checkout", "--", "team-c70.cfg"], env=git,
                                   check=True, capture_output=True, timeout=60)
                    self.assertEqual((checkout / "team-c70.cfg").read_bytes(),
                                     f"[core]\r\n\tabbrev = {working}\r\n".encode(),
                                     "precondition: git checks the file out with its lines ending in CRLF")
                if made == "attribute":
                    subprocess.run(["git", "-C", str(checkout), "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                                    "checkout-index", f"--prefix={tree.as_posix()}/", "team-c70.cfg"], env=git,
                                   check=True, capture_output=True, timeout=60)
                    self.assertEqual((tree / "team-c70.cfg").read_bytes(), b"[core]\r\n\tabbrev = 9\r\n",
                                     "precondition: git checks the commit's file out with its lines ending in CRLF")
                    self.assertEqual((checkout / "team-c70.cfg").read_bytes(), lf,
                                     "precondition: the working tree's file holds LF")
                else:
                    (tree / "team-c70.cfg").write_bytes(commit)

                def listed(where: Path) -> bytes:
                    """git's own reading of the file at `where`."""
                    return subprocess.run(["git", "config", "--file", str(where), "--list", "-z"], env=git,
                                          check=True, capture_output=True, timeout=60).stdout

                self.assertEqual(listed(checkout / "team-c70.cfg") == listed(tree / "team-c70.cfg"), not refused,
                                 "git reads the working tree's file as the commit's only where the values match")
                done, said = self._run_committed(tmp, env, checkout, tree)
                if refused:
                    self.assertEqual(done, 2, said)
                    self.assertIn("team-c70.cfg in the commit is read by git by its path in the checkout", said)
                    self.assertIn("holds it differently from the commit", said)
                else:
                    self.assertEqual(done, 0, said)
                    self.assertIn("team-c70.cfg in the commit", said)        # read, and passed

    # C71 ------------------------------------------------------------------
    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the findings header's and the baseline
    # line's em dashes raised UnicodeEncodeError out of print(). A finding still exited 1 (the traceback's code), but
    # with none of its subjects printed, and a baseline update exited 1 after it had written the baseline.
    # PYTHONIOENCODING=ascii gives the child that console in any locale.
    def test_c71_findings_and_baseline_update_print_on_an_ascii_console(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = gh_dir(tmp)
            lst = tmp / "listing.txt"
            lst.write_text(listing(("git:https://example.com", "U")), encoding="utf-8")
            env = env_for(tmp, extra={"PYTHONIOENCODING": "ascii"})
            args = ("--store-listing", str(lst), "--gh-config-dir", str(d))
            found = run_cli(tmp, env, *args)
            upd = run_cli(tmp, env, *args, "--update-baseline")
            again = run_cli(tmp, env, *args)
        self.assertEqual(found.returncode, 1, found.stdout + found.stderr)
        self.assertIn("credential_hygiene: 1 NEW finding(s) \\u2014 DO NOT COMMIT until triaged", found.stdout)
        self.assertIn("stale-git-credential: git:https://example.com", found.stdout)
        self.assertNotIn("Traceback", found.stderr)
        self.assertEqual(upd.returncode, 0, upd.stdout + upd.stderr)
        self.assertIn("credential_hygiene: baseline updated \\u2014 1 entry(ies) recorded in", upd.stdout)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("clean (0 new findings; 1 baselined", again.stdout)


    # C72 ------------------------------------------------------------------
    # GPT review of #203, round 2 (the same in-place write as the live-fill sheet): --update-baseline rewrote the
    # baseline in place, so a write that failed part-way left a truncated triage record, and every later run then
    # failed closed on it until it was restored from git. It now goes beside the baseline and replaces it once whole.
    def test_c72_a_failed_baseline_write_leaves_the_baseline_as_it_was(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "baseline.json"
            cch.save_baseline(path, {"git:https://example.com": "class=x; triaged"}, "first")
            before, listing = path.read_bytes(), sorted(os.listdir(td))
            with disk_full_on_write(), self.assertRaises(OSError):
                cch.save_baseline(path, {"git:https://example.com": "class=x; triaged", "second": "class=y"}, "second")
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(sorted(os.listdir(td)), listing)
            self.assertEqual(cch.load_baseline(path), {"git:https://example.com": "class=x; triaged"})

    # C73 ------------------------------------------------------------------
    # GPT review of #203, round 3: a symlinked baseline was read through the link but replaced at the link itself, so
    # the real baseline kept the old triage record while --update-baseline reported success. The replace now goes to
    # the file the link resolves to, as the in-place write it replaced did, and the link is left as it was.
    @NEEDS_SYMLINKS
    def test_c73_a_baseline_update_through_a_symlink_updates_the_real_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "real").mkdir()
            target, alias = Path(td) / "real" / "baseline.json", Path(td) / "alias.json"
            cch.save_baseline(target, {"git:https://example.com": "class=x; triaged"}, "first")
            alias.symlink_to(target)
            cch.save_baseline(alias, {"git:https://example.com": "class=x; triaged", "second": "class=y"}, "second")
            self.assertTrue(alias.is_symlink(), "the alias must still be a link")
            self.assertEqual(alias.read_bytes(), target.read_bytes())
            self.assertEqual(cch.load_baseline(target), {"git:https://example.com": "class=x; triaged", "second": "class=y"})
            self.assertEqual(os.listdir(Path(td) / "real"), ["baseline.json"])

    # C74 ------------------------------------------------------------------
    def test_c74_files_git_reads_differently_are_never_held_the_same(self):
        """Break test of 05fd206, H3: C70's cases, each added to tell one wrong rule from working_tree_differs()'s,
        still passed a rule that read a lone CR as a blank on both sides, where git keeps a CR inside quotes
        (`name = "1\\r2"` lists `1\\r2`, `"1 2"` lists `1 2`). A corpus made from a fixed seed now pins the rule
        against git's own reading. Each family is a config file whose value holds three slots, each a line end (LF,
        CRLF, a lone CR), a blank, a tab, a digit, a backslash, an escape, a continuation or a comment, the value
        quoted or not; and the files with one slot changed to another line end or blank, or emptied. git reads each
        file alone (`git config --file F --list -z`), and those it refuses are left out. Of every two files of a
        family git reads, either way round, where git's listings differ working_tree_differs() does not hold them
        the same. Every file git reads that holds no CR is held the same as that file with its lines ending in CRLF,
        and git reads the two alike.

        Precondition, so that the corpus keeps its power: for each of these rules, which take two files git reads
        differently for the same file, the corpus holds such a pair, so that it fails each rule as it fails no
        right one. A rule that drops each line's trailing blanks is not named: no pair here tells it from git,
        which drops them too outside quotes and reads no line that ends inside quotes or in a backslash and a
        blank (`bad config line`)."""
        def crlf(b: bytes) -> bytes:
            return b.replace(b"\r\n", b"\n")

        wrong = {   # (the commit's bytes, the working tree's bytes) -> taken for the same file
            "a lone CR read as a blank, on both sides":
                lambda c, w: crlf(c).replace(b"\r", b" ") == crlf(w).replace(b"\r", b" "),
            "a tab read as a blank, on both sides":
                lambda c, w: crlf(c).replace(b"\t", b" ") == crlf(w).replace(b"\t", b" "),
            "a lone CR read as LF, on both sides":
                lambda c, w: crlf(c).replace(b"\r", b"\n") == crlf(w).replace(b"\r", b"\n"),
            "bytes.splitlines(), on both sides": lambda c, w: c.splitlines() == w.splitlines(),
            "a lone CR read as LF in the commit's copy only": lambda c, w: crlf(c).replace(b"\r", b"\n") == crlf(w),
            "a lone CR read as LF in the working tree's copy only":
                lambda c, w: crlf(c) == crlf(w).replace(b"\r", b"\n"),
            "every CR dropped, on both sides": lambda c, w: c.replace(b"\r", b"") == w.replace(b"\r", b""),
            "every CR dropped from the working tree's copy, CRLF read as LF in the commit's":
                lambda c, w: crlf(c) == w.replace(b"\r", b""),
        }
        slots = ["1", "2", " ", "\t", "\r", "\n", "\r\n", "\\", "\\n", ";", "\\\n"]
        changed = [" ", "\t", "\r", "\n", "\r\n", ""]
        rng = random.Random(74)

        def made(value: list[str], quoted: bool) -> bytes:
            q = '"' if quoted else ""
            return f'[team]\n\tname = {q}a{"".join(value)}b{q}\n\tmail = c\n'.encode()

        families = []
        for _ in range(16):
            quoted, value = rng.random() < 0.5, [rng.choice(slots) for _ in range(3)]
            families.append([made(value, quoted)] + [made(value[:i] + [alt] + value[i + 1:], quoted)
                                                     for i in range(3) for alt in changed if alt != value[i]])
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env["LC_ALL"] = "C"
        with tempfile.TemporaryDirectory() as td:
            where: dict[bytes, Path] = {}
            read: dict[bytes, bytes | None] = {}

            def listed(b: bytes) -> bytes | None:
                """git's own reading of a file holding `b`; None where git refuses it."""
                if b not in where:
                    where[b] = Path(td) / f"c74-{len(where)}.cfg"
                    where[b].write_bytes(b)
                    r = subprocess.run(["git", "config", "--file", str(where[b]), "--list", "-z"], env=env,
                                       capture_output=True, timeout=60)
                    read[b] = r.stdout if r.returncode == 0 else None
                return read[b]

            held_same, power = [], {name: 0 for name in wrong}
            for family in families:
                readable = [b for b in family if listed(b) is not None]
                for committed in readable:
                    for working in readable:
                        if committed == working or read[committed] == read[working]:
                            continue
                        if cch.working_tree_differs(where[committed], str(where[working])) is None:
                            held_same.append((committed, working))
                        for name, rule in wrong.items():
                            power[name] += rule(committed, working)
            self.assertEqual(held_same[:5], [], f"{len(held_same)} pairs git reads differently held the same")
            self.assertEqual([name for name, n in power.items() if not n], [],
                             f"precondition: the corpus fails each wrong rule ({power})")
            crlf_files = [b for b in list(read) if read[b] is not None and b"\r" not in b]
            self.assertGreater(len(crlf_files), 10, "precondition: the corpus holds files without a CR")
            for b in crlf_files:
                ended = b.replace(b"\n", b"\r\n")
                self.assertEqual(listed(ended), read[b], f"precondition: git reads CRLF as LF ({b!r})")
                self.assertIsNone(cch.working_tree_differs(where[b], str(where[ended])), b)
                self.assertIsNone(cch.working_tree_differs(where[ended], str(where[b])), b)

    def test_c77_no_message_holds_a_part_of_a_secret(self):
        """The coordinator's follow-up to #239: an `oauth_token:` at column 0 of hosts.yml was printed, its first 40
        characters, and a .git-credentials password with an unencoded `@` was printed from there on, as the host. The
        class: every other place a secret can stand in what this check prints: a store target's URL (a password, or a
        token in the account's place), an inline helper command, a config key's URL. The baseline is a file of the
        repository, so what --update-baseline writes is read too: an entry whose name holds a secret is not recorded,
        and is reported still."""
        password = "Zq7rTx" + "9wVb2"
        parts = ("Zq7rTx", "9wVb2", FAKE_PAT, FAKE_PAT[4:14])
        cases = {  # .git-credentials, hosts.yml, store targets, helper: exit code, words that must be there
            "hosts.yml, a token at column 0": ("", f"github.com:\n    user: me\noauth_token: {FAKE_PAT}\n", (), "store",
                                               2, "unrecognized hosts.yml structure at indent 0: line 3"),
            "hosts.yml, a token as a host": ("", f"{FAKE_PAT}:\n    user: me\n", (), "store", 1,
                                             "stale-hosts-entry: hosts.yml:***"),
            "hosts.yml, a token among the accounts": (
                "", f"github.com:\n    users:\n        oauth_token: {FAKE_PAT}:\n    user: me\n",
                ("gh:github.com:other",), "store", 1, "(configured: (not shown), me)"),
            "hosts.yml, a token after its key": ("", f"oauth_token {FAKE_PAT}:\n    user: me\n", (), "store", 1,
                                                 "stale-hosts-entry: hosts.yml:***"),
            "an unencoded @": ("https://me:Zq7rTx@9wVb2@github.com\n", "", (), "store", 1,
                               "line 1 is not a usable entry (it has more than one `@` before its path, so git reads a "
                               "wrong host: write an `@` in the user name or the password as %40)"),
            "an unencoded @, then a /": ("https://me:Zq7rTx@9wVb2/x@github.com\n", "", (), "manager", 1,
                                         "store-file:line-1"),
            "the same, read by git's store": ("https://me:Zq7rTx@9wVb2/x@github.com\n", "", (), "store", 0,
                                              "in use for a host (not shown"),
            "a host that is none": (f"https://me:x@github.com {password}\n", "", (), "manager", 1, "store-file:line-1"),
            "a target's password": ("", "", (f"git:https://me:{password}@github.com",), "store", 1,
                                    "stale-git-credential: git:https://***@github.com"),
            "a target's password with a / and an @": ("", "", ("git:https://me:Zq7rTx/9wVb2@x@github.com",), "store", 1,
                                                      "stale-git-credential: git:https://***@github.com"),
            "a target's password with a space": ("", "", ("git:https://me:Zq7rTx 9wVb2@github.com",), "store", 1,
                                                 "stale-git-credential: git:https://***@github.com"),
            "control: an account's mail address": ("", "", ("git:https://me%40example.com@dev.azure.com",), "store", 1,
                                                   "stale-git-credential: git:https://me%40example.com@dev.azure.com"),
            "a target's token": ("", "", (f"git:https://{FAKE_PAT}@github.com",), "store", 1,
                                 "stale-git-credential: git:https://***@github.com"),
            "a target's password without a scheme": ("", "", (f"git:me:{password}@github.com",), "store", 1,
                                                     "stale-git-credential: git:***@github.com"),
            "a token in a target's query": ("", "", (f"git:https://h.example/x?private_token={password}",), "store", 1,
                                            "stale-git-credential: git:https://h.example/x?***"),
            "a query with an @": ("", "", ("git:https://h.example/x?token=Zq7rTx@9wVb2",), "store", 1,
                                  "no OS-store helper reads this entry for https://*** "),
            "a query whose value holds a ;": ("", "", ("git:https://h.example/x?token=a;Zq7rTx",), "store", 1,
                                              "stale-git-credential: git:https://h.example/x?***"),
            "a token in a target's fragment": ("", "", (f"git:https://h.example/x#access_token={password}",), "store",
                                               1, "stale-git-credential: git:https://h.example/x#***"),
            "a field with a [": ("", "", (f"git:https://h.example/x?auth[token]={password}",), "store", 1,
                                 "stale-git-credential: git:https://h.example/x?***"),
            "a :// in a password without a scheme": ("", "", ("git:me:Zq7rTx://9wVb2@h.example",), "store", 1,
                                                     "no OS-store helper reads this entry for ***@h.example "),
            "a gh target cut in a secret": ("", "github.com:\n    user: me\n", ("gh:h?token=a:Zq7rTx",), "store", 1,
                                            "gh's hosts.yml has no entry for h?***"),
            "a token as a gh account": ("", "", (f"gh:github.com:{FAKE_PAT}",), "store", 1,
                                        "orphaned-gh-keyring-token: gh:github.com:***"),
            "control: a scope in a target's path": ("", "", ("git:https://github.com/@scope/pkg",), "store", 1,
                                                    "stale-git-credential: git:https://github.com/@scope/pkg"),
            "another program's target": ("", "", (f"https://me:{password}@example.com",), "store", 0,
                                         "not judged (not git:/gh: targets): https://***@example.com"),
            "an inline helper": ("", "", ("git:https://github.com",), f"!f() {{ echo password={password}; }}; f", 1,
                                 "a command (not shown: it can hold a password)"),  # Apple's Git has osxkeychain first
            "control: an account's name": ("https://me:x@github.com/@scope/a\n", "", ("git:https://me@github.com",),
                                           "store", 1, "stale-git-credential: git:https://me@github.com"),
            "control: a host and a port": (f"https://me:{password}@git.example.com:8443\n", "", (), "store", 0,
                                           "in use for git.example.com:8443"),
            "control: IPv6": (f"https://me:{password}@[2001:db8::1]:8443\n", "", (), "store", 0,
                              "in use for [2001:db8::1]"),
        }
        for what, (creds, hosts, targets, helper, code, words) in cases.items():
            for write in (False, True):
                with self.subTest(what, update_baseline=write), tempfile.TemporaryDirectory() as td:
                    tmp = Path(td)
                    home = tmp / "userhome"
                    home.mkdir()
                    if creds:
                        (home / ".git-credentials").write_text(creds, encoding="utf-8")
                    lst = tmp / "listing.txt"
                    lst.write_text("".join(f"    Target: LegacyGeneric:target={t}\n    User: me\n\n" for t in targets),
                                   encoding="utf-8")
                    helper_line = helper.replace(chr(92), chr(92) * 2).replace('"', chr(92) + '"')
                    env = env_for(tmp, home_dir=home,
                                  gitconfig_path=gitconfig(tmp, f'[credential]\n\thelper = "{helper_line}"\n'))
                    gh = gh_dir(tmp, hosts) if hosts else tmp / "no-gh"
                    r = run_cli(tmp, env, "--store-listing", str(lst), "--gh-config-dir", str(gh),
                                *(["--update-baseline"] if write else []))
                    said = r.stdout + r.stderr
                    hidden = "***" in words or what in ("an unencoded @, then a /", "a host that is none")
                    self.assertEqual(r.returncode, 0 if write and code == 1 and not hidden else code, said)
                    if not write:
                        self.assertIn(words, said)
                    baseline = tmp / "baseline.json"
                    said += baseline.read_text(encoding="utf-8") if baseline.exists() else ""
                    for part in parts:
                        self.assertNotIn(part, said)
        # a line git's store writes, or a person may, reads as before
        for line, host, user in ((f"https://me:{password}@github.com", "github.com", "me"),
                                 (f"https://me:{password}@github.com/", "github.com", "me"),
                                 (f"https://me:{password}@github.com/a/b.git", "github.com", "me"),
                                 (f"https://me:{password}@git.example.com:8443", "git.example.com", "me"),
                                 (f"https://me%40example.com:{password}%40x@my_host-1", "my_host-1", "me%40example.com"),
                                 ("https://me@github.com", "github.com", "me"),
                                 ("https://me:@github.com", "github.com", "me"),
                                 (f"https://:{password}@github.com", "github.com", "")):
            good, bad = cch.parse_credentials_file(line + "\n")
            self.assertEqual(([(e.host, e.user, e.written) for e in good], bad), ([(host, user, host)], []), line)
        with tempfile.TemporaryDirectory() as td:  # and what the commit's own run prints
            tmp = Path(td)
            env, tree = env_for(tmp), tmp / "tree"
            subprocess.run(["git", "init", "-q", str(tree)], env=env, check=True)
            (tree / ".git-credentials").write_text("https://me:Zq7rTx@9wVb2/x@github.com\n"
                                                   "https://me:Zq7rTx@9wVb2@github.com\n", encoding="utf-8")
            r = subprocess.run([sys.executable, str(TOOL), "--baseline", str(tmp / "baseline.json"),
                                "--committed-tree", str(tree)], capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            for n in (1, 2):
                self.assertIn(f"committed-credential: commit:store-file:line-{n}\n", r.stdout)
            for part in parts:
                self.assertNotIn(part, r.stdout + r.stderr)
        for key in (f"includeif.hasconfig:remote.*.url:https://me:{password}@h/x.path",
                    f"remote.https://{FAKE_PAT}@h/x.url"):
            self.assertNotIn(FAKE_PAT, cch.shown(key))
            self.assertNotIn(password, cch.shown(key))

    def test_c78_the_entries_git_itself_writes_are_read_as_git_reads_them(self):
        """The coordinator's test of 760af888: credential-store percent-encodes the host it writes (`%3a8443`, `%5b`,
        `%c3%bc`), and each such entry was refused as `no host name`. Here git writes every entry and reads it back.
        A helper configured for the host without its port is not the one git asks for the host with it."""
        hosts = {"git.example.com:8443": "git.example.com", "[2001:db8::1]:8443": "[2001:db8::1]", "[::1]": "[::1]",
                 "b\u00fccher.example": "b\u00fccher.example", "my_host": "my_host", "github.com": "github.com"}
        cases = [("https", h, shown) for h, shown in hosts.items()] + [("smtp", "smtp.example.com:587",
                                                                        "smtp.example.com")]
        for protocol, host, shown in cases:
            with self.subTest(host=host), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                home = tmp / "userhome"
                home.mkdir()
                store = home / ".git-credentials"
                # the empty one drops the system's helper: Apple's Git has osxkeychain, Git for Windows its manager
                config = f'[credential]\n\thelper =\n\thelper = store --file={store.as_posix()}\n'
                if ":8443" in host:
                    config += f'[credential "https://{shown}"]\n\thelper =\n'
                env = {**env_for(tmp, home_dir=home, gitconfig_path=gitconfig(tmp, config)), "GIT_TERMINAL_PROMPT": "0",
                       "GIT_ASKPASS": "", "SSH_ASKPASS": ""}
                asked = f"protocol={protocol}\nhost={host}\n"
                for what, said in (("approve", "username=me@x\npassword=p w/@:%\u00e9\n"), ("fill", "")):
                    r = subprocess.run(["git", "credential", what], input=f"{asked}{said}\n".encode(), env=env,
                                       capture_output=True, timeout=60, cwd=tmp)
                    self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(b"username=me@x", r.stdout, "precondition: git reads its entry back")
                good, bad = cch.parse_credentials_file(store.read_text(encoding="utf-8"))
                self.assertEqual(([(e.host, e.port) for e in good], bad), ([(shown, host[len(shown) + 1:])], []))
                lst = tmp / "listing.txt"
                lst.write_text("", encoding="utf-8")
                r = run_cli(tmp, env, "--store-listing", str(lst), "--gh-config-dir", str(tmp / "no-gh"))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("in use for " + (host if host.isascii() else "b"), r.stdout)

    def test_c84_the_helper_chain_is_asked_with_the_scheme_of_the_entry(self):
        """GPT's review of df668ac6: an smtp or http entry was judged as https. Here git writes the entry, a helper is
        reset for one URL, and the check says the entry is in use exactly where git still reads it. The key of an
        entry, which a baseline holds, has no scheme."""
        for protocol, host, reset, read in (("smtp", "smtp.example.com", "smtp://smtp.example.com", False),
                                            ("smtp", "smtp.example.com", "https://smtp.example.com", True),
                                            ("http", "h.example", "http://h.example", False),
                                            ("http", "h.example", "https://h.example", True),
                                            ("https", "h.example", "http://h.example", True),
                                            ("https", "h.example", "https://h.example", False),
                                            ("http", "h.example:80", "http://h.example", False),
                                            ("http", "h.example:443", "http://h.example", True),
                                            ("https", "h.example:443", "https://h.example", False),
                                            ("https", "h.example:80", "https://h.example", True)):
            with self.subTest(f"{protocol}://{host}", reset=reset), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                home = tmp / "userhome"
                home.mkdir()
                store = home / ".git-credentials"
                config = f'[credential]\n\thelper =\n\thelper = store --file={store.as_posix()}\n'
                asked = f"protocol={protocol}\nhost={host}\n"

                def git(what: str, said: str, config: str) -> subprocess.CompletedProcess:
                    env = {**env_for(tmp, home_dir=home, gitconfig_path=gitconfig(tmp, config)),
                           "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": ""}
                    return subprocess.run(["git", "credential", what], input=f"{asked}{said}\n".encode(), env=env,
                                          capture_output=True, timeout=60, cwd=tmp)
                r = git("approve", "username=me\npassword=x\n", config)
                self.assertEqual(r.returncode, 0, r.stderr)
                config += f'[credential "{reset}"]\n\thelper =\n'
                self.assertEqual(b"username=me" in git("fill", "", config).stdout, read, "precondition: git's answer")
                lst = tmp / "listing.txt"
                lst.write_text("", encoding="utf-8")
                r = run_cli(tmp, env_for(tmp, home_dir=home, gitconfig_path=gitconfig(tmp, config)), "--store-listing",
                            str(lst), "--gh-config-dir", str(tmp / "no-gh"))
                self.assertEqual(r.returncode, 0 if read else 1, r.stdout + r.stderr)
                key = host.replace(":", "%3a")
                self.assertIn(f"in use for {host} " if read else f"stale-plaintext-credential: store-file:{key}\n",
                              r.stdout)

    def test_c85_the_helper_chain_is_the_one_git_asks(self):
        """The break test of 19bfc002 (each section that matches counts, not the longest URL's alone) and GPT's review
        of 55d49f63 (`https://h/Repo` was taken for `https://h/repo`). Git is asked: each helper of a configuration
        writes its number when git asks it, and helper_chain() names the same ones in the same order. No answer is
        written down here, as it is this git's. A host with an `_`, where git's versions differ, is not among them."""
        rng = random.Random(85)
        pick = rng.choice
        segments = ("a", "A", "b", "%61", "%41", "ab", "%2e", ".", "..", "%2E%2e", "", "a%2Fb", "a%2fb", "x%20y", "x y",
                    "%c3%bc", "\u00fc", "a:b", "a%3ab", "%zz", "a@b", "a%26b", "a&b", "a.git", "*")
        ports = ("", "", "", "", ":8443", ":08443", ":443", ":80", ":", ":0", ":99999", ":8x")
        hosts = ("h.example", "h.example", "H.Example", "git.h.example", "h", "h.example.", "[::1]", "[::ab]", "[::AB]",
                 "%68.example", "127.0.0.1")
        wild = ("*.example", "*.h.example", "*", "*.*", "g*.h.example", "h.*")

        def path() -> str:
            return "".join(f"/{pick(segments)}" for _ in range(rng.randint(0, 3))) + pick(("", "", "/", "?q", "#f"))

        def request() -> str:
            return pick(("https://", "https://", "http://", "HTTPS://", "smtp://")) + pick(
                ("", "", "me@", "Me@", "m%65@", "me%3a@", "@")) + pick(hosts) + pick(ports) + path()

        def section(url: str) -> str:
            scheme, _, rest = url.partition("://")
            return pick((lambda: url, lambda: url.swapcase(), lambda: url + "/", lambda: url + "/a", lambda: rest,
                         lambda: rest.split("/")[0], lambda: rest.split("@")[-1], lambda: url.rpartition("/")[0],
                         lambda: url.replace("a", "%61"), lambda: f"https://{rest}", lambda: f"{scheme}://me@{rest}",
                         lambda: "https://" + pick(wild) + pick(ports) + path(),
                         lambda: pick(hosts) + pick(ports) + path(),
                         lambda: pick(("https://", "/a", "me@", "", "https:///a", "//h.example", "h.example:8443/a",
                                       "https://h.example/a%0ab")),
                         request, request))()
        told = {      # a request and sections for it, without their `https://`: what random ones seldom reach
            "h.example/privaterepo": ("h.example/PrivateRepo", "h.example/privaterepo", "h.example/PRIVATEREPO/"),
            "user@h.example": ("User@h.example", "user@h.example", "u%73er:x@h.example", "@h.example", "h.example"),
            "h.example/a": ("h.example/a//", "h.example/%61", "h.example/./a", "h.example/a/.", "h.example/b/../a"),
            "H.Example//a": ("h.example/a", "h.example//a", "H.EXAMPLE", "h.example.", "*.EXAMPLE", "h.*/a/"),
            "git.h.example": ("*.h.example", "git", "*", "*.example", "*.*.*", "git.*.example", "g*.h.example"),
            "h.example/a%00b": ("h.example/a%00b", "h.example/a", "h.example/a%00"),
            "h.example/%252Fa": ("h.example/%2fa", "h.example/%252fa", "h.example/%252Fa/"),
            "h.example:65536/a/b": ("h.example:65536/a", "h.example:65536/a/b", "h.example:65536"),
            "h.example:8x/a/b": ("h.example:8x/a", "h.example:8x/a/b", "h.example:8x", "h.example"),
            ":8443/a/b": (":8443/a", ":8443/a/b", ":8443"), "h.example/a%2Fb": ("h.example/a", "h.example/a%2fb"),
            "h.example:0443/x y": ("h.example/x%20y", "h.example:443", "h.example:", "h.example:0")}
        rounds = [(f"https://{url}", [kind + of for of in sections for kind in ("https://", "")])
                  for url, sections in told.items()]
        asked = left = 0
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            log = tmp / "asked"
            for n in range(80):
                url = rounds[n][0] if n < len(rounds) else request()
                sections = rounds[n][1] if n < len(rounds) else [section(url) for _ in range(25)]
                entries = [cch.ConfigEntry("f", "credential.helper", "")]
                for i, of in enumerate(sections):
                    asks = f"!echo {i} >>'{log.as_posix()}';:"
                    what = "helper" if n < len(rounds) or rng.random() < 0.9 else "username"
                    value = asks if n < len(rounds) else pick(("me", "Me")) if what == "username" else \
                        asks if rng.random() < 0.9 else ""
                    entries.append(cch.ConfigEntry("f", f"credential.{of}.{what}", value))
                    if rng.random() < 0.05:
                        entries.append(cch.ConfigEntry("f", "credential.helper", asks))
                config = ""
                for e in entries:
                    of, dot, what = e.key.removeprefix("credential.").rpartition(".")
                    quoted = of.replace("\\", "\\\\").replace('"', '\\"')
                    config += (f'[credential "{quoted}"]' if dot else "[credential]") + f'\n\t{what} = "{e.value}"\n'
                log.write_text("", encoding="utf-8")
                env = {**env_for(tmp, home_dir=tmp, gitconfig_path=gitconfig(tmp, config)),
                       "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": ""}
                r = subprocess.run(["git", "credential", "fill"], input=f"url={url}\n".encode(), env=env,
                                   capture_output=True, timeout=60, cwd=tmp)
                chain = cch.helper_chain(url, entries)
                self.assertIn(b"terminal prompts disabled", r.stderr, "precondition: git asked every helper")
                want = [f"!echo {i} >>'{log.as_posix()}';:" for i in log.read_text(encoding="utf-8").split()]
                self.assertEqual(chain, want, f"{url}\n{config}")
                asked += len(want)
                left += len(sections) - len(want)
        self.assertGreater(min(asked, left), 100, "precondition: git asks some and leaves some")
        host = [cch.ConfigEntry("f", "credential.https://my_host.helper", "x")]
        self.assertEqual(cch.helper_chain("https://my_host/a", host), ["x"])
        # nor is one with an encoded `/` in it: 2.43 reads a host and a path there, later versions do not
        encoded = "https://h.example%2fa%3a8443"
        host = [cch.ConfigEntry("f", "credential.https://h.example.helper", "x")]
        self.assertEqual(cch.helper_chain(encoded, host), [])
        entry, = cch.parse_credentials_file(encoded.replace("://", "://me:x@"))[0]
        self.assertEqual(cch._url_parts(entry.url.encode()), (b"https", None, b"h.example/a:8443", None))
        for refused in ("h.example", "https://h.example/a%0ab"):    # git is asked for no such URL
            entries = [cch.ConfigEntry("f", f"credential.{of}helper", "x") for of in (f"{refused}.", "h.example.", ".")]
            entries.append(cch.ConfigEntry("f", "credential.helper", "y"))
            self.assertEqual(cch.helper_chain(refused, entries), ["y"])

    def test_c79_a_store_target_ends_at_a_line_end_alone(self):
        """cmdkey writes in the console's code page: in code page 850 an `\u00e0` is the byte 0x85, U+0085 where the
        listing is read as Latin-1, and str.splitlines() cut the target there."""
        for end in ("\r\n", "\n"):
            listing = f"    Target: git:https://me:Zq7\u00e0rTx@h.example{end}    User: me{end}{end}    Target: b{end}"
            self.assertEqual([(e.target, e.user) for e in cch.parse_store_listing(cch.decode(listing.encode("cp850")))],
                             [("git:https://me:Zq7\x85rTx@h.example", "me"), ("b", "")])

    def judged(self, tmp: Path, creds: list[str], targets: list[str], *more: str, page="utf-8") -> tuple[int, str]:
        """(exit code, what is printed) of the check in this process, with these entries (the targets listed in the code
        page `page`), no helper that reads one, and the baseline of `tmp`."""
        home, lst = tmp / "userhome", tmp / "listing.txt"
        home.mkdir(exist_ok=True)
        (home / ".git-credentials").write_text("".join(c + "\n" for c in creds), encoding="utf-8")
        lst.write_text("".join(f"    Target: {t}\n    User: me\n\n" for t in targets), encoding=page)
        args = cch.parse_args(["--store-listing", str(lst), "--gh-config-dir", str(tmp / "no-gh"), "--baseline",
                               str(tmp / "baseline.json"), *more])
        said = io.StringIO()
        with mock.patch.dict(os.environ, env_for(tmp, home_dir=home), clear=True), contextlib.redirect_stdout(said), \
                contextlib.redirect_stderr(said), mock.patch.object(cch, "config_entries", lambda *_: []):
            return cch.run(args), said.getvalue()

    def test_c80_a_baseline_entry_covers_the_one_credential_it_names(self):
        """The coordinator's test of e2ca4238: with names hidden in the baseline's keys, an entry for one credential
        covered another that shows the same. A key is the name as it is, as before #329; where the name holds a secret
        there is none, and an older one covers nothing and is dropped."""
        cred = "https://me:x@{}".format
        a, b = cred("git-server01-production.corp.com"), cred("git-server02-production.corp.com")
        port = cred("git.example.com%3a8443")
        mine, other = "gh:github.com:anatoli-stepenko2024", "gh:github.com:somebody-elsewhere99"
        encoded = f"git:https://gh%70_{FAKE_PAT[4:]}@github.com"
        token, rotated = f"gh:github.com:{FAKE_PAT}", f"gh:github.com:{FAKE_PAT[:4]}{FAKE_PAT[:3:-1]}"
        scope, part = cred("github.com/@scope/a"), "https://me:Zq7rTx@9wVb2/x@github.com"
        uuids = [f"git:https://{c * 8}-1a2b-4c3d-8e9f-0123456789ab@dev.azure.com" for c in ("a1", "b2")]
        for what, known, keys, now, new in (
                ("another host added", [a], ["store-file:git-server01-production.corp.com"], [a, b], 1),
                ("in its place", [a], ["store-file:git-server01-production.corp.com"], [b], 1),
                ("listed before it", [a], ["store-file:git-server01-production.corp.com"], [b, a], 1),
                ("the host with a port", [cred("git.example.com")], ["store-file:git.example.com"], [port], 1),
                ("the host without it", [port], ["store-file:git.example.com%3a8443"], [cred("git.example.com")], 1),
                ("another account", [mine], [mine], [other], 1),
                ("another account before it", [mine], [mine], [other, mine], 1),
                ("another UUID", uuids[:1], uuids[:1], uuids[::-1], 1),
                ("a scope in the path", [scope], ["store-file:github.com"], [scope], 0),
                ("a malformed line's number", ["", "x"], ["store-file:line-2"], ["", part], 1),
                ("the names as they were", [a, port, mine, *uuids],
                 ["store-file:git-server01-production.corp.com", "store-file:git.example.com%3a8443", mine, *uuids],
                 [*uuids, mine, port, a], 0)):
            with self.subTest(what), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)

                def run(entries, *more):
                    return self.judged(tmp, [e for e in entries if not e.startswith("g")],
                                       [e for e in entries if e.startswith("g")], *more)
                code, said = run(known, "--update-baseline")
                self.assertEqual(code, 0, said)
                self.assertEqual(set(json.loads((tmp / "baseline.json").read_text(encoding="utf-8"))["entries"]),
                                 set(keys), "the keys are those the check wrote before")
                code, said = run(now)
                self.assertEqual(code, 1 if new else 0, said)
                self.assertIn(f"{new} NEW finding(s)" if new else f"{len(keys)} baselined", said)
        for what, known, now in (("a token", token, token), ("a rotated token", token, rotated),
                                 ("a percent-encoded token", encoded, encoded),
                                 ("a part of a password", part, part)):
            with self.subTest(what), tempfile.TemporaryDirectory() as td:
                tmp, baseline = Path(td), Path(td) / "baseline.json"
                key = known if known != part else "store-file:9wVb2"
                old = {key: "why", mine: f"why, https://me:{FAKE_PAT[4:]}@h"}
                baseline.write_text(json.dumps({"entries": old}), encoding="utf-8")
                entries = ([now], [mine]) if now == part else ([], [now, mine])
                for more in ([], ["--update-baseline", "--note", f"not {FAKE_PAT}"], []):
                    code, said = self.judged(tmp, *entries, *more)
                    self.assertEqual((code, "1 NEW finding(s)" in said), (1, True), said)
                    self.assertIn("no baseline entry can cover it", said)
                    self.assertNotIn("if it is known and acceptable", said)
                    self.assertEqual("1 older entr(ies) dropped" in said, bool(more), said)
                    self.assertNotIn(FAKE_PAT[4:], said)
                held = baseline.read_text(encoding="utf-8")
                self.assertEqual(json.loads(held)["entries"], {mine: "why, https://***@h"})
                self.assertNotIn(FAKE_PAT, held)

    def test_c86_a_persons_name_is_an_account(self):
        """The break tests of 358087e1 and 7a7c36d3: a user name with a space, then one such as `'t Hooft`, was taken
        for a password, so the triaged entry for it was dropped with its note and none could be made again. Its key is
        the name as it is, as before #329. No list of characters tells a name: a `:` before the last `@` tells a
        password, and what may hold one stays hidden, which the message says."""
        for name in ("O'Brien", "O\u2019Brien", "Jane Doe", "Jane van der Doe", "Personal Access Token",
                     "o'brien%40corp.com", "o'brien@corp.com", "CORP\\Jane Doe", "CORP\\O'Brien", "J\u00fcrgen D'Arc",
                     "plain.name", "jane@corp.com", "O%27Brien", "Jane%20Doe", "van 't Hoff", "'t Hooft", "Doe, Jane",
                     "Jane Doe (Work)", "Jane  Doe", " Jane ", "Jane~Doe!=$&*;", "CORP\\jane@corp.com",
                     "jane@localhost",
                     "\u0930\u093e\u0939\u0941\u0932", "Jose\u0301", "\u0645\u062d\u0645\u062f \u0639\u0644\u064a",
                     "\u0645\u06cc\u200c\u0646\u0627", "\u200f\u05d3\u05d5\u05d3\u200e", "\uae40\ubbfc\uc218",
                     "\u0e2a\u0e21\u0e0a\u0e32\u0e22 \u0e43\u0e08\u0e14\u0e35", "\u674e\u3000\u5c0f\u9f8d",
                     "Zo\u00eb \U0001f469\u200d\U0001f4bb", "\u0930\u093e@\u092d\u093e\u0930\u0924.example"):
            for before in ("git:https://", "git:"):
                target = f"{before}{name}@git.example.com"
                with self.subTest(target), tempfile.TemporaryDirectory() as td:
                    tmp, baseline = Path(td), Path(td) / "baseline.json"
                    entries = {target: f"class=stale-git-credential; {target} is known"}
                    code, said = self.judged(tmp, [], [target])
                    self.assertEqual((code, f"stale-git-credential: {target}\n" in said), (1, True), said)
                    self.assertIn("if it is known and acceptable", said)
                    baseline.write_text(json.dumps({"entries": entries}), encoding="utf-8")
                    for more in ([], ["--update-baseline"], []):
                        code, said = self.judged(tmp, [], [target], *more)
                        self.assertEqual((code, "dropped" in said), (0, False), said)
                        self.assertEqual(json.loads(baseline.read_text(encoding="utf-8"))["entries"], entries)
                    baseline.unlink()
                    code, said = self.judged(tmp, [], [target], "--update-baseline", "--note", f"{target} is known")
                    self.assertEqual(code, 0, said)
                    self.assertEqual(json.loads(baseline.read_text(encoding="utf-8"))["entries"], entries)
        word = "Zq7rTx"
        for name in (f"me:{word} 9wVb2", f"me:{word}", f"me:p@{word}", f"me:p@{word}.x y", f"Jane Doe:{word}",
                     f"O'Brien:{word}'s", f"CORP\\Jane Doe:{word}", f"jane@corp.com:{word}", f":{word}",
                     f"p@{word} word", f"Jane\t{word}", f"Jane\x7f{word}", f"Jane/{word}",
                     f"CORP\\Jane\\{word}", f"Jane@x@{word}"):
            for before in ("git:https://", "git:"):
                with self.subTest(before + name):
                    self.assertEqual(cch.shown_key(f"{before}{name}@h.example"), f"{before}***@h.example")
        for name in (f"Jane {FAKE_PAT}", f"{FAKE_PAT} Doe", f"O'{FAKE_PAT}", f"Jane gh%70_{FAKE_PAT[4:]}"):
            with self.subTest(name), tempfile.TemporaryDirectory() as td:
                for more in ([], ["--update-baseline", "--note", "x"]):
                    code, said = self.judged(Path(td), [], [f"git:https://{name}@h.example"], *more)
                    self.assertEqual(code, 1, said)
                    self.assertNotIn(FAKE_PAT[4:], said)
                    self.assertIn("its name may hold a password or a token", said)
        # a `://`, `git:` or `gh:` in a password begins no name
        for mark in ("://", "git:", "gh:", "git:https://", "gh:h:", " git:", " gh:", " https://"):
            for before in ("git:https://", "git:", "gh:github.com:", "https://", ""):
                target = f"{before}Jane Doe:{word}{mark}9wVb2 x@h.example"
                with self.subTest(target):
                    self.assertEqual(cch.shown_key(target), f"{before}***@h.example")
                    if before:      # a line and a note are judged word by word, so a space ends a password there
                        note = f"see {before}me:{word}{mark}9wVb2'x@h.example"
                        want = note if " " in mark else f"see {before}***@h.example"
                        self.assertEqual(cch.noted(note), want)
                        self.assertEqual(cch.printed(note), want)
        # so a note keeps its text behind a port, and the stored ones stay as they are
        notes = {f"git:https://me@h{n}.example": f"class=stale-git-credential; {note}" for n, note in enumerate((
            "\u201chttps://jira.corp.com:8443\u201d has the ticket, triaged with jane@corp.com",
            "https://h.example:8443's old server, ask jane@corp.com", "https://h.example:8443->https://n.example, j@x.y",
            "https://h.example:8443\u3002\u62c5\u5f53 jane@c.example", "(https://h.example:8443), gh:h.example:me: j@x.y",
            "https://h.example:port or git:github.com:me/a.git, ask jane@x.y", "https://h.example/a (jane@corp.com)"))}
        with tempfile.TemporaryDirectory() as td:
            tmp, baseline = Path(td), Path(td) / "baseline.json"
            cch.save_baseline(baseline, notes, "")
            before = baseline.read_bytes()
            self.assertEqual(json.loads(before)["entries"], notes)
            code, said = self.judged(tmp, [], list(notes), "--update-baseline")
            self.assertEqual((code, baseline.read_bytes()), (0, before), said)
        # a listing in the console's code page: its bytes read as Latin-1 are the key, as before #329
        for page, name in (("cp850", "Jos\u00e9"), ("cp437", "J\u00fcrgen M\u00fcller"),
                           ("cp850", "Nicol\u00e0 \u00c5s"),
                           ("cp866", "\u0418\u0432\u0430\u043d \u041f\u0435\u0442\u0440\u043e\u0432"),
                           ("cp932", "\u7530\u4e2d \u592a\u90ce"), ("cp932", "\u30d5\u30a1\u30f3")):
            with self.subTest(name, page=page), tempfile.TemporaryDirectory() as td:
                tmp, baseline = Path(td), Path(td) / "baseline.json"
                target = f"git:https://{name}@git.example.com"
                notes = {target.encode(page).decode("latin-1"): "class=stale-git-credential; known"}
                cch.save_baseline(baseline, notes, "")
                before = baseline.read_bytes()
                for more in ([], ["--update-baseline"], []):
                    code, said = self.judged(tmp, [], [target], *more, page=page)
                    self.assertEqual((code, baseline.read_bytes()), (0, before), said)
                self.assertEqual(json.loads(before)["entries"], notes)
                code, said = self.judged(tmp, [], [f"git:https://{name}:{word}@h.example"], page=page)
                self.assertEqual((code, word in said), (1, False), said)
        for key in ("git:https://Jane Doe@github.com/@scope/a", "gh:https://O'Brien@h.example", "url.https://' '@h.x"):
            self.assertEqual(cch.shown_key(key), key)
        for said in ("digit:https://O'Brien@h.example", "high:https://O'Brien@h.example"):
            self.assertEqual(cch.printed(said), said)
        for host in ("\u0930\u093e\u091c.example", "%e0%a4%b0%e0%a4%be.example", "Jose\u0301.example"):
            self.assertEqual(cch.shown_key(f"store-file:{host}"), f"store-file:{host}")
            entry, = cch.parse_credentials_file(f"https://me:x@{host}/a")[0]
            self.assertTrue(entry.named, host)

    def test_c81_the_verdict_is_that_of_the_keys_as_they_are(self):
        """For random sets of ordinary entries and baselines, exactly those are new whose name, as the entry has it, the
        baseline does not hold; whatever it looks like."""
        rng = random.Random(81)
        names = ("github.com", "git.example.com", "git-server01-production.corp.com",
                 "git-server02-production.corp.com", "internationalbusinessmachines.ghe.com",
                 "s" + "k-bratislava-gitlab-server01", "a1b2c3d4e5f6a7b8c9d0.example",
                 "git.example.com%3a8443", "git.example.com%3a8444", "%5b%3a%3a1%5d", "b%c3%bccher.example")
        users = ("", "me", "TheRealAnatoliStepenko", "anatoli-stepenko2024", "a1b2c3d4-1a2b-4c3d-8e9f-0123456789ab")
        entries = {f"https://me:x{n}@{h}{rest}": f"store-file:{h}" for n, h in enumerate(names) for rest in ("", "/a")}
        entries |= {f"{scheme}://me:x@{h}": f"store-file:{h}" for scheme in ("http", "smtp") for h in names[:3]}
        entries |= {f"gh:github.com:{u}": f"gh:github.com:{u}" for u in users}
        entries |= {f"git:https://{u}{'@' if u else ''}{h}": f"git:https://{u}{'@' if u else ''}{h}"
                    for u in users for h in names[:5]}
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for n in range(150):
                now = rng.sample(sorted(entries), rng.randint(1, 8))
                known = {key for key in entries.values() if rng.random() < 0.7}
                (tmp / "baseline.json").write_text(json.dumps({"entries": dict.fromkeys(known, "why")}),
                                                   encoding="utf-8")
                new = [e for e in now if entries[e] not in known]
                code, said = self.judged(tmp, [e for e in now if e[0] != "g"], [e for e in now if e[0] == "g"])
                self.assertEqual(code, 1 if new else 0, (now, known, said))
                if new:
                    self.assertIn(f": {len(new)} NEW finding(s)", said, (now, known))
                for e in new:
                    self.assertIn(f": {entries[e]}\n", said)

    def test_c82_random_secrets_in_every_field_never_show(self):
        """A random secret in every field this check reads, and no 6 characters of it in what it prints or in the
        baseline: a token of a known form where a name can stand, any password where a password stands."""
        rng = random.Random(82)
        letters = string.ascii_letters
        b64 = letters + string.digits + "-_"

        def some(alphabet: str, low: int, high: int) -> str:
            return "".join(rng.choice(alphabet) for _ in range(rng.randint(low, high)))

        def token() -> str:
            return rng.choice((lambda: some("0123456789abcdef", 40, 40), lambda: "gh" + "p_" + some(letters, 36, 36),
                               lambda: "h" + "f_" + some(letters, 34, 34),
                               lambda: "s" + "k-ant-api03-" + some(b64, 80, 80) + "aA1",
                               lambda: "glp" + "at-" + some(b64, 27, 27) + ".01." + some(letters, 9, 9)))()

        def maybe_encoded(name: str) -> str:
            i = rng.randrange(len(name))
            return f"{name[:i]}%{ord(name[i]):02x}{name[i + 1:]}" if rng.random() < 0.4 else name

        def password() -> str:
            return some(letters + string.digits, 1, 1) + some(b64 + "@/: ?#%&=+!$'()*,;[]~\u00e0", 8, 30) + "x"
        fields = ("token=", "access_token=", "x-%61uth-key=", "auth[token]=", "a=b/", "a:", "")
        creds = (lambda p, t: f"https://me:{p}@github.com", lambda p, t: f"https://{t}@github.com",
                 lambda p, t: f"https://me:x@{t}", lambda p, t: f"https://me:x@{t}.example.com:8443/a",
                 lambda p, t: f"https:me:{p}@github.com", lambda p, t: f"{p}")
        targets = (lambda p, t: f"git:https://me:{p}@h.example", lambda p, t: f"git:me:{p}@h.example",
                   lambda p, t: f"git:https://{t}@h.example", lambda p, t: f"git:https://h.example/{t}",
                   lambda p, t: f"git:https://me@h.example/a?private_token={t}&b=c", lambda p, t: f"gh:github.com:{t}",
                   lambda p, t: f"git:https://h.example/a{rng.choice('?#')}{rng.choice(fields)}{p}",
                   lambda p, t: f"git:https://me@h.example/a{rng.choice('?#;&')}{rng.choice(fields[:3])}{p}@{t}",
                   lambda p, t: f"git:me:{p}://{t}@h.example", lambda p, t: f"gh:h?token={p}:{t}",
                   lambda p, t: f"gh:{t}:me", lambda p, t: f"https://me:{p}@h.example", lambda p, t: f"other {t}")
        hosts = (lambda p, t: f"github.com:\n    oauth_token: {p}",
                 lambda p, t: f"github.com:\n    user: me\noauth_token: {p}",
                 lambda p, t: f"{t}:\n    user: me", lambda p, t: f'"{t}":\n    user: me',
                 lambda p, t: f"oauth_token {t}:\n    user: me", lambda p, t: f"github.com:\n    user: {t}",
                 lambda p, t: f"github.com:\n    users:\n        {t}:\n            oauth_token: {p}")
        codes = set()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home, lst, baseline, gh = tmp / "userhome", tmp / "listing.txt", tmp / "baseline.json", tmp / "gh"
            home.mkdir()
            gh.mkdir()
            env = env_for(tmp, home_dir=home, gitconfig_path=gitconfig(tmp, ""))
            for n in range(150):
                secrets = [(password(), maybe_encoded(token())) for _ in range(8)]
                made = iter(secrets)
                helper = next(made)
                config = [cch.ConfigEntry("file:x", "credential.helper", rng.choice(
                    ("store", f"!f() {{ echo password={helper[0]}; }}; f", f"/opt/helper {helper[1]}", helper[1])))]
                (home / ".git-credentials").write_text(
                    "".join(rng.choice(creds)(*next(made)) + "\n" for _ in range(3)), encoding="utf-8", newline="")
                names = [rng.choice(targets)(*next(made)) for _ in range(3)] + ["gh:github.com:stale"]
                # as cmdkey prints it, in a code page of the console's
                lst.write_bytes("".join(f"    Target: {t}\r\n    User: me\r\n" for t in names).encode("cp850"))
                (gh / "hosts.yml").write_text(rng.choice(hosts)(*next(made)) + "\n", encoding="utf-8")
                baseline.write_text(json.dumps({"entries": {names[0]: "x"}} if n % 2 else {}), encoding="utf-8")
                said = io.StringIO()
                read = [e.target for e in cch.parse_store_listing(cch.decode(lst.read_bytes()))]
                note = f"seen: {read[0]}, {read[1]}; https://h.example/a/pull/3#issue-1"
                for more in ([], ["--update-baseline", "--note", note]):
                    args = cch.parse_args(["--store-listing", str(lst), "--gh-config-dir", str(gh), "--baseline",
                                           str(baseline), *more])
                    with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(said), \
                            contextlib.redirect_stderr(said), \
                            mock.patch.object(cch, "config_entries", lambda *_: config):
                        code = cch.run(args)
                    codes.add(code)
                # an older baseline's key stays as it was where the update was refused
                held = said.getvalue() + (baseline.read_text(encoding="utf-8") if code != 2 else "")
                for secret in {part for pair in secrets for part in pair}:
                    for i in range(len(secret) - 5):
                        self.assertNotIn(secret[i:i + 6], held, f"round {n}, of {secret!r}")
        self.assertLessEqual({1, 2}, codes, "precondition: the rounds reach findings and refusals")

    def test_c83_what_is_shown(self):
        """A name shows as it is, whatever it looks like, and a password or a known token beside it or in its place does
        not; nothing changes in what is shown already. A line that forgets shown() is covered by printed()."""
        password, uuid = "Zq7rTx" + "9wVb2", "a1b2c3d4-1a2b-4c3d-8e9f-0123456789ab"
        for key, want in (("git:https://github.com", None), ("git:https://me@github.com", None),
                          ("git:https://DOM\\me@h.example", None), ("git:https://h.example:8443/a/b.git", None),
                          ("git:https://me@example.com@dev.azure.com", None),
                          (f"git:https://{uuid}@dev.azure.com", None),
                          ("git:https://me@github.com/@scope/pkg", None), ("git:git@github.com:me/a", None),
                          ("git:https://h.example/x?a=b", "git:https://h.example/x?***"),
                          ("gh:github.com:TheRealAnatoliStepenko", None),
                          ("store-file:internationalbusinessmachines.ghe.com", None), ("store-file:line-3", None),
                          ("store-file:s" + "k-bratislava-gitlab-server01", None), ("store-file:[2001", None),
                          ("store-file:%5b%3a%3a1%5d%3a8443", None), ('hosts.yml:"my_host-1"', None),
                          ("plaintext-file:a key@home?.txt", None), ("commit:hosts-token:github.com", None),
                          ("git:https://me:a@b/c d@h.example/x", "git:https://***@h.example/x"),
                          (f"git:me:{password}://a@h.example", "git:***@h.example"),
                          ("git:https://h.example/x;sig=Zq7rTx&a=b", "git:https://h.example/x;***"),
                          ("git:https://h.example/R&D/a;b=c", None),
                          ("git:https://me:a?b@h.example", "git:https://***"),
                          ("git:me:a#b@h.example", "git:***"), ("gh:h.example:me:Zq7rTx@x", "gh:h.example:***@x"),
                          ("gh:h?token=a#Zq:7rTx", "gh:h?***"),
                          ("git:git://me@h.example/a", None), ("legit://me@h.example/a", None),
                          ("url.git://me@h.example/.insteadof", None), ("store-file:h%3aZq7rTx", "store-file:***"),
                          ("git:https://h.example/x?***Zq7rTx", "git:https://h.example/x?***"),
                          ("other?token=a;Zq7rTx://h.example", "other?***"),
                          ("other a?token=Zq@7rTx", "***"),
                          ("store-file:h.example?a", "store-file:***"), ("store-file:h.example#a", "store-file:***"),
                          (f"git:https://h.example/{FAKE_PAT}", "git:https://h.example/***"),
                          (f"plaintext-file:{FAKE_PAT}.txt", "plaintext-file:***.txt"),
                          (f"git:https://gh%70_{FAKE_PAT[4:]}@github.com", "git:https://***@github.com"),
                          (f"git:https://h.example/{FAKE_PAT[:-9]}%41{FAKE_PAT[-8:]}", "git:https://h.example/***"),
                          (f"gh:github.com:%67hp_{FAKE_PAT[4:]}", "gh:github.com:***"),
                          (f"store-file:%67hp%5f{FAKE_PAT[4:]}", "store-file:***"),
                          (f"hosts.yml:gh%70_{FAKE_PAT[4:]}", "hosts.yml:***"),
                          (f"plaintext-file:gh%70_{FAKE_PAT[4:]}", "plaintext-file:***"),
                          ("gh:github.com:h" + "f_" + "aBcDeF" * 6, "gh:github.com:***"),
                          ("gh:github.com:n" + "pm_" + "aB1cD2" * 6, "gh:github.com:***"),
                          ("gh:github.com:hf_internationalbusinessmachinescorp", None),
                          ("gh:github.com:npm_internationalbusinessmachinescorp", None),
                          (f"store-file:{password}@h", "store-file:***"), ("store-file:a b", "store-file:***"),
                          (f"store-file:{'0a' * 20}", "store-file:***"),
                          ("hosts.yml:oauth_token Zq7rTx", "hosts.yml:***")):
            with self.subTest(key):
                self.assertEqual(cch.shown_key(key), key if want is None else want)
                self.assertEqual(cch.printed(cch.shown_key(key)), cch.shown_key(key))
        self.assertEqual(cch.printed(f"a new message: {FAKE_PAT} at /var/{uuid}: git:https://me:{password}@h.example"),
                         f"a new message: *** at /var/{uuid}: git:https://***@h.example")
        self.assertEqual(cch.printed(f"a new message: gh%70_{FAKE_PAT[4:]}"), "a new message: ***")
        # nor does a message lose the words around a URL, or a note its link
        for said in ('delete it (`cmdkey /delete:"git:https://h.example/x?***"`)', "for https://***: (none)",
                     "for https://me@h.example:8443/a/b.git \u2014 effective chain", "git: not found, gh: neither",
                     'cmdkey /delete:"git:***@h.example"  (or gh:h?***)', "git:me@h.example gh:github.com:me@x.y",
                     "git:https://github.com, (not git:/gh: targets), gh:github.com:octo; C:\\a\\b at 10:30",
                     "digit:5 high:2 me:a@b"):
            self.assertEqual(cch.printed(said), said)
            self.assertEqual(cch.noted(said), said)
        for said, want in (("a git:me:Zq7rTx@h b", "a git:***@h b"), ("gh:h?token=ab#Zq7rTx b", "gh:h?*** b"),
                           ('cmdkey /delete:"git:me:Zq7rTx@h"', 'cmdkey /delete:"git:***@h"'),
                           ("target=git:h/x#Zq7rTx", "target=git:h/x#***"), ("gh:h:me:Zq7rTx@x", "gh:h:***@x")):
            self.assertEqual(cch.printed(said), want)
            self.assertEqual(cch.noted(said), want)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home, lst = tmp / "userhome", tmp / "listing.txt"
            home.mkdir()
            targets = ("git:me:Zq@h", "git:me:Zq@h 7rTx@h.example", "git:https://h.example")
            lst.write_text("".join(f"    Target: {t}\n    User: me\n\n" for t in targets), encoding="utf-8")
            r = run_cli(tmp, env_for(tmp, home_dir=home, gitconfig_path=gitconfig(tmp, "")), "--store-listing",
                        str(lst), "--gh-config-dir", str(tmp / "no-gh"), "--update-baseline",
                        "--note", f"as {targets[1]} is")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            doc = json.loads((tmp / "baseline.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["entries"], {targets[2]: "class=stale-git-credential; as git:***@h.example is"})
            self.assertEqual(doc["last_update_note"], "as git:***@h.example is")
        self.assertEqual(cch.printed("for git:me:Zq7rTx://9wVb2@h: https://h/x?t=Zq7rTx@9wVb2; https://h/#Zq7rTx"),
                         "for git:***@h: https://*** https://h/#***")
        link = "triaged: https://h.example/a/pull/3?tab=files#issue-1  and git:https://me@h.example"
        self.assertEqual(cch.noted(link), link)
        self.assertEqual(cch.noted("a https://h/#access_token=Zq7rTx b https://h/?t=Zq7rTx@9wVb2"),
                         "a https://h/#*** b https://***")
        # a secret is hidden wherever in a long name it is known for one
        for n in (1, 41, 65, 201, 5000):
            for text, want in ((f"?{'a' * n}token=Zq7rTx", f"?{'a' * n}token=***"),
                               (f"?token{'a' * n}=Zq7rTx&b=c", f"?token{'a' * n}=***&b=c"),
                               (f"?{'a' * n}=b?%74oken=Zq7rTx", f"?{'a' * n}=b?%74oken=***"),
                               (f"?{'a' * n}%ccred=Zq:{FAKE_PAT}:7rTx", f"?{'a' * n}%ccred=***"),
                               ("h" + "f_" + "a" * (n + 15) + "B", "***"), ("n" + "pm_" + "a" * (n + 15) + "B", "***"),
                               ("s" + "k-" + "a" * (n + 15) + "-Bc1x", "***"),
                               ("s" + "k-" + "1" * (n + 15) + "-aB-x", "***"),
                               (f"sk-{'a-' * n}{'0a' * 20}", f"sk-{'a-' * n}***"),
                               ("h" + "f_eyJ" + "aB" * (n + 9) + "_cD", "***")):
                with self.subTest(text[:12], n=n):
                    self.assertEqual(cch.printed(text), want)
                    self.assertEqual(cch.shown_key(f"git:https://h.example/{text}"),
                                     f"git:https://h.example/{'?***' if text[0] == '?' else want}")
        # a long name is read in linear time: a pattern that looks ahead to its end took over 10 s for these
        began = time.monotonic()
        for part in ("s" + "k-", "s" + "k-a-", "://", "token", "h" + "f_", "n" + "pm_", "%70", "a.", "/a", "?", "?a=b",
                     "?key="):
            for name in (part * (48000 // len(part)), "://" + part * (48000 // len(part)) + "@h",
                         "?" + part * (48000 // len(part))):
                cch.shown_key(f"git:{name}")
                cch.printed(name)
        self.assertLess(time.monotonic() - began, 10)
        # an `@` after the host: a path's, or the password's
        for line, named in (("https://me:x@github.com/@scope/a", True), ("https://me:x@github.com/a/@types/node", True),
                            ("https://me:Zq7rTx@9wVb2/x@github.com", False), ("https://me:Zq7rTx@9w.Vb2/x@host", False),
                            ("https://me:Zq7rTx@9w.Vb2/@github.com", False), ("https://me:Zq7rTx@9wVb2/@host", False),
                            ("https://me:Zq7rTx@9w.Vb2?x@github.com", False), ("https://me:x@h:Zq7rTx", False)):
            self.assertEqual([e.named for e in cch.parse_credentials_file(line)[0]], [named], line)

    def test_c87_two_baseline_updates_at_the_same_time_keep_each_other_s_rows(self):
        """As test_a42 of tools/test_app_db_secrets.py: the one that wrote last dropped the other's rows."""
        update = ("--update-baseline", "--note", "one")
        with tempfile.TemporaryDirectory() as td:
            tmp, baseline = Path(td), Path(td) / "baseline.json"

            def rows():
                return set(json.loads(baseline.read_text(encoding="utf-8"))["entries"])
            targets, runs = [f"gh:h{n}.example:me" for n in range(6)], []
            for n, target in enumerate(targets):
                (tmp / f"{n}.txt").write_text(f"    Target: {target}\n", encoding="utf-8")
                runs.append(subprocess.Popen(
                    [sys.executable, str(TOOL), "--store-listing", str(tmp / f"{n}.txt"), "--gh-config-dir",
                     str(tmp / "no-gh"), "--baseline", str(baseline), *update], env=env_for(tmp),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
            for run in runs:
                said = run.communicate(timeout=60)[0]
                self.assertEqual(run.returncode, 0, said)
            self.assertEqual(rows(), set(targets))
            # and without a race: a row that another run wrote after this one had read the baseline stays
            real = cch.hygiene_findings

            def findings(*args):
                cch.save_baseline(baseline, {**cch.load_baseline(baseline), "gh:late.example:me": "why"}, "")
                return real(*args)
            with mock.patch.object(cch, "hygiene_findings", findings):
                self.assertEqual(self.judged(tmp, [], ["gh:mine.example:me"], *update)[0], 0)
            self.assertEqual(rows(), {*targets, "gh:late.example:me", "gh:mine.example:me"})
            before = baseline.read_bytes()
            with cch.cads._baseline_lock(baseline), mock.patch.object(cch.cads, "LOCK_WAIT_S", 0.1):
                code, said = self.judged(tmp, [], ["gh:new.example:me"], *update)
            self.assertEqual((code, "still locked by another run" in said, baseline.read_bytes()), (2, True, before))

    def test_c88_a_baseline_that_is_held_for_a_moment_is_tried_again_and_one_that_cannot_be_looked_up_is_not_empty(self):
        update = ("--update-baseline", "--note", "one")

        def refusing(real, times):
            def act(*args, **kwargs):
                calls.append(1)
                if len(calls) <= times:
                    raise PermissionError(13, "Access is denied")
                return real(*args, **kwargs)
            return act
        with tempfile.TemporaryDirectory() as td:
            tmp, baseline = Path(td), Path(td) / "baseline.json"
            cch.save_baseline(baseline, {"gh:old.example:me": "why"}, "")
            for n, (where, name) in enumerate(((os, "replace"), (Path, "read_text"))):
                for times, code, wait_s in ((2, 0, 60), (10 ** 6, 2, 0.3)):
                    calls, before = [], baseline.read_bytes()
                    with self.subTest(name, times=times), mock.patch.object(cch.cads, "_WINDOWS", True), \
                            mock.patch.object(cch.cads, "READ_WAIT_S", wait_s), \
                            mock.patch.object(cch.cads, "REPLACE_WAIT_S", wait_s), \
                            mock.patch.object(where, name, refusing(getattr(where, name), times)):
                        got, said = self.judged(tmp, [], [f"gh:h{n}.example:me"], *update)
                    self.assertEqual(got, code, said)
                    if code:
                        self.assertIn("Access is denied", said)
                        self.assertEqual(baseline.read_bytes(), before)
            if os.name == "posix":      # a link loop: Path.is_file() says no
                baseline.unlink()
                baseline.symlink_to(baseline.name)
                self.assertEqual(self.judged(tmp, [], ["gh:h.example:me"], *update)[0], 2)

    def test_c89_a_name_whose_letters_hold_a_backslash_or_an_at_sign_in_a_code_page_is_a_name(self):
        """Code page 932: the second byte of the last letter of these is 0x5C, read as a domain's end; the entry was taken
        to hold a password, so none was recorded and an older one was dropped. 0x40 reads as the end of a password."""
        word = "Zq7rTx"
        for page, names in (("cp932", ("\u4f0a\u80fd", "\u4f0a\u4e88", "\u8868@corp.com", "CORP\\\u80fd\u767b", "CORP\\\u4f0a\u80fd",
                                       "\u80fd\u767b", "\u4f0a\u80fd \u592a\u90ce", "\u30bd", "\u9414", "\u84ee", "\u5eb7\u5b97")),
                            ("cp936", ("\u8aa0", "CORP\\\u8aa0")),
                            ("cp950", ("\u8a31\u529f", "CORP\\\u8a31\u5927\u660e", "\u738b\u4e00", "\u529f@corp.com"))):
            for name in names:
                with self.subTest(name, page=page), tempfile.TemporaryDirectory() as td:
                    target = f"git:https://{name}@git.example.com"
                    key = target.encode(page).decode("latin-1")
                    self.assertEqual(self.judged(Path(td), [], [target], page=page)[0], 1)
                    for more in (["--update-baseline", "--note", "known"], [], ["--update-baseline"], []):
                        code, said = self.judged(Path(td), [], [target], *more, page=page)
                        self.assertEqual((code, "dropped" in said), (0, False), said)
                        held = json.loads((Path(td) / "baseline.json").read_text(encoding="utf-8"))["entries"]
                        self.assertEqual(list(held), [key])
                    for secret in (f"{name}:{word}", f"{name}:p@{word}"):
                        code, said = self.judged(Path(td), [], [f"git:https://{secret}@h.example"], page=page)
                        self.assertEqual((code, word in said), (1, False), said)
        # an accented letter and what follows it can be read as one letter of such a page; the rest is not shown for that
        for name in (f"CORP\\Jos\u00e9\\{word}", f"CORP\\\u00e9\\{word}", f"CORP\\Bj\u00f6\\!{word}", f"Jos\u00e9@!{word}",
                     f"\u00e9@!{word}", f"\u00e9\\_{word}\\x"):
            with self.subTest(name):
                self.assertEqual(cch.shown_key(f"git:https://{name}@h.example"), "git:https://***@h.example")


if __name__ == "__main__":
    unittest.main(verbosity=2)
