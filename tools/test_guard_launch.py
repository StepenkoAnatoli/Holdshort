#!/usr/bin/env python3
"""Tests for tools/guard_launch.py — the pre-launch worktree guard.

  G1. launching in the MAIN checkout with worktree+branch is REFUSED (exit 1)
  G2. a directory inside no worktree at all is REFUSED (bare /tmp landing)
  G3. the dedicated linked worktree is ALLOWED, with task/branch binding checked
  G4. right worktree area but wrong task branch is REFUSED
  G5. non-worktree isolation (`none`) launches in place by design (exit 0)
  G6. unreadable repo fails CLOSED (exit 2), never "allowed"
  G7. task-id without branch (or garbage id) is REFUSED, not half-checked
  G10. a repository under a directory whose name is not UTF-8 is judged, not crashed on (any locale)
  G11. a repository under a non-ASCII directory is judged in an ASCII locale (a C-locale child)
Run as part of the regression gate (tools/run_regression.py). Throwaway repos,
isolated git config, no network.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "guard_launch.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


gl = _load("gdl", TOOL)

TASK = "a3f9c1d2"
BRANCH = "sr/a3f9c1d2/auth-refactor"


def _env(tmp: Path) -> dict:
    empty = tmp / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = str(empty)
    env["GIT_CONFIG_SYSTEM"] = str(empty)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(cwd: Path, *args: str, env: dict):
    proc = subprocess.run(["git", *args], cwd=cwd, env=env,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stdout}{proc.stderr}")
    return proc


# An ASCII locale with Python's UTF-8 fallbacks off, for a child process.
C_LOCALE = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}


class GuardLaunch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.env = _env(self.tmp)
        self.repo = self.tmp / "repo"
        _git(self.tmp, "init", "-q", "-b", "main", str(self.repo), env=self.env)
        _git(self.repo, "config", "user.email", "t@t", env=self.env)
        _git(self.repo, "config", "user.name", "t", env=self.env)
        (self.repo / "f.txt").write_text("seed\n")
        _git(self.repo, "add", ".", env=self.env)
        _git(self.repo, "commit", "-qm", "seed", env=self.env)
        self.wt = self.tmp / "wt"
        _git(self.repo, "worktree", "add", "-b", BRANCH, str(self.wt), "main", env=self.env)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *extra: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), *extra],
                              capture_output=True, text=True, timeout=120, env=env or self.env)

    def _base(self, d: Path, iso: str = "worktree+branch") -> list[str]:
        return ["--repo", str(self.repo), "--dir", str(d), "--isolation", iso]

    # G1 ----------------------------------------------------------------------
    def test_g1_main_checkout_refused(self):
        r = self._run(*self._base(self.repo))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("main checkout", r.stderr)

    # G2 ----------------------------------------------------------------------
    def test_g2_bare_directory_refused(self):
        bare = self.tmp / "landing"
        bare.mkdir()
        r = self._run(*self._base(bare))
        self.assertEqual(r.returncode, 1)
        self.assertIn("no git worktree", r.stderr)

    # G3 ----------------------------------------------------------------------
    def test_g3_dedicated_worktree_allowed(self):
        r = self._run(*self._base(self.wt), "--task-id", TASK, "--branch", BRANCH)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ALLOWED", r.stdout)

    # G4 ----------------------------------------------------------------------
    def test_g4_wrong_task_branch_refused(self):
        r = self._run(*self._base(self.wt), "--task-id", TASK,
                      "--branch", "sr/a3f9c1d2/other-work")
        self.assertEqual(r.returncode, 1)
        self.assertIn("wrong task", r.stderr)

    # G5 ----------------------------------------------------------------------
    def test_g5_none_isolation_launches_in_place(self):
        r = self._run(*self._base(self.repo, "none"))
        self.assertEqual(r.returncode, 0)

    # G6 ----------------------------------------------------------------------
    def test_g6_unreadable_repo_fails_closed(self):
        r = self._run("--repo", str(self.tmp / "ghost"), "--dir", str(self.wt),
                      "--isolation", "worktree+branch")
        self.assertEqual(r.returncode, 2)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # G8 ----------------------------------------------------------------------
    def test_g8_unattested_launch_refused_when_required(self):
        import json
        reg = self.tmp / "reg.json"
        reg.write_text(json.dumps({"workers": {TASK: {
            "path": str(self.wt), "branch": BRANCH, "profile": "p",
            "shared": {"attested": False}}}}), encoding="utf-8")
        r = self._run(*self._base(self.wt), "--task-id", TASK,
                      "--branch", BRANCH, "--registry", str(reg),
                      "--require-shared-plan")
        self.assertEqual(r.returncode, 1)
        self.assertIn("shared-surface", r.stderr)
        reg.write_text(json.dumps({"workers": {TASK: {
            "path": str(self.wt), "branch": BRANCH, "profile": "p",
            "shared": {"attested": True, "no_shared_surface": True}}}}),
            encoding="utf-8")
        r2 = self._run(*self._base(self.wt), "--task-id", TASK,
                       "--branch", BRANCH, "--registry", str(reg),
                       "--require-shared-plan")
        self.assertEqual(r2.returncode, 0)

        for mutation in ({"branch": "sr/a3f9c1d2/other"}, {"path": str(self.repo)},
                         {"shared": {"attested": "false", "no_shared_surface": True}},
                         {"shared": {"attested": True}}, {"shared": []}):
            rec = {"path": str(self.wt), "branch": BRANCH, "profile": "p",
                   "shared": {"attested": True, "no_shared_surface": True}}
            rec.update(mutation)
            reg.write_text(json.dumps({"workers": {TASK: rec}}), encoding="utf-8")
            result = self._run(*self._base(self.wt), "--task-id", TASK,
                               "--branch", BRANCH, "--registry", str(reg),
                               "--require-shared-plan")
            self.assertEqual(result.returncode, 1, "invalid attestation must refuse launch")

    # G7 ----------------------------------------------------------------------
    def test_g7_half_binding_refused(self):
        r = self._run(*self._base(self.wt), "--task-id", TASK)
        self.assertEqual(r.returncode, 1)
        r2 = self._run(*self._base(self.wt), "--task-id", "ZZZ",
                       "--branch", "sr/ZZZ/x")
        self.assertEqual(r2.returncode, 1)

    # G9 ----------------------------------------------------------------------
    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the ALLOWED line's em dash raised
    # UnicodeEncodeError out of print(), so every allowed launch exited 1, the REFUSED code, and `guard_launch ... &&
    # launch-agent-here` never launched. PYTHONIOENCODING=ascii gives the child that console in any locale.
    def test_g9_an_allowed_launch_is_allowed_on_an_ascii_console(self):
        env = dict(self.env, PYTHONIOENCODING="ascii")
        r = self._run(*self._base(self.wt), "--task-id", TASK, "--branch", BRANCH, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, f"guard_launch: ALLOWED \\u2014 {self.wt.resolve()}\n")
        none = self._run(*self._base(self.repo, "none"), env=env)
        self.assertEqual(none.returncode, 0, none.stdout + none.stderr)
        self.assertIn("guard_launch: ALLOWED \\u2014 isolation 'none' launches in place by design", none.stdout)

    def _judge_under(self, raw: bytes, env: dict) -> None:
        """A repo and its task worktree under tmp/<raw>: the worktree is ALLOWED, the main checkout REFUSED."""
        try:
            parent = self.tmp / os.fsdecode(raw)
            parent.mkdir()
        except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
            self.skipTest(f"this platform cannot name a directory {raw!r} ({e!r})")
        repo, wt = parent / "repo", parent / "wt"
        _git(parent, "init", "-q", "-b", "main", str(repo), env=self.env)
        _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "seed",
             env=self.env)
        _git(repo, "worktree", "add", "-b", BRANCH, str(wt), "main", env=self.env)

        def run(d: Path) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(TOOL), "--repo", str(repo), "--dir", str(d),
                                   "--isolation", "worktree+branch", "--task-id", TASK, "--branch", BRANCH],
                                  capture_output=True, timeout=120, env=env)

        allowed = run(wt)
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        self.assertIn(b"guard_launch: ALLOWED", allowed.stdout)
        refused = run(repo)
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn(b"main checkout", refused.stderr)
        self.assertNotIn(b"Traceback", refused.stderr)

    # G10 ---------------------------------------------------------------------
    # git writes paths as raw bytes. guard_launch read `rev-parse`, `worktree list` and `branch --show-current`
    # with the locale codec and strict errors, so a repository under a directory whose name is not UTF-8
    # (b"r\xe9po", a Latin-1 e-acute) raised UnicodeDecodeError in every locale: the dedicated worktree exited 1,
    # the REFUSED code, so `guard_launch ... && launch-agent-here` never launched a legitimate worker.
    def test_g10_a_repository_whose_path_is_not_utf8_is_judged(self):
        self._judge_under(b"r\xe9po", self.env)

    # G11 ---------------------------------------------------------------------
    # An ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): an ordinary UTF-8 directory name
    # such as "répo" is not ASCII, and the same decode refused every launch there. The child runs in that locale
    # whatever this one is, on a name the macOS filesystem can hold.
    def test_g11_a_non_ascii_repository_is_judged_in_an_ascii_locale(self):
        env = dict(self.env, **C_LOCALE)
        env.pop("PYTHONIOENCODING", None)
        self._judge_under("r\u00e9po".encode("utf-8"), env)


if __name__ == "__main__":
    unittest.main(verbosity=2)
