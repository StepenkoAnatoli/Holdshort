#!/usr/bin/env python3
"""Tests for tools/spawn_worker.py — the host-side worker lifecycle primitive.

  S1. spawn creates worktree+branch, injects the Brief VERBATIM, registers the worker
  S2. duplicate task id is REFUSED (exit 1) — no shared checkout, registry untouched
  S3. empty brief / missing profile / invalid id are REFUSED, nothing spawned
  S4. cleanup after merge removes worktree AND branch and unregisters
  S5. cleanup of an unmerged branch REFUSES before removing anything (worktree, Brief, branch and
      registry entry all kept) unless --allow-unmerged abandons it
  S6. cleanup of an unknown task id is REFUSED (no blind cleanup)
  S7. corrupt registry fails CLOSED (exit 2), never treated as empty
  S11. cleanup reads a merged branch whose name is not UTF-8 (any locale)
  S12. spawn and cleanup work on a non-ASCII repo, subject and branch in an ASCII locale (a C-locale
       child); uncommitted work under a non-ASCII name still fails closed there
  S13. cleanup does not take another merged branch whose name only strips or splits to the worker's for it
  S14. cleanup reads a merged branch as merged whatever the repository's color, column and sort settings
  S15. cleanup keeps uncommitted output that the repository's status.showUntrackedFiles=no hides from status
  S16. cleanup refuses a --base git can read two ways (a tag `main`) before removing anything
  S17. spawn starts the worker from the branch main though a tag `main` names another commit
  S18. cleanup with a --base that names nothing refuses before removing anything
  S19. cleanup of a dirty worktree, or one whose Brief is committed, refuses with the Brief still in place
  S20. spawn hands git the fully qualified refs/heads/main, so a file .git/main cannot move the start
  S21. cleanup deletes a branch merged into --base though its upstream, or HEAD, has not got its last commits
  S22. cleanup of a locked worktree refuses before removing anything, the Brief included
  S23. a branch moved between cleanup's merge check and its delete is kept (a conditional delete at the checked tip);
       one moved before the destructive steps refuses with nothing removed
  S24. a registry write failing after the worktree is removed is reported as partial, and a second cleanup finishes
  S25. a merged branch checked out in another worktree refuses cleanup before anything is removed
  S26. a git launch failure or timeout at the removal, the branch delete or the config removal is FailClosed, never
       an escaping exception: an intact worktree keeps its Brief, a removal confirmed by what is left carries on, a
       later step's failure is reported as partial with the registry kept, and a second cleanup finishes
  S27. a worktree moved (attached or detached) or removed outside cleanup is refused for reconciliation, not taken as
       removed; --confirm-removed cannot finish a moved one (a recorded git directory, or for an old entry one named
       like it, still exists)
  S28. a branch checked out elsewhere after cleanup's first read is kept (re-read before the delete)
  S29. after a removal git did not finish, a worktree is taken as intact only when its git link and tracked files are
       verified: a partly removed one, or one a filesystem check cannot read, is uncertain (no Brief written back)
  S30. a cleanup start record left by an attempt that removed nothing, or by an interrupted one, is never taken as
       proof of removal: the next cleanup refuses, and --confirm-removed finishes it
  S31. a Brief whose metadata cannot be read refuses cleanup before anything is removed; a failed removal reports
       the Brief as written back only when it was
  S32. spawn rolls back everything it created (worktree, branch) when its git-directory lookup fails or times out,
       and says so when the rollback itself fails
  S33. for an entry from before spawn recorded the git directory, only git's own names for it (its directory's name,
       or that name with a number added) block --confirm-removed, never another registered worker's
  S34. a Brief or shared plan that cannot be written as JSON is refused before anything is created
  S35. a `git worktree add` that fails after creating the worktree and branch (a failing post-checkout hook) is rolled
       back, and what is left is reported
  S36. another legacy worker's git directory is excluded by its verified identity (its own git link), not by its
       directory's name: a numbered git directory git gave it on a clash does not block a removed worker
  S37. a profile that is not a string, or a registry path that names no file, is refused before anything is created
  S38. a relative worktree root is read against the caller's directory by Python and git alike
  S39. another worker's path that now holds a different checkout (not on that worker's branch) does not vouch for
       a git directory: a legacy worker moved there is still refused, not taken as removed
  S40. a registry write whose final replace fails leaves no temporary file behind and the registry as it was; one
       that cannot be removed is reported as not rolled back; the registry keeps its permissions across writes
  S41. S11 holds, and is not skipped, with git's trace (GIT_TRACE=1) on stderr
  S42. S11 skips only where git says the name cannot be held; any other failure of `git branch` fails it
  S43. spawns at once, each a process of its own: every one that exits 0 is in the registry with its worktree and
       branch; one port goes to one worker, whichever registry entry comes first; of one task id, one spawn wins and
       the others remove nothing of it, with one registry or one each
  S44. a lock another holder keeps fails the spawn closed with nothing done; a killed holder's lock is free at once
  S47. a lock can be taken by everyone who may write its directory, whatever the umask of the one who made it
  S45. a registry given through a symlink is the file it names, and stays so, `link/..` included
  S46. the record names the commit the branch was cut from
  S48. an interrupted spawn leaves a registered worker, which cleanup removes
  S49. a rollback that cannot take the registry entry out says so
  S50. an interrupted entry's cleanup does not remove the worker another registry spawned there since
Run as part of the regression gate (tools/run_regression.py). Throwaway repos,
isolated git config, no network.
"""
from __future__ import annotations

