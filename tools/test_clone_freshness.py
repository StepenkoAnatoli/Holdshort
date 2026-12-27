#!/usr/bin/env python3
"""Tests for tools/check_clone_freshness.py — the clone-parity contract.

Pins the runbook §0 precondition: "this clone IS origin/main exactly" must be
decidable, and every way of *not* being exact must surface as a finding:

  * a fresh clone of the pushed tip is OK (exit 0),
  * a local-only commit is flagged by subject, with the ahead count — exit 1,
  * a dirty worktree is flagged, tracked and untracked separately, and a path
    containing spaces arrives intact (`git status -z`),
  * a STALE origin/main tracking ref is named as stale while the live tip has
    moved — the silent-drift bug this tool exists for — exit 1,
  * behind-only (after a fetch) is named as behind and NOT as stale,
  * diverged is named as diverged,
  * a commit reachable from a local branch but from no remote at all is
    flagged even when HEAD itself is exactly origin/main — exit 1,
  * an unborn HEAD is reported, not crashed on — exit 1,
  * an unreachable remote is FAIL-CLOSED exit 2 — never a silent pass — and
  * --offline compares against the last fetch, still flags local-only work,
    and discloses that the remote tip was NOT verified.

Every fixture is a temp bare "origin" plus clones under a temp dir, with
GIT_CONFIG_GLOBAL/SYSTEM pointed at a file of its own so the developer's real git
config cannot leak in; the module under test takes roots as parameters, so no
repo state of the developer machine is touched.
"""
from __future__ import annotations

import importlib.util
import locale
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

TOOLS = Path(__file__).resolve().parent
REMOTE, BRANCH = "origin", "main"

# Loaded by path (the repo's fixture idiom). Registering the module matters:
# @dataclass resolves the class's defining module through sys.modules, and
# exec_module without registration leaves that lookup empty -> AttributeError
# on Python 3.14+ (first CI-local version mismatch this suite caught). One
# line, version-proof.
spec = importlib.util.spec_from_file_location("ccf", TOOLS / "check_clone_freshness.py")
ccf = importlib.util.module_from_spec(spec)
sys.modules["ccf"] = ccf
spec.loader.exec_module(ccf)


def _isolated_env(tmp: Path) -> dict:
    """os.environ with both git config scopes pointed at one file of the test's."""
    config = tmp / "gitconfig"
    config.write_text(_git_env.NO_MAINTENANCE, encoding="utf-8")  # a push's receiving git gets no command-line config
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = str(config)
    env["GIT_CONFIG_SYSTEM"] = str(config)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def on_console(text: str) -> str:
    """text as the CLI writes it to a console of this environment's locale: what the encoding cannot hold is
    backslash-escaped (an ASCII locale with Python's UTF-8 mode off has no em dash); unchanged under UTF-8."""
    encoding = locale.getpreferredencoding(False)
    return text.encode(encoding, "backslashreplace").decode(encoding)


def _git(cwd: Path, *args: str, env: dict, check: bool = True):
    # Read as bytes: under GIT_TRACE=1 git's stderr holds its arguments as raw bytes, which text=True may not decode.
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True)
    proc.stdout = proc.stdout.decode(sys.getfilesystemencoding(), "surrogateescape")
    if check and proc.returncode != 0:
        raise AssertionError(
            f"fixture git {' '.join(args)} failed (exit {proc.returncode}):\n"
            f"{proc.stdout}{proc.stderr.decode('utf-8', 'backslashreplace')}")
    return proc


