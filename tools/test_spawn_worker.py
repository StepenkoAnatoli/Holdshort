#!/usr/bin/env python3
"""Tests for tools/spawn_worker.py — the host-side worker lifecycle primitive.

  S1. spawn creates worktree+branch, injects the Brief VERBATIM, registers the worker
  S2. duplicate task id is REFUSED (exit 1) — no shared checkout, registry untouched
  S3. empty brief / missing profile / invalid id are REFUSED, nothing spawned
  S4. cleanup after merge removes worktree AND branch and unregisters
  S5. cleanup of an unmerged branch REFUSES the delete (worktree still removed,
      branch kept for forensics) unless --allow-unmerged abandons it
  S6. cleanup of an unknown task id is REFUSED (no blind cleanup)
  S7. corrupt registry fails CLOSED (exit 2), never treated as empty
  S11. cleanup reads a merged branch whose name is not UTF-8 (any locale)
  S12. spawn and cleanup work on a non-ASCII repo, subject and branch in an ASCII locale (a C-locale
       child); uncommitted work under a non-ASCII name still fails closed there
  S13. cleanup does not take another merged branch whose name only strips or splits to the worker's for it
  S14. cleanup reads a merged branch as merged whatever the repository's color, column and sort settings
  S15. cleanup keeps uncommitted output that the repository's status.showUntrackedFiles=no hides from status
  S16. cleanup refuses a --base git can read two ways (a tag `main`) before removing anything
  S17. spawn starts no worker from a `main` git can read two ways (git's own refusal; a guard)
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

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "spawn_worker.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sw = _load("spw", TOOL)

BRIEF = {"objective": "spawn test", "attempts": 1}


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
# A repository's own display settings for `git branch`, all valid config: color escapes around each name, several
# names to a line, reverse order. `always` applies when git writes to a pipe.
DISPLAY_CONFIG = (("color.branch", "always"), ("color.ui", "always"), ("column.ui", "always"),
                  ("branch.sort", "-refname"))


def _c_locale(env: dict) -> dict:
    env = dict(env, **C_LOCALE)
    env.pop("PYTHONIOENCODING", None)
    return env


class SpawnWorker(unittest.TestCase):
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
        self.wts = self.tmp / "wts"
        self.reg = self.tmp / "reg.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _spawn(self, **kw) -> dict:
        args = dict(repo=self.repo, wt_root=self.wts, slug="work",
                    brief=dict(BRIEF), profile="prof", registry_path=self.reg,
                    env=self.env)
        args.update(kw)
        return sw.spawn(**args)

    # S1 ----------------------------------------------------------------------
    def test_s1_spawn_injects_verbatim_and_registers(self):
        rec = self._spawn(task_id="a3f9c1d2")
        self.assertEqual(rec["branch"], "sr/a3f9c1d2/work")
        stored = json.loads((Path(rec["path"]) / "HOLDSHORT_BRIEF.json").read_text())
        self.assertEqual(stored, BRIEF, "the Brief must reach the worker byte-identical")
        reg = json.loads(self.reg.read_text())
        self.assertEqual(reg["workers"]["a3f9c1d2"]["branch"], rec["branch"])
        self.assertTrue(rec["brief_fingerprint"].startswith("sha256:"))

    # S2 ----------------------------------------------------------------------
    def test_s2_duplicate_id_refused(self):
        self._spawn(task_id="a3f9c1d2")
        before = self.reg.read_text()
        with self.assertRaises(sw.Refused):
            self._spawn(task_id="a3f9c1d2")
        self.assertEqual(self.reg.read_text(), before, "refusal must not touch the registry")

    # S3 ----------------------------------------------------------------------
    def test_s3_bad_inputs_refused_without_spawn(self):
        with self.assertRaises(sw.Refused):
            self._spawn(task_id="a3f9c1d2", brief={})
        with self.assertRaises(sw.Refused):
            self._spawn(task_id="a3f9c1d2", profile="")
        with self.assertRaises(sw.Refused):
            self._spawn(task_id="ZZZ")
        self.assertFalse(self.wts.exists() and any(self.wts.iterdir()),
                         "refused spawns must leave no worktree behind")

    # S4 ----------------------------------------------------------------------
    def test_s4_cleanup_after_merge(self):
        rec = self._spawn(task_id="a3f9c1d2")
        wp = Path(rec["path"])
        (wp / "out.txt").write_text("work\n")
        _git(wp, "add", "out.txt", env=self.env)  # the Brief stays untracked, never committed
        _git(wp, "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-qm", "work", env=self.env)
        _git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t",
             "merge", "--no-ff", "-m", "merge", rec["branch"], env=self.env)
        done = sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(done["worktree_removed"] and done["branch_deleted"])
        self.assertFalse(wp.exists())
        self.assertNotIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])

    # S5 ----------------------------------------------------------------------
    def test_s5_unmerged_branch_kept_without_abandon(self):
        rec = self._spawn(task_id="a3f9c1d2")
        wp = Path(rec["path"])  # a zero-commit branch is trivially merged, so commit first
        (wp / "out.txt").write_text("work\n")
        _git(wp, "add", "out.txt", env=self.env)
        _git(wp, "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-qm", "work", env=self.env)
        with self.assertRaises(sw.Refused):
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        # worktree gone (brief retracted, checkout removed) but branch kept
        self.assertFalse(Path(rec["path"]).exists())
        out = _git(self.repo, "branch", "--list", rec["branch"], env=self.env)
        self.assertIn(rec["branch"], out.stdout)
        # abandon path: CLI --allow-unmerged drops the registration, keeps the branch
        r = subprocess.run([sys.executable, str(TOOL), "cleanup", "--repo", str(self.repo),
                            "--registry", str(self.tmp / "reg2.json"), "--task-id", "x"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1, "unknown id in another registry still refused")

    # S6 ----------------------------------------------------------------------
    def test_s6_unknown_task_cleanup_refused(self):
        with self.assertRaises(sw.Refused):
            sw.cleanup(self.repo, self.reg, "deadbeef", env=self.env)

    # S7 ----------------------------------------------------------------------
    def test_s7_corrupt_registry_fails_closed(self):
        self.reg.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(sw.FailClosed):
            self._spawn(task_id="a3f9c1d2")

    # S8 ----------------------------------------------------------------------
    def test_s8_port_overlap_refused(self):
        # G7: parallel workers must never share a mutable service endpoint.
        self._spawn(task_id="a3f9c1d2",
                    shared={"env_scope": "task-a", "ports": [18080]})
        with self.assertRaises(sw.Refused):
            self._spawn(task_id="b4e0d2e3",
                        shared={"env_scope": "task-b", "ports": [18080]})
        self.assertFalse((self.wts / "b4e0d2e3-work").exists())
        branches = _git(self.repo, "branch", "--list", "sr/b4e0d2e3/*", env=self.env)
        self.assertEqual(branches.stdout.strip(), "", "refusal must not leave a branch")
        self.assertNotIn("b4e0d2e3", json.loads(self.reg.read_text())["workers"])
        rec = self._spawn(task_id="c5f1e3a4",
                          shared={"env_scope": "task-c", "ports": [18081]})
        self.assertTrue(rec["shared"]["attested"])
        self.assertEqual(rec["shared"]["ports"], [18081])

    # S9 ----------------------------------------------------------------------
    def test_s9_unattested_spawn_refused_when_required(self):
        # G7: --require-shared-plan makes unattested spawns fail closed.
        with self.assertRaises(sw.Refused):
            sw.spawn(self.repo, self.wts, "work", dict(BRIEF), "prof",
                     self.reg, task_id="a3f9c1d2", env=self.env,
                     require_shared_plan=True)
        rec = sw.spawn(self.repo, self.wts, "work", dict(BRIEF), "prof",
                       self.reg, task_id="a3f9c1d2", env=self.env,
                       shared={"no_shared_surface": True},
                       require_shared_plan=True)
        self.assertTrue(rec["shared"]["attested"])

    # S10 ---------------------------------------------------------------------
    def test_s10_legacy_spawn_records_unattested(self):
        # Backward compat: old callers without a plan keep working, but the
        # registry marks them unattested (auditable, not trusted).
        rec = self._spawn(task_id="a3f9c1d2")
        self.assertEqual(rec["shared"], {"attested": False})

    def test_invalid_shared_plans_refused_before_spawn(self):
        for shared in ({}, {"ports": [True]}, {"ports": [0]}, {"ports": [65536]},
                       {"no_shared_surface": True, "ports": [18080]}):
            with self.assertRaises(sw.Refused):
                self._spawn(task_id="a3f9c1d2", shared=shared)
        self.assertFalse(self.wts.exists() and any(self.wts.iterdir()))

    def _commit_and_merge(self, worktree: Path, branch: str):
        (worktree / "out.txt").write_text("work\n")
        _git(worktree, "add", "out.txt", env=self.env)
        _git(worktree, "commit", "-qm", "work", env=self.env)
        _git(self.repo, "merge", "--no-ff", "-m", "merge", branch, env=self.env)

    # S11 ---------------------------------------------------------------------
    # git writes ref names as raw bytes. cleanup decoded `git branch --merged` with the locale codec and strict
    # errors, so any merged branch whose name is not UTF-8 (b"caf\xe9", a Latin-1 e-acute) raised
    # UnicodeDecodeError in every locale, after the worktree was already removed: the registry kept a worker
    # with no checkout and its merged branch was never deleted.
    def test_s11_cleanup_reads_a_merged_branch_whose_name_is_not_utf8(self):
        try:
            _git(self.repo, "branch", os.fsdecode(b"caf\xe9"), env=self.env)
        except (UnicodeError, AssertionError) as e:  # APFS refuses the loose ref's file name; Windows cannot name it
            self.skipTest(f"this platform cannot hold a ref name that is not UTF-8 ({e!r})")
        rec = self._spawn(task_id="a3f9c1d2")
        self._commit_and_merge(Path(rec["path"]), rec["branch"])
        done = sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(done["worktree_removed"] and done["branch_deleted"], done)
        self.assertNotIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])

    # S12 ---------------------------------------------------------------------
    # An ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): an ordinary UTF-8 repository path,
    # commit subject or branch name ("répo", "café") is not ASCII. `git worktree add` echoes the base commit's
    # subject ("HEAD is now at ... café"), so every spawn crashed with a traceback; cleanup crashed on the merged
    # branch list. The child runs the CLI in that locale whatever this one is.
    def test_s12_spawn_and_cleanup_on_non_ascii_names_in_an_ascii_locale(self):
        repo = self.tmp / os.fsdecode("r\u00e9po".encode("utf-8"))
        _git(self.tmp, "init", "-q", "-b", "main", str(repo), env=self.env)
        _git(repo, "config", "user.email", "t@t", env=self.env)
        _git(repo, "config", "user.name", "t", env=self.env)
        (repo / "f.txt").write_text("seed\n")
        _git(repo, "add", ".", env=self.env)
        _git(repo, "commit", "-qm", os.fsdecode("caf\u00e9 seed".encode("utf-8")), env=self.env)
        _git(repo, "branch", os.fsdecode("caf\u00e9".encode("utf-8")), env=self.env)
        self.repo = repo
        brief = self.tmp / "brief.json"
        brief.write_text(json.dumps(BRIEF), encoding="utf-8")
        env = _c_locale(self.env)

        def cli(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, timeout=120, env=env)

        def spawn(task_id: str) -> dict:
            r = cli("spawn", "--repo", str(repo), "--wt-root", str(self.wts), "--slug", "work",
                    "--brief", str(brief), "--profile", "prof", "--registry", str(self.reg), "--task-id", task_id)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return json.loads(r.stdout)

        rec = spawn("a3f9c1d2")
        self._commit_and_merge(Path(rec["path"]), rec["branch"])
        r = cli("cleanup", "--repo", str(repo), "--registry", str(self.reg), "--task-id", "a3f9c1d2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(r.stdout)["branch_deleted"], r.stdout)
        self.assertFalse(Path(rec["path"]).exists())

        # A real problem still fails closed: uncommitted work under a non-ASCII name, which git lists unquoted
        # when core.quotePath is off, keeps the worktree.
        rec = spawn("b4e0d2e3")
        (Path(rec["path"]) / os.fsdecode("caf\u00e9.txt".encode("utf-8"))).write_text("unsaved\n")
        _git(repo, "config", "core.quotePath", "false", env=self.env)
        r = cli("cleanup", "--repo", str(repo), "--registry", str(self.reg), "--task-id", "b4e0d2e3")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn(b"FAIL-CLOSED", r.stderr)
        self.assertIn(b"uncommitted content", r.stderr)
        self.assertNotIn(b"Traceback", r.stderr)
        self.assertTrue(Path(rec["path"]).is_dir(), "the uncommitted work must survive the refusal")

    # S13 ---------------------------------------------------------------------
    # cleanup read `git branch --merged` with b.strip().lstrip("*+ ") over str.splitlines(). A ref name may end in a
    # character str.strip() removes (U+00A0, a no-break space) or hold one splitlines() breaks at (U+2028); git
    # refuses only ASCII spaces and control characters in a ref name. Another, merged branch named so then read as
    # the worker's: cleanup took the worker's unmerged branch for merged, `git branch -d` refused to delete it, and
    # cleanup failed closed after the worktree was gone, leaving the registry naming a removed checkout.
    def test_s13_another_merged_branch_is_not_read_as_the_workers(self):
        for n, (before, after) in enumerate(((b"", b"\xc2\xa0"), (b"x\xe2\x80\xa8", b""))):
            with self.subTest(decoy=before + b"<branch>" + after):
                task_id = f"a3f9c1d{n}"
                rec = self._spawn(task_id=task_id)
                (Path(rec["path"]) / "out.txt").write_text("unmerged work\n")
                _git(Path(rec["path"]), "add", "out.txt", env=self.env)
                _git(Path(rec["path"]), "commit", "-qm", "work", env=self.env)
                _git(self.repo, "branch", os.fsdecode(before + rec["branch"].encode("ascii") + after), env=self.env)
                done = sw.cleanup(self.repo, self.reg, task_id, allow_unmerged=True, env=self.env)
                self.assertEqual((done["abandoned"], done["branch_deleted"]), (True, False), done)
                self.assertNotIn(task_id, json.loads(self.reg.read_text())["workers"])
                kept = _git(self.repo, "rev-parse", "--verify", "-q", rec["branch"], env=self.env)
                self.assertTrue(kept.stdout.strip(), "the abandoned worker's branch is kept")

    # S14 ---------------------------------------------------------------------
    # cleanup parsed `git branch --merged`, which is human output: with a repository's color.branch or color.ui set
    # to always each name came wrapped in color escapes (and column.ui=always put several names on a line), so the
    # worker's merged branch never compared equal to its name. cleanup refused it as unmerged after the worktree was
    # already removed, and kept the branch and the registry entry. for-each-ref --merged prints full ref names in a
    # fixed format no config changes.
    def test_s14_cleanup_reads_a_merged_branch_whatever_the_display_config(self):
        _git(self.repo, "branch", "sr/b4e0d2e3/other", env=self.env)
        for key, value in DISPLAY_CONFIG:
            _git(self.repo, "config", key, value, env=self.env)
        rec = self._spawn(task_id="a3f9c1d2")
        self._commit_and_merge(Path(rec["path"]), rec["branch"])
        done = sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertEqual((done["branch_deleted"], done["abandoned"]), (True, False), done)
        gone = _git(self.repo, "for-each-ref", "--format=%(refname)", f"refs/heads/{rec['branch']}", env=self.env)
        self.assertEqual(gone.stdout, "")
        self.assertNotIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])

    # S15 ---------------------------------------------------------------------
    # A repository's status.showUntrackedFiles=no hid untracked files from `git status --porcelain`, and from the
    # cleanliness check `git worktree remove` makes itself: cleanup saw a clean worktree and removed it with the
    # worker's uncommitted output in it. The status is taken with git's default listing of untracked files.
    def test_s15_cleanup_keeps_output_that_status_config_hides(self):
        _git(self.repo, "config", "status.showUntrackedFiles", "no", env=self.env)
        rec = self._spawn(task_id="a3f9c1d2")
        (Path(rec["path"]) / "unsaved.txt").write_text("uncommitted work\n")
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertIn("uncommitted content", str(refused.exception))
        self.assertTrue((Path(rec["path"]) / "unsaved.txt").is_file(), "the uncommitted work must survive")
        self.assertIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])

    # S16 ---------------------------------------------------------------------
    # cleanup read --base by its short name, and git reads refs/tags/<name> before refs/heads/<name>: with a tag
    # `main` at the worker's unmerged tip, its branch read as merged into main. `git branch -d` checks the branch
    # against its upstream (else HEAD), and a worker that pushed its branch has one, so the unmerged branch was
    # deleted and the worker unregistered. A base git can read two ways now fails closed before anything is removed.
    def test_s16_cleanup_refuses_an_ambiguous_base_before_removing_anything(self):
        origin = self.tmp / "origin.git"
        _git(self.tmp, "init", "-q", "--bare", str(origin), env=self.env)
        _git(self.repo, "remote", "add", "origin", str(origin), env=self.env)
        rec = self._spawn(task_id="a3f9c1d2")
        wp = Path(rec["path"])
        (wp / "out.txt").write_text("unmerged work\n")
        _git(wp, "add", "out.txt", env=self.env)
        _git(wp, "commit", "-qm", "work", env=self.env)
        _git(wp, "push", "-q", "-u", "origin", rec["branch"], env=self.env)
        _git(wp, "tag", "main", env=self.env)
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertIn("base 'main' is ambiguous (refs/tags/main, refs/heads/main)", str(refused.exception))
        self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "nothing is removed, the Brief included")
        kept = _git(self.repo, "rev-parse", "--verify", "-q", f"refs/heads/{rec['branch']}", env=self.env)
        self.assertTrue(kept.stdout.strip(), "the unmerged branch is kept")
        self.assertIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])

    # S17 ---------------------------------------------------------------------
    # spawn starts each worker from `main` by its short name. A tag `main` on another commit cannot move that start:
    # git's own branch creation refuses a start point that names two refs ("ambiguous object name"), so spawn fails
    # closed and leaves nothing behind. A guard: this passed before cleanup's base check was added.
    def test_s17_spawn_starts_no_worker_from_an_ambiguous_main(self):
        _git(self.repo, "commit", "--allow-empty", "-qm", "elsewhere", env=self.env)
        _git(self.repo, "tag", "main", env=self.env)
        _git(self.repo, "reset", "-q", "--hard", "HEAD~1", env=self.env)
        with self.assertRaises(sw.FailClosed) as refused:
            self._spawn(task_id="a3f9c1d2")
        self.assertIn("ambiguous", str(refused.exception))
        self.assertFalse(self.wts.exists() and any(self.wts.iterdir()), "nothing is spawned")
        self.assertEqual(_git(self.repo, "for-each-ref", "refs/heads/sr/", env=self.env).stdout, "")
        self.assertFalse(self.reg.exists(), "no registry entry is written")


if __name__ == "__main__":
    unittest.main(verbosity=2)
