#!/usr/bin/env python3
"""Tests for tools/task_ids.py — the task-id semantics the companions imply.

  T1. format: `a3f9` valid; uppercase / non-hex / too-short / too-long refused
  T2. minting uses secrets entropy, default 8 hex chars, even-length 4..16 enforced
  T3. derivation: branch `sr/<id>/<slug>`, slug sanitization, invalid id refused
  T4. uniqueness: ensure_unique avoids the taken set; exhausts fail-closed
  T5. collect_taken sees live worktrees and sr/<id>/ branches in a temp repo
  T6. CLI: --validate / --branch / --mint contracts
  T7. collect_taken reads a worktree path and a branch whose bytes are not UTF-8 (any locale)
  T8. collect_taken and --mint read a non-ASCII path and branch in an ASCII locale (a C-locale child)
  T9. collect_taken reads a worktree path that holds a line separator (CR, U+2028)
  T10. collect_taken reads a branch checked out in another worktree (git marks it "+ ")
  T11. collect_taken reads every sr/<id>/ branch whatever the repository's color, column and sort settings
  T12. unambiguous_revision refuses special revision names (HEAD, ORIG_HEAD, the worktree forms), a name git reads
       from a file in its own directory, and a name that names nothing; an ordinary ref or commit id still resolves
  T13. revision_commit peels an annotated tag to its commit and refuses a name whose object is not a commit
  T14. T7 holds with git's trace (GIT_TRACE=1) on stderr
Run as part of the regression gate (tools/run_regression.py).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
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
TOOL = REPO / "tools" / "task_ids.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ti = _load("tids", TOOL)


def _isolated_env(tmp: Path) -> dict:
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


# The names the OS hands back for these bytes: the real characters where the filesystem encoding holds them,
# surrogate escapes where it does not. b"r\xe9po" is a Latin-1 e-acute, which is not UTF-8, so no locale
# decodes it strictly; "répo" is UTF-8, which an ASCII locale cannot decode strictly.
NOT_UTF8 = b"r\xe9po"
NON_ASCII_UTF8 = "r\u00e9po".encode("utf-8")
# An ASCII locale with Python's UTF-8 fallbacks off, for a child process.
C_LOCALE = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
# A repository's own display settings for `git branch`, all valid config: color escapes around each name, several
# names to a line, reverse order. `always` applies when git writes to a pipe.
DISPLAY_CONFIG = (("color.branch", "always"), ("color.ui", "always"), ("column.ui", "always"),
                  ("branch.sort", "-refname"))


def _named(parent: Path, raw: bytes) -> Path:
    """parent / the OS name for `raw`, created; a skip where the filesystem cannot hold that name (APFS refuses
    bytes that are not UTF-8, and Windows' filesystem encoding cannot name them)."""
    try:
        path = parent / os.fsdecode(raw)
        path.mkdir()
    except (UnicodeError, OSError) as e:
        raise unittest.SkipTest(f"this platform cannot name a directory {raw!r} ({e!r})")
    return path


def _c_locale(env: dict) -> dict:
    env = dict(env, **C_LOCALE)
    env.pop("PYTHONIOENCODING", None)
    return env


def _repo_with_live_ids(parent: Path, env: dict, branch: bytes) -> Path:
    """A repo at parent/main with worktree .sr-worktrees/a3f9 and the extra branch `branch` (task id b4e0)."""
    repo = parent / "main"
    _git(parent, "init", "-q", "-b", "main", str(repo), env=env)
    _git(repo, "config", "user.email", "t@t", env=env)
    _git(repo, "config", "user.name", "t", env=env)
    (repo / "f.txt").write_text("x")
    _git(repo, "add", ".", env=env)
    _git(repo, "commit", "-qm", "init", env=env)
    _git(repo, "worktree", "add", "-b", "sr/a3f9/auth-refactor",
         str(parent / ".sr-worktrees" / "a3f9"), env=env)
    _git(repo, "branch", os.fsdecode(branch), env=env)
    return repo


class TaskIds(unittest.TestCase):

    # T1 ----------------------------------------------------------------------
    def test_t1_format(self):
        self.assertTrue(ti.valid("a3f9"), "the companions' example must validate")
        for bad in ("A3F9", "a3f9!", "a3", "xyz", "", "a" * 3, "b" * 17, "sr/a3f9/x", "a3f9 ",
                    "a3f9\n", "\na3f9"):  # "$" matched before a final newline, and the branch name held it
            self.assertFalse(ti.valid(bad), f"{bad!r} must be refused")

    # T2 ----------------------------------------------------------------------
    def test_t2_mint_defaults_and_bounds(self):
        seen = {ti.mint() for _ in range(50)}
        self.assertGreater(len(seen), 40, "mints must vary (secrets entropy)")
        for m in seen:
            self.assertTrue(re.fullmatch(r"[0-9a-f]{8}", m), m)
        self.assertTrue(re.fullmatch(r"[0-9a-f]{4}", ti.mint(4)))
        self.assertTrue(re.fullmatch(r"[0-9a-f]{16}", ti.mint(16)))
        for bad in (2, 3, 5, 17, 18):
            with self.assertRaises(ValueError):
                ti.mint(bad)

    # T3 ----------------------------------------------------------------------
    def test_t3_derivation(self):
        self.assertEqual(ti.branch_for("a3f9", "Auth Refactor!!"), "sr/a3f9/auth-refactor")
        self.assertEqual(ti.branch_for("a3f9", "caching-layer"), "sr/a3f9/caching-layer")
        with self.assertRaises(ValueError):
            ti.branch_for("NOTHEX!!", "x")
        main = Path("/repo/main")
        self.assertEqual(ti.worktree_path_outside(main, "a3f9"),
                         Path("/repo/.sr-worktrees/a3f9"))

    # T4 ----------------------------------------------------------------------
    def test_t4_uniqueness_and_fail_closed(self):
        got = ti.ensure_unique({"a3f9"}, 4)
        self.assertNotEqual(got, "a3f9")
        self.assertTrue(ti.valid(got))
        # Exhaustion is infeasible to enumerate (65k 4-hex ids), so force it by
        # monkey-minting a constant already in the taken set: every retry
        # collides and the scope fails closed instead of reusing the id.
        orig = ti.mint
        ti.mint = lambda n=8: "a3f9"  # noqa: E731 — deterministic-collision fixture
        try:
            with self.assertRaises(ti.ScopeUnreachable):
                ti.ensure_unique({"a3f9"}, 4, retries=3)
        finally:
            ti.mint = orig

    # T5 ----------------------------------------------------------------------
    def test_t5_collect_taken_sees_live_state(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            repo = tmp / "repo"
            _git(tmp, "init", "-q", "-b", "main", str(repo), env=env)
            _git(repo, "config", "user.email", "t@t", env=env)
            _git(repo, "config", "user.name", "t", env=env)
            (repo / "f.txt").write_text("x")
            _git(repo, "add", ".", env=env)
            _git(repo, "commit", "-qm", "init", env=env)
            _git(repo, "worktree", "add", "-b", "sr/a3f9/auth-refactor",
                 str(tmp / ".sr-worktrees" / "a3f9"), env=env)
            taken = ti.collect_taken(repo, {"99aa"}, {"77bb"})
            self.assertIn("a3f9", taken)
            self.assertIn("99aa", taken)
            self.assertIn("77bb", taken)

    # T6 ----------------------------------------------------------------------
    def test_t6_cli_contracts(self):
        v = subprocess.run([sys.executable, str(TOOL), "--validate", "a3f9"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(v.returncode, 0)
        self.assertIn("valid", v.stdout)
        v2 = subprocess.run([sys.executable, str(TOOL), "--validate", "ZZZ"],
                            capture_output=True, text=True, timeout=60)
        self.assertEqual(v2.returncode, 1)
        b = subprocess.run([sys.executable, str(TOOL), "--branch", "a3f9", "Auth Refactor!!"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(b.stdout.strip(), "sr/a3f9/auth-refactor")

    # T7 ----------------------------------------------------------------------
    # git writes paths and ref names as raw bytes. collect_taken decoded them with the locale codec and strict
    # errors, so a worktree path or branch whose bytes are not UTF-8 raised UnicodeDecodeError in every locale:
    # the uniqueness scope of a legitimate repository read as broken (spawn_worker and host_dry_run crashed,
    # --mint failed closed). These bytes fail in any locale.
    def test_t7_collect_taken_reads_a_path_and_branch_that_are_not_utf8(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            repo = _repo_with_live_ids(_named(tmp, NOT_UTF8), env, b"sr/b4e0/caf\xe9")
            taken = ti.collect_taken(repo, set(), set())
            self.assertTrue({"a3f9", "b4e0"} <= taken, taken)

    # T8 ----------------------------------------------------------------------
    # The same scope under an ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0), where an
    # ordinary UTF-8 name such as "répo" or "café" is not ASCII: the child process runs in that locale whatever
    # this one is, and its macOS filesystem can hold these names.
    def test_t8_collect_taken_and_mint_read_non_ascii_names_in_an_ascii_locale(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            repo = _repo_with_live_ids(_named(tmp, NON_ASCII_UTF8), env, "sr/b4e0/caf\u00e9".encode("utf-8"))
            child = ("import importlib.util, json, sys; from pathlib import Path; "
                     "spec = importlib.util.spec_from_file_location('tids_c', sys.argv[1]); "
                     "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
                     "print(json.dumps(sorted(m.collect_taken(Path(sys.argv[2]), set(), set()))))")
            r = subprocess.run([sys.executable, "-c", child, str(TOOL), str(repo)],
                               capture_output=True, timeout=60, env=_c_locale(env))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue({"a3f9", "b4e0"} <= set(json.loads(r.stdout)), r.stdout)
            mint = subprocess.run([sys.executable, str(TOOL), "--mint", "--repo", str(repo)],
                                  capture_output=True, timeout=60, env=_c_locale(env))
            self.assertEqual(mint.returncode, 0, mint.stdout + mint.stderr)
            self.assertTrue(ti.valid(mint.stdout.decode("ascii").strip()), mint.stdout)

    # T9 ----------------------------------------------------------------------
    # `worktree list` was read in text mode, which turns a "\r" in a path into "\n", and split with
    # str.splitlines(), which also splits at "\u2028" (and "\x85", "\x0b", ...): the entry of a worktree under a
    # directory whose name holds one of these was split mid-path, so its id was not seen as taken (here a detached
    # worktree, which no branch names) and could be minted again.
    def test_t9_collect_taken_reads_a_worktree_path_that_holds_a_line_separator(self):
        for raw in (b"line\rsep", "line\u2028sep".encode("utf-8")):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                env = _isolated_env(tmp)
                parent = _named(tmp, raw)
                repo = _repo_with_live_ids(parent, env, b"sr/b4e0/work")
                _git(repo, "worktree", "add", "--detach", str(parent / ".sr-worktrees" / "c5d1"), env=env)
                self.assertIn("c5d1", ti.collect_taken(repo, set(), set()))

    # T10 ---------------------------------------------------------------------
    # `git branch` marks a branch checked out in another worktree with "+ ", and the branch list was read with
    # line.strip().lstrip("* "), which kept the "+": such a branch (every live worker's) never read as sr/<id>/...,
    # so its id counted as taken only when a worktree directory happened to be named by it.
    def test_t10_collect_taken_reads_a_branch_checked_out_in_another_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            repo = _repo_with_live_ids(tmp, env, b"sr/b4e0/work")
            _git(repo, "worktree", "add", "-b", "sr/c5d1/work", str(tmp / "elsewhere"), env=env)
            self.assertIn("c5d1", ti.collect_taken(repo, set(), set()))

    # T11 ---------------------------------------------------------------------
    # collect_taken parsed `git branch --list`, which is human output: with a repository's color.branch or color.ui
    # set to always, each name came wrapped in color escapes, and with column.ui=always several names shared a line.
    # A branch checked out in another worktree then read as "\x1b[36msr/...", and names after the first on a line
    # were lost, so those ids were not seen as taken. The scope is read with for-each-ref's full ref names, a fixed
    # format no config changes.
    def test_t11_collect_taken_reads_branches_whatever_the_display_config(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            repo = _repo_with_live_ids(tmp, env, b"sr/b4e0/work")
            _git(repo, "worktree", "add", "-b", "sr/c5d1/work", str(tmp / "elsewhere"), env=env)
            _git(repo, "branch", "sr/d6e2/work", env=env)
            for key, value in DISPLAY_CONFIG:
                _git(repo, "config", key, value, env=env)
            taken = ti.collect_taken(repo, set(), set())
            self.assertTrue({"a3f9", "b4e0", "c5d1", "d6e2"} <= taken, taken)


    def _two_commits(self, tmp: Path, env: dict):
        """A repo at tmp/repo with two commits, main at the second; (repo, first, second, run)."""
        repo = tmp / "repo"
        _git(tmp, "init", "-q", "-b", "main", str(repo), env=env)
        _git(repo, "config", "user.email", "t@t", env=env)
        _git(repo, "config", "user.name", "t", env=env)
        _git(repo, "commit", "-q", "--allow-empty", "-m", "first", env=env)
        first = _git(repo, "rev-parse", "HEAD", env=env).stdout.strip()
        _git(repo, "commit", "-q", "--allow-empty", "-m", "second", env=env)
        second = _git(repo, "rev-parse", "HEAD", env=env).stdout.strip()

        def run(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, timeout=60)
        return repo, first, second, run

    # T12 ---------------------------------------------------------------------
    # unambiguous_revision listed only the refs/ readings of a name and handed git back a name it found none for:
    # git reads a name first as a file of that name in its own directory (gitrevisions(7)), so HEAD and the
    # pseudo-refs passed through, and a file .git/main at another commit stood in for the branch main while the guard
    # reported the one reading refs/heads/main. Special revision names are refused, even when a ref of that name
    # exists; so is a name git itself reads otherwise than as the one reading found, and a name that names nothing.
    def test_t12_special_and_unfound_revision_names_are_refused(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            repo, first, second, run = self._two_commits(tmp, env)
            _git(repo, "update-ref", "ORIG_HEAD", first, env=env)
            _git(repo, "worktree", "add", "-q", "--detach", str(tmp / "wt"), first, env=env)
            _git(repo, "update-ref", "refs/tags/HEAD", second, env=env)  # the same commit as HEAD: still refused
            for name in ("HEAD", "ORIG_HEAD", "FETCH_HEAD", "main-worktree/HEAD", "worktrees/wt/HEAD"):
                with self.subTest(name=name):
                    with self.assertRaises(ValueError) as refused:
                        ti.unambiguous_revision(name, run)
                    self.assertIn(f"{name!r} is a special revision name", str(refused.exception))
            with self.assertRaises(ValueError) as refused:
                ti.unambiguous_revision("nosuch", run)
            self.assertIn("'nosuch' names no ref or commit", str(refused.exception))
            git_dir = repo / ".git"
            (git_dir / "main").write_text(first + "\n")
            (git_dir / "loose").write_text(first + "\n")
            self.assertEqual(_git(repo, "rev-parse", "main", env=env).stdout.strip(), first, "git reads the file")
            with self.assertRaises(ValueError) as refused:
                ti.unambiguous_revision("main", run)
            self.assertIn("'main' is ambiguous (a file in the git directory, refs/heads/main)", str(refused.exception))
            with self.assertRaises(ValueError) as refused:
                ti.unambiguous_revision("loose", run)
            self.assertIn("'loose' names a file in the git directory, not a ref", str(refused.exception))
            (git_dir / "main").unlink()
            self.assertEqual(ti.unambiguous_revision("main", run), "refs/heads/main")
            self.assertEqual(ti.unambiguous_revision("refs/heads/main", run), "refs/heads/main")
            self.assertEqual(ti.unambiguous_revision(first[:12], run), first)

    # T13 ---------------------------------------------------------------------
    # A caller ran `rev-parse --verify` on the reading, which for an annotated tag is the tag object, not its commit:
    # a release tag at the base never equalled the merge-base. revision_commit resolves the one reading to its
    # commit once, peeling tags, and refuses a name whose object is no commit.
    def test_t13_revision_commit_peels_an_annotated_tag_and_refuses_a_non_commit(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            repo, first, second, run = self._two_commits(tmp, env)
            _git(repo, "tag", "-a", "-m", "release", "v1", first, env=env)
            tag_object = _git(repo, "rev-parse", "refs/tags/v1", env=env).stdout.strip()
            self.assertNotEqual(tag_object, first)
            self.assertEqual(ti.revision_commit("v1", run), first)
            self.assertEqual(ti.revision_commit("main", run), second)
            self.assertEqual(ti.revision_commit(first[:12], run), first)
            tree = _git(repo, "rev-parse", "main^{tree}", env=env).stdout.strip()
            _git(repo, "tag", "-a", "-m", "a tree", "treetag", tree, env=env)
            for name in (tree, "treetag"):
                with self.subTest(name=name):
                    with self.assertRaises(ValueError) as refused:
                        ti.revision_commit(name, run)
                    self.assertIn(f"{name!r} names no commit", str(refused.exception))
            with self.assertRaises(ValueError):
                ti.revision_commit("HEAD", run)

    # T14 ---------------------------------------------------------------------
    # With GIT_TRACE=1 exported, git writes each command to stderr, its arguments as raw bytes. The tests read that
    # stderr as text with strict errors, so T7 raised UnicodeDecodeError and the commit hook refused every commit.
    def test_t14_collect_taken_reads_names_that_are_not_utf8_under_git_trace(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            traced = dict(_isolated_env(tmp), GIT_TRACE="1")
            repo = _repo_with_live_ids(_named(tmp, NOT_UTF8), traced, b"sr/b4e0/caf\xe9")
            self.assertIn(b"trace: ", _git(repo, "rev-parse", "HEAD", env=traced).stderr, "git's trace was on")
            with mock.patch.dict(os.environ, {"GIT_TRACE": "1"}):  # collect_taken's own git inherits it
                taken = ti.collect_taken(repo, set(), set())
            self.assertTrue({"a3f9", "b4e0"} <= taken, taken)


if __name__ == "__main__":
    unittest.main(verbosity=2)
