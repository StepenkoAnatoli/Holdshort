#!/usr/bin/env python3
"""Wire the repo's pre-commit regression gate for this clone.

Every fresh clone must run this once (done automatically by
`bash tools/setup_machine.sh`, or directly: `python tools/install_hooks.py`).

What it does:
  1. Sets the REPO-LOCAL core.hooksPath to `.githooks` (the tracked, canonical
     hooks: pre-commit runs the full gate on HEAD+index in a temporary worktree,
     fail-closed, and pre-merge-commit runs pre-commit for a merge git completes
     on its own). No global git config is touched.
  2. Verifies a conflicting GLOBAL core.hooksPath does not silently win —
     repo-local config always overrides global, but we still warn explicitly
     so the operator knows another toolchain's hooks exist.
     A linked worktree (of a clone, or of a bare repository) wires the config it
     shares with the others: git reads the relative `.githooks` in the checkout
     each commit is made in, so every worktree of the repository is then gated.
  3. Syntax-checks the hook scripts and confirms `bash` exists to run it.

Fail-closed: any verification failure exits non-zero and leaves the config as
it was, never half-wired.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK = REPO_ROOT / ".githooks" / "pre-commit"
MERGE_HOOK = "pre-merge-commit"  # beside it: git runs it, not pre-commit, for a merge it completes on its own
# git (a core.hooksPath value) and bash (a syntax error naming the hook) write paths as raw bytes. Decoding them
# with the locale codec and strict errors (text=True) raised UnicodeDecodeError for a path that is not ASCII under
# an ASCII locale (LC_ALL=C with PYTHONUTF8=0), or not UTF-8 under any locale. The filesystem encoding with
# surrogateescape is how Python itself decodes a path (os.fsdecode): it never raises, and the str maps back to
# the same bytes.
PATH_TEXT = {"encoding": sys.getfilesystemencoding(), "errors": "surrogateescape"}


def git(args: list[str], cwd: Path = None, raw: bool = False) -> subprocess.CompletedProcess:
    # cwd resolves the CURRENT module-level REPO_ROOT at call time: tests
    # repoint REPO_ROOT at a throwaway clone, and wiring must happen THERE,
    # not in the dev repo a def-time default would keep touching. env is
    # inherited so GIT_CONFIG_GLOBAL/SYSTEM isolation in tests propagates.
    # raw: git's output as bytes, for a value that is compared exactly.
    return subprocess.run(["git", *args], cwd=cwd or REPO_ROOT, capture_output=True,
                          env=os.environ, **({} if raw else PATH_TEXT))


def _line(out: bytes) -> str:
    """The value git printed, as the bytes it holds, with only git's "\\n" after it removed. .strip() also removed the
    whitespace a value may end in, so ".githooks " (a directory with no hooks in it: git runs no gate) was claimed as
    wired; text mode turned a "\\r" in it into "\\n", with the same result."""
    return (out[:-1] if out.endswith(b"\n") else out).decode(**PATH_TEXT)


def _is_ours(value: str, root: Path) -> bool:
    """Whether a core.hooksPath names `root`'s own .githooks: by that name, or by an absolute path that leads there.
    A backslash separates directories on Windows only: elsewhere ".githooks\\" is another name."""
    if os.name == "nt":
        value = value.replace("\\", "/")
    if not value.startswith("/") and [part for part in value.split("/") if part not in ("", ".")] == [".githooks"]:
        return True
    value = os.path.expanduser(value)
    return os.path.isabs(value) and os.path.realpath(value) == os.path.realpath(root / ".githooks")


def _say(text: str = "", **kw) -> None:
    """print() that cannot crash on the console's encoding. Under an ASCII locale with Python's UTF-8 mode off
    (LC_ALL=C, PYTHONUTF8=0) stdout is ASCII, and a non-ASCII character raised UnicodeEncodeError out of print(),
    so the tool died with a traceback instead of returning its exit code. A line the stream can hold prints
    unchanged; one it cannot is written with backslash escapes for what it cannot hold."""
    stream = kw.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, getattr(stream, "errors", None) or "strict")
        except UnicodeEncodeError:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text, **kw)


def main() -> int:
    # git says whether this is a checkout: a linked worktree's .git is a file. It must be the checkout's top, as an
    # export of these files inside another repository would otherwise wire that repository.
    top = git(["rev-parse", "--show-toplevel"], raw=True)
    found = _line(top.stdout)
    if top.returncode != 0 or not found or not os.path.samefile(found, REPO_ROOT):
        _say("install_hooks: not a git repository — nothing to wire"
             + (f" ({top.stderr.decode(**PATH_TEXT).strip()})" if top.returncode != 0 else
                " (this directory is not the top of a git checkout)"), file=sys.stderr)
        return 2
    hooks = (HOOK, HOOK.with_name(MERGE_HOOK))
    for hook in hooks:
        if not hook.is_file():
            _say(f"install_hooks: .githooks/{hook.name} missing — aborting (it is the tracked, "
                 "fail-closed gate; refusing to install a weaker substitute)", file=sys.stderr)
            return 1

    # Everything that can refuse is looked at before the config is written.
    # The variables that point git at a repository (a GIT_DIR left in the environment) must point at this one: git
    # takes the current directory for that repository's checkout, so the check above passes and its config was written.
    own = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")}
    here = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=REPO_ROOT, env=own, capture_output=True)
    used = git(["rev-parse", "--git-common-dir"], raw=True)
    places = [os.path.realpath(os.path.join(REPO_ROOT, _line(p.stdout))) for p in (here, used)]
    if here.returncode != 0 or used.returncode != 0 or places[0] != places[1]:
        print("install_hooks: GIT_DIR or GIT_COMMON_DIR names another repository than this checkout's — unset it; "
              "nothing was wired", file=sys.stderr)
        return 1

    # 1) The hooks must be bash-parseable and bash must exist.
    for hook in hooks:
        try:
            probe = subprocess.run(["bash", "-n", str(hook)], capture_output=True, **PATH_TEXT)
        except FileNotFoundError:
            print("install_hooks: `bash` not found on PATH — the tracked pre-commit gate is a "
                  "bash script, so it cannot be verified or run here; install bash (e.g. Git for "
                  "Windows) and re-run from a shell where `bash` resolves.", file=sys.stderr)
            return 1
        if probe.returncode != 0:
            print(f"install_hooks: hook script syntax check failed:\n{probe.stderr}", file=sys.stderr)
            return 1

    # 2) A value that overrides the repo-local one (this worktree's own, or git's command line) would leave the hook
    #    not running in this checkout.
    scoped = git(["config", "-z", "--show-scope", "--get-all", "core.hooksPath"], raw=True).stdout.split(b"\0")
    for scope, value in zip(scoped[::2], scoped[1::2]):
        if scope in (b"worktree", b"command") and not _is_ours(value.decode(**PATH_TEXT), REPO_ROOT):
            print(f"install_hooks: effective hooksPath is {value.decode(**PATH_TEXT)!r}, not .githooks "
                  f"({scope.decode()} config) — refusing; nothing was wired", file=sys.stderr)
            return 1

    # 3) Repo-local hooksPath (overrides any global value for this repo only).
    before = git(["config", "--local", "--get", "core.hooksPath"], raw=True)
    r = git(["config", "--local", "core.hooksPath", ".githooks"])
    if r.returncode != 0:
        print(f"install_hooks: could not set local core.hooksPath: {r.stderr}", file=sys.stderr)
        return 1

    configured = _line(git(["config", "core.hooksPath"], raw=True).stdout)
    if not _is_ours(configured, REPO_ROOT):
        git(["config", "--local", "core.hooksPath", _line(before.stdout)] if before.returncode == 0 else
            ["config", "--local", "--unset", "core.hooksPath"])
        print(f"install_hooks: effective hooksPath is {configured!r}, not .githooks — "
              "refusing to claim success; the repo-local value was put back", file=sys.stderr)
        return 1
    if before.returncode == 0 and not _is_ours(_line(before.stdout), REPO_ROOT):
        _say(f"install_hooks: NOTE — this replaced the repository's own core.hooksPath, {_line(before.stdout)!r}: "
             "the hooks there no longer run.")

    # 4) Surface a conflicting global hooksPath (would apply to OTHER repos,
    #    but tells the operator where the machine's global hooks come from).
    g = git(["config", "--global", "core.hooksPath"], cwd=REPO_ROOT)
    if g.returncode == 0 and g.stdout.strip():
        _say(f"install_hooks: NOTE — global core.hooksPath is {g.stdout.strip()!r}; "
             "this repo now overrides it with .githooks (repo-local wins).")

    _say("install_hooks: pre-commit gate wired (repo-local core.hooksPath=.githooks). "
         "Every `git commit`, and every merge git completes on its own, now runs the full "
         "regression gate on this clone. A cherry-pick, revert or rebase step that applies cleanly, and "
         "the step `git rebase --continue` resumes run no pre-commit hook; CI gates those. The "
         "exceptions: an interactive rebase's `reword` step that applies cleanly and, with "
         "--rebase-merges, a `merge` step without -C run it (a `squash` or `fixup -c` step, "
         "which writes a new message too, runs none). A refusal there stops the rebase, but "
         "`git rebase --continue` then keeps that commit as it is, with its old message, ungated; "
         "a step that stopped for a conflict is committed by `git rebase --continue` ungated too, "
         "with the step's own message (README.md, section 3, Enable contributor checks).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
