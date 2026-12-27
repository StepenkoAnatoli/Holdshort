#!/usr/bin/env python3
"""Check that the pre-commit gate is actually wired on this checkout.

Fails the gate (exit 1) when the hook cannot fire, i.e. when Layer 1 is
silently bypassable locally:

  * repo-local core.hooksPath != `.githooks` (unset, wrong, or global-only —
    the same stale-copy failure that motivated 97a7e83),
  * the core.hooksPath git uses in this checkout is another one: a worktree's own
    (extensions.worktreeConfig, `git config --worktree`) overrides the repo-local,
  * `.githooks/pre-commit`, or `.githooks/pre-merge-commit` (which git runs in its
    place for a merge it completes on its own), missing from the worktree or not a
    plain file,
  * a hook lost its executable bit (the real failure 967a179 shipped once),
  * tracked mode in git is not 100755 (a future commit could ship an
    un-runnable hook that looks fine on Windows checkouts).

CI awareness: in the checkout a GitHub Actions job made there is no local
wiring to verify — CI IS layer 2 — so only the tracked-mode assertion runs,
and the OK line says so. That checkout is the one GITHUB_WORKSPACE names while
GITHUB_ACTIONS=true: GITHUB_ACTIONS=true alone, left over in a shell, skips
nothing. Environment variables cannot prove a CI run: whoever sets both on
purpose skips the local check, as `git commit --no-verify` skips the hook, and
CI's own run of the gate is what still holds then.

Designed to sit FIRST in run_regression.py CHECKS: a gate that cannot be
triggered by commits must not itself pretend to be green.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS = ("pre-commit", "pre-merge-commit")
EXPECTED_MODE = "100755"
# git writes paths and config values (core.hooksPath) as raw bytes. Decoding them with the locale codec and strict
# errors (text=True) raised UnicodeDecodeError for a value that is not ASCII under an ASCII locale (LC_ALL=C with
# PYTHONUTF8=0), or not UTF-8 under any locale, so this gate check crashed instead of naming the problem. The
# filesystem encoding with surrogateescape is how Python itself decodes a path (os.fsdecode): it never raises.
PATH_TEXT = {"encoding": sys.getfilesystemencoding(), "errors": "surrogateescape"}


def _on_ci(root: Path, env: dict | None = None) -> bool:
    """Whether `root` is the checkout of a GitHub Actions job (see the top of this file)."""
    env = env if env is not None else os.environ
    workspace = env.get("GITHUB_WORKSPACE")
    if env.get("GITHUB_ACTIONS") != "true" or not workspace:
        return False
    try:
        return os.path.samefile(workspace, root)
    except (OSError, ValueError):
        return False


def tracked_mode(root: Path, name: str = "pre-commit") -> str | None:
    """Mode git has for the hook `name` in `root`, or None if untracked/unreadable."""
    out = subprocess.run(["git", "ls-files", "-s", "--", f".githooks/{name}"],
                         cwd=root, capture_output=True, **PATH_TEXT)
    if out.returncode != 0:
        return None
    line = out.stdout.strip()
    return line.split(" ", 1)[0] if line else None


def local_config_value(key: str, root: Path) -> str | None:
    """Repo-local config only (a global value must never count as wiring).

    The value is read as the bytes git holds, and only git's "\\n" after it is removed. .strip() also removed the
    whitespace a value may end in, so a core.hooksPath of ".githooks " (a directory with no hooks in it: git runs no
    gate) read as ".githooks" and passed; text mode turned a "\\r" in it into "\\n", with the same result."""
    out = subprocess.run(["git", "config", "--local", "--get", key], cwd=root, capture_output=True)
    value = (out.stdout[:-1] if out.stdout.endswith(b"\n") else out.stdout).decode(**PATH_TEXT)
    return value if out.returncode == 0 and value else None


def _is_ours(value: str, root: Path) -> bool:
    """Whether a core.hooksPath names `root`'s own .githooks: by that name, or by an absolute path that leads there.
    A backslash separates directories on Windows only: elsewhere ".githooks\\" is another name."""
    if os.name == "nt":
        value = value.replace("\\", "/")
    if not value.startswith("/") and [part for part in value.split("/") if part not in ("", ".")] == [".githooks"]:
        return True
    value = os.path.expanduser(value)
    return os.path.isabs(value) and os.path.realpath(value) == os.path.realpath(root / ".githooks")


def wiring_problems_for(root: Path, ci: bool = False) -> list[str]:
    """All Layer-1 wiring problems in `root`'s checkout (empty = wired)."""
    problems: list[str] = []

    for name in HOOKS:
        mode = tracked_mode(root, name)
        if mode is None:
            problems.append(f".githooks/{name} is not tracked by git — the tracked, "
                            "canonical hook is gone from the index")
        elif mode != EXPECTED_MODE:
            problems.append(f".githooks/{name} is tracked as mode {mode}, expected "
                            f"{EXPECTED_MODE} (executable bit lost — hook will not fire on Linux)")

    if ci:
        # Only the tracked-side assertion applies here; return early so a
        # bare CI checkout's unset config does not fail the mirror view.
        return problems

    configured = local_config_value("core.hooksPath", root)
    if configured is None:
        problems.append("repo-local core.hooksPath is unset — run `python tools/install_hooks.py` "
                        "to wire the pre-commit gate")
    elif not _is_ours(configured, root):
        problems.append(f"repo-local core.hooksPath is {configured!r}, expected '.githooks'")

    else:
        # What git uses here: the worktree's own config, where there is one, comes after the repo-local.
        used = subprocess.run(["git", "config", "--get", "core.hooksPath"], cwd=root, capture_output=True)
        effective = (used.stdout[:-1] if used.stdout.endswith(b"\n") else used.stdout).decode(**PATH_TEXT)
        if used.returncode != 0 or not _is_ours(effective, root):
            problems.append(f"core.hooksPath in effect is {effective!r}, not the repo-local '.githooks': a setting of "
                            "this worktree (`git config --worktree`) or of git's command line overrides it")

    for name in HOOKS:
        hook = root / ".githooks" / name
        if not hook.exists():
            problems.append(f"{hook} missing from the worktree (deleted after wiring?)")
        elif not hook.is_file():
            problems.append(f"{hook} is not a plain file")
        elif sys.platform != "win32" and not os.stat(hook).st_mode & stat.S_IXUSR:
            problems.append(f"{hook} exists but is not executable "
                            "(exec bit lost — hook is silently skipped by git)")

    return problems


