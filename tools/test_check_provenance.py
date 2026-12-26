#!/usr/bin/env python3
"""Tests for tools/check_provenance.py — the isolation-provenance check.

  P1. a branch that matches sr/<id>/<slug> and touches only permitted prefixes PROVES
  P2. a file outside permitted-effects is a VIOLATION naming the offender (exit 1)
  P3. a wrongly named branch is a VIOLATION even when the diff is in scope
  P4. an invalid task id is a VIOLATION, not a crash
  P5. a missing branch fails CLOSED (exit 2) — absence is never "clean"
  P6. a base that moved on (another worker merged) neither fails a good branch nor hides a bad one
  P7. --worktree verifies the live checkout binding; a stale path is a VIOLATION
  P8. a repository path and a changed file whose names are not UTF-8 are proved, matched exactly
      against --permitted, and printed on a strict UTF-8 console (any locale)
  P9. a non-ASCII repository, file and merge subject are proved in an ASCII locale (a C-locale child)
  P10. changed files whose names begin or end in whitespace (or hold a CR) match --permitted exactly
  P11. a worktree whose path holds a line separator (CR, U+2028) is proved
  P12. a file moved from outside --permitted to inside it is a VIOLATION naming its old path (rename detection off)
  P13. the branch is found whatever the repository's color, column and sort settings; a branch below it is not it
  P14. a gitlink moved outside --permitted is a VIOLATION though .gitmodules says `ignore = all`; one inside is PROVED
  P15. the same with diff.ignoreSubmodules=all in the repository's config
  P16. diff.relative=true narrows nothing, from the root or from a subdirectory given as --repo
  P17. a tag named as the branch does not stand in for it
  P18. a --base git can read two ways (a tag `main`, a tag named as an abbreviated or full commit id) or a revision
       expression fails CLOSED (exit 2)
  P19. a base named in full, a remote-tracking name, or a commit id no ref is named as still proves
  P20. a --merge-commit git can read two ways fails CLOSED
  P21. a special revision name (HEAD), a name git reads from a file in its own directory, and a name that names
       nothing fail CLOSED as --base and as --merge-commit
  P22. an annotated release tag at the base proves (the tag is peeled to its commit)
  P23. P8 holds with git's trace (GIT_TRACE=1) on stderr
  P24. a merged branch gives the verdict it gave before; a fast-forwarded base fails CLOSED, never "no files changed",
       and the commit the branch was cut from, given as --base, still judges it
  P25. a branch that merged main is not charged with main's work; what a merge or an undone edit takes from the base is
       the branch's, however it came about
  P26. nothing to judge fails CLOSED: no commit, a conflict, no shared history, work the base has by a squash merge
  P27. --worktree through a symlink is the worktree it names
  P31. a git that hangs fails CLOSED with the reason and leaves no temporary directory; where none can be made the
       check fails CLOSED
  P32. in a shallow clone a moved base fails CLOSED, naming the remedy, and a merged branch or an unmoved base is judged
  P33. a replacement object does not stand in for the branch
  P34. grafts do not make a merge of an ordinary commit: a graft file the environment names is not read, the
       repository's own fails CLOSED; nor does a commit-graph that says so
  P35. --repo is judged, whatever repository or objects the environment names; from a hook that receives a push it
       fails CLOSED
  P36. --worktree is the directory it names, not one whose name differs by case, and has to exist; where git lists two
       worktrees there, or it matches none and one may not be looked at, it fails CLOSED
  P28. a base that got the branch inside another branch, or in an octopus merge, fails CLOSED
  P29. a git without `merge-tree --write-tree` fails CLOSED once the base has moved on, and judges the rest as any other
  P30. an edit taken back is no change, whether main was merged in between or not
  P37. a merge is judged as a clone without any setup makes it: config, merge drivers, untracked and info/attributes,
       a bare --repo, one on another branch and the environment change nothing, tracked .gitattributes count
  P38. SHA-256 ids, alternates of alternates and a repository path with odd characters are judged; objects a partial
       clone lacks fail CLOSED; the merge adds nothing to --repo, whose permissions do not matter
Run as part of the regression gate (tools/run_regression.py). Throwaway repos,
isolated git config, no network.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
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
TOOL = REPO / "tools" / "check_provenance.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cp = _load("cprov", TOOL)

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
# A repository's own display settings for `git branch`, all valid config: color escapes around each name, several
# names to a line, reverse order. `always` applies when git writes to a pipe.
DISPLAY_CONFIG = (("color.branch", "always"), ("color.ui", "always"), ("column.ui", "always"),
                  ("branch.sort", "-refname"))


def _as_given(parent: Path, name: str) -> None:
    """parent/name, a file created; a skip where the OS does not keep that name exactly as given: Windows drops a
    trailing space or dot from a name, and refuses control characters such as "\\r"."""
    try:
        (parent / name).write_text("doc\n")
        kept = name in os.listdir(parent)
    except (UnicodeError, OSError) as e:
        raise unittest.SkipTest(f"this platform cannot name a file {name!r} ({e!r})")
    if not kept:
        raise unittest.SkipTest(f"this platform does not keep the name {name!r} as given")


def _can_merge_trees() -> bool:
    """Whether this git has `merge-tree --write-tree` (2.38): it answers 129, its usage, where it does not.
    Asked as the tool asks: with two arguments fewer an old git takes the option for a tree, and answers 128."""
    with tempfile.TemporaryDirectory() as td:
        env = _env(Path(td))
        _git(Path(td), "init", "-q", env=env)
        return subprocess.run(["git", "merge-tree", "--write-tree", "-z", "--no-messages", "x", "y"], cwd=td, env=env,
                              capture_output=True).returncode != 129


MERGE_TREE = _can_merge_trees()


class Provenance(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.env = _env(self.tmp)
        self.repo = self.tmp / "repo"
        _git(self.tmp, "init", "-q", "-b", "main", str(self.repo), env=self.env)
        _git(self.repo, "config", "user.email", "t@t", env=self.env)
        _git(self.repo, "config", "user.name", "t", env=self.env)
        (self.repo / "src").mkdir()
        (self.repo / "src" / "keep.py").write_text("base\n")
        _git(self.repo, "add", ".", env=self.env)
        _git(self.repo, "commit", "-qm", "seed", env=self.env)
        self.wt = self.tmp / "wt"
        _git(self.repo, "worktree", "add", "-b", BRANCH, str(self.wt), "main", env=self.env)

    def tearDown(self):
        self._tmp.cleanup()

    def _commit(self, rel: str, body: str = "change\n"):
        p = self.wt / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
        _git(self.wt, "add", ".", env=self.env)
        _git(self.wt, "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-qm", "work", env=self.env)

    def _run(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), "--repo", str(self.repo),
                               "--task-id", TASK, "--branch", BRANCH, *extra],
                              capture_output=True, text=True, timeout=120)

    # P1 ----------------------------------------------------------------------
    def test_p1_in_scope_proves(self):
        self._commit("src/keep.py", "base\nchange\n")
        r = self._run("--permitted", "src/")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PROVED", r.stdout)
        self.assertIn("src/keep.py", r.stdout)

    # P2 ----------------------------------------------------------------------
    def test_p2_out_of_scope_is_violation(self):
        self._commit("src/keep.py", "base\nchange\n")
        (self.wt / "billing.py").write_text("oops\n")
        _git(self.wt, "add", ".", env=self.env)
        _git(self.wt, "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-qm", "scope creep", env=self.env)
        r = self._run("--permitted", "src/")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("billing.py", r.stderr)

    # P3 ----------------------------------------------------------------------
    def test_p3_wrong_branch_name_is_violation(self):
        self._commit("src/keep.py", "base\nchange\n")
        r = subprocess.run([sys.executable, str(TOOL), "--repo", str(self.repo),
                            "--task-id", TASK, "--branch", "feature/stuff",
                            "--permitted", "src/"],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 1)
        self.assertIn("VIOLATION", r.stderr)

    # P4 ----------------------------------------------------------------------
    def test_p4_invalid_task_id_is_violation(self):
        r = subprocess.run([sys.executable, str(TOOL), "--repo", str(self.repo),
                            "--task-id", "NOTHEX!!", "--branch", BRANCH,
                            "--permitted", "src/"],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 1)
        self.assertIn("VIOLATION", r.stderr)

    # P5 ----------------------------------------------------------------------
    def test_p5_missing_branch_fails_closed(self):
        r = subprocess.run([sys.executable, str(TOOL), "--repo", str(self.repo),
                            "--task-id", TASK, "--branch", "sr/a3f9c1d2/ghost",
                            "--permitted", "src/"],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 2)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # P6 ----------------------------------------------------------------------
    # The base had to be an ancestor of the branch, so a good branch became a violation once another worker merged.
    def test_p6_a_base_that_moved_on_changes_no_verdict(self):
        self._commit("src/keep.py", "base\nchange\n")
        _git(self.repo, "checkout", "-qb", "other-base", env=self.env)
        (self.repo / "unrelated.txt").write_text("x\n")
        _git(self.repo, "add", ".", env=self.env)
        _git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-qm", "other", env=self.env)
        self._judged(0, "src/keep.py", "src/", base="other-base")
        self._judged(1, "['src/keep.py']", "docs/", base="other-base")

    def _judged(self, code: int, says: str, *permitted: str, base: str = "main", moved: bool = True):
        """The verdict and a part of its text; where the base moved on (`moved`), an old git's fail-closed one."""
        r = self._run(*[arg for prefix in permitted for arg in ("--permitted", prefix)], "--base", base)
        if moved and not MERGE_TREE:
            code, says = 2, "Git 2.38"
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertIn(says, r.stdout + r.stderr)

    def _merge(self, where: Path, what: str, *how: str) -> None:
        _git(where, "merge", "-q", *(how or ("--no-ff",)), "-m", "merge", what, env=self.env)

    def _main_commits(self, name: str, body: str = "x\n") -> str:
        (self.repo / name).write_text(body)
        _git(self.repo, "add", ".", env=self.env)
        _git(self.repo, "commit", "-qm", name, env=self.env)
        return self._at("HEAD")

    def _at(self, name: str) -> str:
        return _git(self.repo, "rev-parse", name, env=self.env).stdout.strip()

    # P24 ---------------------------------------------------------------------
    # Once main was fast-forwarded to the branch the two were one commit, the diff empty, and a branch that was a
    # VIOLATION before the merge was PROVED "(no files changed)" after it.
    def test_p24_a_merge_does_not_change_the_verdict(self):
        cut = self._at("main")
        self._commit("secret.txt")
        self._judged(1, "['secret.txt']", "src/", moved=False)
        self._main_commits("between.txt")
        self._merge(self.repo, BRANCH)
        for later in ("one.txt", "two.txt"):  # and again once main has moved on
            self._judged(1, "['secret.txt']", "src/", moved=False)
            self._judged(0, "if main was fast-forwarded to a branch that made this merge", "secret.txt", moved=False)
            self._main_commits(later)
        _git(self.repo, "reset", "-q", "--hard", cut, env=self.env)
        _git(self.repo, "merge", "-q", "--ff-only", BRANCH, env=self.env)
        for permitted in ("src/", "secret.txt"):
            self._judged(2, "fast-forwarded", permitted, moved=False)
        self._judged(1, "['secret.txt']", "src/", base=cut, moved=False)
        self._judged(0, "secret.txt", "secret.txt", base=cut, moved=False)

    # P25 ---------------------------------------------------------------------
    def test_p25_the_bases_work_is_not_the_branchs_unless_it_takes_it_away(self):
        self._commit("src/a.py")
        self._main_commits("theirs.txt")
        self._merge(self.wt, "main")
        self._commit("src/b.py")
        self._judged(0, "src/a.py, src/b.py", "src/", moved=False)
        self.assertNotIn("note:", self._run("--permitted", "src/").stdout, "not merged: nothing to doubt")
        self._main_commits("more.txt")
        self._judged(0, "src/a.py, src/b.py", "src/")
        self._merge(self.wt, "main", "-s", "ours")  # drops more.txt from what main becomes
        self._judged(1, "['more.txt']", "src/", moved=False)

    def test_p25_a_merge_that_dropped_the_bases_work_on_a_side_branch(self):
        # The break test of the first reading of this check: PROVED, though merging the branch deleted c/other.
        self._commit("src/one.py")
        _git(self.wt, "branch", "remote", env=self.env)
        self._main_commits("other.txt")
        _git(self.wt, "checkout", "-q", "remote", env=self.env)
        self._merge(self.wt, "main")
        _git(self.wt, "checkout", "-q", BRANCH, env=self.env)
        _git(self.wt, "commit", "-q", "--amend", "-m", "again", env=self.env)
        self._merge(self.wt, "remote", "-s", "ours")
        self._judged(1, "['other.txt']", "src/", moved=False)

    def test_p25_a_pull_of_a_remote_that_merged_main(self):
        self._commit("src/one.py")
        _git(self.wt, "branch", "remote", env=self.env)
        self._main_commits("other.txt")
        _git(self.wt, "checkout", "-q", "remote", env=self.env)
        self._merge(self.wt, "main")
        _git(self.wt, "checkout", "-q", BRANCH, env=self.env)
        self._commit("src/two.py")
        self._merge(self.wt, "remote")
        self._judged(0, "src/one.py, src/two.py", "src/", moved=False)

    def test_p25_a_merge_that_would_revert_another_branch(self):
        _git(self.repo, "checkout", "-q", "-b", "o", env=self.env)
        self._main_commits("README.md", "o's\n")
        _git(self.repo, "checkout", "-q", "main", env=self.env)
        self._main_commits("later.txt")
        self._commit("src/a.py")
        self._merge(self.wt, "o", "-s", "ours")
        self._merge(self.wt, "main")
        self._merge(self.repo, "o")
        self._judged(1, "['README.md']", "src/")

    # P26 ---------------------------------------------------------------------
    def test_p26_nothing_to_judge_fails_closed(self):
        cut = self._at("main")
        self._judged(2, "no commit past base", "src/", moved=False)
        self._commit("src/keep.py", "ours\n")
        self._main_commits("src/keep.py", "theirs\n")
        self._judged(2, "without conflicts", "src/")
        _git(self.repo, "checkout", "-q", "--orphan", "apart", env=self.env)
        _git(self.repo, "commit", "-qm", "another root", env=self.env)
        self._judged(2, "unrelated histories", "src/", base="apart")
        _git(self.repo, "checkout", "-q", "main", env=self.env)
        _git(self.repo, "reset", "-q", "--hard", cut, env=self.env)
        _git(self.repo, "merge", "-q", "--squash", BRANCH, env=self.env)
        _git(self.repo, "commit", "-qm", "squashed", env=self.env)
        self._judged(2, "changes nothing", "src/")
        self._judged(0, "src/keep.py", "src/", base=cut, moved=False)
        self._main_commits("src/keep.py", "edited since\n")
        self._judged(2, "a squash or rebase merge), give --base the commit", "src/")

    # P31 ---------------------------------------------------------------------
    # A traceback exits 1, which reads as a violation.
    def test_p31_a_git_that_hangs_fails_closed(self):
        self._commit("src/a.py")
        self._main_commits("n.txt")
        real, hung = subprocess.run, []

        def run(cmd, **kw):
            if "merge-tree" in cmd:  # only the merge hangs, as one with a driver can
                hung.append(cmd)
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            return real(cmd, **kw)
        err = io.StringIO()
        (self.tmp / "t").mkdir()
        with mock.patch.object(tempfile, "tempdir", str(self.tmp / "t")), \
                mock.patch.object(cp.subprocess, "run", run), contextlib.redirect_stderr(err):
            code = cp.main(["--repo", str(self.repo), "--task-id", TASK, "--branch", BRANCH, "--permitted", "src/"])
        self.assertEqual((code, len(hung)), (2, 1), err.getvalue())
        self.assertIn("git merge-tree did not finish", err.getvalue())
        self.assertEqual(list((self.tmp / "t").iterdir()), [])

    def test_p31_no_place_for_a_temporary_repository_fails_closed(self):
        self._commit("src/a.py")
        self._main_commits("n.txt")
        with mock.patch.object(cp.tempfile, "TemporaryDirectory", side_effect=OSError(28, "No space left")), \
                self.assertRaises(cp.FailClosed):
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"])

    # P32 ---------------------------------------------------------------------
    # The tester's repro: with the merge's base cut off, an older common commit, still reached through another branch,
    # is taken for it, and a branch that undoes main's change to s.txt was PROVED for src/a.py.
    def test_p32_a_shallow_clone(self):
        self._main_commits("s.txt", "old\n")
        _git(self.wt, "reset", "-q", "--hard", "main", env=self.env)
        _git(self.repo, "branch", "sib", "main", env=self.env)
        self._commit("src/a.py")
        self._main_commits("s.txt", "new\n")
        self._merge(self.wt, "main")
        self._commit("s.txt", "old\n")
        for n in range(6):
            self._main_commits("n.txt", f"{n}\n")
        _git(self.repo, "checkout", "-q", "sib", env=self.env)
        self._main_commits("sib.txt")
        _git(self.repo, "checkout", "-q", "main", env=self.env)
        self._merge(self.repo, "sib")
        self._judged(1, "['s.txt']", "src/")
        clone, full = self.tmp / "shallow", self.repo
        _git(self.tmp, "clone", "-q", "--no-single-branch", "--depth", "4", full.as_uri(), str(clone), env=self.env)
        _git(clone, "branch", BRANCH, f"origin/{BRANCH}", env=self.env)
        _git(clone, "config", "user.email", "t@t", env=self.env)
        _git(clone, "config", "user.name", "t", env=self.env)
        self.repo = clone
        self._judged(2, "git fetch --unshallow", "src/", moved=False)
        self._judged(1, "['s.txt']", "src/", base=self._at(f"{BRANCH}~1"), moved=False)
        self._merge(clone, BRANCH, "--no-ff", "-X", "theirs")
        self._judged(1, "between the merge", "sib/", moved=False)
        _git(clone, "reset", "-q", "--hard", "HEAD~1", env=self.env)
        _git(clone, "fetch", "-q", "--unshallow", env=self.env)
        self._judged(1, "['s.txt']", "src/")

    # P33 ---------------------------------------------------------------------
    def test_p33_a_replacement_object_does_not_stand_in(self):
        self._commit("src/a.py")
        good = self._at(BRANCH)
        self._commit("secret.txt")
        _git(self.repo, "replace", self._at(BRANCH), good, env=self.env)
        env = {k: v for k, v in os.environ.items() if k != "GIT_NO_REPLACE_OBJECTS"}
        with mock.patch.dict(os.environ, env, clear=True):
            self._judged(1, "['secret.txt']", "src/", moved=False)

    # P34 ---------------------------------------------------------------------
    # The base took the branch's files in as an ordinary commit with more in it; a graft, or a commit-graph, shows that
    # commit as a merge of the branch, whose first parent already had the rest.
    def _pretended_merge(self) -> tuple:
        """(the commit, its real parent, the commit a merge of the branch would have as its first parent)"""
        parent = self._at("main")
        self._commit("src/a.py")
        for name in ("secret.txt", "src/a.py"):
            (self.repo / name).write_text("change\n")
        _git(self.repo, "add", ".", env=self.env)
        _git(self.repo, "commit", "-qm", "all at once", env=self.env)
        _git(self.repo, "checkout", "-q", "-b", "aside", parent, env=self.env)
        self._main_commits("secret.txt", "change\n")
        aside = self._at("aside")
        _git(self.repo, "checkout", "-q", "main", env=self.env)
        return self._at("main"), parent, aside

    def test_p34_a_graft_does_not_make_a_merge(self):
        commit, _, aside = self._pretended_merge()
        graft = f"{commit} {aside} {self._at(BRANCH)}\n"
        named = self.tmp / "grafts"
        named.write_text(graft)
        before = self._run("--permitted", "src/")
        with mock.patch.dict(os.environ, {"GIT_GRAFT_FILE": str(named)}):
            r = self._run("--permitted", "src/")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (before.returncode, before.stdout, before.stderr))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        own = self.repo / ".git" / "info" / "grafts"
        own.parent.mkdir(exist_ok=True)
        own.write_text(graft)
        for repo in (self.repo, self.wt):
            r = subprocess.run([sys.executable, str(TOOL), "--repo", str(repo), "--task-id", TASK, "--branch", BRANCH,
                                "--permitted", "src/"], capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("other parents than they have", r.stderr)
        own.write_text("# none\n\n  # nor here\n")
        self._judged(0, "PROVED", "src/", "secret.txt", base=self._at("main~1"), moved=False)

    def test_p34_a_commit_graph_does_not_make_a_merge(self):
        if len(self._at("main")) != 40:
            self.skipTest("the graph is edited as one of SHA-1 ids")
        commit, parent, aside = self._pretended_merge()
        self._main_commits("later.txt")  # git reads the commit it starts from itself, the ones behind it in the graph
        self._judged(2, "", "src/")
        _git(self.repo, "-c", "commitGraph.generationVersion=1", "commit-graph", "write", "--reachable", env=self.env)
        graph = self.repo / ".git" / "objects" / "info" / "commit-graph"
        data = bytearray(graph.read_bytes())
        chunks = {bytes(data[at:at + 4]): int.from_bytes(data[at + 4:at + 12], "big")
                  for at in range(8, 8 + 12 * (data[6] + 1), 12)}
        count = int.from_bytes(data[chunks[b"OIDF"] + 1020:chunks[b"OIDF"] + 1024], "big")
        ids = [bytes(data[chunks[b"OIDL"] + 20 * i:chunks[b"OIDL"] + 20 * i + 20]).hex() for i in range(count)]
        entry = chunks[b"CDAT"] + 36 * ids.index(commit)
        self.assertEqual(int.from_bytes(data[entry + 20:entry + 24], "big"), ids.index(parent))
        for at, other in ((20, aside), (24, self._at(BRANCH))):
            data[entry + at:entry + at + 4] = ids.index(other).to_bytes(4, "big")
        level = int.from_bytes(data[entry + 28:entry + 36], "big") + (1 << 34)  # one more than its new parents'
        data[entry + 28:entry + 36] = level.to_bytes(8, "big")
        graph.chmod(0o644)
        graph.write_bytes(data)
        seen = _git(self.repo, "-c", "core.commitGraph=true", "rev-list", "--parents", "main", env=self.env)
        self.assertIn(" ".join([commit, aside, self._at(BRANCH)]), seen.stdout, "git believes the graph")
        self._judged(2, "", "src/")

    # P35 ---------------------------------------------------------------------
    def test_p35_the_environment_names_no_other_repository(self):
        self._commit("src/a.py")
        good = self.tmp / "good"
        _git(self.tmp, "clone", "-q", str(self.repo), str(good), env=self.env)
        _git(good, "branch", BRANCH, f"origin/{BRANCH}", env=self.env)
        self._commit("secret.txt")
        for name, value in (("GIT_DIR", good / ".git"), ("GIT_COMMON_DIR", good / ".git"),
                            ("GIT_OBJECT_DIRECTORY", good / ".git" / "objects")):
            with self.subTest(name), mock.patch.dict(os.environ, {name: str(value)}):
                self._judged(1, "['secret.txt']", "src/", moved=False)

    def test_p35_a_hook_that_receives_a_push_is_told_why(self):
        self._commit("src/a.py")
        with mock.patch.dict(os.environ, {"GIT_QUARANTINE_PATH": str(self.tmp)}):
            self._judged(2, "once the push is in", "src/", moved=False)

    # P37 ---------------------------------------------------------------------
    # Each setting of the caller's could make a conflict a clean merge, or the merge another one, and the branch was
    # PROVED: pinning them one by one never ended. The verdict must be that of a real merge in a fresh clone.
    def _repo(self, name: str, attributes: dict, ours: dict, theirs: dict, *init: str) -> Path:
        """A repository with src/a, src/dir/b and out, 20 lines each, and these .gitattributes files; the branch edits
        the lines `ours` names, main those of `theirs` ({file: line})."""
        repo = self.tmp / name
        _git(self.tmp, "init", "-q", "-b", "main", *init, str(repo), env=self.env)
        for key in ("user.email", "user.name"):
            _git(repo, "config", key, "t@t", env=self.env)

        def commit(files: dict) -> None:
            for file, text in files.items():
                (repo / file).parent.mkdir(parents=True, exist_ok=True)
                (repo / file).write_text(text, newline="\n")
            _git(repo, "add", "-f", *files, env=self.env)
            _git(repo, "commit", "-qm", "c", env=self.env)

        def lines(edited: int = 0, by: str = "") -> str:
            return "".join(f"{n}{by if n == edited else ''}\n" for n in range(1, 21))
        commit({**{file: lines() for file in ("src/a", "src/dir/b", "out")}, **attributes})
        _git(repo, "checkout", "-qb", BRANCH, env=self.env)
        commit({file: lines(line, " ours") for file, line in ours.items()} | {"src/new": "x\n"})
        _git(repo, "checkout", "-q", "main", env=self.env)
        commit({file: lines(line, " theirs") for file, line in theirs.items()})
        return repo

    def _real(self, repo: Path) -> int:
        """The verdict, for --permitted src/, on a merge in a fresh clone."""
        with tempfile.TemporaryDirectory(dir=self.tmp) as td:
            clone = Path(td, "clone")
            _git(self.tmp, "clone", "-q", "-b", "main", str(repo), str(clone), env=self.env)
            done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t", "merge", "-q", "-m", "m",
                                   f"origin/{BRANCH}"], cwd=clone, env=self.env, capture_output=True)
            if done.returncode:
                return 2
            changed = _git(clone, "diff", "--name-only", "HEAD~1", "HEAD", env=self.env).stdout.split()
            return 0 if all(name.startswith("src/") for name in changed) else 1

    def _on(self, repo: Path, **kw) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), "--repo", str(repo), "--task-id", TASK, "--branch", BRANCH,
                               "--permitted", "src/"], capture_output=True, text=True, timeout=120, **kw)

    @unittest.skipUnless(MERGE_TREE, "git merge-tree --write-tree")
    def test_p37_the_merge_is_the_one_a_fresh_clone_makes(self):
        apart, same, inside = {"src/a": 5}, {"src/a": 5, "out": 5}, {"src/a": 15}

        def config(*pairs):
            return lambda repo: [_git(repo, "config", key, value, env=self.env) for key, value in pairs]

        def info(text):
            def write(repo):
                (repo / ".git" / "info").mkdir(exist_ok=True)
                (repo / ".git" / "info" / "attributes").write_text(text)
            return write

        def untracked(repo):
            (repo / ".gitattributes").write_text("* merge=union\n")

        def on_the_branch(repo):
            _git(repo, "checkout", "-q", BRANCH, env=self.env)

        def bare(repo):
            _git(repo, "config", "core.bare", "true", env=self.env)
        top = ".gitattributes"
        cases = (  # name, .gitattributes, the branch's edits, main's edits, the setup, the verdict
            ("plain", {}, apart, inside, None, 0),
            ("a driver for text", {}, same, {"out": 15}, config(("merge.text.driver", "true")), 1),
            ("a driver the base names", {top: "out merge=keep\n"}, same, {"out": 15},
             config(("merge.keep.driver", "true")), 1),
            ("a default driver", {}, same, {"out": 5}, config(("merge.default", "union")), 2),
            ("attributes of another tree", {}, same, {"out": 5}, config(("attr.tree", BRANCH)), 2),
            ("untracked attributes", {}, same, {"out": 5}, untracked, 2),
            ("info/attributes", {}, same, {"out": 5}, info("* merge=union\n"), 2),
            ("info undoes binary", {top: "src/a binary\n"}, apart, inside, info("src/a !binary diff\n"), 2),
            ("info undoes binary otherwise", {top: "src/a binary\n"}, apart, inside, info("src/a -binary\n"), 2),
            ("info sets a tracked macro", {top: "[attr]gen merge=union\n"}, apart, {"src/a": 5}, info("src/a gen\n"),
             2),
            ("info about other things", {}, apart, inside, info("docs/merge.md text\nmerge/* -diff\n  # x\n"), 0),
            ("bare, no text merge", {top: "src/a -merge\n"}, apart, inside, bare, 2),
            ("bare, union", {top: "src/a merge=union\n"}, apart, {"src/a": 5}, bare, 0),
            ("another branch checked out", {top: "src/a -merge\n"}, apart, inside, on_the_branch, 2),
            ("in a directory", {"src/dir/.gitattributes": "b merge=union\n"}, {"src/dir/b": 5}, {"src/dir/b": 5},
             None, 0),
            ("in a directory, for that one alone", {"src/.gitattributes": "* merge=union\n"}, same, {"out": 5}, None,
             2),
            ("a worktree set elsewhere", {top: "src/a -merge\n"}, apart, inside, config(("core.worktree", "..")), 2),
            ("a rename limit", {}, apart, inside, config(("merge.renameLimit", "1"), ("merge.renames", "false")), 0),
        )
        for n, (name, attributes, ours, theirs, setup, verdict) in enumerate(cases):
            with self.subTest(name):
                repo = self._repo(f"case{n}", attributes, ours, theirs)
                self.assertEqual(self._real(repo), verdict, "the real merge")
                if setup:
                    setup(repo)
                for place in (repo, repo / "src"):  # any directory of the checkout is --repo
                    r = self._on(place)
                    self.assertEqual(r.returncode, verdict, f"{place}: {r.stdout}{r.stderr}")

    @unittest.skipUnless(MERGE_TREE, "git merge-tree --write-tree")
    def test_p37_links(self):
        repo = self._repo("linked", {}, {"src/a": 5}, {"src/a": 5})
        link, attributes = self.tmp / "elsewhere" / "l", repo / ".gitattributes"
        link.parent.mkdir()
        try:
            link.symlink_to(repo / "src", target_is_directory=True)
            attributes.symlink_to("* merge=union")  # what git stores for it: the text a file would hold
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"this platform makes no symlink here ({e!r})")
        _git(repo, "add", ".", env=self.env)
        _git(repo, "commit", "-qm", "link", env=self.env)
        self.assertEqual((self._real(repo), self._on(repo).returncode), (2, 2), "git obeys no linked .gitattributes")
        _git(repo, "reset", "-q", "--hard", "HEAD~2", env=self.env)
        self._main_of(repo, "out")
        r = self._on(link)
        self.assertEqual(r.returncode, 0, r.stderr)

    # git reads src/d/.gitattributes through the base's link src/d: the real merge conflicts.
    @unittest.skipUnless(MERGE_TREE and os.name == "posix", "git merge-tree --write-tree, and links")
    def test_p37_a_directory_in_the_place_of_a_link(self):
        repo = self._repo("link", {"e/.gitattributes": "* -merge\n"}, {"src/a": 5}, {"out": 5})
        _git(repo, "checkout", "-q", BRANCH, env=self.env)
        _git(repo, "reset", "-q", "--hard", "HEAD~1", env=self.env)
        (repo / "src" / "d").symlink_to("../e")
        _git(repo, "add", ".", env=self.env)
        _git(repo, "commit", "-qm", "link", env=self.env)
        _git(repo, "branch", "-f", "main", env=self.env)
        (repo / "src" / "d").unlink()
        (repo / "src" / "d").mkdir()
        _git(repo, "mv", "src/a", "src/d/a", env=self.env)
        (repo / "src" / "d" / "a").write_text((repo / "src" / "d" / "a").read_text() + "ours\n")
        _git(repo, "add", "-A", env=self.env)
        _git(repo, "commit", "-qm", "directory", env=self.env)
        _git(repo, "checkout", "-q", "main", env=self.env)
        (repo / "src" / "a").write_text("theirs\n" + (repo / "src" / "a").read_text())
        _git(repo, "commit", "-qam", "edit", env=self.env)
        r = self._on(repo)
        self.assertEqual((self._real(repo), r.returncode), (2, 2), r.stdout)
        self.assertIn("link to a directory", r.stderr)

    def _main_of(self, repo: Path, name: str) -> None:
        (repo / name).write_text("theirs\n")
        _git(repo, "commit", "-qam", name, env=self.env)

    @unittest.skipUnless(MERGE_TREE, "git merge-tree --write-tree")
    def test_p37_the_environment_and_a_rename_setting_change_nothing(self):
        xdg = self.tmp / "xdg" / "git" / "attributes"
        xdg.parent.mkdir(parents=True)
        xdg.write_text("* merge=union\n")
        repo = self._repo("env", {}, {"src/a": 5, "out": 5}, {"out": 5})
        _git(repo, "checkout", "-q", "-b", "at", env=self.env)
        (repo / ".gitattributes").write_text("* merge=union\n")
        _git(repo, "add", ".", env=self.env)
        _git(repo, "commit", "-qm", "at", env=self.env)
        _git(repo, "checkout", "-q", "main", env=self.env)
        for env in ({}, {"GIT_ATTR_SOURCE": "refs/heads/at"}, {"XDG_CONFIG_HOME": str(self.tmp / "xdg")},
                    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "merge.default", "GIT_CONFIG_VALUE_0": "union"}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                self.assertEqual(self._on(repo).returncode, 2)
        # With merge.directoryRenames=false a new file in a directory the base renamed merged clean.
        repo = self._repo("moved", {}, {"src/a": 5}, {"out": 5})
        _git(repo, "mv", "src", "moved", env=self.env)
        _git(repo, "commit", "-qm", "move", env=self.env)
        _git(repo, "config", "merge.directoryRenames", "false", env=self.env)
        self.assertEqual((self._real(repo), self._on(repo).returncode), (2, 2))

    # P38 ---------------------------------------------------------------------
    @unittest.skipUnless(MERGE_TREE, "git merge-tree --write-tree")
    def test_p38_ids_alternates_and_paths(self):
        apart, inside = {"src/a": 5}, {"src/a": 15}
        with self.subTest("SHA-256"):
            repo = self._repo("sha256", {".gitattributes": "out -merge\n"}, apart, inside, "--object-format=sha256")
            self.assertEqual(self._on(repo).returncode, 0)
        odd = "it's a \u00e9 dir;x" + ("" if os.name == "nt" else ':"\\#\n')
        repo = self._repo(odd, {}, apart, inside)
        with self.subTest("path"):
            r = self._on(repo)
            self.assertEqual(r.returncode, 0, r.stderr)
        with self.subTest("relative TMPDIR"):
            r = self._on(repo, cwd=self.tmp, env=dict(os.environ, TMPDIR=".", TMP=".", TEMP="."))
            self.assertEqual(r.returncode, 0, r.stderr)
        repo = self._repo("plain", {}, apart, inside)
        for n in range(3):
            shared = self.tmp / f"shared{n}"
            _git(self.tmp, "clone", "-q", "--shared", str(repo), str(shared), env=self.env)
            _git(shared, "branch", BRANCH, f"origin/{BRANCH}", env=self.env)
            repo = shared
            with self.subTest(f"{n + 1} alternates deep"):
                r = self._on(repo)
                self.assertEqual(r.returncode, 0, r.stderr)

    # The result's trees went into --repo with this user's umask, whatever its core.sharedRepository: a colleague's
    # push into a new objects/xx directory was refused for good.
    @unittest.skipUnless(MERGE_TREE, "git merge-tree --write-tree")
    def test_p38_the_merge_adds_nothing_to_the_repository(self):
        repo = self._repo("kept", {}, {"src/a": 5}, {"src/a": 15})

        def listing():
            return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_mode) for p in (repo / ".git").rglob("*"))
        before = listing()
        r = self._on(repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(listing(), before)

    @unittest.skipUnless(MERGE_TREE, "git merge-tree --write-tree")
    def test_p38_objects_a_partial_clone_lacks(self):
        full = self._repo("full", {}, {"src/a": 5, "out": 5}, {"src/a": 15, "out": 5})
        _git(full, "config", "uploadpack.allowFilter", "true", env=self.env)
        _git(full, "config", "uploadpack.allowAnySHA1InWant", "true", env=self.env)
        for kind in ("blob:none", "tree:0"):
            with self.subTest(kind):
                clone = self.tmp / kind.replace(":", "-")
                _git(self.tmp, "clone", "-q", "--no-checkout", f"--filter={kind}", full.as_uri(), str(clone),
                     env=self.env)
                _git(clone, "branch", BRANCH, f"origin/{BRANCH}", env=self.env)
                r = self._on(clone)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("partial clone", r.stderr)
        # One directory's tree gone: git read it as an empty one, and the branch's edit in it was not seen.
        repo = self._repo("hole", {}, {"src/a": 5}, {"out": 5})
        tree = _git(repo, "rev-parse", f"{BRANCH}:src/dir", env=self.env).stdout.strip()
        lost = repo / ".git" / "objects" / tree[:2] / tree[2:]
        lost.chmod(0o644)
        lost.unlink()
        r = self._on(repo)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("partial clone", r.stderr)
        # With two merge bases git merges those first, onto theirs: a tree only that one has is read too.
        repo = self._repo("cross", {}, {"src/a": 5}, {"out": 5})
        root, a, b = (_git(repo, "rev-parse", name, env=self.env).stdout.strip()
                      for name in ("main~1", "main", BRANCH))
        for name, other in ((BRANCH, a), ("main", b)):
            _git(repo, "checkout", "-q", name, env=self.env)
            _git(repo, "merge", "-q", "-m", "cross", other, env=self.env)
            if name == BRANCH:
                (repo / "src" / "later").write_text("x\n")
                (repo / "src" / "dir" / "b").write_text("changed\n")
            else:
                (repo / "src" / "dir" / "c").write_text("changed\n")
            _git(repo, "add", ".", env=self.env)
            _git(repo, "commit", "-qm", "on", env=self.env)
        self.assertEqual(self._on(repo).returncode, 0)
        tree = _git(repo, "rev-parse", f"{root}^{{tree}}", env=self.env).stdout.strip()
        lost = repo / ".git" / "objects" / tree[:2] / tree[2:]
        lost.chmod(0o644)
        lost.unlink()
        r = self._on(repo)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    # P36 ---------------------------------------------------------------------
    # One that may not be looked at counted as another place: a VIOLATION where it was the claimed one by another path.
    def test_p36_a_listed_worktree_that_may_not_be_looked_at(self):
        self._commit("src/keep.py")
        other, plain, real = self.tmp / "private", self.tmp / "plain", os.path.samefile
        _git(self.repo, "worktree", "add", "-q", "--detach", str(other), "main", env=self.env)
        plain.mkdir()

        def samefile(a, b):  # faked, as root may look at everything
            if Path(a).name == "private":
                raise PermissionError(13, "Permission denied", str(a))
            return real(a, b)

        def check(place):
            return cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], worktree=str(place))
        with mock.patch.object(cp.os.path, "samefile", samefile):
            with self.assertRaises(cp.FailClosed) as refused:
                check(plain)
            self.assertIn("private", str(refused.exception))
            self.assertEqual(check(self.wt)["files"], ["src/keep.py"], "the claimed one is found")
            self.assertRaisesRegex(cp.Violation, "is not on", check, self.repo)
        self.assertRaisesRegex(cp.Violation, "not listed", check, plain)

    def test_p36_a_worktree_that_is_gone_or_listed_twice(self):
        self._commit("src/keep.py")
        other = self.tmp / "other"
        _git(self.repo, "worktree", "add", "-q", "--detach", str(other), "main", env=self.env)
        shutil.rmtree(other)
        try:
            other.symlink_to(self.wt, target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"this platform makes no symlink here ({e!r})")
        r = self._run("--permitted", "src/", "--worktree", str(self.wt))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("git worktree prune", r.stderr)
        other.unlink()
        self.assertEqual(self._run("--permitted", "src/", "--worktree", str(self.wt)).returncode, 0)
        shutil.rmtree(self.wt)
        r = self._run("--permitted", "src/", "--worktree", str(self.wt))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("does not exist", r.stderr)
        self.wt.write_text("a file in its place, which git still lists\n")
        self.assertEqual(self._run("--permitted", "src/", "--worktree", str(self.wt)).returncode, 1)
        self.wt.unlink()
        with mock.patch.object(cp.os, "stat", side_effect=PermissionError(13, "Permission denied")), \
                self.assertRaises(cp.FailClosed):  # another user's 0700 directory
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], worktree=str(self.wt))

    # Names were folded on Windows, where a directory can be set to tell Worker from worker.
    def test_p36_a_worktree_whose_name_differs_by_case_is_another(self):
        self._commit("src/keep.py")
        other = self.tmp / "WT"
        try:
            _git(self.repo, "worktree", "add", "-q", "--detach", str(other), "main", env=self.env)
        except AssertionError:
            self.skipTest("this directory does not tell WT from wt")
        with mock.patch.object(cp.os.path, "normcase", str.lower):
            for place, right in ((self.wt, True), (other, False)):
                with self.subTest(place=place.name):
                    try:
                        cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], worktree=str(place))
                        self.assertTrue(right)
                    except cp.Violation as e:
                        self.assertFalse(right, e)

    # P27 ---------------------------------------------------------------------
    def test_p27_a_worktree_named_through_a_symlink(self):
        self._commit("src/keep.py")
        link = self.tmp / "link"
        try:
            link.symlink_to(self.tmp, target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"this platform makes no symlink here ({e!r})")
        r = self._run("--permitted", "src/", "--worktree", str(link / "wt"))
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self._run("--permitted", "src/", "--worktree", str(link / "repo"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not on", r.stderr)

    # P28 ---------------------------------------------------------------------
    def test_p28_a_branch_merged_inside_another_fails_closed(self):
        self._commit("src/a.py")
        _git(self.repo, "checkout", "-q", "-b", "b", env=self.env)
        self._main_commits("b.txt")
        self._merge(self.repo, BRANCH)
        _git(self.repo, "checkout", "-q", "main", env=self.env)
        self._merge(self.repo, "b")
        self._judged(2, "not of it alone", "src/", moved=False)
        _git(self.repo, "reset", "-q", "--hard", "HEAD~1", env=self.env)
        _git(self.repo, "checkout", "-q", "-B", "b", env=self.env)
        self._main_commits("b.txt")
        _git(self.repo, "checkout", "-q", "main", env=self.env)
        self._main_commits("later.txt")  # or git makes a merge of two, from a head it can fast-forward
        _git(self.repo, "merge", "-q", "-m", "octopus", BRANCH, "b", env=self.env)
        self._judged(2, "not of it alone", "src/", moved=False)

    # P29 ---------------------------------------------------------------------
    def test_p29_an_old_git_judges_what_it_can(self):
        real = cp._git

        def old(repo, *args, env=None):
            if args[0] == "merge-tree":
                return subprocess.CompletedProcess(args, 129, b"", b"usage: git merge-tree <base-tree> <branch1>")
            return real(repo, *args, env=env)

        def check(*permitted):
            return cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=list(permitted))
        with mock.patch.object(cp, "_git", old):
            self._commit("src/a.py")
            self.assertEqual(check("src/")["files"], ["src/a.py"])
            self._main_commits("theirs.txt")
            with self.assertRaises(cp.FailClosed) as refused:
                check("src/")
            self.assertIn("Git 2.38", str(refused.exception))
            self._merge(self.wt, "main")
            self.assertEqual(check("src/")["files"], ["src/a.py"])
            self._merge(self.repo, BRANCH)
            self.assertEqual(check("src/")["files"], ["src/a.py"])
            self.assertRaises(cp.Violation, check, "docs/")

    # P30 ---------------------------------------------------------------------
    def test_p30_an_edit_taken_back_is_no_change(self):
        for merge_between in (False, True):
            with self.subTest(merge_between=merge_between):
                self._commit("README.md", "mine\n")
                if merge_between:
                    self._main_commits("theirs.txt")
                    self._merge(self.wt, "main")
                _git(self.wt, "rm", "-q", "README.md", env=self.env)
                self._commit(f"src/{merge_between}.py")
                self._judged(0, f"src/{merge_between}.py", "src/", moved=False)

    # P7 ----------------------------------------------------------------------
    def test_p7_worktree_binding_checked(self):
        self._commit("src/keep.py", "base\nchange\n")
        r = self._run("--permitted", "src/", "--worktree", str(self.wt))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        wrong_branch = self._run("--permitted", "src/", "--worktree", str(self.repo))
        self.assertEqual(wrong_branch.returncode, 1)
        self.assertIn("is not on", wrong_branch.stderr)
        stale = self._run("--permitted", "src/", "--worktree", str(self.tmp / "nope"))
        self.assertEqual(stale.returncode, 1)
        self.assertIn("VIOLATION", stale.stderr)

    def _merged_work_under(self, raw_dir: bytes, raw_file: bytes, subject: bytes):
        """A repo and its task worktree under tmp/<raw_dir>; the branch adds src/<raw_file> and is merged into an
        integration branch (main stays the base) by a merge commit whose subject is `subject`. Returns (repo,
        worktree, file name, merge sha)."""
        try:
            parent = self.tmp / os.fsdecode(raw_dir)
            parent.mkdir()
        except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
            self.skipTest(f"this platform cannot name a directory {raw_dir!r} ({e!r})")
        repo, wt = parent / "repo", parent / "wt"
        _git(parent, "init", "-q", "-b", "main", str(repo), env=self.env)
        _git(repo, "config", "user.email", "t@t", env=self.env)
        _git(repo, "config", "user.name", "t", env=self.env)
        (repo / "src").mkdir()
        (repo / "src" / "keep.py").write_text("base\n")
        _git(repo, "add", ".", env=self.env)
        _git(repo, "commit", "-qm", "seed", env=self.env)
        _git(repo, "worktree", "add", "-b", BRANCH, str(wt), "main", env=self.env)
        name = "src/" + os.fsdecode(raw_file)
        (wt / name).write_text("work\n")
        _git(wt, "add", ".", env=self.env)
        _git(wt, "commit", "-qm", "work", env=self.env)
        _git(repo, "checkout", "-q", "-b", "integration", env=self.env)
        _git(repo, "merge", "--no-ff", "-m", os.fsdecode(subject), BRANCH, env=self.env)
        merge = _git(repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        return repo, wt, name, merge

    # P8 ----------------------------------------------------------------------
    # git writes paths as raw bytes. check_provenance read `diff --name-only -z` and `worktree list` with the
    # locale codec and strict errors, so a changed file or repository path whose name is not UTF-8
    # (b"caf\xe9", a Latin-1 e-acute) raised UnicodeDecodeError in every locale: an in-scope diff could not be
    # proved. Read as Python reads a path, the name compares exactly with a --permitted prefix given on the
    # command line, an out-of-scope one is still a VIOLATION, and the PROVED line that names it prints on a
    # strict UTF-8 console (macOS) with the byte escaped.
    def test_p8_names_that_are_not_utf8_are_proved_and_matched_exactly(self):
        repo, wt, name, merge = self._merged_work_under(b"r\xe9po", b"caf\xe9.py", b"merge work")
        report = cp.check(repo, task_id=TASK, branch=BRANCH, permitted=["src/"], worktree=str(wt),
                          merge_commit=merge)
        self.assertEqual(report["files"], [name])
        self.assertEqual(cp.check(repo, task_id=TASK, branch=BRANCH, permitted=[name])["files"], [name])
        with self.assertRaises(cp.Violation) as refused:
            cp.check(repo, task_id=TASK, branch=BRANCH, permitted=["src/caf"])
        self.assertIn(repr(name), str(refused.exception))
        r = subprocess.run([sys.executable, str(TOOL), "--repo", str(repo), "--task-id", TASK, "--branch", BRANCH,
                            "--permitted", "src/", "--worktree", str(wt)],
                           capture_output=True, timeout=120, env=dict(self.env, PYTHONIOENCODING="utf-8"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        first, second = r.stdout.splitlines()
        self.assertEqual(first, b"check_provenance: PROVED sr/a3f9c1d2/auth-refactor touches only ['src/']: "
                                b"src/caf\\udce9.py")
        self.assertRegex(second, rb"^check_provenance: compared main and the branch: [0-9a-f]{12}\.\.[0-9a-f]{12}$")

    # P9 ----------------------------------------------------------------------
    # An ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): an ordinary UTF-8 repository path,
    # file name or merge subject ("répo", "café") is not ASCII, and the same decode crashed every check there.
    # The child runs in that locale whatever this one is, on names the macOS filesystem can hold.
    def test_p9_non_ascii_names_and_merge_subject_are_proved_in_an_ascii_locale(self):
        utf8 = lambda text: text.encode("utf-8")  # noqa: E731
        repo, wt, name, merge = self._merged_work_under(utf8("r\u00e9po"), utf8("caf\u00e9.py"),
                                                        utf8("merge caf\u00e9 \u2014 done"))
        env = dict(self.env, **C_LOCALE)
        env.pop("PYTHONIOENCODING", None)
        r = subprocess.run([sys.executable, str(TOOL), "--repo", str(repo), "--task-id", TASK, "--branch", BRANCH,
                            "--permitted", "src/", "--worktree", str(wt), "--merge-commit", merge],
                           capture_output=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(b"check_provenance: PROVED", r.stdout)
        if sys.platform.startswith("linux"):  # glibc's C console writes a surrogate-escaped name's own bytes
            self.assertIn(os.fsencode(name), r.stdout)
        out_of_scope = subprocess.run([sys.executable, str(TOOL), "--repo", str(repo), "--task-id", TASK,
                                       "--branch", BRANCH, "--permitted", "docs/"],
                                      capture_output=True, timeout=120, env=env)
        self.assertEqual(out_of_scope.returncode, 1, out_of_scope.stdout + out_of_scope.stderr)
        self.assertIn(b"VIOLATION", out_of_scope.stderr)
        self.assertNotIn(b"Traceback", out_of_scope.stderr)

    # P10 ---------------------------------------------------------------------
    # git ends each `diff --name-only -z` record with NUL alone. check_provenance read the diff in text mode, which
    # turns a "\r" in a name into "\n", and stripped every name, which also removed whitespace that is part of it:
    # documents named " lead.md" and "trail.md " that --permitted names exactly were refused, and "README.md " (a
    # file of its own) read as "README.md", so with only "README.md" permitted it passed unseen.
    def test_p10_names_with_edge_whitespace_are_matched_exactly(self):
        names = [" lead.md", "trail.md ", "line\rbreak.md"]
        for name in names:
            _as_given(self.wt, name)
        self._commit("src/keep.py", "base\nchange\n")
        self.assertEqual(cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/", *names])["files"],
                         sorted([*names, "src/keep.py"]))
        _as_given(self.wt, "README.md ")
        self._commit("src/keep.py", "base\nchange\nagain\n")
        with self.assertRaises(cp.Violation) as refused:
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/", *names, "README.md"])
        self.assertIn(": ['README.md ']", str(refused.exception))

    # P11 ---------------------------------------------------------------------
    # `worktree list` was read in text mode (a "\r" in a path became "\n") and split with str.splitlines(), which
    # also splits at "\u2028" (and "\x85", "\x0b", ...): the entry of a worktree under a directory whose name holds
    # one of these was split mid-path, so the live --worktree claim was "not listed", a VIOLATION.
    def test_p11_a_worktree_whose_path_holds_a_line_separator_is_proved(self):
        for raw in (b"line\rsep", "line\u2028sep".encode("utf-8")):
            with self.subTest(raw=raw):
                repo, wt, name, _ = self._merged_work_under(raw, b"work.py", b"merge work")
                report = cp.check(repo, task_id=TASK, branch=BRANCH, permitted=["src/"], worktree=str(wt))
                self.assertEqual((report["files"], report["worktree"]), ([name], str(wt)))


    # P12 ---------------------------------------------------------------------
    # `git diff --name-only` detects renames (diff.renames, on by default since git 2.9) and then lists only a
    # renamed file's new path: a branch that moved a file from outside --permitted to inside it was PROVED, and the
    # deletion outside the scope went unseen. The diff is taken with --no-renames, so the old path is listed too.
    # Copies are covered by the same option (diff.renames=copies); a copy deletes nothing, so its new path suffices.
    def test_p12_a_file_moved_into_scope_is_a_violation_naming_its_old_path(self):
        for renames in ("true", "copies"):
            with self.subTest(diff_renames=renames):
                _git(self.repo, "config", "diff.renames", renames, env=self.env)
                (self.repo / "secret").mkdir(exist_ok=True)
                (self.repo / "secret" / f"x-{renames}.txt").write_text(f"outside the scope ({renames})\n" * 8)
                _git(self.repo, "add", ".", env=self.env)
                _git(self.repo, "commit", "-qm", f"seed secret ({renames})", env=self.env)
                _git(self.wt, "reset", "-q", "--hard", "main", env=self.env)
                _git(self.wt, "mv", f"secret/x-{renames}.txt", f"src/x-{renames}.txt", env=self.env)
                _git(self.wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "move in", env=self.env)
                with self.assertRaises(cp.Violation) as refused:
                    cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"])
                self.assertIn(f"['secret/x-{renames}.txt']", str(refused.exception))

    # P13 ---------------------------------------------------------------------
    # The branch was looked up with `git branch --list`, which is human output: with a repository's color.branch or
    # color.ui set to always, the name came wrapped in color escapes ("+ \x1b[36msr/...\x1b[m" for a branch checked
    # out in a worktree, as a worker's is), so it never compared equal and an existing branch FAILED CLOSED as
    # absent. for-each-ref prints the full ref name in a fixed format no config changes. Its pattern also matches the
    # refs below the name, so each line is compared exactly: a branch sr/<id>/ghost/below is not sr/<id>/ghost.
    def test_p13_the_branch_is_found_whatever_the_display_config(self):
        self._commit("src/keep.py", "base\nchange\n")
        _git(self.repo, "branch", "sr/b4e0d2e3/other", env=self.env)
        for key, value in DISPLAY_CONFIG:
            _git(self.repo, "config", key, value, env=self.env)
        report = cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], worktree=str(self.wt))
        self.assertEqual(report["files"], ["src/keep.py"])
        _git(self.repo, "branch", "sr/a3f9c1d2/ghost/below", env=self.env)
        with self.assertRaises(cp.FailClosed) as absent:
            cp.check(self.repo, task_id=TASK, branch="sr/a3f9c1d2/ghost", permitted=["src/"])
        self.assertIn("absent", str(absent.exception))

    def _gitlinks_moved(self, *paths: str, gitmodules: str = ""):
        """main gains a gitlink at each of `paths` (and `gitmodules` as its .gitmodules); the branch, reset to main,
        moves each gitlink to another commit. No submodule repository is needed: a gitlink is an index entry."""
        first = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        if gitmodules:
            (self.repo / ".gitmodules").write_text(gitmodules)
            _git(self.repo, "add", ".gitmodules", env=self.env)
        for path in paths:
            _git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{first},{path}", env=self.env)
        _git(self.repo, "commit", "-qm", "gitlinks", env=self.env)
        second = _git(self.repo, "rev-parse", "HEAD", env=self.env).stdout.strip()
        _git(self.wt, "reset", "-q", "--hard", "main", env=self.env)
        for path in paths:
            _git(self.wt, "update-index", "--add", "--cacheinfo", f"160000,{second},{path}", env=self.env)
        _git(self.wt, "commit", "-qm", "move the gitlinks", env=self.env)

    def _assert_gitlinks_listed(self):
        with self.assertRaises(cp.Violation) as refused:
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"])
        self.assertIn("['vendor/lib']", str(refused.exception))
        self.assertEqual(cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/", "vendor/"])["files"],
                         ["src/lib", "vendor/lib"])

    # P14 ---------------------------------------------------------------------
    # Every diff command honours a submodule's `ignore` setting from .gitmodules (or .git/config) unless told
    # otherwise: with `ignore = all` the changed gitlinks were left out of `git diff --name-only`, so a branch that
    # moved a submodule outside --permitted was PROVED. The diff is taken with --ignore-submodules=none.
    def test_p14_a_gitlink_moved_outside_permitted_is_a_violation_though_gitmodules_ignores_it(self):
        self._gitlinks_moved("src/lib", "vendor/lib", gitmodules=(
            '[submodule "lib"]\n\tpath = vendor/lib\n\turl = ./lib\n\tignore = all\n'
            '[submodule "src-lib"]\n\tpath = src/lib\n\turl = ./src-lib\n\tignore = all\n'))
        self._assert_gitlinks_listed()

    # P15 ---------------------------------------------------------------------
    # `git diff` also reads diff.ignoreSubmodules from the repository's config; with `all` it left changed gitlinks
    # out the same way. diff-tree, the plumbing command the diff is now taken with, reads none of the diff UI config.
    def test_p15_a_gitlink_moved_outside_permitted_is_a_violation_though_config_ignores_it(self):
        self._gitlinks_moved("src/lib", "vendor/lib")
        _git(self.repo, "config", "diff.ignoreSubmodules", "all", env=self.env)
        self._assert_gitlinks_listed()

    # P16 ---------------------------------------------------------------------
    # With diff.relative=true, `git diff` run in a subdirectory lists only the changes under it, relative to it: with
    # --repo naming the checkout's src/, a branch that changed only billing.py was PROVED with no files changed.
    # From the root the setting changes nothing (a guard). diff-tree does not read it and names paths from the root.
    def test_p16_diff_relative_narrows_nothing(self):
        _git(self.repo, "config", "diff.relative", "true", env=self.env)
        self._commit("billing.py", "outside\n")
        for repo in (self.repo, self.repo / "src"):
            with self.subTest(repo=repo):
                with self.assertRaises(cp.Violation) as refused:
                    cp.check(repo, task_id=TASK, branch=BRANCH, permitted=["src/"])
                self.assertIn(": ['billing.py']", str(refused.exception))

    # P17 ---------------------------------------------------------------------
    # The tip was resolved from the branch's short name, and git resolves a short name to refs/tags/<name> before
    # refs/heads/<name>: a tag named as the branch, on an in-scope commit, stood in for the branch, so its later
    # out-of-scope commit was PROVED. The tip is read from refs/heads/<branch>.
    def test_p17_a_tag_named_as_the_branch_does_not_stand_in_for_it(self):
        self._commit("src/keep.py", "base\nchange\n")
        _git(self.wt, "tag", BRANCH, env=self.env)
        self._commit("billing.py", "outside\n")
        with self.assertRaises(cp.Violation) as refused:
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"])
        self.assertIn(": ['billing.py']", str(refused.exception))

    # P18 ---------------------------------------------------------------------
    # --base was resolved by its short name. git reads a name as the first ref of it that exists, refs/tags/<name>
    # before refs/heads/<name>, and an abbreviated commit id only after the refs: a tag `main` at the branch's tip
    # stood in for the branch main, the merge-base was the tip, and a branch with an out-of-scope change was PROVED
    # with no files changed (exit 0). A tag named as main's abbreviated id, or a revision expression on the name
    # (main~0), did the same. A name git can read two ways now fails closed, and so does an expression. A full commit
    # id that is also a ref's name is refused too: git would take the commit, but the rule is one reading or none.
    def test_p18_an_ambiguous_base_fails_closed(self):
        main = _git(self.repo, "rev-parse", "main", env=self.env).stdout.strip()
        self._commit("billing.py", "outside\n")
        _git(self.wt, "tag", "main", env=self.env)
        r = self._run("--permitted", "src/")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)
        self.assertIn("base 'main' is ambiguous (refs/tags/main, refs/heads/main): name the ref in full", r.stderr)
        with self.assertRaises(cp.FailClosed) as refused:
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], base="main~0")
        self.assertIn("base 'main~0' is not a ref name or a commit id", str(refused.exception))
        for base in (main[:12], main):
            with self.subTest(base=base):
                _git(self.wt, "tag", base, env=self.env)
                with self.assertRaises(cp.FailClosed) as refused:
                    cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], base=base)
                self.assertIn(f"base {base!r} is ambiguous (refs/tags/{base}, {main})", str(refused.exception))

    # P19 ---------------------------------------------------------------------
    # With a tag `main` in place, the ways to name the base unambiguously still prove a legitimate branch: the full
    # ref name, a remote-tracking name that only refs/remotes/<name> holds, and a commit id, full or abbreviated,
    # that no ref is named as.
    def test_p19_a_base_named_in_full_or_by_commit_id_still_proves(self):
        self._commit("src/keep.py", "base\nchange\n")
        main = _git(self.repo, "rev-parse", "main", env=self.env).stdout.strip()
        _git(self.repo, "update-ref", "refs/remotes/origin/main", main, env=self.env)
        _git(self.wt, "tag", "main", env=self.env)
        for base in ("refs/heads/main", "origin/main", main, main[:12]):
            with self.subTest(base=base):
                report = cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], base=base)
                self.assertEqual(report["files"], ["src/keep.py"])

    # P20 ---------------------------------------------------------------------
    # --merge-commit was resolved by its name the same way: a tag named as a commit's abbreviated id, on a commit that
    # holds the branch, stood in for a commit that does not hold it, and the merge claim was PROVED.
    def test_p20_an_ambiguous_merge_commit_fails_closed(self):
        self._commit("src/keep.py", "base\nchange\n")
        tree = _git(self.repo, "rev-parse", "main^{tree}", env=self.env).stdout.strip()
        other = _git(self.repo, "commit-tree", tree, "-p", "main", "-m", "not a merge of the branch",
                     env=self.env).stdout.strip()
        with self.assertRaises(cp.Violation):
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], merge_commit=other[:12])
        _git(self.wt, "tag", other[:12], env=self.env)
        with self.assertRaises(cp.FailClosed) as refused:
            cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], merge_commit=other[:12])
        self.assertIn(f"merge commit {other[:12]!r} is ambiguous (refs/tags/{other[:12]}, {other})",
                      str(refused.exception))


    # P21 ---------------------------------------------------------------------
    # The guard handed git back a name it found no ref for, and listed only the refs/ readings: HEAD passed as
    # --base, and a file .git/main at the branch's tip, which git reads before refs/heads/main, stood in for the
    # branch main, so an out-of-scope change was PROVED with no files changed. Each fails closed now.
    def test_p21_a_special_or_unfound_name_fails_closed(self):
        self._commit("billing.py", "outside\n")
        tip = _git(self.repo, "rev-parse", f"refs/heads/{BRANCH}", env=self.env).stdout.strip()
        cases = (("HEAD", "is a special revision name"), ("nosuch", "names no ref or commit"))
        for name, says in cases:
            for field, what in (("base", "base"), ("merge_commit", "merge commit")):
                with self.subTest(name=name, field=field):
                    with self.assertRaises(cp.FailClosed) as refused:
                        cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], **{field: name})
                    self.assertIn(f"{what} {name!r} {says}", str(refused.exception))
        (self.repo / ".git" / "main").write_text(tip + "\n")
        r = self._run("--permitted", "src/")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("base 'main' is ambiguous (a file in the git directory, refs/heads/main)", r.stderr)

    # P22 ---------------------------------------------------------------------
    # The base was resolved with `rev-parse --verify`, which for an annotated tag is the tag object: it never equalled
    # the merge-base, a commit, so a branch cut from a release tag was a VIOLATION. The base is peeled to its commit.
    def test_p22_an_annotated_release_tag_at_the_base_proves(self):
        _git(self.repo, "tag", "-a", "-m", "release 1", "v1", "main", env=self.env)
        self._commit("src/keep.py", "base\nchange\n")
        report = cp.check(self.repo, task_id=TASK, branch=BRANCH, permitted=["src/"], base="v1")
        self.assertEqual(report["files"], ["src/keep.py"])

    # P23 ---------------------------------------------------------------------
    # With GIT_TRACE=1 exported, git writes each command to stderr, its arguments as raw bytes. The tests read that
    # stderr as text with strict errors, so P8 raised UnicodeDecodeError and the commit hook refused every commit.
    def test_p23_names_that_are_not_utf8_are_proved_under_git_trace(self):
        self.env = dict(self.env, GIT_TRACE="1")
        self.test_p8_names_that_are_not_utf8_are_proved_and_matched_exactly()
        self.assertIn(b"trace: ", _git(self.repo, "rev-parse", "HEAD", env=self.env).stderr, "git's trace was on")


if __name__ == "__main__":
    unittest.main(verbosity=2)
