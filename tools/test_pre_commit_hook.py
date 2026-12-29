#!/usr/bin/env python3
"""Tests for .githooks/pre-commit: the gate sees exactly the content being committed, and
the hook leaves the user's checkout alone, merge and sequencer state included.

The hook used to isolate the staged tree with `git stash push --include-untracked
--keep-index`. With an untracked file or an unstaged change in the tree, the stash's reset
deleted MERGE_HEAD, MERGE_MSG and MERGE_MODE (or CHERRY_PICK_HEAD / REVERT_HEAD) while the
commit was being made: the merge commit died on the missing MERGE_HEAD, a cherry-pick or
revert commit lost its message, and committing again recorded one parent where two were
meant, or the committer as the author of a picked commit. It also refused every
`git commit -a` and `git commit -- <paths>` outright, since it ignored the index git names in
GIT_INDEX_FILE. The hook now runs the gate in a temporary worktree checked out from that
index, and these tests pin it:

  1. merge, cherry-pick and revert, each finished with `git commit --no-edit` and with
     `--continue`, and a `git commit` during a rebase stop, each with an untracked file and
     with an unstaged change: the commit has its parents, message and author, the state is
     consumed only by the commit, and the untracked or unstaged file is untouched;
  2. a failing gate still refuses the commit, leaves the merge or sequencer state as it was,
     and the retry after a passing gate records the real merge;
  3. a clean tree still commits, and a failing gate on clean content refuses;
  4. the gate sees what `commit -a`, `--include`, `commit -- <paths>` (`--only`) and
     `commit --amend` commit, not the stale index, and never sees an unstaged change; a refused
     commit leaves the index as it was; symbolic links and line endings are
     checked out as CI checks them out, whatever the user's config says, with the attributes
     of the tree being committed, whatever tree GIT_ATTR_SOURCE or attr.tree names (break
     test of d8f143e), and the gate is given no GIT_ATTR_SOURCE; a submodule is gated
     by the commit it records, and is not checked out even with submodule.recurse set, and
     another one staged during the gate refuses the commit; replacement objects
     (refs/replace) are applied neither to the gate's checkout nor to what the gate reads
     through git, history included (GIT_NO_REPLACE_OBJECTS=1), so the gate sees the objects
     the commit and its history record, as CI does;
  5. a first commit (no HEAD) is gated the same way, in a temporary worktree on the index,
     whatever the working tree holds; content that assume-unchanged hides from `git diff` is
     gated as staged;
  6. fail-closed setup: no temporary directory, a gate missing from the commit, a commit from
     a linked worktree or a checkout with a separate git directory (both commit), a checkout
     whose path ends in a newline or a carriage return (commits, and the gate is told that
     path), a git directory named only from outside the checkout (refused before anything is
     made), a
     broken gate worktree, a worktree that cannot be removed and a temporary directory the
     hook can no longer reach (non-root only), named also where rm exits 0 saying nothing of
     it, as macOS's does, and
     an interrupt during the gate, which leaves nothing behind. The hook runs no
     tool but git, bash, python3, mktemp, cp and rm, and without any of the last three the
     commit is refused. While the hook
     removes its worktree it is paused (an rm on PATH waits for the test): Ctrl-C to the whole
     commit then leaves nothing behind, and a signal to the hook alone (INT, TERM, HUP) still
     refuses the commit after the removal finishes. Ctrl-C as the removal starts, before its
     subshell ignores signals, leaves nothing behind either, nor does a second signal as
     cleanup starts in the hook's exit, after a refusal or an interrupt (a DEBUG trap given
     through BASH_ENV stalls the hook there: break test of b4d4afe, H1);
  7. content staged while the gate runs, or while the hook removes its worktree, refuses the
     commit: a plain `git commit` does not hold the index lock while its hooks run, and would
     commit it ungated. An intent-to-add entry, which the commit does not record, does not;
  8. the gate is told where the user's checkout is (--local-state-root), so the checks that
     audit local state git does not track read it there too (tools/test_run_regression.py);
  9. a sparse checkout is gated in full, files outside it included; a split index and the
     repository's config are left as they were;
 10. no variable that points git at a repository (`git rev-parse --local-env-vars`, less
     command-line config) reaches the gate from the caller; the hook sets one of them,
     GIT_NO_REPLACE_OBJECTS=1, itself (item 4). GIT_COMMON_DIR, GIT_CONFIG, GIT_OBJECT_DIRECTORY
     or GIT_DIR naming the user's own repository commits, or is refused by a failing gate,
     and either way the user's config, refs and worktrees are as they were, though the gate's
     tests set an identity in a scratch repository of their own: with GIT_COMMON_DIR or
     GIT_CONFIG in the gate, that identity was written to the user's config; it is now the
     scratch repository's own. GIT_COMMON_DIR naming another repository is refused before
     anything is made;
 11. ~/.gitconfig reaches nothing in the gate (HOME is the gate's checkout). An
     XDG_CONFIG_HOME the caller set reaches the gate's checks, as documented, and not its
     tests, which read an empty file in place of personal config (tools/git_env.py). The
     real gate runs its two home checks on the committed tree and on the user's checkout,
     which they take as their home (tools/test_run_regression.py HomeChecks), and they take
     USERPROFILE as the home where it is set (tools/test_credential_hygiene.py C12, C21); the
     stub gate here records only the environment the hook gives the gate;
 12. a file system monitor that core.fsmonitor in the user's config names (a program, or git's
     own daemon on macOS and Windows) runs for nothing in the gate's checkout: not for the
     hook's git there, and not for the gate's, as a check or a test runs it (break test of
     08f6ac5, H5);
 13. the gate's Python, and the `python3` of its PATH, import nothing from the user's checkout,
     where the caller's do (PYTHONPATH, an editable install): a module the commit lacks refuses
     it (the coordinator's test of 4a278f3, A1).

Every case gives the hook a stub gate (tools/run_regression.py in the scratch repository)
that records what it saw outside the repository, and its own TMPDIR, so a temporary
worktree left behind is caught. On Windows too, under Git for Windows' bash (the Windows CI job),
but for the cases that send POSIX signals to a process group, which Windows does not have.
"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import venv
from pathlib import Path

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

TOOLS = Path(__file__).resolve().parent
HOOK = TOOLS.parent / ".githooks" / "pre-commit"
STATE = ("MERGE_HEAD", "MERGE_MSG", "MERGE_MODE", "CHERRY_PICK_HEAD", "REVERT_HEAD",
         "REBASE_HEAD", "rebase-merge")
MARKER = "FAIL-" + "THE-GATE"  # content that makes the stub gate fail, wherever it is

# The stub gate. It records what it saw, then fails when the control file says so or when
# any file it can see holds MARKER. Paths are filled in per scratch repository.
STUB_GATE = r'''
import json, os, pathlib, shutil, signal, subprocess, sys, time
RECORD = pathlib.Path({record!r})
CONTROL = pathlib.Path({control!r})
MARKER = {marker_head!r} + {marker_tail!r}  # split, so this file does not hold it

def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout.strip()

# The variables that point git at a repository or a part of one, as this git lists them;
# command-line config may pass. GIT_NO_REPLACE_OBJECTS, which git lists too, is recorded on
# its own: the hook sets it.
LOCATION = [v for v in git("rev-parse", "--local-env-vars").split()
            if v not in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_NO_REPLACE_OBJECTS")]
contents, links = {{}}, {{}}
for p in sorted(pathlib.Path(".").rglob("*")):
    if p.parts[0] == ".git":
        continue
    if p.is_symlink():
        links[p.as_posix()] = os.readlink(p)
        continue
    if not p.is_file():
        continue
    # bytes, decoded leniently: a stray binary file shows as an extra entry, not a crash
    contents[p.as_posix()] = p.read_bytes().decode("utf-8", "replace")
RECORD.write_text(json.dumps({{
    "cwd": os.getcwd(),
    "home": os.environ.get("HOME", ""),
    "argv": sys.argv[1:],
    "git_env": sorted(k for k in LOCATION if k in os.environ),
    "no_replace": os.environ.get("GIT_NO_REPLACE_OBJECTS"),
    "attr_source": os.environ.get("GIT_ATTR_SOURCE"),
    "head": git("rev-parse", "HEAD"),
    # what a check that reads history sees (tools/check_calibration_evidence.py): f.txt as the
    # parent commit records it, read through git, not from the checkout
    "history": subprocess.run(["git", "cat-file", "-p", "HEAD:f.txt"],
                              capture_output=True, text=True).stdout,
    "tree": git("write-tree"),
    # raw: the first column of a status line can be a space
    "status": subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"],
                             capture_output=True, text=True).stdout,
    "contents": contents,
    "links": links,
}}), encoding="utf-8")
mode = CONTROL.read_text(encoding="utf-8").strip() if CONTROL.exists() else "pass"
if mode.startswith("scratch-config"):
    # What a test of the gate does (tools/test_install_hooks.py, SetupMachineSafety): make a
    # scratch repository of its own and set its identity there. The repository is made without
    # the variables above, so that it is made on every Git (Git 2.43 refuses `git init` under
    # GIT_COMMON_DIR); its identity is set with the gate's own environment, as the test sets it.
    scratch = RECORD.parent / "gate-scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir()
    clean = {{k: v for k, v in os.environ.items() if k not in LOCATION}}
    subprocess.run(["git", "init", "-q"], cwd=scratch, env=clean, check=True, capture_output=True)
    for args in (["config", "user.name", "Scratch Test User"],
                 ["config", "user.email", "scratch@example.invalid"]):
        subprocess.run(["git", *args], cwd=scratch, check=True, capture_output=True)
if mode == "personal-config":
    # The probe keys, as one of the gate's checks reads them (this process's environment) and
    # as one of its tests does (after tools/git_env.py's isolate_git_config()).
    probe = ("import importlib.util, json, subprocess, sys\n"
             "spec = importlib.util.spec_from_file_location('git_env', sys.argv[1])\n"
             "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
             "if sys.argv[2] == 'test': m.isolate_git_config()\n"
             "print(json.dumps({{k: subprocess.run(['git', 'config', '--get', 'probe.' + k],"
             " capture_output=True, text=True).stdout.strip() for k in ('home', 'xdg')}}))\n")
    seen = {{who: json.loads(subprocess.run([sys.executable, "-c", probe, {git_env!r}, who],
                                           capture_output=True, text=True, check=True).stdout)
            for who in ("check", "test")}}
    (RECORD.parent / "personal-config.json").write_text(json.dumps(seen), encoding="utf-8")
if mode == "stage":
    # Stage content in the user's checkout while the gate runs; the gate never sees it.
    user = pathlib.Path(sys.argv[sys.argv.index("--local-state-root") + 1])
    # open(), not Path.write_text(newline=), which Python 3.10 added: the stub runs on the hook's python3,
    # macOS's own 3.9 in the macOS CI job
    with open(user / "late.txt", "w", encoding="utf-8", newline="") as late:
        late.write(MARKER + "\n")
    subprocess.run(["git", "add", "late.txt"], cwd=user, check=True)
if mode.startswith("stage-gitlink "):
    # Stage another commit for the submodule at sub, in the user's checkout.
    user = pathlib.Path(sys.argv[sys.argv.index("--local-state-root") + 1])
    subprocess.run(["git", "update-index", "--cacheinfo", "160000," + mode.split()[1] + ",sub"],
                   cwd=user, check=True)
if mode == "fsmonitor":
    # Git that reads the index in the gate's checkout, as a check runs it (tools/git_env.py
    # isolated_env(), the environment tools/run_regression.py gives each check) and as a test
    # runs it (isolate_git_config(), which each test calls when it loads).
    probe = ("import importlib.util, subprocess, sys\n"
             "spec = importlib.util.spec_from_file_location('git_env', sys.argv[1])\n"
             "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
             "env = m.isolated_env() if sys.argv[2] == 'check' else None\n"
             "if sys.argv[2] == 'test': m.isolate_git_config()\n"
             "subprocess.run(['git', 'status', '--porcelain'], env=env, check=True, capture_output=True)\n")
    for who in ("check", "test"):
        subprocess.run([sys.executable, "-c", probe, {git_env!r}, who], check=True, capture_output=True)
    (RECORD.parent / "fsmonitor-probe").write_text("ran", encoding="utf-8")
if mode.startswith("rewrite-hook"):
    # The hook that runs this gate, rewritten in place (truncated, then written) in the user's checkout.
    user = pathlib.Path(sys.argv[sys.argv.index("--local-state-root") + 1])
    with open(user / ".githooks" / "pre-commit", "wb") as hook:
        hook.write((RECORD.parent / "new-hook").read_bytes())
if mode == "interrupt":
    os.killpg(0, signal.SIGINT)
if mode in ("wait", "move-worktree wait"):
    # Says it has started, then waits for the test's go file (60 s at most) and passes.
    (RECORD.parent / "gate-started").write_text(str(os.getpid()), encoding="utf-8")
    deadline = time.monotonic() + 60
    while not (RECORD.parent / "gate-go").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
if mode == "break-gitfile":
    # Rewritten in place: Git for Windows makes a worktree's .git file hidden (core.hideDotFiles),
    # and Windows refuses to create a hidden file anew ([Errno 13], the Windows CI job).
    with open(".git", "r+", encoding="utf-8", newline="") as gitfile:
        gitfile.truncate()
        gitfile.write("gitdir: /nonexistent\n")
if mode in ("lock-parent", "unlink-tmpdir lock-parent"):
    locked = pathlib.Path("..", "locked")
    locked.mkdir()
    (locked / "f").write_text("x", encoding="utf-8")
    locked.chmod(0o500)
if mode == "lock-tmpdir":
    # The TMPDIR the hook made its temporary directory in; the gate inherits it.
    pathlib.Path(os.environ["TMPDIR"]).chmod(0)
if mode in ("unlink-tmpdir", "unlink-tmpdir lock-parent"):
    # The TMPDIR the hook was given is a link: it goes while the gate runs.
    os.unlink(os.environ["TMPDIR"])
if mode in ("move-parent", "move-worktree", "move-worktree remake", "move-worktree deep-entry",
            "move-worktree wait", "move-worktree file", "move-worktree link"):
    # The hook's directory, or the worktree, moved within TMPDIR's directory while the gate runs in it.
    here = os.getcwd()
    parent = os.path.dirname(here)
    if mode == "move-parent":
        os.rename(parent, os.path.join(os.path.dirname(parent), "moved-" + os.path.basename(parent)))
    else:
        os.rename(here, os.path.join(os.path.dirname(parent), "moved-worktree"))
    if mode == "move-worktree file":
        open(here, "w").close()
    if mode == "move-worktree link":
        os.symlink(os.path.join(os.path.dirname(parent), "moved-worktree"), here)
    if mode == "move-worktree remake":
        os.mkdir(here)
if mode in ("move-tmpdir", "move-tmpdir remake"):
    # The directory TMPDIR names, moved while the gate runs in it, another made in its place or not.
    os.rename(os.environ["TMPDIR"], os.environ["TMPDIR"] + "-moved")
    if mode == "move-tmpdir remake":
        os.mkdir(os.environ["TMPDIR"])
if mode == "deep-worktree":
    # A tree deeper than the system's path limit in the gate's checkout, made by relative names:
    # git cannot delete it (it builds each path whole), rm can.
    here = os.open(".", os.O_RDONLY)
    for _ in range(20):
        os.mkdir("d" * 250)
        os.chdir("d" * 250)
    os.fchdir(here)
    os.close(here)
if mode in ("deep-entry", "move-worktree deep-entry"):
    # The same tree in the worktree's entry, in the repository's common git directory: git cannot
    # delete the entry, and the hook does not try.
    here = os.open(".", os.O_RDONLY)
    os.chdir(git("rev-parse", "--absolute-git-dir"))
    for _ in range(20):
        os.mkdir("d" * 250)
        os.chdir("d" * 250)
    os.fchdir(here)
    os.close(here)
if mode.startswith("lock-worktrees "):
    # The directory that holds every worktree's entry, in the repository's common git directory.
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    pathlib.Path(common, "worktrees").chmod(int(mode.split()[1], 8))
if mode == "lock-entry":
    # The worktree is no longer one (break-gitfile), and a directory in it cannot be emptied: git
    # cannot remove it, nor can rm, so its entry in the repository's git directory stays.
    with open(".git", "r+", encoding="utf-8", newline="") as gitfile:
        gitfile.truncate()
        gitfile.write("gitdir: /nonexistent\n")
    locked = pathlib.Path("locked")
    locked.mkdir()
    (locked / "f").write_text("x", encoding="utf-8")
    locked.chmod(0o500)
sys.exit(1 if mode in ("fail", "scratch-config fail", "rewrite-hook fail") or any(MARKER in t for t in contents.values())
         else 0)
'''


# Where the hook says a temporary directory it left is: by TMPDIR's name, and as it was read
# when the hook started (a link on its way may have gone since).
TMP_WHERE = "in the directory $TMPDIR named as the hook started"


# A DEBUG trap given to the hook's bash through BASH_ENV: it stalls the hook once in its
# cleanup, until the test's go file exists. "removal": in the removal's subshell, before its
# first command (its `trap ''`) has run; "start": as cleanup itself starts in the hook's shell.
# functrace hands the trap on to functions and subshells. Nothing else changes: no signal's
# disposition, and no command the hook runs.
STALL_SHIM = r"""set -o functrace
__hook_stall() {
  local __hook_stall_i=0
  [ "${FUNCNAME[1]:-}" = cleanup ] || return 0
  [ ! -e "$HOOK_STALL_MARK" ] || return 0
  case "$HOOK_STALL_WHERE" in
    removal) [ "$BASH_SUBSHELL" -gt 0 ] || return 0 ;;
    start) [ "$BASH_SUBSHELL" -eq 0 ] || return 0 ;;
  esac
  : > "$HOOK_STALL_MARK"
  while [ ! -e "$HOOK_STALL_GO" ] && [ "$__hook_stall_i" -lt 1200 ]; do
    sleep 0.1
    __hook_stall_i=$((__hook_stall_i + 1))
  done
  return 0
}
trap __hook_stall DEBUG
"""


# A DEBUG trap given to the hook's bash through BASH_ENV: it stalls the hook's own shell once,
# before the line HOOK_STALL_LINE runs, until the test's go file exists. The wait forks
# nothing (bash's `read` times out on a FIFO it holds open both ways), so a process limit set
# while it waits binds the hook's next command first.
LINE_STALL_SHIM = r"""trap '[ "$LINENO" = "$HOOK_STALL_LINE" ] && [ "$BASH_SUBSHELL" -eq 0 ] && [ ! -e "$HOOK_STALL_MARK" ] && { : > "$HOOK_STALL_MARK"; exec 9<>"$HOOK_STALL_FIFO"; while [ ! -e "$HOOK_STALL_GO" ]; do read -t 0.1 -u 9 __hook_stall || :; done; exec 9>&-; }' DEBUG
"""


def processes() -> list:
    """(pid, parent pid, argv) of every process visible here: from /proc on Linux (the Git 2.34
    CI container has no ps), else from ps (macOS)."""
    found = []
    if os.path.isdir("/proc/self"):
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                stat = Path("/proc", entry, "stat").read_bytes().decode("utf-8", "replace")
                argv = Path("/proc", entry, "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue  # exited meanwhile
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
            found.append((int(entry), ppid, [a.decode("utf-8", "replace") for a in argv if a]))
        return found
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", check=True, timeout=30).stdout
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2:
            found.append((int(parts[0]), int(parts[1]), parts[2].split() if len(parts) > 2 else []))
    return found


def hook_pids(leader: int) -> list:
    """The pre-commit hooks running below process `leader` (a `git commit`): bash running
    .githooks/pre-commit, not counting the hook's subshells, which share its command line."""
    procs = processes()
    children: dict = {}
    for pid, ppid, _ in procs:
        children.setdefault(ppid, []).append(pid)
    below, todo = set(), [leader]
    while todo:
        for child in children.get(todo.pop(), []):
            if child not in below:
                below.add(child)
                todo.append(child)
    hooks = {pid for pid, _, argv in procs if pid in below and any(
        a == ".githooks/pre-commit" or a.endswith("/.githooks/pre-commit") for a in argv)}
    parent = {pid: ppid for pid, ppid, _ in procs}
    return sorted(pid for pid in hooks if parent.get(pid) not in hooks)


class LineReader:
    """The lines of a process's output, read in a thread of their own, so that a wait for one
    has a deadline: a loop over the stream itself waits as long as the process keeps it open
    (GPT's review of 060ba3e, R56-F1)."""

    def __init__(self, stream):
        self.lines: list = []
        self._cond = threading.Condition()
        self._ended = False
        self._thread = threading.Thread(target=self._read, args=(stream,), daemon=True)
        self._thread.start()

    def _read(self, stream):
        try:
            for line in stream:
                with self._cond:
                    self.lines.append(line)
                    self._cond.notify_all()
        finally:
            stream.close()
            with self._cond:
                self._ended = True
                self._cond.notify_all()

    def wait_for(self, pred, seconds: float) -> bool:
        """True once a line read so far satisfies pred; False once `seconds` have passed, or
        the stream has ended, without one."""
        deadline = time.monotonic() + seconds
        with self._cond:
            while True:
                if any(pred(line) for line in self.lines):
                    return True
                left = deadline - time.monotonic()
                if self._ended or left <= 0:
                    return False
                self._cond.wait(left)

    def text(self, seconds: float) -> str:
        """Everything read, once the stream has ended (within `seconds`, else a failure)."""
        self._thread.join(seconds)
        if self._thread.is_alive():
            raise AssertionError(f"the output was still open after {seconds} s")
        with self._cond:
            return "".join(self.lines)


def git_version(env) -> tuple[int, int]:
    """The major and minor version of the git these tests run (`git version 2.56.1.windows.2`,
    `git version 2.39.5 (Apple Git-154)`)."""
    said = subprocess.run(["git", "version"], env=env, capture_output=True, text=True, encoding="utf-8", check=True,
                          timeout=60).stdout
    found = re.match(r"git version (\d+)\.(\d+)", said)
    if found is None:
        raise AssertionError(f"a git version this test does not read: {said!r}")
    return int(found[1]), int(found[2])


