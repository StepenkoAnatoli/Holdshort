#!/usr/bin/env python3
"""Tests for tools/guard_launch.py — the pre-launch worktree guard.

  G1. launching in the MAIN checkout with worktree+branch is REFUSED (exit 1)
  G2. a directory inside no worktree at all is REFUSED (bare /tmp landing)
  G3. the dedicated linked worktree is ALLOWED, with task/branch binding checked
  G4. right worktree area but wrong task branch is REFUSED
  G5. non-worktree isolation (`none`) launches in place by design (exit 0)
  G5b. `directory` and `ephemeral-container` are allowed; any value outside the four is REFUSED
  G6. unreadable repo fails CLOSED (exit 2), never "allowed"
  G7. task-id without branch (or garbage id) is REFUSED, not half-checked
  G10. a repository under a directory whose name is not UTF-8 is judged, not crashed on (any locale)
  G11. a repository under a non-ASCII directory is judged in an ASCII locale (a C-locale child)
  G12. a repository, worktree and git directory whose names begin or end in whitespace are judged
  G13. a repository under a directory whose name holds a line separator (CR, U+2028) is judged
  G14. a worktree on a branch that only strips to the worker's branch is REFUSED
  G16. the registry entry of a spawn that did not finish is REFUSED, saying so; a finished one, and one from before the
       entry named its git directory, are judged by their plan
  G15. G10 holds with git's trace (GIT_TRACE=1) on stderr
Run as part of the regression gate (tools/run_regression.py). Throwaway repos,
isolated git config, no network.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
    # Read as bytes: with GIT_TRACE=1 in the environment git writes its arguments to stderr as raw bytes, a path
    # or ref name that is not UTF-8 (or not ASCII, in an ASCII locale) included, and text=True failed to decode them.
    # stdout is read as Python reads a path; stderr is left as bytes, and escaped only in a failure's message.
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True)
    proc.stdout = proc.stdout.decode(sys.getfilesystemencoding(), "surrogateescape")
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "backslashreplace")
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stdout}{why}")
    return proc


# An ASCII locale with Python's UTF-8 fallbacks off, for a child process.
C_LOCALE = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}


def _as_given(parent: Path, name: str) -> None:
    """A skip where the OS does not keep a directory `name` exactly as given: Windows drops a trailing space or dot
    from a name, and refuses control characters such as "\\r"."""
    probe = parent / name
    try:
        probe.mkdir()
        kept = name in os.listdir(parent)
        probe.rmdir()
    except (UnicodeError, OSError) as e:
        raise unittest.SkipTest(f"this platform cannot name a directory {name!r} ({e!r})")
    if not kept:
        raise unittest.SkipTest(f"this platform does not keep the name {name!r} as given")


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

    def test_g5b_only_the_specified_isolation_values_are_known(self):
        for iso in ("directory", "ephemeral-container"):
            self.assertEqual(self._run(*self._base(self.repo, iso)).returncode, 0, iso)
        for iso in ("", " ", "worktree", "worktree+branch ", "Worktree+Branch", "worktree + branch", "None", "container"):
            with self.subTest(isolation=iso):
                r = self._run(*self._base(self.repo, iso))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("unknown isolation", r.stderr)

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

    def _judge_under(self, raw: bytes, env: dict, repo_name: str = "repo", wt_name: str = "wt",
                     git_dir: str = "") -> None:
        """A repo and its task worktree under tmp/<raw>: the worktree is ALLOWED, the main checkout REFUSED. With
        `git_dir`, the repository's git directory is tmp/<raw>/<git_dir> (`init --separate-git-dir`)."""
        try:
            parent = self.tmp / os.fsdecode(raw)
            parent.mkdir()
        except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
            self.skipTest(f"this platform cannot name a directory {raw!r} ({e!r})")
        for name in (repo_name, wt_name, git_dir):
            if name:
                _as_given(parent, name)
        repo, wt = parent / repo_name, parent / wt_name
        separate = ["--separate-git-dir", str(parent / git_dir)] if git_dir else []
        _git(parent, "init", "-q", "-b", "main", *separate, str(repo), env=self.env)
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

    # G12 ---------------------------------------------------------------------
    # git ends each path it prints with "\n" alone, and guard_launch stripped every one it read, which also removed
    # whitespace that is part of the name. The main checkout of a repository in "repo " read as "repo", which is not
    # the launch directory, so it was refused as a foreign checkout, not as the main one; and with its git directory
    # in "repo.git " (`init --separate-git-dir`), the repository's own linked worktree read as foreign and was
    # REFUSED, so `guard_launch ... && launch-agent-here` never launched the worker.
    def test_g12_names_that_begin_or_end_in_whitespace_are_judged(self):
        self._judge_under(b"edge", self.env, repo_name="repo ", wt_name=" wt ")
        self._judge_under(b"edge-git-dir", self.env, repo_name="repo ", wt_name=" wt ", git_dir="repo.git ")

    # G13 ---------------------------------------------------------------------
    # guard_launch read git's output in text mode, which turns a "\r" into "\n", and split `worktree list` with
    # str.splitlines(), which also splits at "\u2028" (and "\x85", "\x0b", ...): under a directory whose name holds
    # one of these, the entry of the repository's own linked worktree was split mid-path, so the worktree was "not
    # in this repo's worktree list" and REFUSED.
    def test_g13_a_path_that_holds_a_line_separator_is_judged(self):
        for raw in (b"line\rsep", "line\u2028sep".encode("utf-8")):
            with self.subTest(raw=raw):
                self._judge_under(raw, self.env)

    # G14 ---------------------------------------------------------------------
    # `branch --show-current` was stripped too, and str.strip() removes characters a ref name may end in, such as a
    # no-break space (U+00A0: git refuses only ASCII spaces and control characters in a ref name). A worktree on
    # "<the worker's branch><U+00A0>", another branch, read as the worker's branch and was ALLOWED.
    def test_g14_a_worktree_on_a_branch_that_strips_to_the_workers_is_refused(self):
        other = self.tmp / "wt-other"
        subprocess.run(["git", "worktree", "add", "-b", os.fsdecode(BRANCH.encode("ascii") + b"\xc2\xa0"),
                        str(other), "main"], cwd=self.repo, env=self.env, capture_output=True, check=True)
        r = self._run(*self._base(other), "--task-id", TASK, "--branch", BRANCH)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("right worktree area, wrong task", r.stderr)

    # G15 ---------------------------------------------------------------------
    # With GIT_TRACE=1 exported, git writes each command to stderr, its arguments as raw bytes. The tests read that
    # stderr as text with strict errors, so G10 raised UnicodeDecodeError and the commit hook refused every commit.
    def test_g15_a_repository_whose_path_is_not_utf8_is_judged_under_git_trace(self):
        self.env = dict(self.env, GIT_TRACE="1")
        self._judge_under(b"r\xe9po", self.env)
        self.assertIn(b"trace: ", _git(self.repo, "rev-parse", "HEAD", env=self.env).stderr, "git's trace was on")

    # G16 ---------------------------------------------------------------------
    # Break test of 97ff4750: spawn_worker.py registers a worker before it makes the worktree, and the entry of a spawn
    # killed in between was taken for a finished one: a worker was started in a half-made worktree without a Brief.
    def test_g16_the_entry_of_a_spawn_that_did_not_finish_is_refused(self):
        spec = importlib.util.spec_from_file_location("spw_guard", REPO / "tools" / "spawn_worker.py")
        sw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sw)
        task, reg, real = "b4e0d2e3", self.tmp / "reg.json", sw._git

        def interrupted(cwd, *args, env=None):
            done = real(cwd, *args, env=env)
            if args[:2] == ("worktree", "add"):
                raise KeyboardInterrupt
            return done

        def spawn():
            return sw.spawn(self.repo, self.tmp / "wts", "work", {"objective": "x"}, "p", reg, task_id=task,
                            env=self.env, shared={"no_shared_surface": True}, require_shared_plan=True)

        def guard():
            return self._run(*self._base(self.tmp / "wts" / task), "--task-id", task, "--branch", f"sr/{task}/work",
                             "--registry", str(reg), "--require-shared-plan")
        with mock.patch.object(sw, "_git", interrupted), self.assertRaises(KeyboardInterrupt):
            spawn()
        self.assertTrue((self.tmp / "wts" / task).is_dir(), "precondition: the worktree is there")
        r = guard()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"the spawn of {task} did not finish, or is still running", r.stderr)
        self.assertIn("spawn_worker.py cleanup", r.stderr)
        sw.cleanup(self.repo, reg, task, env=self.env)      # as it says
        spawn()
        r = guard()
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(reg.read_text(encoding="utf-8"))
        older = json.loads(json.dumps(doc))     # as 6f24b654 left one interrupted after its Brief
        del older["workers"][task]["gitdir_before_brief"]
        older["workers"][task].update(gitdir="", base_commit="")
        reg.write_text(json.dumps(older), encoding="utf-8")
        self.assertIn("did not finish", guard().stderr)
        del doc["workers"][task]["gitdir"], doc["workers"][task]["base_commit"]     # a record of before they were kept
        reg.write_text(json.dumps(doc), encoding="utf-8")
        r = guard()
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