import errno
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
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
    config = tmp / "gitconfig"
    config.write_text(_git_env.NO_MAINTENANCE, encoding="utf-8")  # a push's receiving git gets no command-line config
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = str(config)
    env["GIT_CONFIG_SYSTEM"] = str(config)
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
        gitdir = _git(Path(rec["path"]), "rev-parse", "--absolute-git-dir", env=self.env).stdout.strip()
        self.assertEqual(reg["workers"]["a3f9c1d2"]["gitdir"], gitdir, "the worktree's own git directory is recorded")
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
        # A refusal removes nothing: the merge state is settled before the Brief is retracted or the worktree removed.
        self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "the Brief stays")
        self.assertTrue((wp / "out.txt").is_file(), "the worktree stays")
        self.assertIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])
        out = _git(self.repo, "branch", "--list", rec["branch"], env=self.env)
        self.assertIn(rec["branch"], out.stdout)
        done = sw.cleanup(self.repo, self.reg, "a3f9c1d2", allow_unmerged=True, env=self.env)
        self.assertEqual((done["abandoned"], done["branch_deleted"]), (True, False), done)
        self.assertFalse(wp.exists(), "abandonment removes the worktree and keeps the branch")
        self.assertIn(rec["branch"], _git(self.repo, "branch", "--list", rec["branch"], env=self.env).stdout)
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

    def _branch_not_utf8(self) -> None:
        """Make a branch named b"caf\\xe9", or skip where the platform cannot hold that name."""
        # Only a name this platform cannot hold may skip. Any failure of `git branch` once did: a decode error out of
        # _git (it read git's trace as text), or a refs directory git could not write to.
        try:
            name = os.fsdecode(b"caf\xe9")
        except UnicodeError as e:  # Windows cannot name it
            self.skipTest(f"this platform cannot name a ref that is not UTF-8 ({e!r})")
        try:
            _git(self.repo, "branch", name, env=dict(self.env, LC_ALL="C"))  # git's reason, untranslated
        except AssertionError as e:
            if os.strerror(errno.EILSEQ) not in str(e):  # what APFS answers for the loose ref's file name
                raise
            self.skipTest(f"this platform cannot hold a ref name that is not UTF-8 ({e!r})")

    # S11 ---------------------------------------------------------------------
    # git writes ref names as raw bytes. cleanup decoded `git branch --merged` with the locale codec and strict
    # errors, so any merged branch whose name is not UTF-8 (b"caf\xe9", a Latin-1 e-acute) raised
    # UnicodeDecodeError in every locale, after the worktree was already removed: the registry kept a worker
    # with no checkout and its merged branch was never deleted.
    def test_s11_cleanup_reads_a_merged_branch_whose_name_is_not_utf8(self):
        self._branch_not_utf8()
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
    # spawn started each worker from `main` by its short name, which git reads as a tag before the branch: with a tag
    # `main` on another commit, git's branch creation refused the start ("ambiguous object name") and no worker could
    # be spawned. The start is the branch itself, refs/heads/main.
    def test_s17_spawn_starts_from_the_branch_main_whatever_a_tag_main_names(self):
        main = _git(self.repo, "rev-parse", "refs/heads/main", env=self.env).stdout.strip()
        _git(self.repo, "commit", "--allow-empty", "-qm", "elsewhere", env=self.env)
        _git(self.repo, "tag", "main", env=self.env)
        _git(self.repo, "reset", "-q", "--hard", "HEAD~1", env=self.env)
        rec = self._spawn(task_id="a3f9c1d2")
        self.assertEqual(_git(self.repo, "rev-parse", f"refs/heads/{rec['branch']}", env=self.env).stdout.strip(),
                         main)

    # S18 ---------------------------------------------------------------------
    # cleanup removed the Brief and the worktree before it had read --base: a name that names nothing passed the
    # name check, the merged-list lookup then failed, and the registry was left naming a removed worktree. The base
    # is resolved to a commit, and the branch's merge state read, before anything is removed.
    def test_s18_cleanup_with_a_base_that_names_nothing_removes_nothing(self):
        rec = self._spawn(task_id="a3f9c1d2")
        wp = Path(rec["path"])
        registry = self.reg.read_bytes()
        for base in ("nosuch", "HEAD"):
            with self.subTest(base=base):
                with self.assertRaises(sw.FailClosed) as refused:
                    sw.cleanup(self.repo, self.reg, "a3f9c1d2", base=base, env=self.env)
                self.assertIn(f"base {base!r} ", str(refused.exception))
                self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "the Brief stays")
                self.assertTrue((wp / "f.txt").is_file(), "the worktree stays")
                self.assertEqual(self.reg.read_bytes(), registry, "the registry is unchanged")

    # S19 ---------------------------------------------------------------------
    # The Brief was retracted before the worktree's status was read, so a refusal for uncommitted output (or for a
    # Brief committed on the branch, which the retraction turned into a deletion) left the worker without its Brief.
    # The status is read first, the untracked Brief itself excepted; a committed Brief is refused by name.
    def test_s19_a_refused_dirty_cleanup_keeps_the_brief(self):
        rec = self._spawn(task_id="a3f9c1d2")
        wp = Path(rec["path"])
        (wp / "unsaved.txt").write_text("uncommitted work\n")
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertIn("uncommitted content", str(refused.exception))
        self.assertIn("unsaved.txt", str(refused.exception))
        self.assertNotIn("HOLDSHORT_BRIEF", str(refused.exception))
        self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "the Brief stays")
        (wp / "unsaved.txt").unlink()
        _git(wp, "add", "HOLDSHORT_BRIEF.json", env=self.env)
        _git(wp, "commit", "-qm", "the harness bug: a committed Brief", env=self.env)
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", allow_unmerged=True, env=self.env)
        self.assertIn("HOLDSHORT_BRIEF.json is committed", str(refused.exception))
        self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "the Brief stays")
        self.assertIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])

    # S20 ---------------------------------------------------------------------
    # spawn handed git the short name `main`, which git reads first as a file of that name in its own directory
    # (gitrevisions(7)); cleanup resolves its base, spawn did not. spawn hands git refs/heads/main, the branch itself.
    def test_s20_spawn_starts_from_the_fully_qualified_main(self):
        main = _git(self.repo, "rev-parse", "refs/heads/main", env=self.env).stdout.strip()
        calls = []
        real = sw._git

        def recording(cwd, *args, env=None):
            calls.append(args)
            return real(cwd, *args, env=env)
        _git(self.repo, "commit", "--allow-empty", "-qm", "elsewhere", env=self.env)
        other = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        _git(self.repo, "reset", "-q", "--hard", "HEAD~1", env=self.env)
        (self.repo / ".git" / "main").write_text(other + "\n")
        with mock.patch.object(sw, "_git", recording):
            rec = self._spawn(task_id="a3f9c1d2")
        adds = [args for args in calls if args[:2] == ("worktree", "add")]
        self.assertEqual(adds, [("worktree", "add", "-b", rec["branch"], rec["path"], "refs/heads/main")])
        self.assertEqual(_git(self.repo, "rev-parse", f"refs/heads/{rec['branch']}", env=self.env).stdout.strip(),
                         main)


    # S21 ---------------------------------------------------------------------
    # cleanup read the branch as merged into --base, removed the worktree, and then deleted the branch with
    # `git branch -d`, which checks it against its upstream, or HEAD when it has none, never against --base. A worker
    # that pushed (-u) and then committed again, merged into main, or a branch merged into a --base other than HEAD,
    # was refused there: the worktree was gone, the branch kept and the registry left naming a removed checkout.
    # The branch is deleted as merged into --base, at the commit that check read.
    def test_s21_a_branch_merged_into_the_base_is_deleted_whatever_its_upstream_or_head(self):
        origin = self.tmp / "origin.git"
        _git(self.tmp, "init", "-q", "--bare", str(origin), env=self.env)
        _git(self.repo, "remote", "add", "origin", str(origin), env=self.env)
        rec = self._spawn(task_id="a3f9c1d2")
        wp = Path(rec["path"])
        _git(wp, "commit", "-q", "--allow-empty", "-m", "pushed", env=self.env)
        _git(wp, "push", "-q", "-u", "origin", rec["branch"], env=self.env)
        _git(wp, "commit", "-q", "--allow-empty", "-m", "after the push", env=self.env)
        _git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", rec["branch"], env=self.env)
        _git(self.repo, "branch", "release", "main", env=self.env)
        other = self._spawn(task_id="b4e0d2e3")
        _git(Path(other["path"]), "commit", "-q", "--allow-empty", "-m", "for release", env=self.env)
        _git(self.repo, "checkout", "-q", "release", env=self.env)
        _git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", other["branch"], env=self.env)
        _git(self.repo, "checkout", "-q", "main", env=self.env)
        for task_id, base, worker in (("a3f9c1d2", "main", rec), ("b4e0d2e3", "release", other)):
            with self.subTest(base=base):
                done = sw.cleanup(self.repo, self.reg, task_id, base=base, env=self.env)
                self.assertEqual((done["branch_deleted"], done["abandoned"]), (True, False), done)
                self.assertFalse(Path(worker["path"]).exists())
                gone = _git(self.repo, "for-each-ref", f"refs/heads/{worker['branch']}", env=self.env)
                self.assertEqual(gone.stdout, "")
                self.assertNotIn(task_id, json.loads(self.reg.read_text())["workers"])
        config = subprocess.run(["git", "config", "--get-regexp", r"^branch\.sr/"], cwd=self.repo, env=self.env,
                                capture_output=True)  # bytes: stderr may hold git's trace
        self.assertEqual(config.stdout, b"", "the deleted branches' configuration (the pushed one's upstream) goes too")


    def _merged_worker(self, task_id: str = "a3f9c1d2") -> tuple[dict, Path]:
        rec = self._spawn(task_id=task_id)
        wp = Path(rec["path"])
        _git(wp, "commit", "-q", "--allow-empty", "-m", "work", env=self.env)
        _git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", rec["branch"], env=self.env)
        return rec, wp

    def _untouched(self, rec: dict, wp: Path, registry: bytes, tip: str):
        self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "the Brief stays")
        self.assertTrue((wp / "f.txt").is_file(), "the worktree stays")
        self.assertEqual(self.reg.read_bytes(), registry, "the registry is unchanged")
        self.assertEqual(_git(self.repo, "rev-parse", f"refs/heads/{rec['branch']}", env=self.env).stdout.strip(), tip)

    def _injecting(self, when, act):
        """sw._git, with `act()` run once just before the first git call whose args satisfy `when`."""
        real, done = sw._git, []

        def wrapped(cwd, *args, env=None):
            if not done and when(args):
                done.append(args)
                act()
            return real(cwd, *args, env=env)
        return mock.patch.object(sw, "_git", wrapped), done

    def _move(self, rec: dict) -> str:
        """One more commit on the worker's branch, the same tree, as a concurrent writer would add it (with or without
        the worktree); the new tip."""
        ref = f"refs/heads/{rec['branch']}"
        tip = _git(self.repo, "rev-parse", ref, env=self.env).stdout.strip()
        tree = _git(self.repo, "rev-parse", f"{tip}^{{tree}}", env=self.env).stdout.strip()
        new = _git(self.repo, "commit-tree", tree, "-p", tip, "-m", "moved", env=self.env).stdout.strip()
        _git(self.repo, "update-ref", ref, new, tip, env=self.env)
        return new

    # S22 ---------------------------------------------------------------------
    # cleanup retracted the Brief and then ran `git worktree remove`, which refuses a locked worktree: the refusal
    # came with the Brief already gone. A lock is read before anything is removed.
    def test_s22_a_locked_worktree_refuses_before_anything_is_removed(self):
        rec, wp = self._merged_worker()
        _git(self.repo, "worktree", "lock", "--reason", "in use", str(wp), env=self.env)
        registry = self.reg.read_bytes()
        tip = _git(self.repo, "rev-parse", f"refs/heads/{rec['branch']}", env=self.env).stdout.strip()
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertIn("is locked", str(refused.exception))
        self._untouched(rec, wp, registry, tip)

    # S23 ---------------------------------------------------------------------
    # The branch was re-read after the worktree was removed and then deleted with `git branch -D`: a commit landing
    # between the re-read and the delete was deleted with it, and a move before the re-read was refused only after
    # the worktree was gone. The tip is re-read before anything is removed, and the branch deleted only at the tip
    # its merge check read (update-ref's expected old value).
    def test_s23_a_branch_moved_during_cleanup_is_kept(self):
        rec, wp = self._merged_worker()
        moves, done = self._injecting(lambda args: args[:1] in (("branch",), ("update-ref",)) and "-d" in args
                                      or args[:2] == ("branch", "-D"), lambda: moved.append(self._move(rec)))
        moved = []
        with moves, self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(done, "the move was injected at the delete")
        self.assertEqual(_git(self.repo, "rev-parse", f"refs/heads/{rec['branch']}", env=self.env).stdout.strip(),
                         moved[0], "the moved branch is kept")
        self.assertIn("worktree removed", str(refused.exception))
        self.assertIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"], "the worker stays registered")
        with self.assertRaises(sw.Refused):  # the moved tip is not in main: a second cleanup removes nothing more
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertEqual(_git(self.repo, "rev-parse", f"refs/heads/{rec['branch']}", env=self.env).stdout.strip(),
                         moved[0])

        other, owp = self._merged_worker("b4e0d2e3")
        registry = self.reg.read_bytes()
        moves, done = self._injecting(lambda args: args[:1] == ("status",), lambda: moved.append(self._move(other)))
        with moves, self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "b4e0d2e3", env=self.env)
        self.assertTrue(done, "the move was injected before the destructive steps")
        self.assertIn("moved", str(refused.exception))
        self._untouched(other, owp, registry, moved[1])

    # S24 ---------------------------------------------------------------------
    # A registry write failing after the worktree was removed and the branch deleted left the worker registered with
    # no checkout, and every later cleanup failed on the missing directory. The failure names what was done, and a
    # second cleanup, finding the worktree gone, finishes the rest.
    def test_s24_a_failed_registry_write_is_reported_and_a_second_cleanup_finishes(self):
        rec, wp = self._merged_worker()
        real_save, saves = sw.save_registry, []

        def failing_last(path, doc):  # the start and the removal are recorded; the unregistering write fails
            saves.append(path)
            if len(saves) > 2:
                raise OSError("disk full")
            real_save(path, doc)
        with mock.patch.object(sw, "save_registry", failing_last), self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertEqual(len(saves), 3)
        self.assertIn("worktree removed", str(refused.exception))
        self.assertIn("run cleanup again", str(refused.exception))
        self.assertFalse(wp.exists())
        self.assertIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])
        done = sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(done["resumed"], done)
        self.assertNotIn("a3f9c1d2", json.loads(self.reg.read_text())["workers"])
        gone = _git(self.repo, "for-each-ref", f"refs/heads/{rec['branch']}", env=self.env)
        self.assertEqual(gone.stdout, "")
        other, owp = self._merged_worker("b4e0d2e3")  # the progress mark's own write failing removes nothing
        registry = self.reg.read_bytes()
        tip = _git(self.repo, "rev-parse", f"refs/heads/{other['branch']}", env=self.env).stdout.strip()
        with mock.patch.object(sw, "save_registry", side_effect=OSError("disk full")), \
                self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "b4e0d2e3", env=self.env)
        self.assertIn("nothing removed", str(refused.exception))
        self._untouched(other, owp, registry, tip)
        # A removal the registry could not record is not resumed on the word of the start record alone: the next
        # cleanup refuses, and --confirm-removed finishes it.
        third, twp = self._merged_worker("c5f1e3a4")
        saves.clear()

        def failing_second(path, doc):
            saves.append(path)
            if len(saves) == 2:
                raise OSError("disk full")
            real_save(path, doc)
        with mock.patch.object(sw, "save_registry", failing_second), self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "c5f1e3a4", env=self.env)
        self.assertIn("--confirm-removed", str(refused.exception))
        self.assertFalse(twp.exists())
        with self.assertRaises(sw.FailClosed):
            sw.cleanup(self.repo, self.reg, "c5f1e3a4", env=self.env)
        done = sw.cleanup(self.repo, self.reg, "c5f1e3a4", confirm_removed=True, env=self.env)
        self.assertEqual((done["resumed"], done["branch_deleted"]), (True, True), done)
        # The Brief that cannot be read is FailClosed too (an OSError escaped cleanup and the CLI), nothing removed.
        real_read = Path.read_bytes

        def unreadable(self_path):
            if self_path.name == "HOLDSHORT_BRIEF.json":
                raise PermissionError(13, "Permission denied", str(self_path))
            return real_read(self_path)
        with mock.patch.object(Path, "read_bytes", unreadable), self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "b4e0d2e3", env=self.env)
        self.assertIn("nothing removed", str(refused.exception))
        self.assertTrue((owp / "HOLDSHORT_BRIEF.json").is_file())
        self.assertTrue((owp / "f.txt").is_file())
        self.assertEqual(self._branch(other), tip)

    # S25 ---------------------------------------------------------------------
    # `git branch -D` refuses a branch checked out in another worktree, and it ran after the worker's worktree was
    # removed. That protection is now read before anything is removed.
    def test_s25_a_branch_checked_out_elsewhere_refuses_before_anything_is_removed(self):
        rec, wp = self._merged_worker()
        _git(self.repo, "worktree", "add", "-q", "--force", str(self.tmp / "elsewhere"), rec["branch"], env=self.env)
        registry = self.reg.read_bytes()
        tip = _git(self.repo, "rev-parse", f"refs/heads/{rec['branch']}", env=self.env).stdout.strip()
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertIn("checked out in another worktree", str(refused.exception))
        self._untouched(rec, wp, registry, tip)


    def _failing_git(self, match, how: str, real_first: bool = False):
        """subprocess.run, failing once the first time git is run with args starting with `match`: raising OSError
        (git could not be started) or TimeoutExpired, after running the real call when `real_first`. Everything else,
        this test's own git included, runs as usual."""
        real, hit = subprocess.run, []

        def fake(cmd, *a, **kw):
            if not hit and isinstance(cmd, list) and tuple(cmd[1:1 + len(match)]) == match:
                hit.append(cmd)
                if real_first:
                    real(cmd, *a, **kw)
                if how == "launch":
                    raise FileNotFoundError(2, "No such file or directory", "git")
                raise subprocess.TimeoutExpired(cmd, 120)
            return real(cmd, *a, **kw)
        return mock.patch.object(sw.subprocess, "run", fake), hit

    def _registered(self, task_id: str) -> bool:
        return task_id in json.loads(self.reg.read_text())["workers"]

    def _branch(self, rec: dict) -> str:
        found = subprocess.run(["git", "rev-parse", "--verify", "-q", f"refs/heads/{rec['branch']}"], cwd=self.repo,
                               env=self.env, capture_output=True)  # bytes: stderr may hold git's trace
        return found.stdout.decode("ascii").strip()

    # S26 ---------------------------------------------------------------------
    # cleanup handled a git call that ran and failed, not one that could not be started (_git raised FailClosed past
    # the Brief's restore) or timed out (TimeoutExpired escaped _git, cleanup and the CLI), and it took a failed
    # removal to have left the worktree intact without looking. Each is FailClosed now: the worktree's actual state is
    # read before the Brief is written back, anything uncertain or done is reported, the worker stays registered,
    # and a second cleanup finishes.
    def test_s26_a_git_launch_failure_or_timeout_is_reported_and_recoverable(self):
        rec, wp = self._merged_worker()
        tip = self._branch(rec)
        failing, hit = self._failing_git(("worktree", "remove"), "launch")
        with failing, self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(hit)
        self.assertIn("worktree is kept", str(refused.exception))
        self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "an intact worktree keeps its Brief")
        self.assertTrue((wp / "f.txt").is_file())
        self.assertTrue(self._registered("a3f9c1d2"))
        self.assertEqual(self._branch(rec), tip)

        # A timeout after git did remove the worktree: what is left is read, the removal is confirmed (the worktree,
        # its directory and its git directory all gone), and cleanup carries on.
        failing, hit = self._failing_git(("worktree", "remove"), "timeout", real_first=True)
        with failing:
            done = sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(hit)
        self.assertEqual((done["worktree_removed"], done["branch_deleted"], done["resumed"]), (True, True, False), done)
        self.assertFalse(wp.exists())
        self.assertFalse(self._registered("a3f9c1d2"))
        self.assertEqual(self._branch(rec), "")

        for task_id, match in (("b4e0d2e3", ("update-ref", "--no-deref", "-d")),
                               ("c5f1e3a4", ("config", "--local", "--remove-section"))):
            with self.subTest(step=match[0]):
                other, owp = self._merged_worker(task_id)
                _git(self.repo, "config", f"branch.{other['branch']}.remote", "origin", env=self.env)
                failing, hit = self._failing_git(match, "timeout")
                with failing, self.assertRaises(sw.FailClosed) as refused:
                    sw.cleanup(self.repo, self.reg, task_id, env=self.env)
                self.assertTrue(hit)
                self.assertIn("worktree removed", str(refused.exception))
                self.assertIn("run cleanup again", str(refused.exception))
                self.assertTrue(self._registered(task_id))
                done = sw.cleanup(self.repo, self.reg, task_id, env=self.env)
                self.assertTrue(done["resumed"], done)
                self.assertFalse(self._registered(task_id))
                self.assertEqual(self._branch(other), "")
                left = subprocess.run(["git", "config", "--get", f"branch.{other['branch']}.remote"], cwd=self.repo,
                                      env=self.env, capture_output=True)
                self.assertEqual(left.stdout, b"", "the configuration goes on the second cleanup")

    # S27 ---------------------------------------------------------------------
    # A worktree missing from git's list and from its registered path was taken as one an earlier cleanup removed:
    # a checkout moved with `git worktree move` (detached, so no branch points at it) was unregistered and its branch
    # deleted while it lived on. Only a cleanup that recorded it started, and whose worktree's own git directory is
    # gone, is resumed; anything else is refused for reconciliation, and nothing is removed.
    def test_s27_a_moved_or_externally_removed_worktree_is_refused_for_reconciliation(self):
        for task_id, detach in (("a3f9c1d2", True), ("b4e0d2e3", False)):
            with self.subTest(detached=detach):
                rec, wp = self._merged_worker(task_id)
                moved = self.tmp / f"moved-{task_id}"
                _git(self.repo, "worktree", "move", str(wp), str(moved), env=self.env)
                if detach:
                    _git(moved, "checkout", "-q", "--detach", env=self.env)
                registry = self.reg.read_bytes()
                tip = self._branch(rec)
                for confirm in (False, True):  # the operator's word cannot make a moved worktree removed
                    with self.assertRaises(sw.FailClosed) as refused:
                        sw.cleanup(self.repo, self.reg, task_id, confirm_removed=confirm, env=self.env)
                    self.assertIn("nothing removed", str(refused.exception))
                self.assertEqual(self.reg.read_bytes(), registry)
                self.assertEqual(self._branch(rec), tip)
                self.assertTrue((moved / "HOLDSHORT_BRIEF.json").is_file())
        # An entry from before spawn recorded the git directory: a moved, detached worktree is still refused, even on
        # the operator's word, while a git directory named like it exists.
        legacy, lwp = self._merged_worker("d6e2f4a5")
        doc = json.loads(self.reg.read_text())
        del doc["workers"]["d6e2f4a5"]["gitdir"]
        self.reg.write_text(json.dumps(doc))
        moved = self.tmp / "moved-legacy"
        _git(self.repo, "worktree", "move", str(lwp), str(moved), env=self.env)
        _git(moved, "checkout", "-q", "--detach", env=self.env)
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "d6e2f4a5", confirm_removed=True, env=self.env)
        self.assertIn("named like it", str(refused.exception))
        self.assertTrue(self._registered("d6e2f4a5"))
        self.assertTrue(self._branch(legacy))
        rec, wp = self._merged_worker("c5f1e3a4")
        shutil.rmtree(wp)
        _git(self.repo, "worktree", "prune", env=self.env)
        registry = self.reg.read_bytes()
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "c5f1e3a4", env=self.env)
        self.assertIn("reconcile", str(refused.exception))
        self.assertEqual(self.reg.read_bytes(), registry, "an ambiguous missing checkout stays registered")
        self.assertTrue(self._branch(rec))

    # S28 ---------------------------------------------------------------------
    # The branch's other checkouts were read once, before anything was removed, and update-ref deletes a branch
    # however it is checked out: one checked out elsewhere after that read was deleted. The list is read again just
    # before the delete, and a branch in use is kept.
    def test_s28_a_branch_checked_out_after_the_first_read_is_kept(self):
        rec, wp = self._merged_worker()
        tip = self._branch(rec)
        late = self.tmp / "late"
        real, hit = subprocess.run, []

        def fake(cmd, *a, **kw):
            if not hit and isinstance(cmd, list) and cmd[1:3] == ["worktree", "remove"]:
                hit.append(cmd)
                real(["git", "worktree", "add", "-q", "--force", str(late), rec["branch"]], cwd=self.repo,
                     env=self.env, check=True, capture_output=True)
            return real(cmd, *a, **kw)
        with mock.patch.object(sw.subprocess, "run", fake), self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(hit)
        self.assertIn("checked out in another worktree", str(refused.exception))
        self.assertEqual(self._branch(rec), tip, "the branch in use is kept")
        self.assertTrue((late / "f.txt").is_file())
        self.assertTrue(self._registered("a3f9c1d2"))


    def _failing_remove(self, before=None):
        """subprocess.run, with `git worktree remove` answered by exit 128 after `before()`, without running it."""
        real, hit = subprocess.run, []

        def fake(cmd, *a, **kw):
            if isinstance(cmd, list) and cmd[1:3] == ["worktree", "remove"]:
                hit.append(cmd)
                if before:
                    before()
                return subprocess.CompletedProcess(cmd, 128, b"", b"fatal: simulated failure")
            return real(cmd, *a, **kw)
        return mock.patch.object(sw.subprocess, "run", fake), hit

    def _entry(self, task_id: str) -> dict:
        return json.loads(self.reg.read_text())["workers"][task_id]

    # S29 ---------------------------------------------------------------------
    # After a removal git did not finish, the worktree was taken as intact when git listed it and its directory and
    # git directory were there: a removal that had already deleted tracked files got its Brief written back and was
    # reported as kept, and a check that raised (PermissionError) escaped cleanup and the CLI. Intact now also means
    # its git link names that git directory and its tracked files are all there; a check that cannot be read is
    # unknown. Anything else is uncertain: no Brief written back, the worker registered.
    def test_s29_a_partly_removed_or_unreadable_worktree_is_uncertain(self):
        rec, wp = self._merged_worker()
        failing, hit = self._failing_remove(before=lambda: (wp / "f.txt").unlink())
        with failing, self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue(hit)
        self.assertIn("uncertain", str(refused.exception))
        self.assertFalse((wp / "HOLDSHORT_BRIEF.json").exists(), "no Brief written into a partly removed worktree")
        self.assertTrue(self._registered("a3f9c1d2"))

        other, owp = self._merged_worker("b4e0d2e3")
        real_stat, armed = os.stat, []

        def stat(path, *a, **kw):
            if armed and os.fspath(path) == str(owp):
                raise PermissionError(13, "Permission denied", os.fspath(path))
            return real_stat(path, *a, **kw)
        failing, hit = self._failing_remove(before=lambda: armed.append(True))
        with failing, mock.patch.object(sw.os, "stat", stat), self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "b4e0d2e3", env=self.env)
        self.assertTrue(hit)
        self.assertIn("uncertain", str(refused.exception))
        self.assertFalse((owp / "HOLDSHORT_BRIEF.json").exists())
        self.assertTrue(self._registered("b4e0d2e3"))

    # S30 ---------------------------------------------------------------------
    # The start record stayed after an attempt that removed nothing (git could not be started; the Brief written
    # back), and one left by an interrupted run was taken the same way: a worktree removed outside cleanup between
    # two runs was then resumed as cleanup's own removal. A run that removes nothing clears the record; one that
    # confirms its removal marks it removed; only that is resumed. Anything else missing is refused, and
    # --confirm-removed (the operator's word that it is gone) finishes it.
    def test_s30_a_stale_or_interrupted_start_record_is_not_proof_of_removal(self):
        rec, wp = self._merged_worker()
        failing, hit = self._failing_git(("worktree", "remove"), "launch")
        with failing, self.assertRaises(sw.FailClosed):
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file())
        self.assertNotIn("cleanup", self._entry("a3f9c1d2"), "an attempt that removed nothing leaves no start record")
        _git(self.repo, "worktree", "remove", "--force", str(wp), env=self.env)  # removed outside cleanup
        registry = self.reg.read_bytes()
        tip = self._branch(rec)
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertIn("--confirm-removed", str(refused.exception))
        self.assertEqual(self.reg.read_bytes(), registry)
        self.assertEqual(self._branch(rec), tip)
        r = subprocess.run([sys.executable, str(TOOL), "cleanup", "--repo", str(self.repo), "--registry", str(self.reg),
                            "--task-id", "a3f9c1d2", "--confirm-removed"], capture_output=True, text=True,
                           timeout=120, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self._registered("a3f9c1d2"))
        self.assertEqual(self._branch(rec), "")

        other, owp = self._merged_worker("b4e0d2e3")
        real = sw._git

        def interrupted(cwd, *args, env=None):
            if args[:2] == ("worktree", "remove"):
                raise KeyboardInterrupt
            return real(cwd, *args, env=env)
        with mock.patch.object(sw, "_git", interrupted), self.assertRaises(KeyboardInterrupt):
            sw.cleanup(self.repo, self.reg, "b4e0d2e3", env=self.env)
        _git(self.repo, "worktree", "remove", "--force", str(owp), env=self.env)
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "b4e0d2e3", env=self.env)
        self.assertIn("--confirm-removed", str(refused.exception))
        self.assertTrue(self._registered("b4e0d2e3"))
        done = sw.cleanup(self.repo, self.reg, "b4e0d2e3", confirm_removed=True, env=self.env)
        self.assertEqual((done["resumed"], done["branch_deleted"]), (True, True), done)
        self.assertFalse(self._registered("b4e0d2e3"))


    # S31 ---------------------------------------------------------------------
    # The Brief's check answered "unknown" (os.lstat raised) and cleanup took that as no Brief: it went on and removed
    # the worktree. And a failed removal said "its Brief written back" when there was none to write. A check that
    # cannot be made now refuses with nothing removed, and the message says what happened to the Brief.
    def test_s31_an_unreadable_brief_refuses_and_the_message_says_what_happened(self):
        rec, wp = self._merged_worker()
        registry = self.reg.read_bytes()
        tip = self._branch(rec)
        real_lstat = os.lstat

        def lstat(path, *a, **kw):
            if os.fspath(path) == str(wp / "HOLDSHORT_BRIEF.json"):
                raise PermissionError(13, "Permission denied", os.fspath(path))
            return real_lstat(path, *a, **kw)
        with mock.patch.object(sw.os, "lstat", lstat), self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self.assertIn("nothing removed", str(refused.exception))
        self._untouched(rec, wp, registry, tip)

        other, owp = self._merged_worker("b4e0d2e3")
        (owp / "HOLDSHORT_BRIEF.json").unlink()  # no Brief to keep
        failing, hit = self._failing_remove()
        with failing, self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "b4e0d2e3", env=self.env)
        self.assertTrue(hit)
        self.assertIn("there was no Brief to write back", str(refused.exception))
        self.assertNotIn("written back;", str(refused.exception))
        self.assertFalse((owp / "HOLDSHORT_BRIEF.json").exists())

    # S32 ---------------------------------------------------------------------
    # spawn read the new worktree's git directory outside its rollback: a git that timed out or could not be started
    # there raised FailClosed with the worktree and its Brief left behind and no registry entry. And every rollback
    # said "rolled back" without looking: `worktree remove --force` could fail, and the new branch was never
    # removed. A failure there now rolls back the worktree and the branch, and says what is left if it cannot.
    def test_s32_spawn_rolls_back_a_failed_git_directory_lookup_and_reports_a_failed_rollback(self):
        failing, hit = self._failing_git(("rev-parse", "--absolute-git-dir"), "timeout")
        with failing, self.assertRaises(sw.FailClosed) as refused:
            self._spawn(task_id="a3f9c1d2")
        self.assertTrue(hit)
        self.assertIn("spawn rolled back", str(refused.exception))
        self.assertFalse((self.wts / "a3f9c1d2").exists(), "no worktree is left")
        self.assertEqual(_git(self.repo, "for-each-ref", "refs/heads/sr/", env=self.env).stdout, "", "no branch")
        self.assertFalse(self.reg.exists() and "a3f9c1d2" in json.loads(self.reg.read_text())["workers"])

        real, hits = subprocess.run, []

        def fake(cmd, *a, **kw):
            if isinstance(cmd, list) and cmd[1:3] == ["rev-parse", "--absolute-git-dir"]:
                hits.append(cmd)
                raise subprocess.TimeoutExpired(cmd, 120)
            if isinstance(cmd, list) and cmd[1:4] == ["worktree", "remove", "--force"]:
                hits.append(cmd)
                return subprocess.CompletedProcess(cmd, 128, b"", b"fatal: simulated failure")
            return real(cmd, *a, **kw)
        with mock.patch.object(sw.subprocess, "run", fake), self.assertRaises(sw.FailClosed) as refused:
            self._spawn(task_id="b4e0d2e3")
        self.assertEqual(len(hits), 2)
        self.assertIn("NOT fully rolled back", str(refused.exception))
        self.assertIn(str(self.wts / "b4e0d2e3"), str(refused.exception))

    # S33 ---------------------------------------------------------------------
    # The check for an entry from before spawn recorded the git directory took every git directory whose name
    # began with the worktree's: a removed worker with a short task id could not be finished while another worker's
    # longer id shared its first characters. Only git's names for it count now (its directory's name, or that name
    # with a number added on a clash), and not one that is another registered worker's own.
    def test_s33_a_legacy_entry_is_not_blocked_by_another_workers_git_directory(self):
        short, swp = self._merged_worker("a3f9")
        longer, lwp = self._merged_worker("a3f9c1d2")
        numbered, nwp = self._merged_worker("a3f912")
        doc = json.loads(self.reg.read_text())
        for task_id in ("a3f9", "a3f9c1d2", "a3f912"):
            del doc["workers"][task_id]["gitdir"]
        self.reg.write_text(json.dumps(doc))
        _git(self.repo, "worktree", "remove", "--force", str(swp), env=self.env)  # removed outside cleanup
        done = sw.cleanup(self.repo, self.reg, "a3f9", confirm_removed=True, env=self.env)
        self.assertEqual((done["resumed"], done["branch_deleted"]), (True, True), done)
        self.assertFalse(self._registered("a3f9"))
        for other, wp in ((longer, lwp), (numbered, nwp)):
            self.assertTrue((wp / "HOLDSHORT_BRIEF.json").is_file(), "the other workers are not disturbed")
            self.assertTrue(self._branch(other))


    def _nothing_spawned(self, task_id: str):
        self.assertFalse((self.wts / task_id).exists(), "no worktree is left")
        self.assertEqual(_git(self.repo, "for-each-ref", f"refs/heads/sr/{task_id}/", env=self.env).stdout, "",
                         "no branch is left")
        self.assertFalse(self.reg.exists() and task_id in json.loads(self.reg.read_text())["workers"])

    # S34 ---------------------------------------------------------------------
    # spawn serialized the Brief, and the registry record with the shared plan's note, only after `git worktree add`,
    # catching OSError alone: a Brief holding a set (TypeError) left the worktree and branch with no registry entry.
    # Both are written as JSON before anything is created, and refused if they cannot be.
    def test_s34_a_brief_or_plan_that_is_not_json_is_refused_before_anything_is_created(self):
        for task_id, kw in (("a3f9c1d2", {"brief": {"objective": {"a set"}}}),
                            ("b4e0d2e3", {"shared": {"env_scope": "x", "note": {"a set"}}})):
            with self.subTest(arg=next(iter(kw))):
                with self.assertRaises(sw.Refused) as refused:
                    self._spawn(task_id=task_id, **kw)
                self.assertIn("JSON", str(refused.exception))
                self._nothing_spawned(task_id)

    # S35 ---------------------------------------------------------------------
    # `git worktree add` can fail after it created the worktree and branch (a post-checkout hook exiting 1 makes it
    # exit 1 with both in place); spawn raised its error and left them. What a failed add created (the path did not
    # exist and the branch was not taken before it) is rolled back, and anything left is reported.
    def test_s35_a_failed_worktree_add_that_created_state_is_rolled_back(self):
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        with self.assertRaises(sw.FailClosed) as refused:
            self._spawn(task_id="a3f9c1d2")
        self.assertIn("spawn rolled back", str(refused.exception))
        self._nothing_spawned("a3f9c1d2")

    # S36 ---------------------------------------------------------------------
    # The legacy rule excluded another worker's git directory by that worker's directory name. git names a worktree's
    # git directory after its directory with a number added on a clash, so a worker "a3f912" spawned while another
    # worktree's git directory had that name got "a3f9121": that name was not excluded, and a removed legacy worker
    # "a3f9" could not be finished. Another worker's git directory is now its verified one (recorded, or read from its
    # own git link); one that cannot be verified still blocks.
    def test_s36_a_legacy_entry_is_not_blocked_by_another_workers_numbered_git_directory(self):
        # A worktree made at a directory named "a3f912" and moved keeps the git directory "a3f912" (git keeps that name
        # on a move), so the worker "a3f912" spawned while it is there gets "a3f9121"; that worktree is then removed.
        # A real, valid git directory: newer git (2.56) prunes an empty stale one by itself on `worktree add`.
        stray = self.tmp / "stray" / "a3f912"
        _git(self.repo, "worktree", "add", "-q", "--detach", str(stray), "main", env=self.env)
        _git(self.repo, "worktree", "move", str(stray), str(self.tmp / "stray" / "elsewhere"), env=self.env)
        numbered, nwp = self._merged_worker("a3f912")
        _git(self.repo, "worktree", "remove", "--force", str(self.tmp / "stray" / "elsewhere"), env=self.env)
        gitdir = _git(nwp, "rev-parse", "--absolute-git-dir", env=self.env).stdout.strip()
        self.assertEqual(Path(gitdir).name, "a3f9121", "git numbered it on the clash")
        short, swp = self._merged_worker("a3f9")
        doc = json.loads(self.reg.read_text())
        for task_id in ("a3f9", "a3f912"):
            del doc["workers"][task_id]["gitdir"]
        self.reg.write_text(json.dumps(doc))
        _git(self.repo, "worktree", "remove", "--force", str(swp), env=self.env)
        done = sw.cleanup(self.repo, self.reg, "a3f9", confirm_removed=True, env=self.env)
        self.assertEqual((done["resumed"], done["branch_deleted"]), (True, True), done)
        self.assertTrue((nwp / "HOLDSHORT_BRIEF.json").is_file(), "the other worker is not disturbed")
        self.assertTrue(self._branch(numbered))


    # S37 ---------------------------------------------------------------------
    # spawn checked only that the profile was truthy, and never looked at the registry path until it saved: a set as
    # the profile raised TypeError at that save, and a registry path naming no file (the filesystem root) raised
    # ValueError there, both after the worktree and branch were created. Both are refused before anything is.
    def test_s37_a_bad_profile_or_registry_path_is_refused_before_anything_is_created(self):
        for task_id, kw in (("a3f9c1d2", {"profile": {"not", "a string"}}), ("b4e0d2e3", {"registry_path": Path("/")}),
                            ("c5f1e3a4", {"registry_path": self.tmp})):
            with self.subTest(arg=next(iter(kw))):
                with self.assertRaises(sw.Refused):
                    self._spawn(task_id=task_id, **kw)
                self._nothing_spawned(task_id)

    # S38 ---------------------------------------------------------------------
    # A relative worktree root was read against the caller's directory by Python (its existence check, the Brief's
    # write, the rollback's comparison) and against the repository by git (which runs there): from the repository's
    # parent, spawn checked one place and created the worktree in another. The root is made absolute once, against
    # the caller's directory, and both use it.
    def test_s38_a_relative_worktree_root_is_one_place_for_python_and_git(self):
        here = os.getcwd()
        os.chdir(self.tmp)
        try:
            rec = self._spawn(task_id="a3f9c1d2", wt_root=Path("relative-wts"))
        finally:
            os.chdir(here)
        self.assertEqual(Path(rec["path"]), self.tmp / "relative-wts" / "a3f9c1d2")
        self.assertTrue((self.tmp / "relative-wts" / "a3f9c1d2" / "HOLDSHORT_BRIEF.json").is_file())
        self.assertFalse((self.repo / "relative-wts").exists(), "nothing is created relative to the repository")

    # S39 ---------------------------------------------------------------------
    # For an old entry, another registered worker's path was taken to vouch for the git directory found there. A
    # stale record's path can hold another checkout: a legacy worker moved (detached) into a gone worker's path had its
    # git directory excluded on that worker's word, and --confirm-removed deleted its branch while it lived on. A
    # worker vouches only for the worktree git lists at its path, on its own branch, whose git link names that
    # git directory (and its recorded one, if any).
    def test_s39_another_workers_stale_path_does_not_vouch_for_a_git_directory(self):
        legacy, lwp = self._merged_worker("a3f9")
        gone, gwp = self._merged_worker("b4e0d2e3")
        doc = json.loads(self.reg.read_text())
        for task_id in ("a3f9", "b4e0d2e3"):
            del doc["workers"][task_id]["gitdir"]
        self.reg.write_text(json.dumps(doc))
        _git(self.repo, "worktree", "remove", "--force", str(gwp), env=self.env)  # the other worker's checkout gone
        _git(self.repo, "worktree", "move", str(lwp), str(gwp), env=self.env)  # the legacy one moved into its path
        _git(gwp, "checkout", "-q", "--detach", env=self.env)
        with self.assertRaises(sw.FailClosed) as refused:
            sw.cleanup(self.repo, self.reg, "a3f9", confirm_removed=True, env=self.env)
        self.assertIn("nothing removed", str(refused.exception))
        self.assertTrue(self._registered("a3f9"))
        self.assertTrue(self._branch(legacy), "the moved worker's branch is kept")
        self.assertTrue((gwp / "HOLDSHORT_BRIEF.json").is_file())


    # S40 ---------------------------------------------------------------------
    # save_registry wrote <registry>.tmp and then replaced the registry with it; a replace that failed left the
    # temporary document behind while spawn said "spawn rolled back". The temporary file is the write's own (a unique
    # name beside the registry), removed when the replace fails, and anything left is reported.
    def test_s40_a_failed_registry_replace_leaves_no_temporary_file(self):
        self._spawn(task_id="a3f9c1d2")
        before = self.reg.read_bytes()
        real_replace = os.replace

        def failing(src, dst, *a, **kw):
            if os.fspath(dst) == str(self.reg):
                raise OSError(28, "No space left on device")
            return real_replace(src, dst, *a, **kw)
        with mock.patch.object(sw.os, "replace", failing), self.assertRaises(sw.FailClosed) as refused:
            self._spawn(task_id="b4e0d2e3")
        self.assertIn("spawn rolled back", str(refused.exception))
        self._nothing_spawned("b4e0d2e3")
        self.assertEqual(self.reg.read_bytes(), before, "the registry is as it was")
        self.assertEqual(sorted(p.name for p in self.reg.parent.iterdir() if p.name.startswith(self.reg.name)),
                         [self.reg.name], "no temporary registry document is left")
        # A temporary file that cannot be removed is reported: the rollback is then not complete.
        real_unlink = os.unlink

        def stuck(path, *a, **kw):
            if os.fspath(path).startswith(str(self.reg) + "."):
                raise PermissionError(13, "Permission denied", os.fspath(path))
            return real_unlink(path, *a, **kw)
        with mock.patch.object(sw.os, "replace", failing), mock.patch.object(sw.os, "unlink", stuck), \
                self.assertRaises(sw.FailClosed) as refused:
            self._spawn(task_id="c5f1e3a4")
        self.assertIn("NOT fully rolled back", str(refused.exception))
        left = [p for p in self.reg.parent.iterdir() if p.name.startswith(self.reg.name + ".")]
        self.assertEqual(len(left), 1)
        self.assertIn(f"the temporary registry file {left[0]} is still there", str(refused.exception))
        self._nothing_spawned("c5f1e3a4")
        self.assertEqual(self.reg.read_bytes(), before, "the registry is as it was")
        left[0].unlink()
        # The registry keeps its permissions across writes; a new one gets a plain file's (0o666 less the umask).
        if os.name == "posix":
            os.chmod(self.reg, 0o640)
            self._spawn(task_id="d6a2f4b5")
            self.assertEqual(stat.S_IMODE(os.stat(self.reg).st_mode), 0o640)
            fresh = self.reg.with_name("fresh.json")
            umask = os.umask(0o027)
            try:
                sw.save_registry(fresh, {"workers": {}})
            finally:
                os.umask(umask)
            self.assertEqual(stat.S_IMODE(os.stat(fresh).st_mode), 0o640)

    # S41 ---------------------------------------------------------------------
    # With GIT_TRACE=1 exported, git writes each command to stderr, its arguments as raw bytes. The tests read that
    # stderr as text with strict errors, so S12 and S13 raised UnicodeDecodeError in an ASCII locale, and S11, which
    # took that error for a platform that cannot hold the name, was skipped in every locale.
    def test_s41_cleanup_reads_a_merged_branch_whose_name_is_not_utf8_under_git_trace(self):
        self.env = dict(self.env, GIT_TRACE="1")
        self.test_s11_cleanup_reads_a_merged_branch_whose_name_is_not_utf8()
        self.assertIn(b"trace: ", _git(self.repo, "rev-parse", "HEAD", env=self.env).stderr, "git's trace was on")

    # S42 ---------------------------------------------------------------------
    # S11 took every failure of `git branch <name>` for a platform that cannot hold the name, so one with another cause
    # (here a branch of that name already there, which git refuses whatever its ref storage: files or reftable) skipped
    # the test instead of failing it.
    def test_s42_s11_skips_only_where_the_name_cannot_be_held(self):
        s11 = self.test_s11_cleanup_reads_a_merged_branch_whose_name_is_not_utf8
        refused = AssertionError(f"git branch failed: fatal: cannot lock ref: {os.strerror(errno.EILSEQ)}")
        git = mock.Mock(side_effect=refused)
        with self.subTest("the name cannot be held"), mock.patch.dict(globals(), {"_git": git}):
            with self.assertRaisesRegex(unittest.SkipTest, "cannot (hold|name) a ref"):
                s11()
        self._branch_not_utf8()  # skips here only where the platform cannot hold the name, so S11 itself skips too
        with self.subTest("another failure"), self.assertRaisesRegex(AssertionError, "already exists"):
            try:
                s11()
            except unittest.SkipTest as e:
                raise RuntimeError(f"S11 was skipped: {e}") from e

    # S43 ---------------------------------------------------------------------
    # spawn read the registry, ran git and wrote the registry back with nothing to keep another process out: four at
    # once all exited 0 and one record survived, two workers got one port, and the rollback of a spawn that lost a
    # race for one id removed the winner's worktree by force.
    def _spawn_at_once(self, *extra: list) -> list:
        """One spawn process for each list of extra arguments, all running at once: [(exit code, stdout, stderr)]."""
        brief = self.tmp / "brief.json"
        brief.write_text(json.dumps(BRIEF), encoding="utf-8")
        running = [subprocess.Popen(
            [sys.executable, str(TOOL), "spawn", "--repo", str(self.repo), "--wt-root", str(self.wts), "--slug", "w",
             "--brief", str(brief), "--profile", "p", *args], env=self.env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE) for args in extra]
        out = [p.communicate(timeout=300) for p in running]
        return [(p.returncode, *streams) for p, streams in zip(running, out)]

    def _assert_registered_as_reported(self, done: list, registries: list) -> dict:
        """Every spawn that exited 0 is in its registry, with its worktree, Brief and branch, and nothing else is."""
        won = [json.loads(out) for code, out, _ in done if code == 0]
        workers = {}
        for reg in {str(r): r for r in registries}.values():
            workers.update(sw.load_registry(reg)["workers"])
        self.assertEqual(sorted(workers), sorted(rec["task_id"] for rec in won), done)
        for rec in won:
            self.assertTrue((Path(rec["path"]) / "HOLDSHORT_BRIEF.json").is_file(), rec)
            self.assertTrue(sw._branch_tip(self.repo, rec["branch"], self.env), rec)
        made = sorted(p.name for p in self.wts.iterdir()) if self.wts.is_dir() else []
        self.assertEqual(made, sorted(workers))
        return workers

    def test_s43_parallel_spawns_keep_every_record_one_port_and_the_winners_worktree(self):
        with self.subTest("distinct ids, one registry"):
            done = self._spawn_at_once(*[["--registry", str(self.reg)]] * 6)
            self.assertEqual([code for code, _, _ in done], [0] * 6, done)
            self.assertEqual(len(self._assert_registered_as_reported(done, [self.reg])), 6)
        with self.subTest("one port"):
            self.wts, reg = self.tmp / "wts-port", self.tmp / "port.json"
            done = self._spawn_at_once(*[["--registry", str(reg), "--shared-plan", '{"ports": [8080]}']] * 4)
            self.assertEqual(sorted(code for code, _, _ in done), [0, 1, 1, 1], done)
            self._assert_registered_as_reported(done, [reg])
        for n in range(3):
            for name, regs in (("one registry", [self.tmp / f"id{n}.json"] * 4),
                               ("a registry each", [self.tmp / f"id{n}-{k}.json" for k in range(4)])):
                with self.subTest(f"one task id, {name}", round=n):
                    self.wts = self.tmp / f"wts-{n}-{len(set(regs))}"
                    task_id = f"a3f9{n}{len(set(regs))}"
                    done = self._spawn_at_once(*[["--registry", str(r), "--task-id", task_id] for r in regs])
                    self.assertEqual(sorted(code for code, _, _ in done), [0, 1, 1, 1], done)
                    self._assert_registered_as_reported(done, regs)

    def test_s43_a_cleanup_beside_spawns_loses_no_record(self):
        self._spawn(task_id="a3f9c1d2")
        clean = subprocess.Popen([sys.executable, str(TOOL), "cleanup", "--repo", str(self.repo), "--registry",
                                  str(self.reg), "--task-id", "a3f9c1d2"], env=self.env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        done = self._spawn_at_once(*[["--registry", str(self.reg)]] * 3)
        out = clean.communicate(timeout=300)
        self.assertEqual(clean.returncode, 0, out)
        self.assertEqual([code for code, _, _ in done], [0] * 3, done)
        self._assert_registered_as_reported(done, [self.reg])

    # S44 ---------------------------------------------------------------------
    def test_s44_a_held_lock_fails_closed_and_a_killed_holders_lock_is_free(self):
        self._spawn(task_id="a3f9c1d2")
        before = self.reg.read_bytes()
        lock = self.reg.with_name(f".{self.reg.name}.lock")
        self.assertTrue(lock.is_file())
        hold = ("import importlib.util, pathlib, sys, time\n"
                "s = importlib.util.spec_from_file_location('sw', sys.argv[1])\n"
                "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                "with m._exclusive(pathlib.Path(sys.argv[2]), 'it'):\n"
                "    print('held', flush=True); time.sleep(300)\n")
        for held in (lock, self.repo / ".git" / "holdshort-workers.lock"):
            with self.subTest(lock=held.name):
                holder = subprocess.Popen([sys.executable, "-c", hold, str(TOOL), str(held)], stdout=subprocess.PIPE)
                try:
                    self.assertEqual(holder.stdout.readline().strip(), b"held")
                    with mock.patch.object(sw, "LOCK_WAIT_S", 0.3):
                        with self.assertRaises(sw.FailClosed) as refused:
                            self._spawn(task_id="b4e0d2e3")
                        self.assertIn("still locked", str(refused.exception))
                        with self.assertRaises(sw.FailClosed):
                            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
                    self._nothing_spawned("b4e0d2e3")
                    self.assertEqual(self.reg.read_bytes(), before)
                finally:
                    holder.kill()
                    holder.wait()
                    holder.stdout.close()
        began = time.monotonic()
        self._spawn(task_id="b4e0d2e3")
        self.assertLess(time.monotonic() - began, 60)

    # S47 ---------------------------------------------------------------------
    # The lock was made with its maker's umask: in a repository shared with a group, no second user could spawn.
    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_s47_a_lock_in_a_shared_directory_is_open_to_those_who_share_it(self):
        umask = os.umask(0o022)
        try:
            for mode, want in ((0o2775, 0o664), (0o755, 0o644), (0o1777, 0o666)):
                with self.subTest(directory=oct(mode)):
                    folder = self.tmp / f"d{mode:o}"
                    folder.mkdir()
                    folder.chmod(mode)
                    with sw._exclusive(folder / "lock", "it"):
                        pass
                    self.assertEqual(stat.S_IMODE(os.stat(folder / "lock").st_mode), want)
        finally:
            os.umask(umask)
        real = os.open

        def read_only(path, flags, *a, **kw):  # as root's lock is to the repository's owner
            if flags & os.O_RDWR and not flags & os.O_CREAT:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, flags, *a, **kw)
        lock = self.tmp / "d755" / "lock"
        with mock.patch.object(sw.os, "open", read_only), mock.patch.object(sw, "LOCK_WAIT_S", 0.2), \
                sw._exclusive(lock, "it"), self.assertRaises(sw.FailClosed):
            with sw._exclusive(lock, "it"):
                pass
        # A FIFO opened to read waits for a writer, past any LOCK_WAIT_S: refused at once, in a process of its own.
        fifo = self.tmp / "d755" / "fifo"
        os.mkfifo(fifo)
        code = ("import importlib.util, os, pathlib, sys\n"
                "s = importlib.util.spec_from_file_location('sw', sys.argv[1])\n"
                "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                "real = os.open\n"
                "def ro(p, f, *a):\n"
                "    if f & os.O_RDWR and not f & os.O_CREAT: raise PermissionError(13, 'no', str(p))\n"
                "    return real(p, f, *a)\n"
                "if sys.argv[3] == 'ro': os.open = ro\n"
                "try:\n"
                "    with m._exclusive(pathlib.Path(sys.argv[2]), 'it'): pass\n"
                "except m.FailClosed as e: print(e)\n")
        for way in ("ro", "rw"):
            done = subprocess.run([sys.executable, "-c", code, str(TOOL), str(fifo), way], capture_output=True,
                                  text=True, encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                  timeout=30)
            self.assertIn("not a regular file", done.stdout, done.stderr)

    # S45 ---------------------------------------------------------------------
    def test_s45_a_registry_given_through_a_symlink_is_the_file_it_names(self):
        self._spawn(task_id="a3f9c1d2")
        link = self.tmp / "elsewhere" / "link.json"
        link.parent.mkdir()
        try:
            link.symlink_to(self.reg)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"this platform makes no symlink here ({e!r})")
        self._spawn(task_id="b4e0d2e3", registry_path=link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(sorted(json.loads(self.reg.read_text())["workers"]), ["a3f9c1d2", "b4e0d2e3"])
        sw.cleanup(self.repo, link, "a3f9c1d2", env=self.env)
        self.assertEqual(sorted(json.loads(self.reg.read_text())["workers"]), ["b4e0d2e3"])
        # link/.. is the parent of what the link names, not the link's own: another registry, and another root.
        deep, near = self.tmp / "far" / "deep", self.tmp / "near"
        deep.mkdir(parents=True)
        near.mkdir()
        (near / "link").symlink_to(deep, target_is_directory=True)
        rec = self._spawn(task_id="c5f1e3f4", registry_path=near / "link" / ".." / "r.json",
                          wt_root=near / "link" / ".." / "wts")
        if os.name != "nt":  # Windows itself folds link\\.. first
            self.assertTrue((self.tmp / "far" / "r.json").is_file())
            self.assertTrue(os.path.samefile(Path(rec["path"]).parent, self.tmp / "far" / "wts"))

    # S46 ---------------------------------------------------------------------
    def test_s46_the_record_names_the_commit_the_branch_was_cut_from(self):
        start = _git(self.repo, "rev-parse", "refs/heads/main", env=self.env).stdout.strip()
        rec = self._spawn(task_id="a3f9c1d2")
        _git(self.repo, "commit", "--allow-empty", "-qm", "main moves on", env=self.env)
        self.assertEqual(rec["base_commit"], start)
        self.assertEqual(json.loads(self.reg.read_text())["workers"]["a3f9c1d2"]["base_commit"], start)

    # S48 ---------------------------------------------------------------------
    # An interrupted spawn left a worktree and a branch no registry named: cleanup refused them, and so did a spawn of the
    # same id. The worker is registered first now, so cleanup takes what an interruption leaves, wherever it falls.
    def test_s48_an_interrupted_spawn_leaves_a_registered_worker_that_cleanup_removes(self):
        real = sw._git
        for task_id, at, after in (("a3f9c1d2", ("worktree", "add"), False), ("b4e0d2e3", ("worktree", "add"), True),
                                   ("c5f1e3a4", ("rev-parse", "--absolute-git-dir"), False)):
            def interrupted(cwd, *args, env=None):
                if args[:2] == at:
                    if after:
                        real(cwd, *args, env=env)
                    raise KeyboardInterrupt
                return real(cwd, *args, env=env)
            with self.subTest(at=at, after=after):
                with mock.patch.object(sw, "_git", interrupted), self.assertRaises(KeyboardInterrupt):
                    self._spawn(task_id=task_id)
                self.assertTrue(self._registered(task_id))
                there = (self.wts / task_id).exists()
                self.assertEqual(there, after or at[0] == "rev-parse")
                sw.cleanup(self.repo, self.reg, task_id, confirm_removed=not there, env=self.env)
                self._nothing_spawned(task_id)
                self._spawn(task_id=task_id)

    # S49 ---------------------------------------------------------------------
    def test_s49_a_rollback_that_cannot_take_the_entry_out_says_so(self):
        real_save, saves = sw.save_registry, []

        def first_only(path, doc):
            saves.append(path)
            if len(saves) > 1:
                raise OSError("disk full")
            real_save(path, doc)
        with mock.patch.object(sw, "save_registry", first_only), self.assertRaises(sw.FailClosed) as refused:
            self._spawn(task_id="a3f9c1d2")
        self.assertIn("NOT fully rolled back (the registry still holds a3f9c1d2 (disk full))", str(refused.exception))
        self.assertFalse((self.wts / "a3f9c1d2").exists())

    # S50 ---------------------------------------------------------------------
    # Break test of #353: registry A's spawn was killed before git ran, registry B spawned the same id in the same place, and
    # A's cleanup removed B's worktree and branch, the Brief being the same.
    def test_s50_an_interrupted_entry_does_not_remove_another_registrys_worker(self):
        real, other = sw._git, self.reg.with_name("other.json")

        def interrupted(cwd, *args, env=None):
            if args[:2] == ("worktree", "add"):
                raise KeyboardInterrupt
            return real(cwd, *args, env=env)
        with mock.patch.object(sw, "_git", interrupted), self.assertRaises(KeyboardInterrupt):
            self._spawn(task_id="a3f9c1d2")
        ours, self.reg = self.reg, other
        self._spawn(task_id="a3f9c1d2")
        with self.assertRaisesRegex(sw.FailClosed, "another registry has spawned a worker there") as refused:
            sw.cleanup(self.repo, ours, "a3f9c1d2", env=self.env)
        # how to tell the two cases: the other registry's entry names this git directory
        gitdir = json.loads(other.read_text())["workers"]["a3f9c1d2"]["gitdir"]
        self.assertIn(f"the one whose entry names {gitdir} has the worker", str(refused.exception))
        self.assertTrue((self.wts / "a3f9c1d2" / sw.BRIEF_FILENAME).is_file())
        sw.cleanup(self.repo, other, "a3f9c1d2", env=self.env)      # as it says
        sw.cleanup(self.repo, ours, "a3f9c1d2", confirm_removed=True, env=self.env)
        self.assertEqual(json.loads(ours.read_text())["workers"], {})

    def test_s50_a_brief_put_there_by_hand_is_named_with_the_way_out(self):
        real = sw._git

        def interrupted(cwd, *args, env=None):
            if args[:2] == ("rev-parse", "--absolute-git-dir"):
                raise KeyboardInterrupt
            return real(cwd, *args, env=env)
        with mock.patch.object(sw, "_git", interrupted), self.assertRaises(KeyboardInterrupt):
            self._spawn(task_id="a3f9c1d2")
        brief = self.wts / "a3f9c1d2" / sw.BRIEF_FILENAME
        brief.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(sw.FailClosed, f"by hand — then remove {sw.BRIEF_FILENAME} and run cleanup again"):
            sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        brief.unlink()      # as it says
        sw.cleanup(self.repo, self.reg, "a3f9c1d2", env=self.env)
        self._nothing_spawned("a3f9c1d2")

    def test_s50_an_older_entry_interrupted_after_its_brief_is_cleaned_up_as_before(self):
        # Codex on 8f6fb3bd: 6f24b654 wrote the Brief first and the git directory at the end, so such an entry has none,
        # and the Brief is its own; the refusal was for good, and named a registry that is not there.
        for task_id, finished in (("a3f9c1d2", False), ("b4e0d2e3", True)):
            with self.subTest(finished=finished):
                self._spawn(task_id=task_id)
                doc = json.loads(self.reg.read_text())
                del doc["workers"][task_id]["worktree_gitdir"]
                if not finished:
                    doc["workers"][task_id].update(gitdir="", base_commit="")
                self.reg.write_text(json.dumps(doc))
                self.assertTrue((self.wts / task_id / sw.BRIEF_FILENAME).is_file())
                sw.cleanup(self.repo, self.reg, task_id, env=self.env)
                self._nothing_spawned(task_id)

    def test_s50_an_entry_is_unfinished_until_the_end_and_owns_its_worktree_before_its_brief(self):
        """Codex on b63e73ab: `gitdir` was filled in before the Brief, and the launch guard of 6f24b654 takes that for a
        finished spawn."""
        real = sw.save_registry
        for task_id, last in (("a3f9c1d2", 2), ("b4e0d2e3", 3)):    # killed before the Brief, and after it
            saves = []

            def killed(path, doc):
                saves.append(path)
                if len(saves) == 3:
                    raise KeyboardInterrupt
                real(path, doc)
                if len(saves) == last:
                    raise KeyboardInterrupt
            with self.subTest(last=last):
                with mock.patch.object(sw, "save_registry", killed), self.assertRaises(KeyboardInterrupt):
                    self._spawn(task_id=task_id)
                doc = json.loads(self.reg.read_text())
                rec = doc["workers"][task_id]
                self.assertEqual((rec["gitdir"], rec["base_commit"]), ("", ""))
                self.assertEqual((self.wts / task_id / sw.BRIEF_FILENAME).is_file(), last == 3)
                own = rec["worktree_gitdir"]
                self.assertTrue(Path(own).is_dir())
                rec["worktree_gitdir"] = own + "1"
                real(self.reg, doc)
                with self.assertRaisesRegex(sw.FailClosed, "is not the one spawned there"):
                    sw.cleanup(self.repo, self.reg, task_id, env=self.env)
                rec["worktree_gitdir"] = own
                real(self.reg, doc)
                sw.cleanup(self.repo, self.reg, task_id, env=self.env)
                self._nothing_spawned(task_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