class Scratch:
    """A throwaway repository wired to the tracked hook, with a stub gate."""

    def __init__(self, root: Path, born: bool = True, name: str = "repo"):
        self.root = root
        self.repo = root / name
        self.tmpdir = root / "tmp"
        self.record = root / "gate-record.json"
        self.control = root / "gate-control"
        for d in (self.repo, self.tmpdir, root / "home"):
            d.mkdir()
        config = root / "gitconfig"
        config.write_text(_git_env.NO_MAINTENANCE, encoding="utf-8")
        # No git variable of the caller reaches the scratch's git: under the gate this test
        # itself runs below a hook, and git's own hook variables would redirect it.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        # The hook sets HOME to the gate's checkout, and macOS's own python3 (Xcode's) writes
        # bytecode under ~/Library/Caches/com.apple.python: the stub gate would find its own
        # .pyc files in the checkout it is checking. The stub writes no bytecode.
        self.env.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1",
                        GIT_EDITOR="true", HOME=str(root / "home"), TMPDIR=str(self.tmpdir),
                        PYTHONDONTWRITEBYTECODE="1")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Committer")
        self.git("config", "user.email", "committer@example.invalid")
        self.git("config", "core.hooksPath", ".githooks")
        (self.repo / ".githooks").mkdir()
        shutil.copy2(HOOK, self.repo / ".githooks" / "pre-commit")
        os.chmod(self.repo / ".githooks" / "pre-commit", 0o755)
        shutil.copy2(HOOK.with_name("pre-merge-commit"), self.repo / ".githooks" / "pre-merge-commit")
        os.chmod(self.repo / ".githooks" / "pre-merge-commit", 0o755)
        (self.repo / "tools").mkdir()
        self.write("tools/run_regression.py", STUB_GATE.format(
            record=str(self.record), control=str(self.control),
            marker_head=MARKER[:4], marker_tail=MARKER[4:],
            git_env=str(Path(__file__).resolve().parent / "git_env.py")))
        self.write("f.txt", "1\n2\n3\n")
        self.write("g.txt", "g\n")
        if born:
            self.git("add", "-A")
            self.git("commit", "-q", "--no-verify", "-m", "base")

    # --- plumbing -------------------------------------------------------------------
    def git(self, *args, check=True, env=None, cwd=None):
        done = subprocess.run(["git", *args], cwd=cwd or self.repo, env=env or self.env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        if check and done.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed:\n{done.stdout}{done.stderr}")
        return done

    def git_input(self, data: str, *args, cwd=None) -> str:
        """The output of `git <args>`, stripped, with `data` on its stdin as UTF-8 bytes: in text
        mode Python on Windows would write each "\n" in it as "\r\n"."""
        done = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                              input=data.encode("utf-8"), capture_output=True, timeout=120)
        if done.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed:\n"
                                 f"{done.stdout.decode('utf-8', 'replace')}{done.stderr.decode('utf-8', 'replace')}")
        return done.stdout.decode("utf-8").strip()

    def out(self, *args, cwd=None) -> str:
        return self.git(*args, cwd=cwd).stdout.strip()

    def status(self, cwd=None) -> list:
        """Porcelain status lines, unstripped: the first column can be a space."""
        return self.git("status", "--porcelain", "--untracked-files=all", cwd=cwd).stdout.splitlines()

    def write(self, name: str, text: str, base: Path | None = None) -> None:
        """Write `text` as it is: newline="" keeps Windows' Python from writing "\n" as "\r\n"."""
        path = (base or self.repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")

    def set_gate(self, mode: str) -> None:
        self.control.write_text(mode, encoding="utf-8")

    def through_hook(self, *args, cwd=None, new_session=False):
        """Run a git command that commits through the hook. Clears the last gate record."""
        if self.record.exists():
            self.record.unlink()
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                              capture_output=True, text=True, encoding="utf-8", timeout=300,
                              start_new_session=new_session)

    def gate_record(self) -> dict:
        return json.loads(self.record.read_text(encoding="utf-8"))

    def state(self, cwd=None) -> dict:
        """The merge / sequencer state files present, with their contents."""
        gitdir = Path(self.out("rev-parse", "--absolute-git-dir", cwd=cwd))
        found = {}
        for name in STATE:
            p = gitdir / name
            if p.is_file():
                found[name] = p.read_text(encoding="utf-8")
            elif p.is_dir():
                found[name] = "<dir>"
        return found

    def parents(self, rev="HEAD", cwd=None) -> list:
        return self.out("rev-list", "--parents", "-1", rev, cwd=cwd).split()[1:]

    def committed_contents(self, rev="HEAD", cwd=None) -> dict:
        names = self.out("ls-tree", "-r", "--name-only", rev, cwd=cwd).splitlines()
        return {n: self.git("show", f"{rev}:{n}", cwd=cwd).stdout for n in names}

    def index_contents(self, cwd=None) -> dict:
        names = self.out("ls-files", cwd=cwd).splitlines()
        return {n: self.git("show", f":{n}", cwd=cwd).stdout for n in names}

    def worktrees(self) -> list:
        lines = self.out("worktree", "list", "--porcelain").splitlines()
        return [line.split(" ", 1)[1] for line in lines if line.startswith("worktree ")]

    # --- operations stopped on a conflict, resolved and staged -----------------------
    def resolve(self, cwd=None) -> None:
        self.write("f.txt", "1\n2-resolved\n3\n", base=cwd)
        self.git("add", "f.txt", cwd=cwd)

    def side_commits(self, cwd=None, author_env=None):
        """`other` and the current branch both change line 2 of f.txt."""
        branch = self.out("symbolic-ref", "--short", "HEAD", cwd=cwd)
        self.git("checkout", "-q", "-b", "other", cwd=cwd)
        self.write("f.txt", "1\n2-other\n3\n", base=cwd)
        self.git("commit", "-qam", "picked change", "--no-verify", cwd=cwd, env=author_env)
        self.git("checkout", "-q", branch, cwd=cwd)
        self.write("f.txt", "1\n2-main\n3\n", base=cwd)
        self.git("commit", "-qam", "main change", "--no-verify", cwd=cwd)

    def stop_merge(self, cwd=None) -> None:
        self.side_commits(cwd=cwd)
        assert self.git("merge", "other", check=False, cwd=cwd).returncode != 0
        self.resolve(cwd=cwd)

    def stop_cherry_pick(self) -> None:
        picked = dict(self.env, GIT_AUTHOR_NAME="Picked Author",
                      GIT_AUTHOR_EMAIL="picked@example.invalid")
        self.side_commits(author_env=picked)
        assert self.git("cherry-pick", "other", check=False).returncode != 0
        self.resolve()

    def stop_revert(self) -> None:
        self.write("f.txt", "1\n2-a\n3\n")
        self.git("commit", "-qam", "a", "--no-verify")
        reverted = self.out("rev-parse", "HEAD")
        self.write("f.txt", "1\n2-b\n3\n")
        self.git("commit", "-qam", "b", "--no-verify")
        assert self.git("revert", "--no-edit", reverted, check=False).returncode != 0
        self.resolve()

    def stop_rebase(self) -> None:
        self.git("checkout", "-q", "-b", "feature")
        self.write("f.txt", "1\n2-feat\n3\n")
        self.git("commit", "-qam", "feat", "--no-verify")
        self.git("checkout", "-q", "main")
        self.write("f.txt", "1\n2-main\n3\n")
        self.git("commit", "-qam", "main change", "--no-verify")
        self.git("checkout", "-q", "feature")
        assert self.git("rebase", "main", check=False).returncode != 0
        self.resolve()

    def add_dirt(self, kind: str, base: Path | None = None) -> None:
        if kind == "untracked":
            self.write("notes/scratch.txt", "mine\n", base=base)
        elif kind == "unstaged":
            self.write("g.txt", "g-unstaged\n", base=base)


# GPT review of 7133cc0 (Windows acceptance): the hook runs on Windows too, under Git for Windows' bash, and these
# tests commit through it there (the Windows CI job). Only what Windows does not have is skipped: POSIX signals to a
# process group (Windows has no SIGHUP, os.killpg() or setsid(); Ctrl+C reaches a console's processes otherwise).
POSIX_SIGNALS = unittest.skipIf(sys.platform == "win32", "POSIX signals to a process group: Windows has none")


class HookCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._n = 0

    def scratch(self, born: bool = True, name: str = "repo") -> Scratch:
        self._n += 1
        root = Path(self._tmp.name) / f"s{self._n}"
        root.mkdir()
        return Scratch(root, born=born, name=name)

    # --- shared assertions -----------------------------------------------------------
    def assert_dirt_untouched(self, s: Scratch, kind: str, base: Path | None = None):
        base = base or s.repo
        status = s.status(cwd=base)
        if kind == "untracked":
            self.assertEqual((base / "notes" / "scratch.txt").read_text(encoding="utf-8"), "mine\n")
            self.assertIn("?? notes/scratch.txt", status)
        elif kind == "unstaged":
            self.assertEqual((base / "g.txt").read_text(encoding="utf-8"), "g-unstaged\n")
            self.assertIn(" M g.txt", status)
        self.assertEqual(s.out("stash", "list", cwd=base), "", "the hook must not leave a stash")

    def assert_told_the_checkout(self, rec: dict, checkout: Path):
        argv = rec["argv"]
        named = argv[1] if len(argv) == 2 and argv[0] == "--local-state-root" else "/nonexistent"
        self.assertEqual(Path(named).resolve(), checkout.resolve(),
                         f"the gate must be told where the user's checkout is: {argv}")

    def assert_gate_saw(self, s: Scratch, tree: str, head: str, contents: dict,
                        checkout: Path | None = None):
        """The gate ran on exactly `contents` (tree `tree`, on HEAD `head`) and nothing else,
        and was told that the user's checkout is `checkout` (default: the scratch repository)."""
        rec = s.gate_record()
        self.assert_told_the_checkout(rec, checkout or s.repo)
        self.assertEqual(rec["tree"], tree, "the gate's checkout must hold the tree being committed")
        self.assertEqual(rec["head"], head, "the gate's HEAD must be the commit's first parent")
        self.assertEqual(rec["contents"], contents,
                         "the gate must see exactly the committed files: no untracked file, "
                         "no unstaged change")
        dirty = [line for line in rec["status"].splitlines()
                 if line.startswith("??") or line[1:2] not in (" ", "")]
        self.assertEqual(dirty, [], "the gate's checkout must have nothing unstaged or untracked")
        self.assertEqual(rec["git_env"], [], "git's hook variables must not reach the gate")
        self.assertEqual(rec["no_replace"], "1", "the gate's git applies no replacement object")
        cwd = Path(rec["cwd"]).resolve()
        self.assertEqual(Path(rec["home"]).resolve(), cwd, "HOME is the root of the gate's checkout")
        self.assertNotEqual(cwd, s.repo.resolve(), "the gate must run in a temporary worktree")

    def assert_gate_saw_commit(self, s: Scratch, rev="HEAD", cwd=None):
        self.assert_gate_saw(s, s.out("rev-parse", f"{rev}^{{tree}}", cwd=cwd),
                             s.parents(rev, cwd=cwd)[0], s.committed_contents(rev, cwd=cwd),
                             checkout=cwd)

    def run_paused_in_removal(self, s: Scratch, args, during=None, stage=False):
        """Run `git <args>` in a new session, with the hook paused while it removes its
        temporary directory: an rm on PATH marks the start of that removal (after staging
        content in the user's checkout, with `stage`), then waits for the test's go file. The
        test calls during(proc) while the hook is paused, then lets the removal finish.
        Returns (git's exit status, its output). On any failure, everything started here is
        killed. (Not a git shim: git puts its own exec-path first on a hook's PATH.)"""
        real_rm = shutil.which("rm", path=s.env["PATH"])
        mark, go, bin_dir = s.root / "removing", s.root / "go", s.root / "bin"
        bin_dir.mkdir()
        staging = ""
        if stage:
            staging = (f"  printf '%s\\n' {shlex.quote(MARKER)} > {shlex.quote(str(s.repo / 'late.txt'))}\n"
                       f"  git -C {shlex.quote(str(s.repo))} add late.txt\n")
        (bin_dir / "rm").write_text(
            "#!/bin/sh\n"
            'case "$*" in *holdshort-pre-commit*)\n'
            + staging
            + f"  : > {shlex.quote(str(mark))}\n"
            "  i=0\n"
            f'  while [ ! -e {shlex.quote(str(go))} ] && [ "$i" -lt 1200 ]; do sleep 0.1; i=$((i + 1)); done ;;\n'
            "esac\n"
            f'exec {shlex.quote(real_rm)} "$@"\n', encoding="utf-8", newline="")
        (bin_dir / "rm").chmod(0o755)
        env = dict(s.env, PATH=str(bin_dir) + os.pathsep + s.env["PATH"])
        if s.record.exists():
            s.record.unlink()
        # stdout and stderr stay open in the hook after git exits, so reading them to the end
        # waits for the hook too.
        proc = subprocess.Popen(["git", *args], cwd=s.repo, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", start_new_session=True)
        finished = False
        try:
            deadline = time.monotonic() + 120
            while not mark.exists():
                if time.monotonic() > deadline:
                    self.fail("the hook never started removing its temporary directory")
                time.sleep(0.05)
            if during is not None:
                during(proc)
            go.touch()
            output, _ = proc.communicate(timeout=120)
            finished = True
            return proc.returncode, output
        finally:
            go.touch()
            if not finished:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.communicate(timeout=60)

    def run_stalled_in_cleanup(self, s: Scratch, args, where: str, during=None):
        """Run `git <args>` in a new session, with the hook stalled once in its cleanup (STALL_SHIM:
        `where` is "removal" or "start"). The test calls during(proc) while it is stalled, then
        lets it go on. Returns (git's exit status, its output); fails if the hook never stalled.
        On any failure, everything started here is killed."""
        mark, go, shim = s.root / "stalled", s.root / "stall-go", s.root / "stall.bash"
        shim.write_text(STALL_SHIM, encoding="utf-8", newline="")
        env = dict(s.env, BASH_ENV=str(shim), HOOK_STALL_WHERE=where,
                   HOOK_STALL_MARK=str(mark), HOOK_STALL_GO=str(go))
        if s.record.exists():
            s.record.unlink()
        proc = subprocess.Popen(["git", *args], cwd=s.repo, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", start_new_session=True)
        finished = False
        try:
            deadline = time.monotonic() + 120
            while not mark.exists():
                if time.monotonic() > deadline:
                    self.fail(f"the hook never stalled in its cleanup ({where})")
                time.sleep(0.05)
            if during is not None:
                during(proc)
            go.touch()
            output, _ = proc.communicate(timeout=120)
            finished = True
            return proc.returncode, output
        finally:
            go.touch()
            if not finished:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.communicate(timeout=60)

    @staticmethod
    def trace2_exits(trace: Path, *words) -> list:
        """The exit codes of the git processes a GIT_TRACE2_EVENT log shows running `words` (the
        first words of their arguments that are not options), in the order they started."""
        starts, exits = [], {}
        lines = trace.read_text(encoding="utf-8", errors="replace").splitlines() if trace.exists() else []
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") == "start":
                argv = [a for a in event.get("argv", [])[1:] if not a.startswith("-")]
                if argv[:len(words)] == list(words):
                    starts.append(event["sid"])
            elif event.get("event") == "exit":
                exits[event["sid"]] = event.get("code")
        return [exits.get(sid) for sid in starts]

    @staticmethod
    def trace2_hook_exits(trace: Path) -> list:
        """The exit codes of the hooks a GIT_TRACE2_EVENT log shows the top-level git running, in
        the order they started. The hook's own git commands write to the same log; their events
        carry a nested session id."""
        hooks, codes = [], {}
        lines = trace.read_text(encoding="utf-8", errors="replace").splitlines() if trace.exists() else []
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if "/" in event.get("sid", "/"):
                continue
            if event.get("event") == "child_start" and event.get("child_class") == "hook":
                hooks.append(event.get("child_id"))
            elif event.get("event") == "child_exit":
                codes[event.get("child_id")] = event.get("code")
        return [codes.get(child) for child in hooks]

    def assert_no_leftovers(self, s: Scratch, worktrees=1, output=None):
        self.assertEqual(len(s.worktrees()), worktrees,
                         f"the gate's temporary worktree must be removed: {s.worktrees()}")
        self.assertEqual(sorted(os.listdir(s.tmpdir)), [],
                         "the gate's temporary directory must be removed")
        if output is not None:
            # Nothing is left, so nothing may be named as left.
            self.assertNotIn("could not remove the gate's temporary worktree", output)


class OperationsInProgress(HookCase):
    """1. A merge, cherry-pick, revert or rebase step commits with its state intact."""

    def test_merge_commit_keeps_both_parents(self):
        for command in (["commit", "--no-edit"], ["merge", "--continue"]):
            for kind in ("untracked", "unstaged"):
                with self.subTest(command=command, dirt=kind):
                    s = self.scratch()
                    s.stop_merge()
                    ours, theirs = s.out("rev-parse", "HEAD"), s.out("rev-parse", "other")
                    s.add_dirt(kind)
                    done = s.through_hook(*command)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn("pre-commit: regression gate PASS", done.stdout + done.stderr)
                    self.assertEqual(s.parents(), [ours, theirs], "a merge commit has two parents")
                    self.assertEqual(s.out("log", "-1", "--format=%s"), "Merge branch 'other'")
                    self.assertEqual(s.state(), {})
                    self.assertEqual(s.committed_contents()["f.txt"], "1\n2-resolved\n3\n")
                    self.assertEqual(s.committed_contents()["g.txt"], "g\n")
                    self.assert_gate_saw_commit(s)
                    self.assert_dirt_untouched(s, kind)
                    self.assert_no_leftovers(s)

    def test_cherry_pick_commit_keeps_message_and_author(self):
        for command in (["commit", "--no-edit"], ["cherry-pick", "--continue"]):
            for kind in ("untracked", "unstaged"):
                with self.subTest(command=command, dirt=kind):
                    s = self.scratch()
                    s.stop_cherry_pick()
                    before = s.out("rev-parse", "HEAD")
                    s.add_dirt(kind)
                    done = s.through_hook(*command)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertEqual(s.parents(), [before])
                    self.assertEqual(s.out("log", "-1", "--format=%s"), "picked change")
                    self.assertEqual(s.out("log", "-1", "--format=%an <%ae>"),
                                     "Picked Author <picked@example.invalid>")
                    self.assertEqual(s.state(), {})
                    self.assert_gate_saw_commit(s)
                    self.assert_dirt_untouched(s, kind)
                    self.assert_no_leftovers(s)

    def test_revert_commit_keeps_message(self):
        for command in (["commit", "--no-edit"], ["revert", "--continue"]):
            for kind in ("untracked", "unstaged"):
                with self.subTest(command=command, dirt=kind):
                    s = self.scratch()
                    s.stop_revert()
                    before = s.out("rev-parse", "HEAD")
                    s.add_dirt(kind)
                    done = s.through_hook(*command)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertEqual(s.parents(), [before])
                    self.assertEqual(s.out("log", "-1", "--format=%s"), 'Revert "a"')
                    self.assertEqual(s.state(), {})
                    self.assert_gate_saw_commit(s)
                    self.assert_dirt_untouched(s, kind)
                    self.assert_no_leftovers(s)

    def test_commit_during_a_rebase_stop_keeps_the_rebase(self):
        # `git rebase --continue` commits the step it resumes without running pre-commit (git's
        # sequencer passes --no-verify); a `git commit` made at the stop does run it.
        for kind in ("untracked", "unstaged"):
            with self.subTest(dirt=kind):
                s = self.scratch()
                s.stop_rebase()
                onto = s.out("rev-parse", "main")
                s.add_dirt(kind)
                done = s.through_hook("commit", "--no-edit")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(s.parents(), [onto])
                self.assertEqual(s.out("log", "-1", "--format=%s"), "feat")
                self.assertIn("rebase-merge", s.state(), "the rebase is still in progress")
                self.assert_gate_saw_commit(s)
                self.assert_dirt_untouched(s, kind)
                self.assert_no_leftovers(s)
                if kind == "untracked":
                    done = s.through_hook("rebase", "--continue")
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertNotIn("rebase-merge", s.state(), "the rebase is finished")
                    self.assertEqual(s.out("symbolic-ref", "--short", "HEAD"), "feature")
                    self.assertEqual(s.parents("feature"), [onto])
                    self.assert_dirt_untouched(s, kind)

    def test_a_reword_step_is_gated(self):
        # Break test of 4b9b2dc: the hook's header, the README and the installer said no rebase step that applies
        # cleanly runs pre-commit. git runs it for a `reword` step, as an amend of the commit the step picked: the
        # gate's HEAD is that commit (on the new base, or the commit itself where the step fast-forwards) and its
        # tree the reworded commit's. A passing gate lets the rebase finish; a failing one stops it there, its state
        # kept, HEAD the picked commit, which `git rebase --continue` then keeps with its old message, ungated
        # (test_rebase_continue_runs_no_hook_for_the_step_it_resumes).
        for moved in (False, True):
            for gate in ("pass", "fail"):
                with self.subTest(onto_a_moved_branch=moved, gate=gate):
                    s = self.scratch()
                    edit = s.root / "edit.py"
                    edit.write_text(
                        "import sys\n"
                        "path = sys.argv[2]\n"
                        "text = open(path, encoding='utf-8').read()\n"
                        "if sys.argv[1] == 'todo':\n"
                        "    text = text.replace('pick', 'reword', 1)\n"
                        "else:\n"
                        "    first, _, rest = text.partition('\\n')\n"
                        "    text = first + '-reworded\\n' + rest\n"
                        "open(path, 'w', encoding='utf-8', newline='').write(text)\n", encoding="utf-8")
                    run = f'"{Path(sys.executable).as_posix()}" "{edit.as_posix()}"'
                    env = dict(s.env, GIT_SEQUENCE_EDITOR=f"{run} todo", GIT_EDITOR=f"{run} msg")
                    if moved:
                        s.git("checkout", "-q", "-b", "feature")
                    s.write("g.txt", "g-feat\n")
                    s.git("commit", "-qam", "feat", "--no-verify")
                    feat = s.out("rev-parse", "HEAD")
                    upstream = "HEAD~1"
                    if moved:
                        s.git("checkout", "-q", "main")
                        s.write("f.txt", "1\n2-main\n3\n")
                        s.git("commit", "-qam", "main change", "--no-verify")
                        s.git("checkout", "-q", "feature")
                        upstream = "main"
                    onto = s.out("rev-parse", upstream)
                    s.add_dirt("untracked")
                    s.set_gate(gate)
                    if s.record.exists():
                        s.record.unlink()
                    done = subprocess.run(["git", "rebase", "-i", upstream], cwd=s.repo, env=env,
                                          capture_output=True, text=True, encoding="utf-8", timeout=300)
                    self.assertTrue(s.record.exists(), "git ran the hook for the reword step")
                    picked = s.gate_record()["head"]
                    self.assertEqual(s.out("log", "-1", "--format=%s", picked), "feat", "the gate's HEAD is the pick")
                    self.assertEqual(s.parents(picked), [onto])
                    if not moved:
                        self.assertEqual(picked, feat, "a step that fast-forwards picks the commit itself")
                    if gate == "pass":
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        self.assertEqual(s.state(), {})
                        self.assertEqual(s.out("log", "-1", "--format=%s"), "feat-reworded")
                        self.assertEqual(s.parents(), [onto])
                        self.assert_gate_saw(s, s.out("rev-parse", "HEAD^{tree}"), picked, s.committed_contents())
                    else:
                        self.assertNotEqual(done.returncode, 0, "a failing gate must stop the rebase")
                        self.assertIn("rebase-merge", s.state(), "the rebase stops there, its state kept")
                        self.assertEqual(s.out("rev-parse", "HEAD"), picked, "HEAD is the picked commit")
                    self.assert_dirt_untouched(s, "untracked")
                    self.assert_no_leftovers(s)

    @staticmethod
    def _sequence_editor(s: "Scratch") -> str:
        """A command for GIT_SEQUENCE_EDITOR and GIT_EDITOR: `<cmd> <mode>`. Mode `msg` adds "-reworded" to a
        message's first line that is neither blank nor a comment; the others change the rebase's todo list (`merge`
        drops a merge step's `-C <commit>`; `squash` and `fixup-c` make the second pick a `squash` or a `fixup -c`)."""
        edit = s.root / "edit.py"
        edit.write_text(
            "import re, sys\n"
            "path = sys.argv[2]\n"
            "text = open(path, encoding='utf-8').read()\n"
            "mode = sys.argv[1]\n"
            "if mode == 'edit-reword':\n"
            "    text = text.replace('pick', 'edit', 1).replace('pick', 'reword', 1)\n"
            "elif mode == 'reword':\n"
            "    text = text.replace('pick', 'reword', 1)\n"
            "elif mode == 'merge-c':\n"
            "    text = text.replace('merge -C', 'merge -c', 1)\n"
            "elif mode == 'merge':\n"
            "    text = re.sub(r'^merge -C \\S+ ', 'merge ', text, count=1, flags=re.M)\n"
            "elif mode in ('squash', 'fixup-c'):\n"
            "    second = [m.start() for m in re.finditer(r'^pick ', text, flags=re.M)][1]\n"
            "    text = text[:second] + ('squash ' if mode == 'squash' else 'fixup -c ') + text[second + 5:]\n"
            "elif mode == 'msg':\n"
            "    lines = text.split('\\n')\n"
            "    at = next(i for i, line in enumerate(lines) if line.strip() and not line.startswith('#'))\n"
            "    lines[at] += '-reworded'\n"
            "    text = '\\n'.join(lines)\n"
            "open(path, 'w', encoding='utf-8', newline='').write(text)\n"
            "if mode != 'msg':\n"
            "    open(__file__[:-len('edit.py')] + 'todo-seen', 'w', encoding='utf-8').write(text)\n",
            encoding="utf-8")
        return f'"{Path(sys.executable).as_posix()}" "{edit.as_posix()}"'

    def test_rebase_continue_runs_no_hook_for_the_step_it_resumes(self):
        # Break test of 0387eb7 (GPT review of 0387eb7, R24-F1, and the break test's own reviewer): the texts said
        # `git rebase --continue` runs no pre-commit hook and that each `reword` step does. git runs none for the
        # step --continue resumes: a `reword` that stopped for a conflict, or that the hook refused, is committed
        # ungated, the refused one with its old message. It runs it for a later `reword` that applies cleanly.
        for case in ("edit, then a reword", "a reword that stopped for a conflict", "a reword the gate refused"):
            for gate in ("pass", "fail"):
                with self.subTest(case=case, gate=gate):
                    s = self.scratch()
                    run = self._sequence_editor(s)
                    if case == "a reword that stopped for a conflict":
                        s.git("checkout", "-q", "-b", "feature")
                        s.write("f.txt", "1\n2-feat\n3\n")
                        s.git("commit", "-qam", "feat", "--no-verify")
                        s.git("checkout", "-q", "main")
                        s.write("f.txt", "1\n2-main\n3\n")
                        s.git("commit", "-qam", "main change", "--no-verify")
                        s.git("checkout", "-q", "feature")
                        upstream, todo = "main", "reword"
                    else:
                        s.write("g.txt", "g-1\n")
                        s.git("commit", "-qam", "first", "--no-verify")
                        upstream, todo = "HEAD~1", "reword"
                        if case == "edit, then a reword":
                            s.write("g.txt", "g-2\n")
                            s.git("commit", "-qam", "second", "--no-verify")
                            upstream, todo = "HEAD~2", "edit-reword"
                    last = s.out("rev-parse", "HEAD")
                    onto = s.out("rev-parse", upstream)
                    env = dict(s.env, GIT_SEQUENCE_EDITOR=f"{run} {todo}", GIT_EDITOR=f"{run} msg")
                    s.add_dirt("untracked")
                    s.set_gate("fail" if case == "a reword the gate refused" else gate)
                    if s.record.exists():
                        s.record.unlink()
                    started = subprocess.run(["git", "rebase", "-i", upstream], cwd=s.repo, env=env,
                                             capture_output=True, text=True, encoding="utf-8", timeout=300)
                    self.assertIn("rebase-merge", s.state(), started.stdout + started.stderr)
                    if case == "a reword the gate refused":
                        self.assertNotEqual(started.returncode, 0)
                        self.assertTrue(s.record.exists(), "the hook ran for the reword and refused it")
                        self.assertEqual(s.out("rev-parse", "HEAD"), last, "the step's commit is in place")
                        s.record.unlink()
                        s.set_gate(gate)
                    else:
                        self.assertFalse(s.record.exists(), "no hook ran before the stop")
                    if case == "a reword that stopped for a conflict":
                        s.resolve()
                    done = subprocess.run(["git", "rebase", "--continue"], cwd=s.repo, env=env,
                                          capture_output=True, text=True, encoding="utf-8", timeout=300)
                    if case == "edit, then a reword":
                        self.assertTrue(s.record.exists(), "git ran the hook for the later reword step")
                        self.assertEqual(s.gate_record()["head"], last, "the gate's HEAD is the pick (fast-forward)")
                        if gate == "pass":
                            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                            self.assertEqual(s.state(), {})
                            self.assertEqual(s.out("log", "-1", "--format=%s"), "second-reworded")
                            self.assertEqual(s.out("log", "-1", "--format=%s", "HEAD~1"), "first")
                            self.assert_gate_saw(s, s.out("rev-parse", "HEAD^{tree}"), last, s.committed_contents())
                        else:
                            self.assertNotEqual(done.returncode, 0, "a failing gate must stop the rebase")
                            self.assertIn("rebase-merge", s.state(), "the rebase stops there, its state kept")
                            self.assertEqual(s.out("rev-parse", "HEAD"), last, "HEAD is the picked commit")
                    else:
                        self.assertFalse(s.record.exists(), "git runs no hook for the step --continue resumes")
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        # finished; git 2.43 leaves REBASE_HEAD behind after a conflict, with or without a hook
                        self.assertNotIn("rebase-merge", s.state(), "the rebase is finished")
                        self.assertEqual(s.parents(), [onto])
                        if case == "a reword the gate refused":
                            self.assertEqual(s.out("rev-parse", "HEAD"), last, "kept as it was, its old message")
                        else:
                            self.assertEqual(s.out("log", "-1", "--format=%s"), "feat-reworded")
                    self.assert_dirt_untouched(s, "untracked")
                    self.assert_no_leftovers(s)

    def test_a_rebase_merges_step_that_writes_its_message_is_gated(self):
        # Break test of 0387eb7 (its reviewer's H3): with --rebase-merges, git runs pre-commit for a `merge -c` step
        # and a `merge` without -C, as an amend of the merge commit the step has made, and none for `merge -C`. A
        # merge step the hook refused is kept, with its message, by the `git rebase --continue` that follows, which
        # runs no hook for it (GPT review of 08f6ac5, R25-F2: the bare `merge` and the --continue were not tested).
        for form in ("merge -c", "merge", "merge -C"):
            for gate in ("pass", "fail"):
                with self.subTest(step=form, gate=gate):
                    s = self.scratch()
                    run = self._sequence_editor(s)
                    s.git("checkout", "-q", "-b", "side")
                    s.write("s.txt", "s\n")
                    s.git("add", "s.txt")
                    s.git("commit", "-qm", "side", "--no-verify")
                    s.git("checkout", "-q", "main")
                    s.git("merge", "-q", "--no-ff", "--no-edit", "--no-verify", "side")
                    onto = s.out("rev-parse", "HEAD~1")
                    todo = {"merge -c": "merge-c", "merge": "merge", "merge -C": "msg-none"}[form]
                    env = dict(s.env, GIT_SEQUENCE_EDITOR=f"{run} {todo}", GIT_EDITOR=f"{run} msg")
                    s.add_dirt("untracked")
                    s.set_gate(gate)
                    if s.record.exists():
                        s.record.unlink()
                    done = subprocess.run(["git", "rebase", "-i", "-r", "--force-rebase", "HEAD~1"], cwd=s.repo,
                                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=300)
                    if form == "merge":
                        self.assertIn("merge side", s.root.joinpath("todo-seen").read_text(encoding="utf-8"),
                                      "precondition: the step is a bare merge")
                    if form == "merge -C":
                        self.assertFalse(s.record.exists(), "no hook runs for a merge that keeps its message")
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        self.assertNotIn("rebase-merge", s.state())
                        self.assertEqual(s.out("log", "-1", "--format=%s"), "Merge branch 'side'")
                    else:
                        self.assertTrue(s.record.exists(), "git ran the hook for the merge step")
                        merged = s.gate_record()["head"]
                        self.assertEqual(len(s.parents(merged)), 2, "the gate's HEAD is the merge the step made")
                        self.assertEqual(s.parents(merged)[0], onto)
                        if gate == "pass":
                            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                            self.assertNotIn("rebase-merge", s.state())
                            self.assertEqual(s.out("log", "-1", "--format=%s"), "Merge branch 'side'-reworded")
                            self.assert_gate_saw(s, s.out("rev-parse", "HEAD^{tree}"), merged, s.committed_contents())
                        else:
                            self.assertNotEqual(done.returncode, 0, "a failing gate must stop the rebase")
                            self.assertIn("rebase-merge", s.state(), "the rebase stops there, its state kept")
                            self.assertEqual(s.out("rev-parse", "HEAD"), merged, "HEAD is the merge the step made")
                            message = s.out("log", "-1", "--format=%s")
                            s.record.unlink()
                            resumed = subprocess.run(["git", "rebase", "--continue"], cwd=s.repo, env=env,
                                                     capture_output=True, text=True, encoding="utf-8", timeout=300)
                            self.assertFalse(s.record.exists(), "git runs no hook for the step --continue resumes")
                            self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
                            self.assertNotIn("rebase-merge", s.state(), "the rebase is finished")
                            self.assertEqual(s.out("rev-parse", "HEAD"), merged, "kept as it was, its message too")
                            self.assertEqual(s.out("log", "-1", "--format=%s"), message)
                    self.assert_dirt_untouched(s, "untracked")
                    self.assert_no_leftovers(s)

    def test_a_squash_or_fixup_c_step_runs_no_hook(self):
        # Break test of 08f6ac5, H4: the texts said an interactive rebase's step that applies cleanly and writes a
        # new message runs pre-commit. A `squash` and a `fixup -c` step write one too, and git runs no hook for
        # either: with a failing gate the rebase still finishes, one commit with the new message.
        for form in ("squash", "fixup-c"):
            with self.subTest(step=form):
                s = self.scratch()
                run = self._sequence_editor(s)
                base = s.out("rev-parse", "HEAD")
                for n in ("first", "second"):
                    s.write("g.txt", f"g-{n}\n")
                    s.git("commit", "-qam", n, "--no-verify")
                env = dict(s.env, GIT_SEQUENCE_EDITOR=f"{run} {form}", GIT_EDITOR=f"{run} msg")
                s.add_dirt("untracked")
                s.set_gate("fail")
                if s.record.exists():
                    s.record.unlink()
                done = subprocess.run(["git", "rebase", "-i", "HEAD~2"], cwd=s.repo, env=env,
                                      capture_output=True, text=True, encoding="utf-8", timeout=300)
                word = {"squash": "squash", "fixup-c": "fixup -c"}[form]
                self.assertIn(f"\n{word} ", "\n" + s.root.joinpath("todo-seen").read_text(encoding="utf-8"),
                              "precondition: the second step is a " + word)
                self.assertFalse(s.record.exists(), "git runs no hook for the step")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("rebase-merge", s.state())
                self.assertEqual(s.parents(), [base], "the two commits are one")
                self.assertEqual(s.out("log", "-1", "--format=%s"),
                                 {"squash": "first", "fixup-c": "second"}[form] + "-reworded",
                                 "the step wrote a new message")
                self.assert_dirt_untouched(s, "untracked")
                self.assert_no_leftovers(s)


class MergeGitCompletes(HookCase):
    """A merge without a conflict: git runs pre-merge-commit for it, not pre-commit."""

    def diverged(self, branches=("side",)):
        s = self.scratch()
        for name in branches:
            s.git("checkout", "-q", "-b", name, "main")
            s.write(f"{name}.txt", f"{name}\n")
            s.git("add", "-A")
            s.git("commit", "-qm", name, "--no-verify")
        s.git("checkout", "-q", "main")
        s.write("m.txt", "m\n")
        s.git("add", "-A")
        s.git("commit", "-qm", "main", "--no-verify")
        s.add_dirt("untracked")
        return s

    def test_the_merged_content_is_gated(self):
        for branches in (("side",), ("one", "two")):    # an octopus merge too
            with self.subTest(branches=branches):
                s = self.diverged(branches)
                head = s.out("rev-parse", "HEAD")
                done = s.through_hook("merge", "--no-edit", *branches)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(s.parents(), [head, *(s.out("rev-parse", b) for b in branches)])
                self.assert_gate_saw(s, s.out("rev-parse", "HEAD^{tree}"), head, s.committed_contents())
                self.assertEqual({f"{b}.txt" for b in branches} - set(s.committed_contents()), set())
                self.assert_dirt_untouched(s, "untracked")
                self.assert_no_leftovers(s)

    def test_a_failing_gate_refuses_the_merge_and_git_commit_gates_it_again(self):
        s = self.diverged()
        head, side = s.out("rev-parse", "HEAD"), s.out("rev-parse", "side")
        s.set_gate("fail")
        done = s.through_hook("merge", "--no-edit", "side")
        self.assertNotEqual(done.returncode, 0, "a failing gate must refuse the merge")
        self.assertIn("regression gate FAILED", done.stderr)
        self.assertEqual(s.out("rev-parse", "HEAD"), head, "no commit is made")
        self.assertIn("MERGE_HEAD", s.state(), "the merge is left in progress")
        self.assertNotEqual(s.through_hook("commit", "--no-edit").returncode, 0)
        self.assertTrue(s.record.exists(), "git commit runs the gate for it again")
        s.set_gate("pass")
        done = s.through_hook("commit", "--no-edit")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(s.parents(), [head, side])
        self.assert_dirt_untouched(s, "untracked")
        self.assert_no_leftovers(s)

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_an_interrupted_merge_says_how_to_undo_it(self):
        # git writes MERGE_HEAD once the hook has refused: a Ctrl-C ends it before that, the merge staged
        s = self.diverged()
        s.write("tools/run_regression.py", "import pathlib, time\n"
                f"pathlib.Path({str(s.root / 'started')!r}).touch()\ntime.sleep(60)\n")
        s.git("commit", "-qam", "a gate that waits", "--no-verify")
        tree = s.out("rev-parse", "HEAD^{tree}")
        with open(s.root / "err", "wb") as err:
            p = subprocess.Popen(["git", "merge", "--no-edit", "side"], cwd=s.repo, env=s.env, stderr=err,
                                 stdout=subprocess.DEVNULL, start_new_session=True)
            end = time.monotonic() + 60
            while not (s.root / "started").exists() and time.monotonic() < end:
                time.sleep(0.02)
            os.killpg(p.pid, signal.SIGINT)
            self.assertNotEqual(p.wait(timeout=60), 0)
        while "git reset --merge" not in (s.root / "err").read_text(encoding="utf-8"):
            self.assertLess(time.monotonic(), end, (s.root / "err").read_text(encoding="utf-8"))
            time.sleep(0.05)
        self.assertNotIn("MERGE_HEAD", s.state(), "precondition: git has not recorded the merge")
        self.assertIn("A  side.txt", s.status())
        s.git("reset", "--merge")
        self.assertEqual(s.out("write-tree"), tree)
        self.assertFalse((s.repo / "side.txt").exists())
        self.assert_dirt_untouched(s, "untracked")

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_a_signal_the_gate_does_not_show_refuses_the_merge_too(self):
        # Codex on #352: git ends of a signal to the group whatever pre-commit does with it. pre-commit here ignores
        # it and passes; or the hook alone meets it, as it starts, before pre-commit, or after it has passed
        s = self.scratch()
        hook, ran, sent = s.repo / ".githooks" / "pre-merge-commit", s.root / "ran", s.root / "sent"
        s.write(".githooks/pre-commit", "#!/usr/bin/env bash\ntrap '' HUP INT QUIT TERM\n"
                f"touch {shlex.quote(str(ran))}\n[ -z \"$TO\" ] || {{ kill -s \"$TO\" $PPID && : > \"$SENT\"; }}\nexit 0\n")
        # Before the command that begins with $AT, which only the hook has, the signal $SIG to it, once. It does not
        # ask for the hook by $0: while bash before 5.2 reads BASH_ENV, that is still "bash", and no signal was sent (CI
        # on f4e4304b, bash 5.1 and 3.2). $SENT says that one was.
        shim = s.root / "shim"
        shim.write_text("trap '[ \"${BASH_COMMAND#\"$AT\"}\" = \"$BASH_COMMAND\" ] || "
                        "{ trap - DEBUG; : > \"$SENT\"; kill -s \"$SIG\" $$; }' DEBUG\n", encoding="utf-8")

        def run(**env):
            ran.unlink(missing_ok=True)
            sent.unlink(missing_ok=True)
            done = subprocess.run([str(hook)], cwd=s.repo, env={**s.env, "TO": "", "SENT": str(sent), **env},
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(sent.exists(), bool(env), "the test's own signal was not sent: this says nothing of the hook")
            return done

        done = run()
        self.assertEqual((done.returncode, done.stderr), (0, ""), "precondition: with no signal the merge is allowed")
        for name in ("HUP", "INT", "QUIT", "TERM"):
            for when, env, runs in (("during", {"TO": name}, True),
                                    ("before", {"BASH_ENV": str(shim), "AT": "RUNNING=1", "SIG": name}, False),
                                    ("after", {"BASH_ENV": str(shim), "AT": "exit \"$STATUS\"", "SIG": name}, True)):
                with self.subTest(signal=name, when=when):
                    done = run(**env)
                    self.assertNotEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(done.stderr.count("git reset --merge"), 1, done.stderr)
                    self.assertEqual(ran.exists(), runs)

    def test_without_a_pre_commit_to_run_the_merge_is_refused(self):
        s = self.diverged()
        head = s.out("rev-parse", "HEAD")
        (s.repo / ".githooks" / "pre-commit").unlink()
        done = s.through_hook("merge", "--no-edit", "side")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(s.record.exists())
        self.assertEqual(s.out("rev-parse", "HEAD"), head)


class FailingGate(HookCase):
    """2-3. A failing gate refuses the commit and changes nothing; a clean tree still works."""

    def test_refusal_keeps_the_operation_and_the_retry_records_it(self):
        ops = {"merge": Scratch.stop_merge, "cherry-pick": Scratch.stop_cherry_pick,
               "revert": Scratch.stop_revert}
        for op, stop in ops.items():
            for kind in ("untracked", "unstaged"):
                with self.subTest(op=op, dirt=kind):
                    s = self.scratch()
                    stop(s)
                    head = s.out("rev-parse", "HEAD")
                    s.add_dirt(kind)
                    state, tree, staged = s.state(), s.out("write-tree"), s.index_contents()
                    s.set_gate("fail")
                    done = s.through_hook("commit", "--no-edit")
                    self.assertNotEqual(done.returncode, 0, "a failing gate must refuse the commit")
                    self.assertIn("pre-commit: regression gate FAILED (exit 1)",
                                  done.stdout + done.stderr)
                    self.assertEqual(s.out("rev-parse", "HEAD"), head)
                    self.assertEqual(s.state(), state, "a refusal must leave the operation's state")
                    self.assertEqual(s.out("write-tree"), tree, "a refusal must leave the index")
                    self.assert_gate_saw(s, tree, head, staged)
                    self.assert_dirt_untouched(s, kind)
                    self.assert_no_leftovers(s)

                    s.set_gate("pass")
                    done = s.through_hook("commit", "--no-edit")
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    expected = [head, s.out("rev-parse", "other")] if op == "merge" else [head]
                    self.assertEqual(s.parents(), expected)
                    self.assertEqual(s.out("write-tree"), tree)
                    self.assertEqual(s.state(), {})
                    self.assert_dirt_untouched(s, kind)
                    self.assert_no_leftovers(s)

    def test_the_hook_rewritten_in_place_during_the_gate_decides_as_it_was_started(self):
        """The coordinator's break test of 0463bff, F1: bash reads a script as it runs it. The hook rewritten in place
        while the gate ran was read on at the old offset once the gate returned, past the lines that refuse or at the
        file's end: the commit was made though the gate had failed, and the worktree was left."""
        hook = HOOK.read_bytes()
        lines = hook.splitlines(keepends=True)
        comments = [i for i, line in enumerate(lines) if line.startswith(b"# ")][:8]
        rewrites = {
            "shortened": b"".join(line for i, line in enumerate(lines) if i not in comments),
            "emptied": b"",
            "longer": b"".join(lines[:2] + [b"# one more line of the header\n"] * 8 + lines[2:]),
            "a short hook": b"#!/usr/bin/env bash\nset -u\necho 'another hook'\n",
            "exit 0 throughout": b"#!/usr/bin/env bash\n" + b"exit 0\n" * (len(hook) // 4),
        }
        for what, text in rewrites.items():
            for gate in ("fail", "pass"):
                with self.subTest(hook=what, gate=gate):
                    s = self.scratch()
                    (s.root / "new-hook").write_bytes(text)
                    s.write("f.txt", "1\n2-x\n3\n")
                    s.git("add", "f.txt")
                    head = s.out("rev-parse", "HEAD")
                    s.set_gate(f"rewrite-hook {gate}")
                    done = s.through_hook("commit", "-m", "x")
                    output = done.stdout + done.stderr
                    self.assertEqual((s.repo / ".githooks" / "pre-commit").read_bytes(), text,
                                     "precondition: the gate rewrote the hook\n" + output)
                    if gate == "fail":
                        self.assertNotEqual(done.returncode, 0, "a failing gate must refuse the commit\n" + output)
                        self.assertEqual(s.out("rev-parse", "HEAD"), head)
                        self.assertIn("pre-commit: regression gate FAILED (exit 1)", output)
                    else:
                        self.assertEqual(done.returncode, 0, output)
                        self.assertEqual(s.parents(), [head])
                        self.assert_gate_saw_commit(s)
                    self.assert_no_leftovers(s, output=output)

    def test_a_hook_that_ends_before_its_last_line_refuses(self):
        """The same finding: an exit with status 0 that is not the hook's last allows no commit, and a hook cut short
        (half written as git starts it) is a syntax error, which refuses."""
        hook = HOOK.read_text(encoding="utf-8")
        last = "ALLOWED=1\ntrap - EXIT\n"
        self.assertEqual(hook.count(last), 1)
        self.assertTrue(hook.endswith("\nexit 0\n}\n"), "nothing of the hook comes after its last exit")
        third = hook.index("\n", hook.index("\n") + 1) + 1
        said = "pre-commit: the hook ended before its last check had passed — commit refused"
        for what, text, words in (("no last exit", hook[:hook.index(last)] + "}\n", said),
                                  ("two lines", hook[:third], "syntax error"),
                                  ("half", hook[:len(hook) // 2], "syntax error"),
                                  ("all but the end", hook[:-2], "syntax error")):
            with self.subTest(hook=what):
                s = self.scratch()
                s.write(".githooks/pre-commit", text)
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt")
                head = s.out("rev-parse", "HEAD")
                s.env["ALLOWED"] = "1"  # the caller's is not the hook's
                done = s.through_hook("commit", "-m", "x")
                output = done.stdout + done.stderr
                self.assertNotEqual(done.returncode, 0, output)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertIn(words, output)
                self.assert_no_leftovers(s, output=output)

    def test_clean_tree_commits(self):
        s = self.scratch()
        s.write("f.txt", "1\n2-clean\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        done = s.through_hook("commit", "-m", "clean")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("pre-commit: regression gate PASS — commit allowed", done.stdout + done.stderr)
        self.assertEqual(s.parents(), [head])
        self.assert_gate_saw_commit(s)
        self.assertEqual(s.out("status", "--porcelain"), "")
        self.assert_no_leftovers(s)

    def test_clean_tree_with_failing_content_is_refused(self):
        s = self.scratch()
        s.write("f.txt", f"1\n{MARKER}\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        done = s.through_hook("commit", "-m", "bad")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("pre-commit: regression gate FAILED", done.stdout + done.stderr)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertEqual(s.out("diff", "--cached", "--name-only"), "f.txt", "the index is kept")
        self.assert_no_leftovers(s)


class WhatTheGateSees(HookCase):
    """4. The gate sees the index git commits: `commit -a`, `commit -- <paths>`, never unstaged."""

    def test_unstaged_content_is_not_gated(self):
        s = self.scratch()
        s.write("g.txt", "g2\n")
        s.git("add", "g.txt")
        s.write("f.txt", f"1\n{MARKER}\n3\n")  # unstaged: the gate must not see it
        done = s.through_hook("commit", "-m", "staged only")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(s.committed_contents()["f.txt"], "1\n2\n3\n")
        self.assert_gate_saw_commit(s)
        self.assertIn(MARKER, (s.repo / "f.txt").read_text(encoding="utf-8"))
        self.assert_no_leftovers(s)

    def test_commit_all_and_commit_paths_gate_what_they_commit(self):
        # g.txt is staged first: `-a` and `--include` commit it with f.txt; `-- <paths>` and
        # `--only` commit f.txt alone and leave g.txt staged.
        cases = ((["commit", "-a", "-m", "all"], True),
                 (["commit", "-m", "paths", "--", "f.txt"], False),
                 (["commit", "--only", "-m", "only", "--", "f.txt"], False),
                 (["commit", "--include", "-m", "include", "--", "f.txt"], True))
        for command, commits_g in cases:
            with self.subTest(command=command):
                s = self.scratch()
                s.add_dirt("untracked")
                s.write("g.txt", "g-staged\n")
                s.git("add", "g.txt")
                s.write("f.txt", "1\n2-new\n3\n")
                head = s.out("rev-parse", "HEAD")
                done = s.through_hook(*command)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(s.parents(), [head])
                committed = s.committed_contents()
                self.assertEqual(committed["f.txt"], "1\n2-new\n3\n")
                self.assertEqual(committed["g.txt"], "g-staged\n" if commits_g else "g\n")
                self.assertEqual(s.out("diff", "--cached", "--name-only"), "" if commits_g else "g.txt")
                self.assert_gate_saw_commit(s)
                self.assert_dirt_untouched(s, "untracked")
                self.assert_no_leftovers(s)

                s.write("f.txt", f"1\n{MARKER}\n3\n")
                head, staged = s.out("rev-parse", "HEAD"), s.out("ls-files", "-s")
                done = s.through_hook(*command)
                self.assertNotEqual(done.returncode, 0,
                                    f"the gate must see the content `{' '.join(command)}` commits")
                self.assertIn("pre-commit: regression gate FAILED", done.stdout + done.stderr)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertEqual(s.out("ls-files", "-s"), staged,
                                 "a refused commit leaves the index as it was")
                self.assert_no_leftovers(s)

    def test_amend_gates_the_amended_content(self):
        s = self.scratch()
        s.write("g.txt", "g2\n")
        s.git("commit", "-qam", "second", "--no-verify")
        first, second = s.out("rev-parse", "HEAD~1"), s.out("rev-parse", "HEAD")
        s.write("f.txt", "1\n2-amended\n3\n")
        s.git("add", "f.txt")
        done = s.through_hook("commit", "--amend", "--no-edit")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(s.parents(), [first])
        self.assertEqual(s.out("log", "-1", "--format=%s"), "second")
        self.assertEqual(s.committed_contents()["f.txt"], "1\n2-amended\n3\n")
        self.assertEqual(s.committed_contents()["g.txt"], "g2\n")
        # The gate's HEAD is the commit being amended; its tree is the amended commit's.
        self.assert_gate_saw(s, s.out("rev-parse", "HEAD^{tree}"), second, s.committed_contents())
        self.assert_no_leftovers(s)

        amended = s.out("rev-parse", "HEAD")
        s.write("f.txt", f"1\n{MARKER}\n3\n")
        s.git("add", "f.txt")
        done = s.through_hook("commit", "--amend", "--no-edit")
        self.assertNotEqual(done.returncode, 0, "an amend with failing content must be refused")
        self.assertIn("pre-commit: regression gate FAILED", done.stdout + done.stderr)
        self.assertEqual(s.out("rev-parse", "HEAD"), amended)
        self.assert_no_leftovers(s)


    def test_links_and_line_endings_are_checked_out_as_ci_does(self):
        # Whatever the user's config says: a symbolic link as a link (core.symlinks=false
        # would write a file holding its target), and line endings as committed (core.autocrlf
        # or core.eol would write CRLF), except where the repository's .gitattributes ask for
        # a conversion, which CI's checkout makes too.
        cases = {
            "core.symlinks=false": ({"core.symlinks": "false"}, None, "\n"),
            "core.autocrlf=true": ({"core.autocrlf": "true"}, None, "\n"),
            "core.eol=crlf": ({"core.eol": "crlf"}, "lines.txt text\n", "\n"),
            "eol=crlf in .gitattributes": ({}, "lines.txt text eol=crlf\n", "\r\n"),
        }
        for name, (config, attributes, eol) in cases.items():
            with self.subTest(case=name):
                s = self.scratch()
                for key, value in config.items():
                    s.git("config", key, value)
                if attributes:
                    s.write(".gitattributes", attributes)
                    s.git("add", ".gitattributes")
                s.write("lines.txt", "a\nb\n")
                s.git("add", "lines.txt")
                target = s.git_input("g.txt", "hash-object", "-w", "--stdin")
                s.git("update-index", "--add", "--cacheinfo", f"120000,{target},link")
                done = s.through_hook("commit", "-m", name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                rec = s.gate_record()
                self.assertEqual(rec["tree"], s.out("rev-parse", "HEAD^{tree}"))
                self.assertEqual(rec["links"], {"link": "g.txt"},
                                 "a symbolic link is checked out as a link")
                self.assertEqual(rec["contents"]["lines.txt"], f"a{eol}b{eol}",
                                 "line endings are as committed, or as .gitattributes ask")
                self.assert_no_leftovers(s)

    def test_an_attribute_source_does_not_change_the_checkout(self):
        # Break test of d8f143e, H5: a tree named in GIT_ATTR_SOURCE or attr.tree stood in for the repository's
        # .gitattributes in the gate's checkout, and one asking for eol=crlf checked the files out with CRLF. The
        # checkout reads the attributes of the tree being committed, as CI's does, and the gate is given no
        # GIT_ATTR_SOURCE. Git reads GIT_ATTR_SOURCE from 2.41 (git.c, attr.c; RelNotes 2.41.0: --attr-source) and
        # attr.tree from 2.43 (config.c; RelNotes 2.43.0); only a Git older than that may skip a case, and only
        # where it answers as a Git that ignores the source (GPT review of 7133cc0, R20-F5: any error or other
        # answer skipped the case).
        def tree_with(s, attributes):
            blob = s.git_input(attributes, "hash-object", "-w", "--stdin")
            return s.git_input(f"100644 blob {blob}\t.gitattributes\n", "mktree")

        # name: (the repository's .gitattributes, where the source is named, its attributes, line ending,
        #        the first Git that reads it)
        cases = {
            "GIT_ATTR_SOURCE": (None, "env", "lines.txt text eol=crlf\n", "\n", (2, 41)),
            "git -c attr.tree": (None, "-c", "lines.txt text eol=crlf\n", "\n", (2, 43)),
            "attr.tree in the repository's config": (None, "config", "lines.txt text eol=crlf\n", "\n", (2, 43)),
            "GIT_ATTR_SOURCE without the repository's eol=crlf": ("lines.txt text eol=crlf\n", "env", "", "\r\n",
                                                                   (2, 41)),
        }
        for name, (attributes, where, source, eol, since) in cases.items():
            with self.subTest(case=name):
                s = self.scratch()
                if attributes:
                    s.write(".gitattributes", attributes)
                    s.git("add", ".gitattributes")
                s.write("lines.txt", "a\nb\n")
                s.git("add", "lines.txt")
                other = tree_with(s, source)
                env = dict(s.env)
                args = ["commit", "-m", name]
                if where == "env":
                    env["GIT_ATTR_SOURCE"] = other
                elif where == "-c":
                    args = ["-c", f"attr.tree={other}", *args]
                else:
                    s.git("config", "attr.tree", other)
                # the source applies here: it is what the hook must not let reach the checkout
                said = subprocess.run(["git", *args[:-3], "check-attr", "eol", "--", "lines.txt"], cwd=s.repo,
                                      env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
                ignored = "lines.txt: eol: crlf\n" if attributes else "lines.txt: eol: unspecified\n"
                wanted = "lines.txt: eol: unspecified\n" if attributes else "lines.txt: eol: crlf\n"
                self.assertEqual(said.returncode, 0, said.stdout + said.stderr)
                version = git_version(s.env)
                if version < since:
                    self.assertEqual(said.stdout, ignored, f"git {version} ignores the source")
                    self.skipTest(f"git {version} reads no attribute source this way (from {since})")
                self.assertEqual(said.stdout, wanted, f"precondition: git {version} reads the source")
                if s.record.exists():
                    s.record.unlink()
                done = subprocess.run(["git", *args], cwd=s.repo, env=env, capture_output=True, text=True,
                                      encoding="utf-8", timeout=300)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                rec = s.gate_record()
                self.assertEqual(rec["contents"]["lines.txt"], f"a{eol}b{eol}",
                                 "line endings are as committed, or as the commit's .gitattributes ask")
                self.assertIsNone(rec["attr_source"], "the gate is given no GIT_ATTR_SOURCE")
                self.assert_no_leftovers(s)

    def test_a_submodule_is_gated_by_the_commit_it_records(self):
        # The gate's checkout holds a submodule as the commit it records: an empty directory,
        # as in CI's checkout, which fetches no submodules. The hook's last check compares
        # that commit: another one staged while the gate runs refuses the commit.
        s = self.scratch()
        first = s.out("rev-parse", "HEAD")
        s.write("g.txt", "g2\n")
        s.git("commit", "-q", "--no-verify", "-am", "second")
        second = s.out("rev-parse", "HEAD")
        s.git("update-index", "--add", "--cacheinfo", f"160000,{first},sub")
        done = s.through_hook("commit", "-m", "submodule")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        rec = s.gate_record()
        self.assertEqual(rec["tree"], s.out("rev-parse", "HEAD^{tree}"))
        self.assertEqual(s.out("rev-parse", "HEAD:sub"), first)
        self.assertEqual([n for n in rec["contents"] if n.startswith("sub/")], [],
                         "no submodule contents are checked out")
        self.assert_no_leftovers(s)

        head = s.out("rev-parse", "HEAD")
        s.control.write_text(f"stage-gitlink {second}", encoding="utf-8")
        s.write("f.txt", "1\n2-submodule\n3\n")
        s.git("add", "f.txt")
        done = s.through_hook("commit", "-m", "late submodule")
        self.assertNotEqual(done.returncode, 0, "a submodule commit staged during the gate "
                            "must refuse the commit")
        self.assertIn("the index changed while the gate ran", done.stdout + done.stderr)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertEqual(s.out("rev-parse", ":sub"), second, "what was staged stays staged")
        self.assert_no_leftovers(s)

    def test_a_registered_submodule_is_not_checked_out_with_submodule_recurse(self):
        # A submodule added with `git submodule add`, and submodule.recurse=true in the
        # repository's config: read-tree would try to check the submodule out in the gate's
        # worktree, where it has no git directory, and fail. The gate's checkout holds the
        # submodule as an empty directory, and the user's submodule is left as it was.
        s = self.scratch()
        lib = s.root / "lib"
        lib.mkdir()
        s.git("init", "-q", "-b", "main", cwd=lib)
        s.write("lib.txt", "lib\n", base=lib)
        s.git("add", "lib.txt", cwd=lib)
        s.git("-c", "user.name=Lib", "-c", "user.email=lib@example.invalid",
              "commit", "-q", "-m", "lib", cwd=lib)
        s.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "sub")
        s.git("commit", "-q", "--no-verify", "-m", "add the submodule")
        s.git("config", "submodule.recurse", "true")
        sub = s.repo / "sub"
        sub_head, sub_status = s.out("rev-parse", "HEAD", cwd=sub), s.status(cwd=sub)
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        done = s.through_hook("commit", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(s.parents(), [head])
        rec = s.gate_record()
        self.assertEqual(rec["tree"], s.out("rev-parse", "HEAD^{tree}"))
        self.assertEqual([n for n in rec["contents"] if n.startswith("sub/")], [],
                         "no submodule contents are checked out")
        self.assertEqual(rec["contents"][".gitmodules"], (s.repo / ".gitmodules").read_text())
        self.assertEqual(s.out("rev-parse", "HEAD", cwd=sub), sub_head)
        self.assertEqual(s.status(cwd=sub), sub_status)
        self.assertEqual((sub / "lib.txt").read_text(encoding="utf-8"), "lib\n")
        self.assert_no_leftovers(s)

    def test_replacement_objects_are_not_applied(self):
        # refs/replace makes git read another object in a recorded one's place, and CI does
        # not fetch it. A replacement for the blob f.txt records must reach neither the gate's
        # checkout nor what the gate reads through git (a check that reads history, such as
        # tools/check_calibration_evidence.py): the gate checks the objects the commit and its
        # history record, as CI does. The commit's own environment applies replacements.
        s = self.scratch()
        self.assertNotIn("GIT_NO_REPLACE_OBJECTS", s.env)
        recorded = s.out("rev-parse", "HEAD:f.txt")
        replacement = s.git_input(f"{MARKER}\n", "hash-object", "-w", "--stdin")
        s.git("replace", recorded, replacement)
        self.assertIn(MARKER, s.out("cat-file", "-p", recorded), "precondition: the replacement applies")
        self.assertIn(MARKER, s.out("cat-file", "-p", "HEAD:f.txt"),
                      "precondition: a history read applies it too")
        s.write("g.txt", "g2\n")
        s.git("add", "g.txt")
        done = s.through_hook("commit", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        rec = s.gate_record()
        self.assertEqual(rec["contents"]["f.txt"], "1\n2\n3\n", "the checkout holds the recorded blob")
        self.assertEqual(rec["history"], "1\n2\n3\n", "the gate's history read sees the recorded blob")
        self.assertEqual(rec["no_replace"], "1")
        self.assertEqual(rec["tree"], s.out("rev-parse", "HEAD^{tree}"))
        self.assert_no_leftovers(s)

    def test_a_file_system_monitor_runs_nowhere_in_the_gates_checkout(self):
        # Break test of 08f6ac5, H5: core.fsmonitor in the user's config (a program, or `true`
        # for git's own daemon) applies to every worktree of the repository, the hook's
        # included. Git ran the program from the hook's own commands in its worktree (12 times
        # for one commit) and from every git the gate ran there that reads the index. The hook
        # gives its git and the gate core.fsmonitor empty, which turns it off, and so does
        # tools/git_env.py for every check and test: a program that records where it runs runs
        # for the commit in the user's checkout and nowhere in the gate's (for the daemon, see
        # the next test).
        s = self.scratch()
        log = s.root / "fsmonitor-log"
        s.write("fsmonitor.sh", f'#!/bin/sh\nprintf "%s\\n" "$PWD" >> "{log.as_posix()}"\nexit 1\n',
                base=s.root)
        os.chmod(s.root / "fsmonitor.sh", 0o755)
        s.git("config", "core.fsmonitor", (s.root / "fsmonitor.sh").as_posix())
        s.set_gate("fsmonitor")
        s.write("g.txt", "g2\n")
        s.git("add", "g.txt")
        if log.exists():
            log.unlink()
        done = s.through_hook("commit", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((s.root / "fsmonitor-probe").exists(), "the gate's check and test git ran")
        ran = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        self.assertTrue([w for w in ran if w.rstrip("/").endswith("/" + s.repo.name)],
                        f"precondition: the commit ran the monitor for the user's checkout: {ran}")
        self.assertEqual([w for w in ran if "holdshort-pre-commit." in w], [])
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

    def test_gits_own_file_system_monitor_serves_nothing_in_the_gates_checkout(self):
        # H5's daemon form, where git has one (macOS, Windows): with core.fsmonitor=true the
        # first git that reads an index starts `git fsmonitor--daemon` for its worktree, and the
        # daemon outlives it, watching a worktree the hook then removes. Every git writes trace2
        # events here (GIT_TRACE2_EVENT): none that runs in the gate's checkout, or below a git
        # that does, asks a monitor or starts one, and every monitor event is placed, while the
        # commit's own git asks the daemon for the user's checkout. The same reading of a trace
        # finds the daemon in a disposable worktree named as the gate's are, where it is turned on
        # on purpose (GPT review of 162c1b6, R27-F3: a process that wrote no def_repo event of its
        # own was taken for no gate's, and any such event for the user's checkout).
        s = self.scratch()
        if "not watching" not in s.git("fsmonitor--daemon", "status", check=False).stdout:
            self.skipTest("this git has no file system monitor daemon on this platform")

        def monitor(e: dict) -> bool:
            return (e.get("category", "").startswith("fsm") or e.get("child_class") == "fsmonitor"
                    or (e.get("event") == "cmd_name" and "fsmonitor" in e.get("name", "")))
        user = os.path.normcase(os.path.realpath(s.repo))

        def placed(trace: Path) -> dict:
            """The monitor events of `trace` by where their git ran: "gate" (a worktree whose path
            holds holdshort-pre-commit.), "user" (the user's checkout), "other" (another worktree,
            or none the trace names). Each git names its worktree in a def_repo event; one that
            names none ran for the nearest git above it that does: trace2 gives a git the session
            id of the git that started it, `/`, then its own."""
            events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
            worktree: dict = {}
            for e in events:
                if e.get("event") == "def_repo":
                    worktree.setdefault(e["sid"], e.get("worktree", ""))

            def where(sid: str) -> str:
                parts = sid.split("/")
                for n in range(len(parts), 0, -1):
                    w = worktree.get("/".join(parts[:n]))
                    if w is None:
                        continue
                    if "holdshort-pre-commit." in w:
                        return "gate"
                    return "user" if w and os.path.normcase(os.path.realpath(w)) == user else "other"
                return "other"
            found: dict = {}
            for e in events:
                if monitor(e):
                    found.setdefault(where(e["sid"]), []).append(e)
            return found

        # Control: the daemon turned on in a disposable worktree named as the gate's are.
        control, control_trace = s.root / "holdshort-pre-commit.control", s.root / "control-trace2.json"
        s.git("worktree", "add", "--detach", str(control))
        try:
            s.git("-c", "core.fsmonitor=true", "status", "--porcelain", cwd=control,
                  env=dict(s.env, GIT_TRACE2_EVENT=str(control_trace)))
        finally:
            s.git("fsmonitor--daemon", "stop", check=False, cwd=control)
            for attempt in range(10):
                if s.git("worktree", "remove", "--force", str(control), check=attempt == 9).returncode == 0:
                    break
                time.sleep(0.5)
        found = placed(control_trace)
        self.assertTrue(found.get("gate"), f"control: a daemon in a worktree named as the gate's is placed there: "
                                           f"{sorted(found)}")

        trace = s.root / "trace2.json"
        s.git("config", "core.fsmonitor", "true")
        s.set_gate("fsmonitor")
        s.write("g.txt", "g2\n")
        try:
            s.git("add", "g.txt")
            s.env["GIT_TRACE2_EVENT"] = str(trace)
            done = s.through_hook("commit", "-m", "x")
        finally:
            s.env.pop("GIT_TRACE2_EVENT", None)
            s.git("fsmonitor--daemon", "stop", check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        self.assertTrue([e for e in events if e.get("event") == "def_repo"
                         and "holdshort-pre-commit." in e.get("worktree", "")],
                        "precondition: git in the gate's checkout wrote trace2 events")
        found = placed(trace)
        self.assertTrue(found.get("user"), "precondition: the commit asked the daemon for the user's checkout")
        self.assertEqual(found.get("gate", []), [])
        self.assertEqual(found.get("other", []), [], "every monitor event is placed in the user's checkout")
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

    def test_personal_config_reaches_the_gates_checks_but_not_its_tests(self):
        # HOME is the gate's checkout, so ~/.gitconfig is read by nothing in the gate. An
        # XDG_CONFIG_HOME the caller set still reaches the gate's checks, which may read
        # personal config on purpose (tools/check_credential_hygiene.py); the gate's tests read
        # an empty file in its place (tools/git_env.py). This is the environment the hook gives
        # the gate; where the real gate then points its home checks, and USERPROFILE, are pinned
        # in tools/test_run_regression.py (HomeChecks) and tools/test_credential_hygiene.py.
        s = self.scratch()
        home, xdg = s.root / "home", s.root / "xdg"
        home.mkdir(exist_ok=True)
        (home / ".gitconfig").write_text("[probe]\n\thome = personal\n", encoding="utf-8", newline="")
        (xdg / "git").mkdir(parents=True)
        (xdg / "git" / "config").write_text("[probe]\n\txdg = personal\n", encoding="utf-8", newline="")
        del s.env["GIT_CONFIG_GLOBAL"]
        s.env["XDG_CONFIG_HOME"] = str(xdg)
        self.assertEqual((s.out("config", "--get", "probe.home"), s.out("config", "--get", "probe.xdg")),
                         ("personal", "personal"), "precondition: the commit's git reads both")
        s.set_gate("personal-config")
        s.write("g.txt", "g2\n")
        s.git("add", "g.txt")
        done = s.through_hook("commit", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        seen = json.loads((s.root / "personal-config.json").read_text(encoding="utf-8"))
        self.assertEqual(seen, {"check": {"home": "", "xdg": "personal"},
                                "test": {"home": "", "xdg": ""}})
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

    def callers_venv(self, s: Scratch) -> tuple[str, Path]:
        """A virtual environment whose python3 the hook finds first on PATH: its Python, and its site-packages."""
        env_dir = s.root / "env"
        venv.EnvBuilder(symlinks=os.name != "nt").create(env_dir)
        bin_dir = env_dir / ("Scripts" if os.name == "nt" else "bin")
        if os.name == "nt":  # which makes no python3
            shutil.copy2(bin_dir / "python.exe", bin_dir / "python3.exe")
        python = str(bin_dir / ("python3.exe" if os.name == "nt" else "python3"))
        # Debian's Python names directories a virtual environment does not have, too.
        packages = subprocess.run([python, "-c", "import os, site; print(next(p for p in "
                                   "site.getsitepackages() if os.path.isdir(p)))"],
                                  capture_output=True, encoding="utf-8", check=True, env=s.env).stdout
        s.env["PATH"] = f"{bin_dir}{os.pathsep}{s.env['PATH']}"
        return python, Path(packages.strip())

    def test_the_gate_imports_no_module_from_the_users_checkout(self):
        """The coordinator's test of 4a278f3, A1: where the caller's Python can import from the checkout (PYTHONPATH,
        or `pip install -e .` in a virtual environment), a module the commit lacks was found there, untracked, and the
        gate passed. The stash-based hook took the file away first. The gate here starts a test as the real one does,
        by sys.executable, and one by the `python3` of its PATH, as its scripts do (not on Windows, where the gate's
        own Python has no `python3`); the test imports the module as the project's do, by its name or from `tools`."""
        for setup in ("PYTHONPATH the checkout", "PYTHONPATH its tools", "installed editable"):
            with self.subTest(setup=setup):
                s = self.scratch()
                s.write("tools/run_regression.py", "import subprocess, sys\n"
                        "runs = [[sys.executable]] + ([] if sys.platform == 'win32' else [['python3']])\n"
                        "sys.exit(any([subprocess.run(run + ['tools/test_it.py']).returncode for run in runs]))\n")
                s.write("tools/test_it.py", "try:\n    import needed\nexcept ImportError:\n"
                        "    from tools import needed\nprint('needed is', needed.VALUE)\n"
                        "import sys\nfor p in sys.path:\n    if p.endswith('-packages'): print('packages from', p)\n")
                s.git("add", "-A")
                s.git("commit", "-q", "--no-verify", "-m", "a gate that imports")
                if setup == "installed editable":
                    python, packages = self.callers_venv(s)
                    (packages / "editable.pth").write_text(f"{s.repo}\n{s.repo / 'tools'}\n", encoding="utf-8")
                else:
                    python = sys.executable
                    s.env["PYTHONPATH"] = str(s.repo if setup == "PYTHONPATH the checkout" else s.repo / "tools")
                s.write("tools/needed.py", "VALUE = 'here'\n")
                s.write("f.txt", "1\n2-uses it\n3\n")
                s.git("add", "f.txt")
                found = subprocess.run([python, "-c", (s.repo / "tools/test_it.py").read_text(encoding="utf-8")],
                                       cwd=s.root, env=s.env, capture_output=True, encoding="utf-8")
                self.assertIn("needed is here\n", found.stdout, f"precondition: the caller's finds it {found}")
                head = s.out("rev-parse", "HEAD")
                done = s.through_hook("commit", "-m", "the module forgotten")
                output = done.stdout + done.stderr
                self.assertEqual(done.returncode, 1, output)
                runs = 1 if sys.platform == "win32" else 2
                self.assertEqual(output.count("No module named 'tools'"), runs, output)
                self.assertIn("regression gate FAILED (exit 1)", output)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                s.git("add", "tools/needed.py")
                done = s.through_hook("commit", "-m", "the module committed")
                output = done.stdout + done.stderr
                self.assertEqual(done.returncode, 0, output)
                self.assertEqual(output.count("needed is here"), runs, output)
                packages = re.findall(r"packages from (.*)", output)
                self.assertEqual([p for p in packages if "holdshort-pre-commit." not in p], [], "no one else's packages")
                self.assertEqual(len(packages), runs, output)
                self.assert_no_leftovers(s)

    def test_making_the_gates_python_runs_none_of_the_callers_site_code(self):
        """The coordinator's test of 62ff5349: the caller's Python makes the gate's in the user's checkout, and ran its
        site code there first (what a .pth file imports). It could write into the checkout, and a finder it put
        first gave the hook another `venv`, which refused the commit."""
        writes = "open('written-by-site', 'w').close()\n"
        breaks = ("import sys\nclass Finder:\n    def find_spec(name, path=None, target=None):\n"
                  "        if name == 'venv':\n            raise ImportError('not this venv')\n"
                  "sys.meta_path.insert(0, Finder)\n")
        for what, code in (("writes a file", writes), ("offers a broken venv", breaks)):
            with self.subTest(site_code=what):
                s = self.scratch()
                python, packages = self.callers_venv(s)
                (packages / "site_code.py").write_text(code, encoding="utf-8")
                (packages / "site_code.pth").write_text("import site_code\n", encoding="utf-8")
                ran = subprocess.run([python, "-I", "-c", "import venv"], cwd=s.root, env=s.env, capture_output=True)
                self.assertEqual((ran.returncode != 0, (s.root / "written-by-site").exists()),
                                 (code is breaks, code is writes), f"precondition: the site code runs {ran}")
                s.write("f.txt", "1\n2-site\n3\n")
                s.git("add", "f.txt")

                def files() -> dict:
                    return {p.relative_to(s.repo).as_posix(): p.read_bytes() for p in s.repo.rglob("*")
                            if p.is_file() and ".git" not in p.relative_to(s.repo).parts}
                before = files()
                done = s.through_hook("commit", "-m", "site code")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(files(), before, "the user's checkout is as it was")
                self.assert_gate_saw_commit(s)
                self.assert_no_leftovers(s)

    def test_a_checkout_path_may_end_in_a_newline_or_a_carriage_return(self):
        # Both are valid in a POSIX path. The hook reads every path from git whole, and the
        # gate is told the checkout's path as it is. A Windows name holds neither ([WinError
        # 123] making the directory, the Windows CI job), so no checkout there has such a path.
        if sys.platform == "win32":
            self.skipTest("a Windows file name holds no newline or carriage return")
        for name in ("repo\n", "repo\r", "repo\r\n"):
            with self.subTest(name=name):
                s = self.scratch(name=name)
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt")
                head = s.out("rev-parse", "HEAD")
                done = s.through_hook("commit", "-m", "x")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(s.parents(), [head])
                self.assert_gate_saw_commit(s)
                # exactly the path git gives, the name's last character included (macOS: /private/var)
                self.assertEqual(s.gate_record()["argv"], ["--local-state-root", str(s.repo.resolve())])
                self.assert_no_leftovers(s)


class FirstCommit(HookCase):
    """5. A first commit (no HEAD) is gated like any other: in a temporary worktree, on the index."""

    def test_first_commit_gates_the_index_in_a_temporary_worktree(self):
        for kind in ("clean", "untracked", "unstaged"):
            with self.subTest(dirt=kind):
                s = self.scratch(born=False)
                s.git("add", "-A")
                s.add_dirt(kind)
                done = s.through_hook("commit", "-m", "root")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(s.parents(), [])
                rec = s.gate_record()
                self.assert_gate_saw(s, s.out("rev-parse", "HEAD^{tree}"), rec["head"],
                                     s.committed_contents())
                self.assertEqual(s.out("ls-tree", rec["head"]), "",
                                 "the gate's HEAD is a commit of the empty tree")
                self.assertEqual(s.git("rev-list", "--parents", "-1", rec["head"]).stdout.split()[1:],
                                 [], "and a root commit")
                self.assert_dirt_untouched(s, kind)
                self.assert_no_leftovers(s)

    def test_a_first_commit_failing_gate_refuses(self):
        s = self.scratch(born=False)
        s.write("f.txt", f"1\n{MARKER}\n3\n")
        s.git("add", "-A")
        done = s.through_hook("commit", "-m", "root")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("pre-commit: regression gate FAILED", done.stdout + done.stderr)
        self.assertNotEqual(s.git("rev-parse", "-q", "--verify", "HEAD", check=False).returncode, 0)
        self.assertIn("f.txt", s.out("ls-files").splitlines(), "the index is kept")
        self.assert_no_leftovers(s)

    def test_assume_unchanged_hides_nothing_from_the_gate(self):
        # The index holds failing content and the file on disk does not, and assume-unchanged
        # hides the difference from `git diff`: the gate must check what is staged. A first
        # commit used to run the gate in the working tree whenever `git diff` showed nothing.
        for born in (False, True):
            with self.subTest(first_commit=not born):
                s = self.scratch(born=born)
                s.write("f.txt", f"1\n{MARKER}\n3\n")
                s.git("add", "-A")
                s.git("update-index", "--assume-unchanged", "f.txt")
                s.write("f.txt", "1\n2\n3\n")
                self.assertEqual(s.out("diff", "--name-only"), "", "precondition: git diff is empty")
                head = s.git("rev-parse", "-q", "--verify", "HEAD", check=False).stdout.strip()
                done = s.through_hook("commit", "-m", "x")
                self.assertNotEqual(done.returncode, 0, "the gate must check the staged content")
                self.assertIn("pre-commit: regression gate FAILED", done.stdout + done.stderr)
                self.assertEqual(s.git("rev-parse", "-q", "--verify", "HEAD", check=False)
                                 .stdout.strip(), head)
                self.assert_no_leftovers(s)


class FailClosed(HookCase):
    """6. Setup and cleanup failures refuse the commit; nothing of the user's is touched."""

    def test_no_temporary_directory_refuses(self):
        s = self.scratch()
        s.stop_merge()
        s.add_dirt("untracked")
        head, state = s.out("rev-parse", "HEAD"), s.state()
        s.env["TMPDIR"] = str(s.root / "missing")
        done = s.through_hook("commit", "--no-edit")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("cannot make a temporary directory for the gate", done.stdout + done.stderr)
        self.assertFalse(s.record.exists())
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertEqual(s.state(), state)
        self.assert_dirt_untouched(s, "untracked")
        self.assertEqual(len(s.worktrees()), 1)

    @unittest.skipIf(os.name == "nt", "a limit on the size of a file is POSIX's")
    def test_a_disk_without_room_for_the_checkout_refuses_and_says_what_to_do(self):
        """git says "unable to write file" and not why. A limit on a file's size stands in for the full disk."""
        s = self.scratch()
        s.write("large.txt", "x" * 3_000_000)
        s.git("add", "large.txt")
        head = s.out("rev-parse", "HEAD")
        done = subprocess.run(["bash", "-c", "trap '' XFSZ; ulimit -f 1024; exec git commit -m x"], cwd=s.repo, env=s.env,
                              capture_output=True, text=True, encoding="utf-8", timeout=300)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("unable to write file large.txt", done.stderr)
        self.assertIn("where the disk is full, make room on it, or set TMPDIR to a directory on another) — commit refused",
                      done.stderr)
        self.assertFalse(s.record.exists())
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assert_no_leftovers(s)

    def test_a_working_tree_root_the_hook_cannot_enter_refuses_naming_no_path(self):
        """Break test of a324284, H1: the hook refused with "cannot enter <the root>", the path
        raw, so a root whose name holds E2 80 AE (U+202E, a bidi override) or C2 9B (CSI)
        reached the terminal as those bytes, under any locale. git cannot be made to name a root
        the hook cannot enter through `git commit` (git puts its own exec-path first on a hook's
        PATH), so the hook runs as git runs it, from the checkout, with a git first on PATH that
        names such a root, one that is not there, and is the real git for every other command.
        The refusal says what failed and names no path."""
        if sys.platform == "win32":
            self.skipTest("a POSIX shell script stands in for git")
        s = self.scratch()
        real_git = shutil.which("git", path=s.env["PATH"])
        self.assertIsNotNone(real_git, "precondition: git is installed")
        bin_dir = s.root / "bin"
        bin_dir.mkdir()
        gone = os.fsencode(str(s.root)) + b"/gone\xe2\x80\xae\xc2\x9b"
        (bin_dir / "git").write_bytes(
            b"#!/bin/sh\n"
            b'if [ "$1 $2" = "rev-parse --show-toplevel" ]; then printf \'%s\\n\' \'' + gone + b"'; exit 0; fi\n"
            b'exec \'' + os.fsencode(real_git) + b'\' "$@"\n')
        (bin_dir / "git").chmod(0o755)
        env = dict(s.env, PATH=str(bin_dir) + os.pathsep + s.env["PATH"])
        found = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=s.repo, env=env,
                               capture_output=True, timeout=60)
        self.assertEqual(found.stdout, gone + b"\n", "precondition: the stand-in names that root")
        done = subprocess.run(["bash", str(s.repo / ".githooks" / "pre-commit")], cwd=s.repo, env=env,
                              capture_output=True, timeout=120)
        output = done.stdout + done.stderr
        self.assertEqual(done.returncode, 1, output)
        self.assertIn(b"pre-commit: cannot enter the working tree's root \xe2\x80\x94 commit refused", output)
        self.assertNotIn(os.fsencode(str(s.root)), output, "the refusal names no path")
        self.assertNotIn(b"\xe2\x80\xae", output)
        self.assertFalse(s.record.exists(), "the gate must not run")

    def test_a_tool_that_cannot_run_refuses_the_commit(self):
        # With only git, bash, python3 (for the gate), mktemp, cp and rm on PATH, the hook
        # commits, and no command it runs is missing: it uses nothing else. Without any one
        # of the system tools, the commit is refused. A check whose command cannot run must
        # never read as a pass: a grep that could not run once let the checkout's completeness
        # check through. The PATH of links is POSIX's: on Windows git looks for the hook's bash
        # by its .exe name and cannot spawn the hook ("cannot spawn .githooks/pre-commit", the
        # Windows CI job), and Git for Windows' programs load their DLLs from their own
        # directories, not from a link's.
        if sys.platform == "win32":
            self.skipTest("a PATH of links to POSIX tools: Windows finds and loads programs otherwise")
        s = self.scratch()
        bin_dir = s.root / "bin"
        bin_dir.mkdir()
        system = ("mktemp", "cp", "rm")
        for name in ("git", "bash", "python3") + system:
            # The tool under test from PATH; the system's own copy of the others, as a wrapper
            # first on PATH (some hosted shells put an rm guard there) can need a later entry.
            found = ((shutil.which(name, path="/usr/bin:/bin") if name in system else None)
                     or shutil.which(name, path=s.env["PATH"]))
            self.assertIsNotNone(found, f"precondition: {name} is installed")
            (bin_dir / name).symlink_to(found)
        s.env["PATH"] = str(bin_dir)
        s.write("f.txt", "1\n2-tools\n3\n")
        s.git("add", "f.txt")
        done = s.through_hook("commit", "-m", "tools")
        output = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, output)
        self.assertNotIn("not found", output, "the hook ran a command that is not on PATH")
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)
        for name in system:
            with self.subTest(missing=name):
                head = s.out("rev-parse", "HEAD")
                s.write("f.txt", f"1\n2-without-{name}\n3\n")
                s.git("add", "f.txt")
                (bin_dir / name).rename(s.root / name)
                try:
                    done = s.through_hook("commit", "-m", f"without {name}")
                finally:
                    (s.root / name).rename(bin_dir / name)
                self.assertNotEqual(done.returncode, 0,
                                    f"without {name} the commit must be refused")
                self.assertIn("commit refused", done.stdout + done.stderr)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                # Without rm the hook cannot remove its temporary directory; it says so.
                for leftover in s.tmpdir.iterdir():
                    shutil.rmtree(leftover)
                s.git("worktree", "prune")
                self.assert_no_leftovers(s)

    def test_a_file_stored_unnormalized_is_named(self):
        """The coordinator's test of 4a278f3, A2: a file the commit stores otherwise than its .gitattributes would (CRLF
        where they say eol=lf) refused the commit, and nothing said which. git compares the content only where the
        file's time does not tell it from the index's, so a commit made as a second ends can pass: tried again."""
        s = self.scratch()
        s.write(".gitattributes", "*.txt text eol=lf\n")
        s.git("add", ".gitattributes")
        name = os.fsdecode("crlf \u202e.txt".encode("utf-8"))  # as argv takes it, under an ASCII locale too
        for attempt in range(5):
            blob = s.git_input(f"{attempt}\r\n", "hash-object", "-w", "--no-filters", "--stdin")
            s.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
            done = s.through_hook("commit", "-m", "unnormalized")
            if done.returncode:
                break
        output = done.stdout + done.stderr
        self.assertEqual(done.returncode, 1, output)
        self.assertIn('\n"crlf \\342\\200\\256.txt"\npre-commit: the gate\'s checkout does not hold every file being '
                      "committed", "\n" + output)
        self.assertNotIn("f.txt\n", output, "only the file that differs")
        self.assertFalse(s.record.exists(), "the gate must not run")
        self.assert_no_leftovers(s)

    @unittest.skipIf(sys.platform == "win32", "a link to python3 on PATH: Windows finds programs otherwise")
    def test_a_python_of_a_relative_path_entry_runs_the_gate(self):
        """The coordinator's test of 4a278f3, A3: python3 was looked up in the working tree's root and run in the
        gate's worktree, so one found by a relative entry of PATH refused every commit with 127."""
        s = self.scratch()
        (s.repo / "bin").mkdir()
        (s.repo / "bin" / "python3").symlink_to(sys.executable)
        s.env["PATH"] = f"bin{os.pathsep}{s.env['PATH']}"
        s.write("f.txt", "1\n2-relative\n3\n")
        s.git("add", "f.txt")
        done = s.through_hook("commit", "-m", "relative PATH")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

    def test_a_python_without_venv_refuses_and_says_what_is_missing(self):
        """The gate's own Python is made by the standard library's venv, which some distributions package apart."""
        s = self.scratch()
        s.write("lib/venv.py", "raise ImportError('no venv here')\n")
        s.git("add", "-A")
        s.git("commit", "-q", "--no-verify", "-m", "a venv module of the checkout's: never read")
        s.write("f.txt", "1\n2-venv\n3\n")
        s.git("add", "f.txt")
        s.env["PYTHONPATH"] = str(s.repo / "lib")
        done = s.through_hook("commit", "-m", "the standard library's")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        hook = (s.repo / ".githooks" / "pre-commit").read_text(encoding="utf-8")
        self.assertEqual(hook.count("import os, sys, venv\n"), 1)
        s.write(".githooks/pre-commit", hook.replace("import os, sys, venv\n", "import os, sys, no_venv_here\n"))
        s.write("f.txt", "1\n2-no venv\n3\n")
        s.git("add", "f.txt")
        done = s.through_hook("commit", "-m", "none")
        output = done.stdout + done.stderr
        self.assertEqual(done.returncode, 1, output)
        self.assertIn("no_venv_here", output)
        self.assertIn("pre-commit: cannot make the gate a Python environment of its own", output)
        self.assertFalse(s.record.exists(), "the gate must not run")
        self.assert_no_leftovers(s)

    def test_gate_missing_from_the_commit_refuses(self):
        s = self.scratch()
        s.git("rm", "-q", "--cached", "tools/run_regression.py")  # still on disk, untracked
        done = s.through_hook("commit", "-m", "drop the gate")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("tools/run_regression.py missing", done.stdout + done.stderr)
        self.assertFalse(s.record.exists())
        # Break test of cf4614c, N2: the cleanup the hook's exit runs named the directory and
        # the entry it had removed, as gone() took a bare `return`'s status, in the EXIT trap
        # the refusal's 1.
        self.assert_no_leftovers(s, output=done.stdout + done.stderr)

    def test_commit_from_a_linked_worktree(self):
        s = self.scratch()
        linked = s.root / "linked"
        s.git("worktree", "add", "-q", "-b", "side", str(linked))
        s.stop_merge(cwd=linked)
        ours = s.out("rev-parse", "HEAD", cwd=linked)
        s.add_dirt("untracked", base=linked)
        done = s.through_hook("commit", "--no-edit", cwd=linked)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(s.parents(cwd=linked), [ours, s.out("rev-parse", "other")])
        self.assert_gate_saw_commit(s, cwd=linked)
        self.assertNotEqual(Path(s.gate_record()["cwd"]).resolve(), linked.resolve())
        self.assert_dirt_untouched(s, "untracked", base=linked)
        self.assert_no_leftovers(s, worktrees=2)

    def test_commit_from_a_checkout_with_a_separate_git_directory(self):
        # `git init --separate-git-dir` moves the git directory out and leaves a .git file.
        s = self.scratch()
        s.git("init", "-q", f"--separate-git-dir={s.root / 'separate.git'}")
        self.assertTrue((s.repo / ".git").is_file(), "precondition: .git is a file")
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        done = s.through_hook("commit", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(s.parents(), [head])
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

    def test_a_git_directory_named_only_from_outside_refuses(self):
        # With no .git in the checkout, git finds the repository only through GIT_DIR (or
        # --git-dir), and the gate, which finds it from the checkout, could not: the hook
        # refuses before it makes anything. Inside another repository, the checkout would lead
        # git to that one. The refusal says which, and names no path: it named the checkout and
        # the git directory raw, controls and all (break test of a324284, H1).
        unknown = "from the checkout git cannot determine the repository"
        for case, why in (("GIT_DIR and core.worktree", unknown),
                          ("--git-dir and --work-tree", unknown),
                          ("inside another repository",
                           "from the checkout git finds another git directory")):
            with self.subTest(case=case):
                s = self.scratch()
                gitdir = s.root / "separate.git"
                s.git("init", "-q", f"--separate-git-dir={gitdir}")
                (s.repo / ".git").unlink()
                plain = dict(s.env, GIT_DIR=str(gitdir), GIT_WORK_TREE=str(s.repo))
                if case == "--git-dir and --work-tree":
                    env = s.env
                    args = [f"--git-dir={gitdir}", f"--work-tree={s.repo}", "commit", "-m", "x"]
                else:
                    s.git("config", "core.worktree", str(s.repo), env=plain)
                    env, args = dict(s.env, GIT_DIR=str(gitdir)), ["commit", "-m", "x"]
                if case == "inside another repository":
                    s.git("init", "-q", cwd=s.root)
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt", env=plain)

                def read(*a):
                    return s.git(*a, env=plain).stdout

                head, staged = read("rev-parse", "HEAD"), read("ls-files", "-s")
                config = (gitdir / "config").read_bytes()
                if s.record.exists():
                    s.record.unlink()
                done = subprocess.run(["git", *args], cwd=s.repo, env=env, capture_output=True,
                                      text=True, encoding="utf-8", timeout=300)
                output = done.stdout + done.stderr
                self.assertNotEqual(done.returncode, 0, output)
                self.assertIn(f"does not lead git to the repository this commit uses ({why})", output)
                self.assertNotIn(str(s.root), output, "the refusal names no path")
                self.assertFalse(s.record.exists(), "the gate must not run")
                self.assertEqual(read("rev-parse", "HEAD"), head)
                self.assertEqual(read("ls-files", "-s"), staged)
                self.assertEqual((gitdir / "config").read_bytes(), config)
                self.assertEqual(read("worktree", "list", "--porcelain").count("worktree "), 1)
                self.assertFalse((gitdir / "worktrees").exists())
                self.assertEqual(os.listdir(s.tmpdir), [])

    def test_a_lookup_that_fails_is_not_said_to_be_named_from_outside(self):
        """GPT's review of b4d4afe, R54-F1: where git's lookup from the checkout fails (no
        repository there, or one git cannot read), the refusal said the git directory "is named
        from outside the checkout", which a read error does not show. It says it may be, and
        points at git's own message above it. git cannot be made to fail that lookup alone
        through `git commit`, so the hook runs as git runs it, from the checkout, with a git
        first on PATH that fails the hook's second `rev-parse --absolute-git-dir` (its lookup
        once git's variables are cleared) and is the real git for every other command."""
        if sys.platform == "win32":
            self.skipTest("a POSIX shell script stands in for git")
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        real_git = shutil.which("git", path=s.env["PATH"])
        self.assertIsNotNone(real_git, "precondition: git is installed")
        bin_dir, counter = s.root / "bin", s.root / "lookups"
        bin_dir.mkdir()
        (bin_dir / "git").write_text(
            "#!/bin/sh\n"
            'if [ "$1 $2" = "rev-parse --absolute-git-dir" ]; then\n'
            f"  n=$(cat {shlex.quote(str(counter))} 2>/dev/null || echo 0); n=$((n + 1))\n"
            f"  echo \"$n\" > {shlex.quote(str(counter))}\n"
            '  if [ "$n" -eq 2 ]; then echo "fatal: the stand-in cannot read it" >&2; exit 128; fi\n'
            "fi\n"
            f'exec {shlex.quote(real_git)} "$@"\n', encoding="utf-8", newline="")
        (bin_dir / "git").chmod(0o755)
        env = dict(s.env, PATH=str(bin_dir) + os.pathsep + s.env["PATH"])
        done = subprocess.run(["bash", str(s.repo / ".githooks" / "pre-commit")], cwd=s.repo, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        output = done.stdout + done.stderr
        self.assertEqual(counter.read_text(encoding="utf-8").strip(), "2",
                         "precondition: the stand-in failed the hook's second lookup")
        self.assertEqual(done.returncode, 1, output)
        self.assertIn("fatal: the stand-in cannot read it", output, "git's message reaches the terminal")
        own = "\n".join(line for line in output.splitlines() if line.startswith("pre-commit:"))
        self.assertIn("does not lead git to the repository this commit uses (from the checkout git "
                      "cannot determine the repository)", own)
        self.assertIn("may be named from outside the checkout", own)
        self.assertNotIn("is named from outside the checkout", own)
        self.assertIn("git's message above", own)
        self.assertFalse(s.record.exists(), "the gate must not run")
        self.assertEqual(os.listdir(s.tmpdir), [])

    def test_broken_gate_worktree_is_still_removed(self):
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        s.set_gate("break-gitfile")
        done = s.through_hook("commit", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assert_no_leftovers(s)
        admin = s.repo / ".git" / "worktrees"
        self.assertEqual(sorted(os.listdir(admin)) if admin.exists() else [], [],
                         "the worktree's entry in .git/worktrees must be removed too")

    def skip_unless_permissions_bind(self):
        probe = Path(self._tmp.name) / "probe"
        probe.mkdir()
        (probe / "f").write_text("x", encoding="utf-8")
        probe.chmod(0o500)
        try:
            os.remove(probe / "f")
            self.skipTest("this process deletes files in a read-only directory (root, or "
                          "CAP_DAC_OVERRIDE), so a worktree that cannot be removed cannot be made")
        except PermissionError:
            pass
        finally:
            probe.chmod(0o700)
            shutil.rmtree(probe)

    def test_worktree_that_cannot_be_removed_refuses(self):
        self.skip_unless_permissions_bind()
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        s.set_gate("lock-parent")
        try:
            done = s.through_hook("commit", "-m", "x")
            self.assertNotEqual(done.returncode, 0, "a cleanup failure must refuse the commit")
            self.assertIn("was not removed — commit refused", done.stdout + done.stderr)
            self.assertNotIn(str(s.repo), done.stdout + done.stderr,
                             "the refusal names no path in the checkout")
            self.assertEqual(s.out("rev-parse", "HEAD"), head)
        finally:
            for locked in s.tmpdir.glob("*/locked"):
                locked.chmod(0o700)

    def test_a_temporary_directory_the_hook_cannot_reach_refuses(self):
        # The gate passes, then its temporary directory cannot be reached: the TMPDIR above it
        # lost its permissions. `[ -e ]` is false for a path in a directory the hook may not
        # search, so the hook takes the directory for gone only where the directory above it can
        # be searched.
        self.skip_unless_permissions_bind()
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head, staged = s.out("rev-parse", "HEAD"), s.out("ls-files", "-s")
        s.set_gate("lock-tmpdir")
        trace = s.root / "trace2.json"
        s.env["GIT_TRACE2_EVENT"] = str(trace)  # the hook's git commands inherit it
        try:
            done = s.through_hook("commit", "-m", "x")
        finally:
            s.tmpdir.chmod(0o700)
            del s.env["GIT_TRACE2_EVENT"]
        output = done.stdout + done.stderr
        # Break test of b4d4afe, H2: git cannot look the worktree up, and what it exits with then
        # is git's own: 0 by the path it recorded (it takes the worktree for one already gone and
        # drops its entry), 128 through a link it cannot resolve (CI on 8637d81), and another git
        # may say another. The refusal rests on neither git's status nor rm's, so the test pins
        # only that the hook ran the removal, and shows git's status where it fails (GPT's review
        # of cf4614c, R55-F2).
        removes = self.trace2_exits(trace, "worktree", "remove")
        self.assertTrue(removes, "precondition: the hook ran `git worktree remove`")
        output += f"\n(git worktree remove exited {removes})"
        self.assertNotEqual(done.returncode, 0, "a cleanup failure must refuse the commit:\n" + output)
        self.assertIn("could not remove the gate's temporary worktree", output)
        self.assertIn("was not removed — commit refused", output)
        self.assertNotIn(str(s.repo), output, "the refusal names no path in the checkout")
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertEqual(s.out("ls-files", "-s"), staged)
        left = os.listdir(s.tmpdir)
        self.assertEqual(len(left), 1, "the temporary directory was really left behind")
        self.assertIn(f"{left[0]} {TMP_WHERE}", output, "the message names what is left")
        shutil.rmtree(s.tmpdir / left[0])
        s.git("worktree", "prune")
        self.assert_no_leftovers(s)

    def test_a_temporary_directory_rm_says_nothing_of_is_named_where_not_shown_gone(self):
        """CI on 326a1da: macOS's rm -rf exited 0, saying nothing, for the hook's temporary
        directory below a TMPDIR it may not search, and the refusal, which judged the directory
        by rm's status and `[ -e ]`, did not name it. Through a link, as macOS's TMPDIR is, git
        kept the worktree's entry, and the refusal named the entry alone; by the real path git
        drops the entry, and nothing was left to name: the commit was made with the directory
        left behind. An rm on PATH that hides its failure stands in for macOS's (the real rm's
        output is discarded and its status recorded); by either path the directory, which
        cannot be shown gone, is named and the commit refused."""
        self.skip_unless_permissions_bind()
        for through_a_link in (False, True):
            with self.subTest(through_a_link=through_a_link):
                s = self.scratch()
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt")
                head, staged = s.out("rev-parse", "HEAD"), s.out("ls-files", "-s")
                real_rm = shutil.which("rm", path=s.env["PATH"])
                statuses, bin_dir = s.root / "rm-statuses", s.root / "bin"
                bin_dir.mkdir()
                (bin_dir / "rm").write_text(
                    "#!/bin/sh\n"
                    'case "$*" in *holdshort-pre-commit*)\n'
                    f'  {shlex.quote(real_rm)} "$@" 2>/dev/null\n'
                    f'  echo "$?" >> {shlex.quote(str(statuses))}\n'
                    "  exit 0 ;;\n"
                    "esac\n"
                    f'exec {shlex.quote(real_rm)} "$@"\n', encoding="utf-8", newline="")
                (bin_dir / "rm").chmod(0o755)
                s.env["PATH"] = str(bin_dir) + os.pathsep + s.env["PATH"]
                # The TMPDIR the hook is given: by its real path, or through a link of the test's
                # own, whatever path the suite's TMPDIR takes.
                s.env["TMPDIR"] = os.path.realpath(s.tmpdir)
                if through_a_link:
                    link = s.root / "tmp-link"
                    link.symlink_to(s.env["TMPDIR"], target_is_directory=True)
                    s.env["TMPDIR"] = str(link)
                s.set_gate("lock-tmpdir")
                try:
                    done = s.through_hook("commit", "-m", "x")
                finally:
                    s.tmpdir.chmod(0o700)
                output = done.stdout + done.stderr
                self.assertTrue(statuses.exists(), "precondition: the hook's rm is the stand-in")
                left = os.listdir(s.tmpdir)
                self.assertEqual(len(left), 1, "precondition: the temporary directory was left behind")
                self.assertNotIn("rm: ", output, "precondition: rm said nothing of what it left")
                self.assertNotEqual(done.returncode, 0, "a cleanup failure must refuse the commit:\n" + output)
                self.assertIn("was not removed — commit refused", output)
                self.assertIn(f"{left[0]} {TMP_WHERE}", output, "the message names what is left")
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertEqual(s.out("ls-files", "-s"), staged)
                shutil.rmtree(s.tmpdir / left[0])
                s.git("worktree", "prune")
                self.assert_no_leftovers(s)

    def test_a_tmpdir_link_removed_during_the_gate_leaves_nothing_behind(self):
        """Break test of cf4614c, H3: with TMPDIR a link, removed while the gate ran, the hook's rm
        and git found nothing by TMPDIR's path, and gone() took the directory, still at the link's
        old target, for gone: the refusal named the worktree's entry alone, and the directory was
        left with nothing naming it. The hook makes its directory in TMPDIR's physical path now,
        and removes it by that path: the passing commit is made, and nothing is left."""
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        link = s.root / "tmp-link"
        try:
            link.symlink_to(os.path.realpath(s.tmpdir), target_is_directory=True)
        except OSError as e:  # Windows, without the right to make a link
            self.skipTest(f"cannot make a link here: {e}")
        s.env["TMPDIR"] = str(link)
        s.set_gate("unlink-tmpdir")
        done = s.through_hook("commit", "-m", "x")
        output = done.stdout + done.stderr
        self.assertTrue(s.record.exists(), "precondition: the gate ran")
        self.assertFalse(os.path.lexists(link), "precondition: the gate removed TMPDIR's link")
        self.assert_no_leftovers(s)
        self.assertEqual(done.returncode, 0, output)
        self.assertNotEqual(s.out("rev-parse", "HEAD"), head, "the passing commit is made")

    def moved_by_the_gate(self, mode: str):
        """A commit through the hook whose passing gate moves something on the worktree's way
        (`mode`, the stub gate's). Returns the result, the HEAD before it, and the directory what
        was moved is left in; the scratch's TMPDIR is there again, empty, once the test ends."""
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        s.set_gate(mode)
        moved = Path(str(s.tmpdir) + "-moved")
        self.addCleanup(self.tidy_moved, s, moved)
        done = s.through_hook("commit", "-m", "x")
        self.assertTrue(s.record.exists(), "precondition: the gate ran")
        return s, done, head, moved if mode.startswith("move-tmpdir") else s.tmpdir

    def assert_said_moved(self, output: str) -> str:
        """The hook says, once, that the worktree was moved, and names it as it made it. Returns
        the name of the directory it made it in."""
        self.assertEqual(output.count("pre-commit: the gate's temporary worktree was moved or removed while "
                                      "the gate ran: what was moved may be left where it was moved"), 1, output)
        made = re.search(r"the hook made it as (holdshort-pre-commit\.[A-Za-z0-9]{6})/\1 "
                         + re.escape(TMP_WHERE) + " — commit refused", output)
        self.assertIsNotNone(made, "the refusal names the worktree as the hook made it\n" + output)
        return made.group(1)

    @staticmethod
    def tidy_moved(s: Scratch, moved: Path) -> None:
        shutil.rmtree(moved, ignore_errors=True)
        s.tmpdir.mkdir(exist_ok=True)
        for p in s.tmpdir.iterdir():
            shutil.rmtree(p, ignore_errors=True)
        s.git("worktree", "prune", check=False)

    @unittest.skipIf(sys.platform == "win32", "Windows does not rename a directory a process works in")
    def test_a_gate_that_moves_its_worktree_refuses_the_commit(self):
        """Break test of 403d915, H2: a passing gate that moved the hook's directory, the
        worktree, or the directory TMPDIR names (another made in its place or not) left the
        commit made, with the moved checkout left and nothing naming it: the removal by the
        worktree's path found nothing there, git dropped the worktree's entry, and gone() took the
        directory for gone. The stated limit named only TMPDIR's directory moved and remade. The
        worktree is gone from its path once the gate has run, and the commit is refused now,
        the refusal naming the worktree as the hook made it (060ba3e's H4, rerun with this fix,
        was refused with nothing naming it)."""
        for mode in ("move-parent", "move-worktree", "move-tmpdir", "move-tmpdir remake"):
            with self.subTest(mode=mode):
                s, done, head, where = self.moved_by_the_gate(mode)
                output = done.stdout + done.stderr
                self.assertEqual(done.returncode, 1, output)
                self.assertEqual(s.out("rev-parse", "HEAD"), head, output)
                name = self.assert_said_moved(output)
                if mode == "move-parent":
                    self.assertTrue((s.tmpdir / ("moved-" + name) / name).is_dir(), output)
                elif mode.startswith("move-tmpdir"):
                    self.assertTrue((where / name / name).is_dir(), output)
                self.assertEqual(len(s.worktrees()), 1, "the worktree's entry is dropped")
                self.assertTrue(where.is_dir() and any(where.iterdir()),
                                "precondition: what the gate moved is left where it moved it")

    @unittest.skipIf(sys.platform == "win32", "Windows does not rename a directory a process works in")
    def test_a_moved_worktree_is_said_where_the_removal_fails_too(self):
        """GPT's review of d0904a9, R58-F1: the hook said that the worktree was moved only after a
        removal that had left nothing. Where the gate also left the worktree's entry unable to be
        removed, the refusal named the entry and nothing said that the worktree was moved."""
        s, done, head, where = self.moved_by_the_gate("move-worktree deep-entry")
        output = done.stdout + done.stderr
        holder = s.repo / ".git" / "worktrees"
        entries = [e for e in os.listdir(holder) if e.startswith("holdshort-pre-commit.")]
        self.assertEqual(len(entries), 1, "precondition: the worktree's entry is left:\n" + output)
        shutil.rmtree(holder / entries[0])
        self.assertEqual(done.returncode, 1, output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head, output)
        self.assertIn(f"could not remove the gate's temporary worktree: its entry worktrees/{entries[0]}", output)
        self.assertEqual(sorted(os.listdir(where)), ["moved-worktree"], output)
        self.assert_said_moved(output)

    @POSIX_SIGNALS
    def test_a_moved_worktree_is_said_where_a_signal_ends_the_hook_too(self):
        """GPT's review of d0904a9, R58-F1, the same loss on another way out: a signal during the
        gate that moved the worktree ended the hook before it looked, and nothing said that the
        worktree was moved. The signal is still what the hook exits for."""
        s = self.scratch()
        head = s.out("rev-parse", "HEAD")
        self.addCleanup(self.tidy_moved, s, Path(str(s.tmpdir) + "-moved"))
        code, output = self.signal_during_the_gate(s, signal.SIGTERM, "move-worktree wait")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head, output)
        self.assertEqual(sorted(os.listdir(s.tmpdir)), ["moved-worktree"], output)
        self.assertIn(f"pre-commit: interrupted by SIGTERM (exit {128 + signal.SIGTERM}) — commit refused", output)
        self.assert_said_moved(output)

    @unittest.skipIf(sys.platform == "win32", "Windows does not rename a directory a process works in")
    def test_a_gate_that_leaves_no_directory_where_its_worktree_was_refuses_the_commit(self):
        """GPT's review of d0904a9, R58-F2: a gate that moved the worktree and put a file at its
        path, or a link to where it moved it, was taken for one that did not move it: the commit
        was made with the moved directory left. The limit the hook states named a directory made
        there alone. What is there is no directory of its own, so the hook tells the two apart."""
        for mode in ("move-worktree file", "move-worktree link"):
            with self.subTest(mode=mode):
                s, done, head, where = self.moved_by_the_gate(mode)
                output = done.stdout + done.stderr
                self.assertEqual(sorted(os.listdir(where)), ["moved-worktree"], output)
                self.assertEqual(len(s.worktrees()), 1, "the worktree's entry is dropped")
                self.assertEqual(done.returncode, 1, output)
                self.assertEqual(s.out("rev-parse", "HEAD"), head, output)
                self.assert_said_moved(output)

    @unittest.skipIf(sys.platform == "win32", "Windows does not rename a directory a process works in")
    def test_a_gate_that_moves_its_worktree_and_remakes_its_path_is_a_stated_limit(self):
        """Break test of 403d915, H2, the limit the hook states: a gate that moves the worktree and
        makes a directory again at its path is not told from one that did not move it. The
        removal by that path removes the new directory, and the commit, its gate passed, is made
        with the moved checkout left. This pins the limit as the hook's header states it."""
        s, done, head, where = self.moved_by_the_gate("move-worktree remake")
        output = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, output)
        self.assertNotEqual(s.out("rev-parse", "HEAD"), head, output)
        self.assertEqual(sorted(os.listdir(where)), ["moved-worktree"], output)

    def test_a_directory_left_after_tmpdirs_link_is_removed_is_named_where_it_is(self):
        """Break test of 060ba3e, H7 (GPT's review of 060ba3e, R56-F2): with TMPDIR a link the
        gate removes, and a directory the removal cannot empty, the refusal named the directory
        "in $TMPDIR", which led nowhere by then. It names it in the directory $TMPDIR named as the
        hook started, where it is."""
        self.skip_unless_permissions_bind()
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        link = s.root / "tmp-link"
        link.symlink_to(os.path.realpath(s.tmpdir), target_is_directory=True)
        s.env["TMPDIR"] = str(link)
        s.set_gate("unlink-tmpdir lock-parent")
        try:
            done = s.through_hook("commit", "-m", "x")
        finally:
            for locked in s.tmpdir.glob("*/locked"):
                locked.chmod(0o700)
        output = done.stdout + done.stderr
        self.assertFalse(os.path.lexists(link), "precondition: the gate removed TMPDIR's link")
        left = os.listdir(s.tmpdir)
        self.assertEqual(len(left), 1, "precondition: the temporary directory was left behind")
        self.assertNotEqual(done.returncode, 0, "a cleanup failure must refuse the commit:\n" + output)
        self.assertIn(f"could not remove the gate's temporary worktree: {left[0]} {TMP_WHERE}", output)
        self.assertNotIn(f"{left[0]} in $TMPDIR", output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        shutil.rmtree(s.tmpdir / left[0])
        s.git("worktree", "prune")
        self.assert_no_leftovers(s)

    def test_a_worktree_entry_left_behind_is_named_by_its_name(self):
        """Break test of a324284, H1 (a): the entry of a worktree the hook cannot remove is in the
        repository's common git directory, here in the checkout, and the refusal named it by its
        path, the checkout's name and all. It names it by its name now."""
        self.skip_unless_permissions_bind()
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        s.set_gate("lock-entry")
        try:
            done = s.through_hook("commit", "-m", "x")
        finally:
            for locked in s.tmpdir.glob("*/*/locked"):
                locked.chmod(0o700)
        output = done.stdout + done.stderr
        self.assertNotEqual(done.returncode, 0, "a cleanup failure must refuse the commit:\n" + output)
        self.assertIn("was not removed — commit refused", output)
        entries = os.listdir(s.repo / ".git" / "worktrees")
        self.assertEqual(len(entries), 1, "precondition: the worktree's entry is left behind")
        self.assertNotIn(str(s.repo), output, "the refusal names no path in the checkout")
        self.assertIn(f"its entry worktrees/{entries[0]} in the repository's common git directory", output)
        # GPT's review of 586bd52, R53-F3: `git worktree prune` prunes every stale entry, another
        # worktree's moved away among them, so the refusal suggests its dry run first, and no
        # prune before it.
        own = "\n".join(line for line in output.splitlines() if line.startswith("pre-commit:"))
        self.assertIn("git worktree prune --dry-run --verbose", own)
        self.assertEqual(re.findall(r"git worktree prune(?! --dry-run --verbose)", own), [],
                         "the refusal suggests no prune before git's dry run is read")
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        for left in os.listdir(s.tmpdir):
            shutil.rmtree(s.tmpdir / left)
        dry = s.git("worktree", "prune", "--dry-run", "--verbose")  # it writes to stderr
        self.assertIn(f"worktrees/{entries[0]}", dry.stdout + dry.stderr,
                      "with the directory removed, the dry run lists the hook's entry")
        s.git("worktree", "prune")
        self.assert_no_leftovers(s)

    @unittest.skipIf(sys.platform == "win32", "a tree deeper than the path limit: Windows' limits are others")
    def test_an_entry_left_from_a_linked_worktree_is_placed_in_the_common_git_directory(self):
        """Break test of b4d4afe, H4: every worktree's entry is in the repository's common git
        directory, and the refusal placed a left entry in "the repository's git directory", which
        from a linked worktree is that worktree's own (it has no worktrees/ at all). It says the
        common git directory now, from the main checkout and from a linked worktree alike."""
        for where in ("the main checkout", "a linked worktree"):
            with self.subTest(where=where):
                s = self.scratch()
                cwd, worktrees = None, 1
                if where == "a linked worktree":
                    cwd, worktrees = s.root / "linked", 2
                    s.git("worktree", "add", "-q", "-b", "side", str(cwd))
                s.write("f.txt", "1\n2-x\n3\n", base=cwd)
                s.git("add", "f.txt", cwd=cwd)
                head = s.out("rev-parse", "HEAD", cwd=cwd)
                own_git_dir = Path(s.out("rev-parse", "--absolute-git-dir", cwd=cwd))
                s.set_gate("deep-entry")
                done = s.through_hook("commit", "-m", "x", cwd=cwd)
                output = done.stdout + done.stderr
                own = "\n".join(line for line in output.splitlines() if line.startswith("pre-commit:"))
                holder = s.repo / ".git" / "worktrees"
                entries = [e for e in os.listdir(holder) if e.startswith("holdshort-pre-commit.")]
                self.assertEqual(len(entries), 1, "precondition: the hook's entry is left:\n" + output)
                self.assertNotEqual(done.returncode, 0, output)
                self.assertIn(f"its entry worktrees/{entries[0]} in the repository's common git directory",
                              own)
                self.assertEqual(s.out("rev-parse", "HEAD", cwd=cwd), head)
                if where == "a linked worktree":
                    self.assertFalse((own_git_dir / "worktrees").exists(),
                                     "precondition: the linked worktree's git directory holds no entries")
                shutil.rmtree(holder / entries[0])
                s.git("worktree", "prune")
                self.assert_no_leftovers(s, worktrees=worktrees)

    def test_a_relative_tmpdir_puts_no_path_of_the_checkout_in_the_cleanup_refusals(self):
        """GPT's review of 586bd52, R53-F1: a relative TMPDIR is taken from the working tree's root,
        where the hook runs, and the hook made its temporary directory's path absolute by putting
        the root before it. So the refusals for a worktree it could not remove named that
        directory by a path that began with the checkout's, and a checkout whose name holds
        E2 80 AE (U+202E, a bidi override) reached the terminal raw, though TMPDIR holds no
        control. They name the directory by its name (in the directory $TMPDIR named as the hook started) now, as its entry is named. The
        lines checked are the hook's own. `rm`'s own complaint about the directory it could not
        remove is passed on as the utility writes it, and names its path (R53-F2: a known limit,
        left so by the owner's ruling): that it still reaches the terminal is checked too, so that
        no change can hide a diagnostic while the documentation says it is passed on."""
        self.skip_unless_permissions_bind()
        s = self.scratch(name=os.fsdecode(b"a\xe2\x80\xaeb"))
        s.env["TMPDIR"] = os.path.join("..", "tmp")  # the scratch's tmp, seen from the checkout
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        s.set_gate("lock-entry")
        try:
            done = s.through_hook("commit", "-m", "x")
        finally:
            for locked in s.tmpdir.glob("*/*/locked"):
                locked.chmod(0o700)
        output = done.stdout + done.stderr
        self.assertNotEqual(done.returncode, 0, "a cleanup failure must refuse the commit:\n" + output)
        self.assertIn("was not removed — commit refused", output)
        left = os.listdir(s.tmpdir)
        self.assertEqual(len(left), 1, "precondition: the hook's directory was made in ../tmp and left")
        own = "\n".join(line for line in output.splitlines() if line.startswith("pre-commit:"))
        self.assertIn("was not removed — commit refused", own)
        self.assertNotIn("\u202e", own, "the refusals name no path in the checkout")
        self.assertNotIn(str(s.root), own, "the refusals name no path in the checkout")
        self.assertIn(f"could not remove the gate's temporary worktree: {left[0]} {TMP_WHERE},", own)
        theirs = [line for line in output.splitlines()
                  if line.startswith("rm: ") and left[0] in line]
        self.assertTrue(theirs, "rm's own complaint, naming the directory, is passed on:\n" + output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        shutil.rmtree(s.tmpdir / left[0])
        s.git("worktree", "prune")
        self.assert_no_leftovers(s)

    def test_the_cleanup_refusal_suggests_no_command_that_holds_a_path(self):
        """GPT's review of 586bd52, R53-F4: the refusal suggested `git worktree remove --force $WT;
        rm -rf $PARENT`, the paths unquoted, so under a TMPDIR whose name holds spaces a copied
        `rm -rf` would take each word for a path of its own. Since R53-F1 it names the directory by
        its name, in the directory $TMPDIR named as the hook started, and suggests no command that holds a path; this pins it."""
        self.skip_unless_permissions_bind()
        s = self.scratch()
        s.tmpdir = s.root / "my temporary files"
        s.tmpdir.mkdir()
        s.env["TMPDIR"] = str(s.tmpdir)
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        s.set_gate("lock-entry")
        try:
            done = s.through_hook("commit", "-m", "x")
        finally:
            for locked in s.tmpdir.glob("*/*/locked"):
                locked.chmod(0o700)
        output = done.stdout + done.stderr
        self.assertNotEqual(done.returncode, 0, "a cleanup failure must refuse the commit:\n" + output)
        left = os.listdir(s.tmpdir)
        self.assertEqual(len(left), 1, "precondition: the hook's directory was left in that TMPDIR")
        own = "\n".join(line for line in output.splitlines() if line.startswith("pre-commit:"))
        self.assertNotIn("rm -rf", own, "no command that removes a path")
        self.assertNotIn("git worktree remove", own, "no command that removes a path")
        self.assertNotIn("my temporary files", own, "the refusal names no path")
        self.assertIn(f"could not remove the gate's temporary worktree: {left[0]} {TMP_WHERE},", own)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        shutil.rmtree(s.tmpdir / left[0])
        s.git("worktree", "prune")
        self.assert_no_leftovers(s)

    @unittest.skipIf(sys.platform == "win32", "a tree deeper than the path limit: Windows' limits are others")
    def test_the_cleanup_refusal_names_only_what_is_left(self):
        """Break test of b4d4afe, H3: the cleanup took any failure of its second `git worktree
        remove` for the directory left behind, and named the entry only where `[ -e ]` saw it.
        That second call, after rm, fails on an entry git has already dropped. A passing commit
        was refused, naming a directory already removed, where git could not delete the worktree
        and rm could (a tree deeper than the path limit); and where the directory that holds the
        entries could not be searched, the refusal named the removed directory and not the entry
        left. The directory and the entry are each named now where they cannot be shown gone
        (the entry where its directory cannot be searched), the directory also where rm fails;
        git's status decides neither."""
        for mode in ("deep-worktree", "lock-worktrees 500", "lock-worktrees 600"):
            with self.subTest(mode=mode):
                if mode.startswith("lock-"):
                    self.skip_unless_permissions_bind()
                s = self.scratch()
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt")
                head = s.out("rev-parse", "HEAD")
                s.set_gate(mode)
                trace = s.root / "trace2.json"
                s.env["GIT_TRACE2_EVENT"] = str(trace)
                holder = s.repo / ".git" / "worktrees"
                try:
                    done = s.through_hook("commit", "-m", "x")
                finally:
                    del s.env["GIT_TRACE2_EVENT"]
                    if holder.exists():
                        holder.chmod(0o755)
                output = done.stdout + done.stderr
                own = "\n".join(line for line in output.splitlines() if line.startswith("pre-commit:"))
                left = sorted(os.listdir(s.tmpdir))
                entries = sorted(os.listdir(holder)) if holder.exists() else []
                if mode == "deep-worktree":
                    # An empty list would say no removal ran, not that git failed one.
                    removes = self.trace2_exits(trace, "worktree", "remove")
                    self.assertTrue(removes, "precondition: the hook ran `git worktree remove`")
                    self.assertNotEqual(removes[0], 0, "precondition: git cannot delete the worktree")
                    # Break test of b4d4afe, H5 (GPT's review of b4d4afe, R54-F2): the header says the
                    # hook discards the cleanup's `git worktree remove` messages, and it does.
                    theirs = [line for line in output.splitlines() if line.startswith(("error:", "fatal:"))]
                    self.assertEqual(theirs, [], "the cleanup's git messages are discarded, as the header says")
                else:
                    self.assertEqual(len(entries), 1, "precondition: the worktree's entry is left")
                if left:
                    self.assertIn(f"{left[0]} {TMP_WHERE}", own, "what is left is named:\n" + output)
                    self.assertIn("(remove the directory; then", own)
                else:
                    self.assertNotIn(TMP_WHERE, own, "the directory is gone, and not named:\n" + output)
                    self.assertNotIn("remove the directory", own, "no directory to remove:\n" + output)
                if entries:
                    self.assertIn(f"its entry worktrees/{entries[0]}", own, "what is left is named:\n" + output)
                else:
                    self.assertNotIn("its entry", own, "the entry is gone, and not named:\n" + output)
                if left or entries:
                    self.assertNotEqual(done.returncode, 0, output)
                    self.assertIn("was not removed — commit refused", own)
                    self.assertEqual(s.out("rev-parse", "HEAD"), head)
                else:
                    self.assertEqual(done.returncode, 0, "a passing gate commits:\n" + output)
                for name in left:
                    shutil.rmtree(s.tmpdir / name)
                s.git("worktree", "prune")
                self.assert_no_leftovers(s)

    @POSIX_SIGNALS
    def test_interrupt_during_the_gate_leaves_nothing_behind(self):
        s = self.scratch()
        s.stop_merge()
        s.add_dirt("untracked")
        head, state, tree = s.out("rev-parse", "HEAD"), s.state(), s.out("write-tree")
        s.set_gate("interrupt")
        done = s.through_hook("commit", "--no-edit", new_session=True)
        self.assertNotEqual(done.returncode, 0)
        # The interrupted git exits at once; the hook cleans up as it exits after it.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and (os.listdir(s.tmpdir) or len(s.worktrees()) > 1):
            time.sleep(0.1)
        self.assert_no_leftovers(s)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertEqual(s.state(), state)
        self.assertEqual(s.out("write-tree"), tree)
        self.assert_dirt_untouched(s, "untracked")

    @POSIX_SIGNALS
    def test_a_signal_to_the_whole_commit_during_removal_leaves_nothing_behind(self):
        # The hook removes its worktree after a refusal, after an interrupt and after a passing
        # gate. Ctrl-C (SIGINT to the whole process group) during that removal must not stop it
        # half-way. git itself dies of it, so nothing is committed. Break test of cf4614c, H5 (a):
        # the hook runs a removal that a signal ended before its `trap ''` again, 5 times at most,
        # and 3 SIGINTs passed with the `trap ''` gone, each try ended and the fourth finishing.
        # Ctrl-C is sent 6 times now, each to the removal running then.
        for case in ("after a refusal", "after an interrupt during the gate", "after a passing gate"):
            with self.subTest(case=case):
                s = self.scratch()
                head = s.out("rev-parse", "HEAD")
                if case == "after a refusal":
                    s.git("rm", "-q", "--cached", "tools/run_regression.py")  # gate missing
                else:
                    s.write("f.txt", "1\n2-x\n3\n")
                    s.git("add", "f.txt")
                    if case == "after an interrupt during the gate":
                        s.set_gate("interrupt")

                mark = s.root / "removing"

                def interrupt(proc):
                    # The hook is waiting on the paused rm, so the group exists: a
                    # ProcessLookupError at the first signal fails the test. A removal run again
                    # pauses anew (its rm marks it); one that ignored the signal goes on pausing.
                    for i in range(6):
                        if i:
                            mark.unlink(missing_ok=True)
                            deadline = time.monotonic() + 1
                            while not mark.exists() and time.monotonic() < deadline:
                                time.sleep(0.02)
                        try:
                            os.killpg(proc.pid, signal.SIGINT)
                        except ProcessLookupError:
                            if not i:
                                raise
                            break
                        time.sleep(0.1)

                code, output = self.run_paused_in_removal(s, ["commit", "-m", "x"], interrupt)
                self.assertNotEqual(code, 0, output)
                self.assert_no_leftovers(s)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)

    @POSIX_SIGNALS
    def test_a_signal_to_the_hook_during_removal_refuses_the_commit(self):
        # A signal that reaches only the hook (git goes on waiting for it) while it removes its
        # worktree after a passing gate: the removal finishes, and the commit is refused.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig.name):
                s = self.scratch()
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt")
                head = s.out("rev-parse", "HEAD")

                def signal_the_hook(proc, sig=sig):
                    hooks = hook_pids(proc.pid)
                    self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
                    os.kill(hooks[0], sig)

                code, output = self.run_paused_in_removal(s, ["commit", "-m", "x"], signal_the_hook)
                self.assertNotEqual(code, 0, "a signal to the hook must refuse the commit\n" + output)
                self.assertIn("interrupted", output)
                self.assertTrue(s.record.exists(), "the gate ran and passed before the signal")
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertEqual(s.out("diff", "--cached", "--name-only"), "f.txt", "the index is kept")
                self.assert_no_leftovers(s)


    @POSIX_SIGNALS
    def test_a_signal_as_the_removal_starts_leaves_nothing_behind(self):
        """Break test of b4d4afe, H1 (a): the removal runs in a `( )` subshell, and bash starts it
        with HUP, INT and TERM back at their defaults until its first command, `trap ''`, has run.
        Ctrl-C in that window ended it before it had removed anything: the worktree was left, and
        a passing commit was refused for it. The subshell is run again for that now, and Ctrl-C
        still refuses the commit. The control stalls there and sends nothing.

        Break test of cf4614c, H5 (b): Ctrl-C alone passed a retry narrowed to SIGINT's status.
        TERM, HUP and USR1 (one of the signals bash would end the hook for itself, H1) to the whole
        commit are cases too."""
        for case in ("Ctrl-C to the whole commit", "TERM to the whole commit", "HUP to the whole commit",
                     "USR1 to the whole commit", "no signal (control)"):
            with self.subTest(case=case):
                s = self.scratch()
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt")
                head = s.out("rev-parse", "HEAD")
                interrupt = None
                sig = {"Ctrl-C": signal.SIGINT, "TERM": signal.SIGTERM, "HUP": signal.SIGHUP,
                       "USR1": signal.SIGUSR1}.get(case.split()[0])
                if sig is not None:
                    def interrupt(proc, sig=sig):
                        os.killpg(proc.pid, sig)

                code, output = self.run_stalled_in_cleanup(s, ["commit", "-m", "x"], "removal", interrupt)
                self.assertTrue(s.record.exists(), "the gate ran and passed before the removal")
                self.assert_no_leftovers(s)
                if interrupt is None:
                    self.assertEqual(code, 0, output)
                else:
                    self.assertNotEqual(code, 0, output)
                    self.assertEqual(s.out("rev-parse", "HEAD"), head)

    @POSIX_SIGNALS
    def test_a_signal_as_cleanup_starts_on_exit_leaves_nothing_behind(self):
        """Break test of b4d4afe, H1 (b): once the hook exits (a refusal, or the gate interrupted),
        its EXIT trap runs cleanup, and the hook's traps for HUP, INT and TERM ran `exit` until
        cleanup set its own. A second signal as cleanup started ended the shell part-way through
        the EXIT trap: the worktree was left, and nothing said so. A signal then is recorded, not
        obeyed, now. The control stalls there and sends nothing.

        Break test of cf4614c, H4: the refusals were the gate's missing alone, an exit of its own
        through leave(), so a refuse() that had gone back to `exit 1` passed every case. A refusal
        through refuse() is a case too: an entry whose name is longer than a file name may be,
        which the gate's checkout cannot hold. A refusal is the hook's own exit, and no line says
        that bash ended the hook."""
        for case in ("after a refusal, TERM to the hook", "after an interrupt during the gate, Ctrl-C again",
                     "after a refusal through refuse(), TERM to the hook",
                     "after a refusal, no signal (control)"):
            with self.subTest(case=case):
                s = self.scratch()
                head = s.out("rev-parse", "HEAD")
                if case.startswith("after a refusal through refuse()"):
                    blob = s.git_input("", "hash-object", "-w", "--stdin")
                    s.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{'n' * 300}")
                elif case.startswith("after a refusal"):
                    s.git("rm", "-q", "--cached", "tools/run_regression.py")  # gate missing
                else:
                    s.write("f.txt", "1\n2-x\n3\n")
                    s.git("add", "f.txt")
                    s.set_gate("interrupt")

                def term_to_the_hook(proc):
                    hooks = hook_pids(proc.pid)
                    self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
                    os.kill(hooks[0], signal.SIGTERM)

                def interrupt(proc):
                    os.killpg(proc.pid, signal.SIGINT)

                during = {"after a refusal, TERM to the hook": term_to_the_hook,
                          "after an interrupt during the gate, Ctrl-C again": interrupt,
                          "after a refusal through refuse(), TERM to the hook": term_to_the_hook}.get(case)
                code, output = self.run_stalled_in_cleanup(s, ["commit", "-m", "x"], "start", during)
                if "refuse()" in case:
                    self.assertIn("cannot check out the content being committed (git's message", output)
                self.assertNotIn("bash ended the hook", output)
                self.assertNotEqual(code, 0, output)
                self.assert_no_leftovers(s)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)

    def signal_during_the_gate(self, s: Scratch, sig: int, mode: str = "wait"):
        """git commit with a gate that waits (`mode`, the stub gate's); `sig` goes to the hook's bash alone while the gate
        runs, and the gate is let go. Returns the exit status and the whole output."""
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        s.set_gate(mode)
        started, go = s.root / "gate-started", s.root / "gate-go"
        proc = subprocess.Popen(["git", "commit", "-m", "x"], cwd=s.repo, env=s.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                start_new_session=True)
        reader, finished = LineReader(proc.stdout), False
        try:
            deadline = time.monotonic() + 120
            while not started.exists():
                self.assertLess(time.monotonic(), deadline, "the gate never started")
                time.sleep(0.05)
            hooks = hook_pids(proc.pid)
            self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
            os.kill(hooks[0], sig)
            # bash runs a trap once the gate it waits on has exited; it dies of an untrapped
            # signal at once. The gate is let go either way.
            go.touch()
            proc.wait(timeout=120)
            finished = True
        finally:
            go.touch()
            if not finished:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=60)
        # The output ends once the gate, let go, has exited too, where the hook did not wait for it.
        return proc.returncode, reader.text(60)

    @POSIX_SIGNALS
    def test_a_signal_during_the_gate_says_why_the_commit_is_refused(self):
        """Break test of 060ba3e, H5: a signal the hook exits for, during the gate, refused the
        commit with no line saying why; for USR1 or ALRM, which bash had ended the hook for
        itself before, git's "died of signal" line went with the trap. The hook names the signal
        and the status it gives now."""
        for sig in (signal.SIGUSR1, signal.SIGALRM, signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=sig.name):
                s = self.scratch()
                head = s.out("rev-parse", "HEAD")
                code, output = self.signal_during_the_gate(s, sig)
                self.assertNotEqual(code, 0, output)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertIn(f"pre-commit: interrupted by {sig.name} (exit {128 + sig}) — commit refused",
                              output)
                self.assert_no_leftovers(s)

    @staticmethod
    def bash_signal_name(number: int) -> str:
        """The name bash's `kill -l` gives a signal's number (RTMIN+6, say), with SIG before it."""
        name = subprocess.run(["bash", "-c", f"kill -l {number}"], capture_output=True, text=True,
                              check=True).stdout.strip()
        return "SIG" + name

    # Every signal whose default action ends the process and that bash lets a script trap,
    # but those the hook leaves to bash (the faults' signals, which bash ends the hook for
    # itself, its EXIT trap run; QUIT; KILL and STOP), as this system has them: bash's own
    # terminating list, those it has no handler for, and the real-time range.
    TRAPPED_SIGNALS = ("SIGHUP", "SIGINT", "SIGTERM", "SIGPIPE", "SIGALRM", "SIGUSR1", "SIGUSR2",
                       "SIGXCPU", "SIGXFSZ", "SIGVTALRM", "SIGPROF", "SIGIO", "SIGPOLL", "SIGPWR",
                       "SIGSTKFLT", "SIGLOST")

    @staticmethod
    def signal_probe_hook(numbers: list[int]) -> str:
        """The probe hook of signals_a_hook_starts_with_ignored: it starts with the hook's own
        first line, so the shell that git's start of a hook is asked about is the one that runs
        the hook (`#!/usr/bin/env bash` takes the first bash on PATH, which on macOS need not be
        /bin/bash)."""
        first = HOOK.read_text(encoding="utf-8").split("\n", 1)[0]
        probe = "".join(f"trap 'echo caught {n}' {n}\nkill -{n} $$\n" for n in numbers)
        return first + "\n" + probe + "echo probe done\nexit 1\n"

    def test_the_signal_probe_hook_starts_as_the_hook_does(self):
        """GPT round 57, R57-F1: the probe hook began `#!/bin/bash` while the hook begins
        `#!/usr/bin/env bash`, so where those are two shells (Homebrew's bash on PATH on macOS)
        the probe asked about a shell that does not run the hook. This fails if the probe's first
        line is not the hook's."""
        first = HOOK.read_text(encoding="utf-8").split("\n", 1)[0]
        self.assertTrue(first.startswith("#!"), first)
        self.assertEqual(self.signal_probe_hook([1, 2]).split("\n", 1)[0], first)

    def signals_a_hook_starts_with_ignored(self, numbers: list[int]) -> set[int]:
        """Those of `numbers` that a hook this git starts has ignored on entry. bash can neither
        trap nor reset such a signal, and it ends nothing: Git 2.54 and later start their hooks
        with PIPE ignored, as run_processes_parallel() ignores it while it starts them and
        start_command() keeps an ignored signal ignored (run-command.c). A probe hook traps each
        number, sends it to itself, and says which of its traps ran."""
        s = self.scratch()
        hook = s.repo / ".githooks" / "pre-commit"
        hook.write_text(self.signal_probe_hook(numbers), encoding="utf-8", newline="")
        s.write("f.txt", "probe\n")
        s.git("add", "f.txt")
        done = s.git("commit", "-m", "probe", check=False)
        output = done.stdout + done.stderr
        self.assertIn("probe done", output.splitlines(), "the probe hook ran to its end:\n" + output)
        return set(numbers) - {int(n) for n in re.findall(r"^caught (\d+)$", output, re.M)}

    @POSIX_SIGNALS
    def test_every_signal_that_would_end_the_hook_is_trapped(self):
        """Break test of 060ba3e, H1 and H6: for a signal whose default action ends the process
        and that bash has no handler of its own for (PROF, IO, PWR, STKFLT, the real-time range),
        bash died at once, its EXIT trap not run: the gate's worktree and the hook's directory were
        left, and nothing named them. And the suite's tests passed with the hook trapping HUP, INT
        and TERM alone. Each such signal, during the gate, is the hook's own now: it says so,
        removes both, and refuses the commit with 128 + the signal's number. This fails if any one
        of them is not trapped.
        One that a hook starts with ignored (PIPE, under Git 2.54 and later) ends nothing, and the
        hook goes on: CI on 992d18d, whose Git is 2.56.1, failed here for PIPE as a hook with no
        trap for it would have. Such a signal is sent all the same, and the commit, its gate
        passed, is made with nothing left.
        The real-time range is Python's, SIGRTMIN to SIGRTMAX: on Linux, 32 and 33 below it cannot
        be trapped, a limit the hook states (test_a_signal_bash_cannot_trap_is_a_stated_limit)."""
        numbers = sorted({int(getattr(signal, name)) for name in self.TRAPPED_SIGNALS
                          if hasattr(signal, name)})
        if hasattr(signal, "SIGRTMIN"):
            numbers += range(signal.SIGRTMIN, signal.SIGRTMAX + 1)
        ignored = self.signals_a_hook_starts_with_ignored(numbers)
        for number in numbers:
            name = self.bash_signal_name(number)
            with self.subTest(signal=name, ignored_as_the_hook_starts=number in ignored):
                s = self.scratch()
                head = s.out("rev-parse", "HEAD")
                code, output = self.signal_during_the_gate(s, number)
                if number in ignored:
                    self.assertEqual(code, 0, output)
                    self.assertNotEqual(s.out("rev-parse", "HEAD"), head, output)
                    self.assertNotIn("interrupted by", output)
                    self.assert_no_leftovers(s, output=output)
                    continue
                self.assertEqual(code, 1, output)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertIn(f"pre-commit: interrupted by {name} (exit {128 + number}) — commit refused",
                              output)
                self.assert_no_leftovers(s, output=output)

    @unittest.skipUnless(hasattr(signal, "SIGRTMIN") and sys.platform.startswith("linux")
                         and platform.libc_ver()[0] == "glibc",
                         "the numbers below Python's SIGRTMIN that the hook names are those glibc keeps on Linux")
    def test_a_signal_bash_cannot_trap_is_a_stated_limit(self):
        """Break test of 403d915, H1: on Linux with glibc, signals 32 and 33, below the SIGRTMIN
        it gives programs, end the hook at once with the worktree left and nothing naming it:
        a trap for one is set unsaid and never runs. The hook's comment named only KILL and STOP
        as signals it cannot trap. This fails if the numbers from 32 to below SIGRTMIN that a bash
        script's trap does not catch are not the ones the hook names. Such a signal must be what
        ended the script: a bash that failed for another cause had counted as one that could not
        trap it (GPT's review of d0904a9, R58-F3)."""
        uncaught = set()
        for number in range(32, int(signal.SIGRTMIN)):
            done = subprocess.run(["bash", "-c", f"trap 'echo caught' {number}; kill -{number} $$; echo alive"],
                                  capture_output=True, text=True)
            if "caught" not in done.stdout.split():
                self.assertEqual(done.returncode, -number, f"signal {number} itself ends the script it is not "
                                                           f"trapped in: {done.stdout}{done.stderr}")
                uncaught.add(number)
        text = " ".join(HOOK.read_text(encoding="utf-8").replace("#", " ").split())
        stated = re.search(r"KILL and STOP cannot be trapped, nor, on Linux with glibc, signals (\d+) and (\d+),", text)
        self.assertIsNotNone(stated, "the hook names the signals below RTMIN it cannot trap")
        self.assertEqual(uncaught, {int(n) for n in stated.groups()})

    @POSIX_SIGNALS
    def test_a_signal_bash_would_exit_for_itself_is_recorded_too(self):
        """Break test of cf4614c, H1: once an EXIT trap is set, bash ends the shell itself for a
        terminating signal it has no trap for, running that trap first. The hook trapped HUP, INT
        and TERM alone, so USR1 or PIPE (a broken pipe on stderr) began an exit that had not
        passed through leave(), and TERM as the EXIT trap's cleanup started then ran `exit` in it:
        the worktree was left, and nothing said so. The hook traps those signals as it traps
        HUP, INT and TERM now. The control sends USR1 alone.
        A first signal the hook starts with ignored (PIPE, under Git 2.54 and later) ends nothing,
        so the case would check TERM alone: it is skipped, and says so, where the hook git starts
        is given it ignored, and each first signal must say it refused the commit (break test of
        403d915, H4: with PIPE untrapped, the hook passed the PIPE case under such a git)."""
        ignored = self.signals_a_hook_starts_with_ignored([int(signal.SIGUSR1), int(signal.SIGPIPE)])
        for first, then in ((signal.SIGUSR1, signal.SIGTERM), (signal.SIGPIPE, signal.SIGTERM),
                            (signal.SIGUSR1, None)):
            with self.subTest(first=first.name, then=then.name if then else "nothing (control)"):
                if int(first) in ignored:
                    # ChatGPT's review of 0463bff: CI's gate-older-toolchain job (Git 2.34) must run it, not skip it
                    if os.environ.get("HOLDSHORT_REQUIRE_OLD_GIT") == "1":
                        self.fail(f"HOLDSHORT_REQUIRE_OLD_GIT=1, but this git starts its hooks with {first.name} ignored")
                    self.skipTest(f"git starts its hooks with {first.name} ignored: it ends nothing")
                s = self.scratch()
                s.write("f.txt", "1\n2-x\n3\n")
                s.git("add", "f.txt")
                head = s.out("rev-parse", "HEAD")
                s.set_gate("wait")
                started, go = s.root / "gate-started", s.root / "gate-go"
                mark, stall_go, shim = s.root / "stalled", s.root / "stall-go", s.root / "stall.bash"
                shim.write_text(STALL_SHIM, encoding="utf-8", newline="")
                env = dict(s.env, BASH_ENV=str(shim), HOOK_STALL_WHERE="start",
                           HOOK_STALL_MARK=str(mark), HOOK_STALL_GO=str(stall_go))
                proc = subprocess.Popen(["git", "commit", "-m", "x"], cwd=s.repo, env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                        encoding="utf-8", start_new_session=True)
                finished = False
                try:
                    deadline = time.monotonic() + 120
                    while not started.exists():
                        self.assertLess(time.monotonic(), deadline, "the gate never started")
                        time.sleep(0.05)
                    hooks = hook_pids(proc.pid)
                    self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
                    os.kill(hooks[0], first)
                    # bash runs a trapped signal's trap once the gate it waits on has exited, and
                    # ran its own exit at once: the gate is let go either way.
                    go.touch()
                    while not mark.exists():
                        self.assertLess(time.monotonic(), deadline, "the hook never stalled in its cleanup")
                        time.sleep(0.05)
                    if then is not None:
                        os.kill(hooks[0], then)
                        time.sleep(0.3)
                    stall_go.touch()
                    output, _ = proc.communicate(timeout=120)
                    finished = True
                finally:
                    go.touch()
                    stall_go.touch()
                    if not finished:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.communicate(timeout=60)
                self.assertNotEqual(proc.returncode, 0, output)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertIn(f"pre-commit: interrupted by {first.name} (exit {128 + first})", output)
                # The gate, let go, exits on its own; the hook no longer waits for it.
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and (os.listdir(s.tmpdir) or len(s.worktrees()) > 1):
                    time.sleep(0.1)
                self.assert_no_leftovers(s)

    @POSIX_SIGNALS
    def test_a_signal_during_the_exit_cleanup_is_the_hooks_status(self):
        """GPT's review of cf4614c, R55-F1: a signal the hook recorded while its EXIT trap removed
        the worktree, after a refusal, did not reach its exit status: the hook exited 1, the
        refusal's, and said nothing of the signal, though the same signal during the main path's
        removal ends the hook with the signal's status and says so. The EXIT trap does both now.
        The control sends nothing, and exits with the refusal's 1."""
        for sig, status in ((signal.SIGTERM, 143), (signal.SIGHUP, 129), (None, 1)):
            with self.subTest(signal=sig.name if sig else "none (control)"):
                s = self.scratch()
                head = s.out("rev-parse", "HEAD")
                s.git("rm", "-q", "--cached", "tools/run_regression.py")  # gate missing: refused
                trace = s.root / "trace2.json"
                s.env["GIT_TRACE2_EVENT"] = str(trace)
                during = None
                if sig is not None:
                    def during(proc, sig=sig):
                        hooks = hook_pids(proc.pid)
                        self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
                        os.kill(hooks[0], sig)

                code, output = self.run_stalled_in_cleanup(s, ["commit", "-m", "x"], "start", during)
                del s.env["GIT_TRACE2_EVENT"]
                self.assertIn("missing — refusing commit", output)
                self.assertNotEqual(code, 0, output)
                self.assertEqual(self.trace2_hook_exits(trace), [status], output)
                if sig is None:
                    self.assertNotIn("interrupted", output)
                else:
                    self.assertIn(f"interrupted (exit {status}) while removing the gate's worktree", output)
                self.assert_no_leftovers(s)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() != 0,
                         "a process limit set on the running hook (prlimit, Linux), which binds a user "
                         "other than root")
    def test_a_fork_that_fails_as_the_removal_starts_names_what_may_be_left(self):
        """Break test of cf4614c, H2: a fork that fails as cleanup starts its removal's subshell
        (here the hook's process limit, lowered while the gate runs) has bash give cleanup up
        after its retries, and the EXIT trap's cleanup failed the same way: the worktree was
        left, and nothing named it. The EXIT trap names what may be left first now, with no
        fork, then tries again. The test lets that try fork, once the line is out, and the
        hook says the worktree was removed after all."""
        import resource
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        s.set_gate("wait")
        started, go = s.root / "gate-started", s.root / "gate-go"
        proc = subprocess.Popen(["git", "commit", "-m", "x"], cwd=s.repo, env=s.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", start_new_session=True)
        reader, finished = LineReader(proc.stdout), False
        try:
            deadline = time.monotonic() + 120
            while not started.exists():
                self.assertLess(time.monotonic(), deadline, "the gate never started")
                time.sleep(0.05)
            hooks = hook_pids(proc.pid)
            self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
            soft, hard = resource.prlimit(hooks[0], resource.RLIMIT_NPROC)
            resource.prlimit(hooks[0], resource.RLIMIT_NPROC, (1, hard))
            go.touch()
            # bash retries a failed fork for about 15 s before it gives up. The limit is lifted
            # once the line is out, or after 60 s without it, so that the hook can end either way.
            reader.wait_for(lambda line: "before it had removed the gate's temporary worktree" in line, 60)
            try:
                resource.prlimit(hooks[0], resource.RLIMIT_NPROC, (soft, hard))
            except ProcessLookupError:
                pass  # the hook is gone: the assertions below say what it left
            proc.wait(timeout=120)
            finished = True
        finally:
            go.touch()
            if not finished:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=60)
        output = reader.text(60)
        self.assertIn("fork", output, "precondition: a fork of the hook's failed")
        self.assertNotEqual(proc.returncode, 0, output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        named = [line for line in output.splitlines() if "before it had removed" in line]
        self.assertEqual(len(named), 1, output)
        self.assertRegex(named[0], r"holdshort-pre-commit\.\w+ " + re.escape(TMP_WHERE) + ", its entry worktrees/", output)
        self.assertIn("the gate's temporary worktree was removed after all", output)
        self.assert_no_leftovers(s)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() != 0,
                         "a process limit set on the running hook (prlimit, Linux), which binds a user "
                         "other than root")
    def test_a_fork_that_fails_as_a_signal_s_removal_starts_names_what_may_be_left(self):
        """Break test of 060ba3e, H2: TERM during the gate, then a removal that cannot fork (the
        hook's process limit, lowered once the signal is sent). The exit left the removal to the
        EXIT trap, and bash gave the trap up after its retries: the worktree was left, and nothing
        named it. leave() removes first now, so bash ends the hook outside its EXIT trap, which
        names what may be left, with no fork, and tries again. The test lets that try fork, once
        the line is out."""
        import resource
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        s.set_gate("wait")
        started, go = s.root / "gate-started", s.root / "gate-go"
        proc = subprocess.Popen(["git", "commit", "-m", "x"], cwd=s.repo, env=s.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", start_new_session=True)
        reader, finished = LineReader(proc.stdout), False
        try:
            deadline = time.monotonic() + 120
            while not started.exists():
                self.assertLess(time.monotonic(), deadline, "the gate never started")
                time.sleep(0.05)
            hooks = hook_pids(proc.pid)
            self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
            soft, hard = resource.prlimit(hooks[0], resource.RLIMIT_NPROC)
            os.kill(hooks[0], signal.SIGTERM)
            resource.prlimit(hooks[0], resource.RLIMIT_NPROC, (1, hard))
            go.touch()
            # The limit is lifted once the line is out, or after 60 s without it.
            reader.wait_for(lambda line: "before it had removed the gate's temporary worktree" in line, 60)
            try:
                resource.prlimit(hooks[0], resource.RLIMIT_NPROC, (soft, hard))
            except ProcessLookupError:
                pass  # the hook is gone: the assertions below say what it left
            proc.wait(timeout=120)
            finished = True
        finally:
            go.touch()
            if not finished:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=60)
        output = reader.text(60)
        self.assertIn("fork", output, "precondition: a fork of the hook's failed")
        self.assertIn("pre-commit: interrupted by SIGTERM (exit 143) — commit refused", output)
        self.assertNotEqual(proc.returncode, 0, output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        named = [line for line in output.splitlines() if "before it had removed" in line]
        self.assertEqual(len(named), 1, output)
        self.assertRegex(named[0], r"holdshort-pre-commit\.\w+ " + re.escape(TMP_WHERE) + ", its entry worktrees/", output)
        self.assertIn("the gate's temporary worktree was removed after all", output)
        self.assert_no_leftovers(s)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() != 0,
                         "a process limit set on the running hook (prlimit, Linux), which binds a user "
                         "other than root")
    def test_a_signal_pending_as_bash_ends_the_hook_has_the_removal_done(self):
        """Break test of 060ba3e, H3: the gate's subshell cannot fork (the hook's process limit,
        lowered while the hook stands at the line before it), and TERM comes during bash's
        retries. Once bash gives the fork up, it runs the signal's trap as its EXIT trap starts,
        before the hook has marked its exit: the trap's `exit` ended the hook there, nothing
        removed or named. leave() removes first now. The test lifts the limit once bash has
        given up, so that the removal can fork."""
        import resource
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head = s.out("rev-parse", "HEAD")
        lines = HOOK.read_text(encoding="utf-8").splitlines()
        at = [i for i, line in enumerate(lines, 1) if line == "GATE_EXIT=0"]
        self.assertEqual(len(at), 1, "the hook has one GATE_EXIT=0 line, before the gate's")
        mark, go, fifo, shim = (s.root / "stalled", s.root / "stall-go", s.root / "stall-fifo",
                                s.root / "stall.bash")
        shim.write_text(LINE_STALL_SHIM, encoding="utf-8", newline="")
        os.mkfifo(fifo)
        env = dict(s.env, BASH_ENV=str(shim), HOOK_STALL_LINE=str(at[0]), HOOK_STALL_MARK=str(mark),
                   HOOK_STALL_GO=str(go), HOOK_STALL_FIFO=str(fifo))
        proc = subprocess.Popen(["git", "commit", "-m", "x"], cwd=s.repo, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", start_new_session=True)
        reader, finished, hook, limits = LineReader(proc.stdout), False, None, None
        try:
            deadline = time.monotonic() + 120
            while not mark.exists():
                self.assertLess(time.monotonic(), deadline, "the hook never stood at GATE_EXIT=0")
                time.sleep(0.05)
            hooks = hook_pids(proc.pid)
            self.assertEqual(len(hooks), 1, f"one hook process below git: {hooks}")
            hook = hooks[0]
            limits = resource.prlimit(hook, resource.RLIMIT_NPROC)
            resource.prlimit(hook, resource.RLIMIT_NPROC, (1, limits[1]))
            go.touch()
            self.assertTrue(reader.wait_for(lambda line: "fork: retry" in line, 30),
                            "precondition: bash retried the gate's fork")
            time.sleep(1.0)
            os.kill(hook, signal.SIGTERM)
            self.assertTrue(reader.wait_for(lambda line: "fork:" in line and "retry" not in line, 60),
                            "precondition: bash gave the fork up")
            try:
                resource.prlimit(hook, resource.RLIMIT_NPROC, limits)
            except ProcessLookupError:
                pass  # the hook is gone: the assertions below say what it left
            limits = None
            proc.wait(timeout=120)
            finished = True
        finally:
            go.touch()
            if limits is not None:
                try:
                    resource.prlimit(hook, resource.RLIMIT_NPROC, limits)
                except ProcessLookupError:
                    pass
            if not finished:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=60)
        output = reader.text(60)
        self.assertNotEqual(proc.returncode, 0, output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertIn("pre-commit: interrupted by SIGTERM (exit 143) — commit refused", output)
        self.assert_no_leftovers(s, output=output)

class RepositoryEnvironment(HookCase):
    """10. No variable that points git at a repository reaches the gate."""

    def snapshot(self, s: Scratch) -> dict:
        gitdir = s.repo / ".git"
        return {"config": (gitdir / "config").read_bytes(),
                "refs": s.out("for-each-ref", "--format=%(refname) %(objectname)"),
                "worktrees": s.worktrees()}

    def test_a_variable_naming_the_users_repository_does_not_reach_the_gate(self):
        # git hands the hook the caller's environment. A variable that names the user's own
        # repository, or a part of it, is valid for the commit; in the gate it reached a test's
        # scratch repository, whose `git config` then wrote the user's config. The stub gate
        # does what such a test does, and passes or fails.
        gitdir_of = {"GIT_COMMON_DIR": "", "GIT_CONFIG": "config",
                     "GIT_OBJECT_DIRECTORY": "objects", "GIT_DIR": ""}
        for var, part in gitdir_of.items():
            for gate in ("pass", "fail"):
                with self.subTest(variable=var, gate=gate):
                    s = self.scratch()
                    s.write("f.txt", "1\n2-x\n3\n")
                    s.git("add", "f.txt")
                    head, staged, before = s.out("rev-parse", "HEAD"), s.out("ls-files", "-s"), \
                        self.snapshot(s)
                    s.set_gate("scratch-config" if gate == "pass" else "scratch-config fail")
                    s.env[var] = str(s.repo / ".git" / part) if part else str(s.repo / ".git")
                    try:
                        done = s.through_hook("commit", "-m", "x")
                    finally:
                        del s.env[var]
                    output = done.stdout + done.stderr
                    after = self.snapshot(s)
                    self.assertEqual(after["config"], before["config"],
                                     "the user's config must be left as it was")
                    self.assertEqual(s.out("config", "user.name"), "Committer")
                    self.assertEqual(s.gate_record()["git_env"], [],
                                     "no repository variable may reach the gate")
                    self.assertTrue((s.root / "gate-scratch" / ".git" / "config").is_file(),
                                    "the gate's scratch repository has its own config:\n" + output)
                    self.assertEqual(
                        [s.out("config", "--local", key, cwd=s.root / "gate-scratch")
                         for key in ("user.name", "user.email")],
                        ["Scratch Test User", "scratch@example.invalid"],
                        "the gate's scratch repository holds the identity the gate set")
                    self.assertEqual(after["worktrees"], before["worktrees"])
                    if gate == "pass":
                        self.assertEqual(done.returncode, 0, output)
                        self.assertEqual(s.parents(), [head])
                        self.assert_gate_saw_commit(s)
                        self.assertEqual(
                            [r for r in after["refs"].splitlines() if not r.startswith("refs/heads/main ")],
                            [r for r in before["refs"].splitlines() if not r.startswith("refs/heads/main ")])
                    else:
                        self.assertNotEqual(done.returncode, 0, output)
                        self.assertIn("regression gate FAILED", output)
                        self.assertEqual(s.out("rev-parse", "HEAD"), head)
                        self.assertEqual(s.out("ls-files", "-s"), staged)
                        self.assertEqual(after["refs"], before["refs"])
                    self.assert_no_leftovers(s)

    def test_a_common_directory_of_another_repository_refuses(self):
        # With GIT_COMMON_DIR naming another repository, git from the checkout finds a
        # different one than the commit uses: refused before anything is made, saying so and
        # naming no path (break test of a324284, H1). The other one is a clone that also runs
        # .githooks, so that `git commit` gets as far as the hook.
        s = self.scratch()
        other = s.root / "other"
        s.git("clone", "-q", "--no-local", str(s.repo), str(other), cwd=s.root)
        # git reads config from the common directory: its identity, and the hooks to run.
        for key, value in (("user.name", "Committer"), ("user.email", "committer@example.invalid"),
                           ("core.hooksPath", ".githooks")):
            s.git("config", key, value, cwd=other)
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        # git builds the commit's tree before its hooks run, from objects in the common directory
        s.git_input("1\n2-x\n3\n", "hash-object", "-w", "--stdin", cwd=other)
        head, staged, before = s.out("rev-parse", "HEAD"), s.out("ls-files", "-s"), self.snapshot(s)
        other_config = (other / ".git" / "config").read_bytes()
        other_refs = s.out("for-each-ref", cwd=other)
        s.env["GIT_COMMON_DIR"] = str(other / ".git")
        try:
            done = s.through_hook("commit", "-m", "x")
        finally:
            del s.env["GIT_COMMON_DIR"]
        output = done.stdout + done.stderr
        self.assertNotEqual(done.returncode, 0, output)
        self.assertIn("does not lead git to the repository this commit uses (from the checkout git finds "
                      "another common git directory)", output)
        self.assertNotIn(str(s.root), output, "the refusal names no path")
        self.assertFalse(s.record.exists(), "the gate must not run")
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertEqual(s.out("ls-files", "-s"), staged)
        self.assertEqual(self.snapshot(s), before)
        self.assertEqual((other / ".git" / "config").read_bytes(), other_config)
        self.assertEqual(s.out("for-each-ref", cwd=other), other_refs)
        self.assertFalse((other / ".git" / "worktrees").exists())
        self.assertEqual(os.listdir(s.tmpdir), [])


class IndexChangedDuringTheGate(HookCase):
    """7. Content staged while the gate runs is never committed ungated."""

    def test_content_staged_during_the_gate_refuses_the_commit(self):
        for case in ("plain", "merge"):
            with self.subTest(case=case):
                s = self.scratch()
                if case == "merge":
                    s.stop_merge()
                    s.add_dirt("untracked")
                else:
                    s.write("f.txt", "1\n2-x\n3\n")
                    s.git("add", "f.txt")
                head, state, tree = s.out("rev-parse", "HEAD"), s.state(), s.out("write-tree")
                s.set_gate("stage")
                done = s.through_hook("commit", "--no-edit") if case == "merge" \
                    else s.through_hook("commit", "-m", "x")
                self.assertNotEqual(done.returncode, 0, "content the gate never saw must not be committed")
                self.assertIn("the index changed while the gate ran", done.stdout + done.stderr)
                self.assertEqual(s.out("rev-parse", "HEAD"), head)
                self.assertEqual(s.state(), state, "a refusal must leave the operation's state")
                self.assertEqual(s.gate_record()["tree"], tree, "the gate checked the original tree")
                self.assertIn("late.txt", s.out("diff", "--cached", "--name-only").splitlines(),
                              "the hook leaves what was staged in the index")
                self.assert_no_leftovers(s)

    def test_content_staged_while_the_hook_removes_its_worktree_refuses_the_commit(self):
        # The hook's last check comes after its worktree is removed: content staged during that
        # removal must not be committed ungated either.
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        head, tree = s.out("rev-parse", "HEAD"), s.out("write-tree")
        code, output = self.run_paused_in_removal(s, ["commit", "-m", "x"], stage=True)
        self.assertNotEqual(code, 0, "content the gate never saw must not be committed\n" + output)
        self.assertIn("the index changed while the gate ran", output)
        self.assertEqual(s.out("rev-parse", "HEAD"), head)
        self.assertEqual(s.gate_record()["tree"], tree, "the gate checked the original tree")
        self.assertIn("late.txt", s.out("diff", "--cached", "--name-only").splitlines(),
                      "the hook leaves what was staged in the index")
        self.assert_no_leftovers(s)

    def test_an_intent_to_add_entry_is_not_a_change(self):
        # `git add -N` puts an entry in the index that neither write-tree nor the commit records;
        # the hook's last check must not count it as content staged during the gate.
        s = self.scratch()
        s.write("f.txt", "1\n2-x\n3\n")
        s.git("add", "f.txt")
        s.write("later.txt", "later\n")
        s.git("add", "-N", "later.txt")
        done = s.through_hook("commit", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("later.txt", s.committed_contents())
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

    def test_content_staged_during_a_first_commit_gate_refuses_it(self):
        s = self.scratch(born=False)
        s.git("add", "-A")
        s.set_gate("stage")
        done = s.through_hook("commit", "-m", "root")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("the index changed while the gate ran", done.stdout + done.stderr)
        self.assertNotEqual(s.git("rev-parse", "-q", "--verify", "HEAD", check=False).returncode, 0)
        self.assertIn("late.txt", s.out("ls-files").splitlines())


class SparseAndSplitIndexes(HookCase):
    """9. A sparse checkout is gated in full; a split index and the config are left as they were."""

    def test_files_outside_a_sparse_checkout_are_gated(self):
        # A new linked worktree can inherit the user's sparse checkout. Checked out sparsely,
        # the gate's checkout would lack the files outside it, and a check that skips missing
        # files (tools/check_secrets.py) would pass without them.
        for mode in ("cone", "cone with a sparse index"):
            for content in ("passing", "failing"):
                with self.subTest(mode=mode, content=content):
                    s = self.scratch()
                    docs = "guide\n" if content == "passing" else f"{MARKER}\n"
                    s.write("docs/guide.txt", docs)
                    s.git("add", "-A")
                    s.git("commit", "-qm", "docs", "--no-verify")
                    init = ["sparse-checkout", "init", "--cone"]
                    if "sparse index" in mode:
                        init.append("--sparse-index")
                    s.git(*init)
                    s.git("sparse-checkout", "set", "tools", ".githooks")
                    self.assertFalse((s.repo / "docs" / "guide.txt").exists(),
                                     "precondition: docs/ is outside the sparse checkout")
                    s.write("f.txt", "1\n2-sparse\n3\n")
                    s.git("add", "f.txt")
                    head = s.out("rev-parse", "HEAD")
                    done = s.through_hook("commit", "-m", "sparse")
                    self.assertEqual(s.gate_record()["contents"].get("docs/guide.txt"), docs,
                                     "the gate must see the files outside the sparse checkout")
                    if content == "passing":
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        self.assert_gate_saw_commit(s)
                    else:
                        self.assertNotEqual(done.returncode, 0,
                                            "failing content outside the sparse checkout must refuse")
                        self.assertEqual(s.out("rev-parse", "HEAD"), head)
                    self.assertFalse((s.repo / "docs" / "guide.txt").exists(),
                                     "the user's sparse checkout is left as it was")
                    self.assert_no_leftovers(s)

    def test_a_split_index_is_left_as_it_was(self):
        # The hook reads the tree from a copy of the index that it writes whole
        # (core.splitIndex=false). Written split, the copy would add a shared index file to
        # the user's git directory: here the index holds a change that its shared index does
        # not (staged with maxPercentChange=100), its cache tree is not valid (as after
        # `git add`, so write-tree writes the copy), and the repository's maxPercentChange=0
        # makes every split write start a new shared index. The control below shows that a
        # split write of a copy does add one. The hook is run as git runs it (GIT_INDEX_FILE
        # set, from the top of the checkout), not through git commit, which refreshes the
        # index before any hook and may rewrite it itself (it does for racily clean entries,
        # on Apple's git). Times are not compared: every git command that reads a split index
        # sets its shared index file's modification time to now, `git commit` included. Windows
        # runs no script by itself ([WinError 193], the Windows CI job): there the hook is run
        # through `git hook run` (Git 2.36 and later), as git runs a hook, through its shell.
        s = self.scratch()
        s.git("config", "core.splitIndex", "true")
        s.git("config", "splitIndex.maxPercentChange", "0")
        s.git("update-index", "--split-index")
        s.write("f.txt", "1\n2-split\n3\n")
        s.git("-c", "splitIndex.maxPercentChange=100", "add", "f.txt")
        gitdir = s.repo / ".git"

        def shared():
            return sorted(p.name for p in gitdir.glob("sharedindex.*"))

        def tree_of_a_copy(*config):
            copy = s.root / "copy-index"
            shutil.copyfile(gitdir / "index", copy)
            try:
                return subprocess.run(
                    ["git", *config, "write-tree"], cwd=s.repo,
                    env=dict(s.env, GIT_INDEX_FILE=str(copy)), capture_output=True,
                    text=True, encoding="utf-8", check=True, timeout=60).stdout.strip()
            finally:
                copy.unlink()

        shared_before = shared()
        tree = tree_of_a_copy("-c", "core.splitIndex=false")
        self.assertEqual(shared(), shared_before, "precondition: a whole copy adds no file")
        self.assertEqual(tree_of_a_copy(), tree)
        added = sorted(set(shared()) - set(shared_before))
        self.assertNotEqual(added, [], "precondition: a split write of a copy adds a file")
        for name in added:  # the control's own file, which no index of the user's links to
            (gitdir / name).unlink()
        head, staged = s.out("rev-parse", "HEAD"), s.index_contents()
        index_before = (gitdir / "index").read_bytes()
        self.assertIn(b"link", index_before, "precondition: the index links to a shared index")
        self.assertNotEqual(shared_before, [], "precondition: the index is split")
        env = dict(s.env, GIT_INDEX_FILE=str(gitdir / "index"))
        for gate in ("fail", "pass"):
            with self.subTest(gate=gate):
                s.set_gate(gate)
                if s.record.exists():
                    s.record.unlink()
                run = (["git", "hook", "run", "pre-commit"] if sys.platform == "win32"
                       else [str(s.repo / ".githooks" / "pre-commit")])
                done = subprocess.run(run, cwd=s.repo, env=env, capture_output=True, text=True, encoding="utf-8",
                                      timeout=300)
                self.assertEqual(done.returncode != 0, gate == "fail", done.stdout + done.stderr)
                self.assertEqual((gitdir / "index").read_bytes(), index_before,
                                 "the hook leaves the index as it was")
                self.assertEqual(shared(), shared_before, "the hook writes no shared index file")
                self.assert_gate_saw(s, tree, head, staged)
                self.assert_no_leftovers(s)

        done = s.through_hook("commit", "-m", "split")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

    def test_the_repository_config_is_left_as_it_was(self):
        # With worktree.useRelativePaths=true, `git worktree add` on Git 2.48+ would set
        # extensions.relativeWorktrees in .git/config, which Git before 2.48 refuses to read.
        # (Git before 2.48 does not know the setting, so there this passes either way.)
        s = self.scratch()
        s.git("config", "worktree.useRelativePaths", "true")
        s.write("f.txt", "1\n2-config\n3\n")
        s.git("add", "f.txt")
        config = (s.repo / ".git" / "config").read_bytes()
        done = s.through_hook("commit", "-m", "config")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((s.repo / ".git" / "config").read_bytes(), config,
                         "the hook leaves the repository's config as it was")
        self.assert_gate_saw_commit(s)
        self.assert_no_leftovers(s)

if __name__ == "__main__":
    unittest.main(verbosity=2)