class CloneFreshness(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.env = _isolated_env(self.tmp)
        self._others = 0
        self.origin = self.tmp / "origin.git"
        _git(self.tmp, "init", "-q", "--bare", str(self.origin), env=self.env)
        _git(self.origin, "symbolic-ref", "HEAD", f"refs/heads/{BRANCH}", env=self.env)
        self.work = self.tmp / "work"
        _git(self.tmp, "clone", "-q", str(self.origin), str(self.work), env=self.env)
        self._identify(self.work)
        self._commit(self.work, "README.md", "one\n", "first")
        _git(self.work, "push", "-q", "-u", REMOTE, BRANCH, env=self.env)

    def tearDown(self):
        self._tmpdir.cleanup()

    # --- fixture helpers ----------------------------------------------------

    def _identify(self, root: Path) -> None:
        _git(root, "config", "user.email", "t@example.invalid", env=self.env)
        _git(root, "config", "user.name", "t", env=self.env)
        _git(root, "config", "core.autocrlf", "false", env=self.env)

    def _commit(self, root: Path, name: str, content: str, message: str) -> str:
        (root / name).write_text(content, encoding="utf-8")
        _git(root, "add", "--", name, env=self.env)
        _git(root, "commit", "-q", "-m", message, env=self.env)
        return _git(root, "rev-parse", "HEAD", env=self.env).stdout.strip()

    def _advance_remote(self, message: str) -> str:
        """A second clone pushes: the remote moves while `work` never fetches."""
        self._others += 1
        other = self.tmp / f"other-{self._others}"
        _git(self.tmp, "clone", "-q", str(self.origin), str(other), env=self.env)
        self._identify(other)
        sha = self._commit(other, "remote.txt", f"{message}\n", message)
        _git(other, "push", "-q", REMOTE, BRANCH, env=self.env)
        return sha

    def _head(self) -> str:
        return _git(self.work, "rev-parse", "HEAD", env=self.env).stdout.strip()

    def _check(self, *args: str, root: Path | None = None, env: dict | None = None):
        """Run the CLI the operator runs, against the fixture."""
        return subprocess.run(
            [sys.executable, str(TOOLS / "check_clone_freshness.py"),
             "--root", str(root or self.work), *args],
            cwd=TOOLS, env=env or self.env, capture_output=True, text=True)

    # --- the contract -------------------------------------------------------

    def test_fresh_clone_is_ok(self):
        out = self._check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("clone_freshness: OK", out.stdout)
        self.assertIn(self._head()[:10], out.stdout)
        self.assertIn(f"'{BRANCH}'", out.stdout)

    def test_local_only_commit_flagged_by_subject(self):
        sha = self._commit(self.work, "local.txt", "x\n", "local-only work")
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("ahead 1", out.stdout)
        self.assertIn("local-only commit(s)", out.stdout)
        self.assertIn(sha[:7], out.stdout)
        self.assertIn("local-only work", out.stdout)

    def test_dirty_worktree_flagged_tracked_and_untracked(self):
        (self.work / "README.md").write_text("changed\n", encoding="utf-8")
        (self.work / "untracked file with spaces.txt").write_text("x\n", encoding="utf-8")
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("1 tracked change(s)", out.stdout)
        self.assertIn("1 untracked file(s)", out.stdout)
        self.assertIn("README.md", out.stdout)
        self.assertIn("untracked file with spaces.txt", out.stdout)

    # Each of these was reported "worktree clean, no local-only commits".
    def test_untracked_files_config_hides_are_flagged(self):
        _git(self.work, "config", "status.showUntrackedFiles", "no", env=self.env)
        (self.work / "new.txt").write_text("x\n", encoding="utf-8")
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("?? new.txt", out.stdout)

    def test_a_stash_is_local_only_work(self):
        (self.work / "README.md").write_text("changed\n", encoding="utf-8")
        _git(self.work, "stash", "push", "-q", "-m", "half done", env=self.env)
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("1 stash entry", out.stdout)
        self.assertIn("half done", out.stdout)

    def test_tracked_files_git_was_told_not_to_look_at_are_flagged(self):
        for flag, undo in (("--assume-unchanged", "--no-assume-unchanged"),
                           ("--skip-worktree", "--no-skip-worktree")):
            with self.subTest(flag=flag):
                _git(self.work, "update-index", flag, "README.md", env=self.env)
                (self.work / "README.md").write_text("changed\n", encoding="utf-8")
                out = self._check()
                self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
                self.assertIn(f"README.md ({flag[2:]})", out.stdout)
                _git(self.work, "update-index", undo, "README.md", env=self.env)
                _git(self.work, "checkout", "-q", "--", "README.md", env=self.env)
        _git(self.work, "update-index", "--skip-worktree", "README.md", env=self.env)
        (self.work / "README.md").unlink()  # as a sparse checkout leaves it
        self.assertEqual(self._check().returncode, 0)

    def test_files_only_this_machine_ignores_are_a_note(self):
        with open(self.work / ".git" / "info" / "exclude", "a", encoding="utf-8") as f:
            f.write("\n.DS_Store\n")
        (self.work / ".DS_Store").write_text("x\n", encoding="utf-8")
        out = self._check()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("note: 1 untracked path(s) hidden by an ignore rule of this machine", out.stdout)
        self.assertIn(".DS_Store", out.stdout)

    def test_a_file_this_machine_ignores_beside_a_visible_one_is_named(self):
        with open(self.work / ".git" / "info" / "exclude", "a", encoding="utf-8") as f:
            f.write("\n*.key\n/cache/\n")
        for name in ("new/seen.txt", "new/hidden.key", "new/only/a.key", "new/only/b/c.key", "cache/a", "cache/deep/b"):
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text("x\n", encoding="utf-8")
        out = self._check()
        self.assertIn("note: 3 untracked path(s) hidden", out.stdout)
        self.assertIn("  cache/\n  new/hidden.key\n  new/only/\n", out.stdout)

    def test_stale_tracking_ref_flagged_without_fetch(self):
        # The exact silent-drift bug: HEAD still equals the local origin/main,
        # but the remote has moved on and this clone has no idea — the new tip
        # is not even an object here yet, so no ahead/behind count exists to
        # report and none may be invented.
        self._advance_remote("remote moved")
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("tracking ref is STALE", out.stdout)
        self.assertIn("not present in this clone", out.stdout)
        self.assertIn(f"git fetch {REMOTE}", out.stdout)
        self.assertNotIn("ahead", out.stdout)
        self.assertNotIn("behind", out.stdout)

    def test_behind_only_after_fetch_is_behind_not_stale(self):
        self._advance_remote("remote moved")
        _git(self.work, "fetch", "-q", REMOTE, env=self.env)
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("behind 1", out.stdout)
        self.assertNotIn("STALE", out.stdout)

    def test_diverged_flagged(self):
        self._advance_remote("remote moved")
        self._commit(self.work, "local.txt", "x\n", "local work")
        _git(self.work, "fetch", "-q", REMOTE, env=self.env)
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn(on_console("diverged — ahead 1, behind 1"), out.stdout)

    def test_commit_on_no_remote_flagged_even_when_head_is_exact(self):
        _git(self.work, "checkout", "-q", "-b", "wip", env=self.env)
        sha = self._commit(self.work, "wip.txt", "x\n", "unpushed wip work")
        _git(self.work, "checkout", "-q", BRANCH, env=self.env)
        out = self._check()
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("on no remote at all", out.stdout)
        self.assertIn(sha[:7], out.stdout)
        self.assertIn("unpushed wip work", out.stdout)
        self.assertNotIn("is NOT", out.stdout)  # HEAD itself is exact; the finding is elsewhere

    def test_unborn_head_reported_when_remote_main_exists(self):
        bare = self.tmp / "fresh-origin.git"
        _git(self.tmp, "init", "-q", "--bare", str(bare), env=self.env)
        _git(bare, "symbolic-ref", "HEAD", f"refs/heads/{BRANCH}", env=self.env)
        unborn = self.tmp / "unborn-clone"
        _git(self.tmp, "clone", "-q", str(bare), str(unborn), env=self.env)
        # the remote gets main from elsewhere AFTER the unborn clone was created
        _git(self.work, "push", "-q", str(bare), f"{BRANCH}:{BRANCH}", env=self.env)
        out = self._check(root=unborn)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("HEAD is unborn", out.stdout)

    def test_unreachable_remote_fails_closed_exit_2(self):
        _git(self.work, "remote", "set-url", REMOTE,
             str(self.tmp / "does-not-exist.git"), env=self.env)
        out = self._check()
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("FAIL-CLOSED", out.stderr)
        self.assertIn("--offline", out.stderr)
        self.assertNotIn("OK", out.stdout)

    def test_offline_compares_last_fetch_and_discloses(self):
        self._advance_remote("remote moved")
        out = self._check("--offline")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("OK-LOCAL", out.stdout)
        self.assertIn("NOT verified", out.stdout)

    def test_offline_still_flags_local_only_commit(self):
        self._commit(self.work, "local.txt", "x\n", "local-only work")
        out = self._check("--offline")
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("local-only work", out.stdout)
        self.assertIn("NOT verified", out.stdout)  # a FAIL report still discloses its basis

    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the report's em dashes raised
    # UnicodeEncodeError out of print(), so an exact clone exited 1 with a traceback instead of 0, and a drifted one
    # exited 1 with none of its findings printed. PYTHONIOENCODING=ascii gives the child that console in any locale.
    def test_report_prints_on_an_ascii_console(self):
        env = dict(self.env, PYTHONIOENCODING="ascii")
        exact = self._check(env=env)
        self.assertEqual(exact.returncode, 0, exact.stdout + exact.stderr)
        self.assertIn("clone_freshness: OK \\u2014 HEAD", exact.stdout)
        self._commit(self.work, "local.txt", "x\n", "local-only work")
        drift = self._check(env=env)
        self.assertEqual(drift.returncode, 1, drift.stdout + drift.stderr)
        self.assertIn("clone_freshness: FAIL \\u2014 this clone is not exactly", drift.stdout)
        self.assertIn("ahead 1", drift.stdout)
        self.assertIn("local-only work", drift.stdout)
        self.assertNotIn("Traceback", drift.stderr)

    # git writes a commit subject in UTF-8; read with an ASCII locale's codec, each non-ASCII character of it became a
    # replacement character. ascii_text_run stands in for that locale whatever this process's own is: each text-mode
    # subprocess.run that names no encoding decodes as ASCII, as under LC_ALL=C with PYTHONUTF8=0.
    def test_a_non_ascii_subject_reads_as_written_whatever_the_locale(self):
        message = self.tmp / "message.txt"
        message.write_bytes("caf\u00e9 \u2014 local-only work\n".encode("utf-8"))
        (self.work / "local.txt").write_text("x\n", encoding="utf-8")
        _git(self.work, "add", "--", "local.txt", env=self.env)
        _git(self.work, "commit", "-q", "-F", str(message), env=self.env)
        real_run = subprocess.run

        def ascii_text_run(*args, **kwargs):
            if (kwargs.get("text") or kwargs.get("errors")) and not kwargs.get("encoding"):
                kwargs["encoding"] = "ascii"
            return real_run(*args, **kwargs)

        with mock.patch.object(subprocess, "run", ascii_text_run):
            report = ccf.inspect(self.work)
        self.assertEqual(len(report.local_only), 1, report.local_only)
        self.assertIn("caf\u00e9 \u2014 local-only work", report.local_only[0])

    def test_module_report_fields_are_usable_programmatically(self):
        sha = self._commit(self.work, "local.txt", "x\n", "local-only work")
        report = ccf.inspect(self.work)
        self.assertEqual(report.ahead, 1)
        self.assertEqual(report.behind, 0)
        self.assertEqual(report.tip_source, "live")
        self.assertEqual(len(report.local_only), 1)
        self.assertIn("local-only work", report.local_only[0])
        self.assertEqual(report.head, sha)
        self.assertTrue(report.problems)
        (self.work / "README.md").write_text("changed\n", encoding="utf-8")
        dirty = ccf.inspect(self.work)
        self.assertEqual(len(dirty.dirty_tracked), 1)
        self.assertEqual(dirty.dirty_untracked, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