def wiring_problems(root: Path | None = None) -> list[str]:
    """Convenience wrapper used by run_regression.py and the CLI."""
    r = root or REPO_ROOT
    return wiring_problems_for(r, ci=_on_ci(r))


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


def parse_args(argv: list[str] | None = None):
    import argparse
    ap = argparse.ArgumentParser(description="Verify the pre-commit gate is wired on this checkout.")
    ap.add_argument("--root", type=Path, default=None,
                    help="repo root to check (default: the checkout containing this tool)")
    return ap.parse_args(argv)


def main(root: Path | None = None) -> int:
    problems = wiring_problems(root)
    if problems:
        _say("hook_wiring: FAIL — pre-commit gate is NOT enforcing on this checkout:")
        for p in problems:
            _say(f"  - {p}")
        _say("  fix: python tools/install_hooks.py   (repo-local core.hooksPath=.githooks)")
        return 1
    cfg = ON_CI_SCOPE if _on_ci(root or REPO_ROOT) else LOCAL_SCOPE
    _say(f"hook_wiring: OK ({cfg} verified)")
    return 0


ON_CI_SCOPE = "GitHub Actions checkout, local wiring not checked: tracked mode"
LOCAL_SCOPE = "hooksPath + hook file + exec bit + tracked mode"

if __name__ == "__main__":
    args = parse_args()
    sys.exit(main(args.root))
