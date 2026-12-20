#!/usr/bin/env python3
"""Tests for tools/pr_overlap.py, the clash check for branches built in parallel.

Every fixture is a throwaway repository under a temp dir, built with real git
commits, so the stacking, diff and merge answers are git's own:

  * branches that change different files are reported as not overlapping (exit 0);
  * two branches that change the same line are a CONFLICT naming that path, and
    --fail-on-conflict exits 1;
  * two branches that change different parts of one file overlap but merge cleanly;
  * a file that changed in base after a branch was cut also conflicts for that
    branch alone; the pair still counts as a conflict, with that path marked;
  * a file on one side and a directory of the same name on the other conflict
    though no path is shared, and a rename on both sides reports the new paths;
  * a branch built on another listed branch is STACKED on it: the pair is not
    reported, and the upper branch's own files leave out the lower branch's;
  * with two listed branches below it, a branch is stacked on the closer one;
  * a stacked branch still overlaps an independent branch through its own files;
  * a stack whose lower branch moved on is DIVERGED: the commits both carry are not
    an overlap between them, but each still overlaps a third branch through them;
  * a commit several branches only carry is not a hot spot;
  * two names at one commit are compared once;
  * a rename counts as both paths;
  * a branch already merged into the base has no changes of its own;
  * a path with spaces and non-ASCII letters arrives intact, a carriage return or
    non-UTF-8 bytes in a name keep its identity, and the text report escapes them;
    the last two also under a Latin-1 locale, and a raw name is skipped only where
    the file system refuses it;
  * a failed git rev-list is a usage error, never a depth of 0;
  * on an ASCII console a non-ASCII name is escaped and the exit code still holds,
    and a non-ASCII branch found by --glob is passed back to git intact;
  * when git cannot simulate a merge the pair is UNKNOWN, never clean, and
    --fail-on-conflict exits 2;
  * files changed by three or more branches are listed as hot spots;
  * long file lists are capped in the text report, never in --json;
  * --glob picks up refs by pattern, and --json prints the same answers;
  * an unknown ref, a non-repository and fewer than two branches exit 3;
  * the run moves no ref and leaves the index and worktree as they were;
  * on git older than 2.38 the tests that need a real merge result are skipped,
    and every merge is checked to come back UNKNOWN (exit 2), never clean.
"""
from __future__ import annotations

import ast
import contextlib
import errno
import importlib.util
import inspect
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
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
spec = importlib.util.spec_from_file_location("pr_overlap", TOOLS / "pr_overlap.py")
po = importlib.util.module_from_spec(spec)
sys.modules["pr_overlap"] = po
spec.loader.exec_module(po)

LINES = "".join(f"line {i}\n" for i in range(1, 21))


def _fs(name: str) -> str:
    """`name` as this process's file system and argv take it: its UTF-8 bytes, decoded as
    os.fsdecode decodes them. Under a UTF-8 locale that is `name` itself. Under an ASCII one
    (the regression gate's LC_ALL=C LANG=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0) a non-ASCII
    letter becomes surrogate escapes, which Python passes on as the same UTF-8 bytes, so the
    fixtures below can write such a name and hand it to git or to the tool. The names the
    tests expect in a report stay as written: the tool decodes git's bytes as UTF-8."""
    return os.fsdecode(name.encode("utf-8", "surrogateescape"))


def _merge_tree_works() -> bool:
    """True when this git can simulate a merge (`git merge-tree --write-tree`, git
    2.38+). Older git is supported: the tool then reports every merge as UNKNOWN."""
    with tempfile.TemporaryDirectory() as tmp:
        def git(*args: str) -> int:
            return subprocess.run(["git", "-C", tmp, *args], capture_output=True).returncode
        if git("init", "-q") != 0:
            return False
        git("-c", "user.name=Probe", "-c", "user.email=probe@example.invalid",
            "commit", "-q", "--allow-empty", "-m", "probe")
        return git("merge-tree", "--write-tree", "HEAD", "HEAD") == 0


HAS_MERGE_TREE = _merge_tree_works()
# Tests that check a real merge result need git 2.38+. On older git they are skipped,
# and the test that runs only there checks the UNKNOWN fallback instead.
needs_merge_tree = unittest.skipUnless(
    HAS_MERGE_TREE, "git merge-tree --write-tree needs git 2.38 or later")


class Repo:
    """A temp repository with a main branch and helpers to grow branches on it."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.write("shared.txt", LINES)
        self.write("other.txt", "other\n")
        self.commit("base")

    def git(self, *args: str) -> str:
        proc = subprocess.run(["git", "-C", str(self.root), *map(_fs, args)],
                              capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
        return proc.stdout

    def write(self, path: str, text: str) -> None:
        target = self.root / _fs(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def branch(self, name: str, start: str = "HEAD") -> None:
        """Start a branch from `start`, by default from the branch checked out now."""
        self.git("switch", "-q", "-c", name, start)

    def edit_line(self, path: str, number: int, text: str) -> None:
        lines = (self.root / _fs(path)).read_text(encoding="utf-8").splitlines(keepends=True)
        lines[number - 1] = text + "\n"
        self.write(path, "".join(lines))

    def done(self) -> None:
        self.git("switch", "-q", "main")


def run(repo: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = po.main(["--repo", str(repo), "--base", "main", *argv])
    return code, out.getvalue(), err.getvalue()


class PrOverlapTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(Path(self._tmp.name) / "repo")

    def tearDown(self):
        self._tmp.cleanup()

    def report(self, *refs: str, merge=po.simulate_merge) -> dict:
        return po.analyse(self.repo.root, "main", list(refs), merge=merge)

    @needs_merge_tree
    def test_disjoint_branches_do_not_overlap(self):
        r = self.repo
        r.branch("a"); r.write("a.txt", "a\n"); r.commit("a")
        r.branch("b", "main"); r.write("b.txt", "b\n"); r.commit("b"); r.done()
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, 0)
        self.assertIn("No two independent branches change the same file or conflict.", out)

    @needs_merge_tree
    def test_same_line_is_a_conflict(self):
        r = self.repo
        r.branch("a"); r.edit_line("shared.txt", 5, "from a"); r.commit("a")
        r.branch("b", "main"); r.edit_line("shared.txt", 5, "from b"); r.commit("b"); r.done()
        report = self.report("a", "b")
        self.assertEqual(len(report["pairs"]), 1)
        pair = report["pairs"][0]
        self.assertEqual((pair["shared"], pair["merge"], pair["conflicted"]),
                         (["shared.txt"], po.CONFLICT, ["shared.txt"]))
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, po.EXIT_CONFLICT)
        self.assertIn("a + b: 1 shared file - CONFLICT in shared.txt", out)
        # Without --fail-on-conflict the report is informational.
        self.assertEqual(run(r.root, "a", "b")[0], 0)

    @needs_merge_tree
    def test_same_file_different_regions_merges_cleanly(self):
        r = self.repo
        r.branch("a"); r.edit_line("shared.txt", 2, "from a"); r.commit("a")
        r.branch("b", "main"); r.edit_line("shared.txt", 18, "from b"); r.commit("b"); r.done()
        pair = self.report("a", "b")["pairs"][0]
        self.assertEqual((pair["shared"], pair["merge"]), (["shared.txt"], po.CLEAN))
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, 0)
        self.assertIn("merges cleanly", out)

    @needs_merge_tree
    def test_a_conflict_with_newer_base_is_marked_but_still_counts_for_the_pair(self):
        r = self.repo
        r.branch("old"); r.edit_line("shared.txt", 5, "old"); r.write("both.txt", "1\n2\n3\n4\n5\n")
        r.commit("old")
        r.git("switch", "-q", "main"); r.edit_line("shared.txt", 5, "main moved"); r.commit("main moves")
        r.branch("new"); r.write("both.txt", "1\n2\n3\n4\n5\nsix\n"); r.commit("new"); r.done()
        report = self.report("old", "new")
        pair = report["pairs"][0]
        self.assertEqual((pair["shared"], pair["merge"]), (["both.txt"], po.CONFLICT))
        # Every path git reports is kept; the one that also conflicts with main alone
        # is marked, not dropped.
        self.assertEqual((pair["conflicted"], pair["also_base"]),
                         (["both.txt", "shared.txt"], ["shared.txt"]))
        old = next(b for b in report["branches"] if b["name"] == "old")
        new = next(b for b in report["branches"] if b["name"] == "new")
        self.assertEqual((old["base_merge"], old["base_conflicted"]), (po.CONFLICT, ["shared.txt"]))
        self.assertEqual((new["base_merge"], new["base_conflicted"]), (po.CLEAN, []))
        out = run(r.root, "old", "new")[1]
        self.assertIn("Already conflict with the base on their own (rebase these first):\n"
                      "  old: CONFLICT in shared.txt", out)
        self.assertIn("CONFLICT in both.txt, shared.txt (also conflicts with the base on "
                      "its own: shared.txt)", out)

    @needs_merge_tree
    def test_a_pair_is_never_called_clean_when_git_reports_a_conflict(self):
        # The only conflicting path comes from base drift; the pair stays a conflict.
        r = self.repo
        r.branch("old"); r.edit_line("shared.txt", 5, "old"); r.write("both.txt", "a\n" * 10)
        r.commit("old")
        r.git("switch", "-q", "main"); r.edit_line("shared.txt", 5, "main moved"); r.commit("main moves")
        r.branch("new"); r.write("both.txt", "a\n" * 10); r.commit("new"); r.done()
        report = self.report("old", "new")
        pair = report["pairs"][0]
        self.assertEqual((pair["merge"], pair["conflicted"], pair["also_base"]),
                         (po.CONFLICT, ["shared.txt"], ["shared.txt"]))
        self.assertEqual(po.exit_code(report, fail_on_conflict=True), po.EXIT_CONFLICT)

    @needs_merge_tree
    def test_a_file_and_a_directory_of_one_name_conflict_without_a_shared_path(self):
        r = self.repo
        r.branch("a"); r.write("d", "a file\n"); r.commit("a")
        r.branch("b", "main"); r.write("d/inner.txt", "in a dir\n"); r.commit("b"); r.done()
        report = self.report("a", "b")
        self.assertEqual([b["base_merge"] for b in report["branches"]], [po.CLEAN, po.CLEAN])
        pair = report["pairs"][0]
        self.assertEqual((pair["shared"], pair["merge"]), ([], po.CONFLICT))
        self.assertTrue(pair["conflicted"])
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, po.EXIT_CONFLICT)
        self.assertIn("a + b: 0 shared files - CONFLICT in", out)

    @needs_merge_tree
    def test_a_rename_on_both_sides_reports_the_new_paths_too(self):
        r = self.repo
        r.branch("a"); r.git("mv", "shared.txt", "moved-a.txt"); r.commit("a")
        r.branch("b", "main"); r.git("mv", "shared.txt", "moved-b.txt"); r.commit("b"); r.done()
        pair = self.report("a", "b")["pairs"][0]
        self.assertEqual((pair["shared"], pair["merge"]), (["shared.txt"], po.CONFLICT))
        self.assertTrue({"moved-a.txt", "moved-b.txt"} <= set(pair["conflicted"]),
                        pair["conflicted"])

    def test_stacked_branch_is_not_a_pair_and_counts_only_its_own_files(self):
        r = self.repo
        r.branch("low"); r.edit_line("shared.txt", 5, "low"); r.commit("low")
        r.branch("high"); r.edit_line("shared.txt", 5, "high"); r.write("high.txt", "h\n")
        r.commit("high"); r.done()
        report = self.report("high", "low")
        self.assertEqual(report["pairs"], [])
        high = next(b for b in report["branches"] if b["name"] == "high")
        self.assertEqual(high["stacked_on"], "low")
        self.assertEqual(high["files"], ["high.txt", "shared.txt"])
        low = next(b for b in report["branches"] if b["name"] == "low")
        self.assertIsNone(low["stacked_on"])
        self.assertIn("high is stacked on low", run(r.root, "high", "low")[1])

    def test_stacked_on_the_closest_of_two_lower_branches(self):
        r = self.repo
        r.branch("one"); r.write("one.txt", "1\n"); r.commit("one")
        r.branch("two"); r.write("two.txt", "2\n"); r.commit("two")
        r.branch("three"); r.write("three.txt", "3\n"); r.commit("three"); r.done()
        report = self.report("one", "three", "two")
        three = next(b for b in report["branches"] if b["name"] == "three")
        self.assertEqual((three["stacked_on"], three["files"]), ("two", ["three.txt"]))

    @needs_merge_tree
    def test_stacked_branch_overlaps_an_independent_branch_through_its_own_files(self):
        r = self.repo
        r.branch("low"); r.write("low.txt", "l\n"); r.commit("low")
        r.branch("high"); r.edit_line("shared.txt", 3, "high"); r.commit("high")
        r.branch("side", "main"); r.edit_line("shared.txt", 3, "side"); r.commit("side"); r.done()
        pairs = self.report("low", "high", "side")["pairs"]
        self.assertEqual([(p["a"], p["b"], p["merge"]) for p in pairs],
                         [("high", "side", po.CONFLICT)])

    @needs_merge_tree
    def test_a_stack_whose_lower_branch_moved_on_is_diverged_not_double_counted(self):
        r = self.repo
        r.branch("low"); r.edit_line("shared.txt", 5, "low"); r.commit("low 1")
        r.branch("high"); r.write("high.txt", "h\n"); r.commit("high")
        r.git("switch", "-q", "low"); r.write("other.txt", "low 2\n"); r.commit("low 2")
        r.branch("side", "main"); r.edit_line("shared.txt", 5, "side"); r.commit("side"); r.done()
        report = self.report("low", "high", "side")
        self.assertEqual(report["diverged"], [["low", "high"]])
        # low 1 is on both low and high: the same change, not an overlap between them.
        self.assertNotIn(("low", "high"), [(p["a"], p["b"]) for p in report["pairs"]])
        # Both still carry low 1, so each conflicts with side on that line.
        self.assertEqual(sorted((p["a"], p["b"], p["merge"]) for p in report["pairs"]),
                         [("high", "side", po.CONFLICT), ("low", "side", po.CONFLICT)])
        high = next(b for b in report["branches"] if b["name"] == "high")
        self.assertIsNone(high["stacked_on"])
        self.assertIn("low and high", run(r.root, "low", "high", "side")[1])

    @needs_merge_tree
    def test_a_commit_two_branches_only_carry_is_not_a_hot_spot(self):
        r = self.repo
        r.branch("trunk"); r.write("carried.txt", "c\n"); r.commit("carried")
        for n in ("x", "y", "z"):
            r.branch(n, "trunk"); r.write(f"{n}.txt", n); r.commit(n)
        r.done()
        report = self.report("x", "y", "z")
        self.assertEqual(report["pairs"], [])
        self.assertEqual(po.hot_files(report, 3), {})
        self.assertEqual(len(report["diverged"]), 3)

    def test_two_names_at_one_commit_are_compared_once(self):
        r = self.repo
        r.branch("a"); r.edit_line("shared.txt", 5, "a"); r.commit("a")
        r.git("branch", "a-copy", "a")
        r.branch("b", "main"); r.edit_line("shared.txt", 5, "b"); r.commit("b"); r.done()
        report = self.report("a", "a-copy", "b")
        copy = next(b for b in report["branches"] if b["name"] == "a-copy")
        self.assertEqual((copy["same_as"], copy["files"]), ("a", []))
        self.assertEqual([(p["a"], p["b"]) for p in report["pairs"]], [("a", "b")])
        self.assertIn("a-copy: same commit as a, compared once", run(r.root, "a", "a-copy", "b")[1])

    def test_a_rename_counts_as_both_paths(self):
        r = self.repo
        r.branch("mover"); r.git("mv", "other.txt", "moved.txt"); r.commit("move")
        r.branch("editor", "main"); r.write("other.txt", "edited\n"); r.commit("edit"); r.done()
        report = self.report("mover", "editor")
        mover = next(b for b in report["branches"] if b["name"] == "mover")
        self.assertEqual(mover["files"], ["moved.txt", "other.txt"])
        self.assertEqual(report["pairs"][0]["shared"], ["other.txt"])

    def test_a_branch_already_merged_has_no_changes_of_its_own(self):
        r = self.repo
        r.branch("merged"); r.write("m.txt", "m\n"); r.commit("m")
        r.git("switch", "-q", "main"); r.git("merge", "-q", "--ff-only", "merged")
        r.branch("fresh"); r.write("f.txt", "f\n"); r.commit("f"); r.done()
        report = self.report("merged", "fresh")
        merged = next(b for b in report["branches"] if b["name"] == "merged")
        fresh = next(b for b in report["branches"] if b["name"] == "fresh")
        self.assertEqual(merged["files"], [])
        # A branch contained in base is never the one a later branch is "stacked on".
        self.assertIsNone(fresh["stacked_on"])
        self.assertEqual(fresh["files"], ["f.txt"])
        self.assertIn("merged: no changes of its own", run(r.root, "merged", "fresh")[1])

    @needs_merge_tree
    def test_path_with_spaces_and_non_ascii_letters_arrives_intact(self):
        r = self.repo
        name = "docs/מסמך with space.md"
        r.branch("a"); r.write(name, "a\n"); r.commit("a")
        r.branch("b", "main"); r.write(name, "b\n"); r.commit("b"); r.done()
        pair = self.report("a", "b")["pairs"][0]
        self.assertEqual((pair["shared"], pair["conflicted"]), ([name], [name]))

    def _write_bytes_name(self, raw: bytes, text: str) -> str:
        """Write a file whose name is exactly `raw` and return the name the tool reports
        for it: git's bytes decoded as UTF-8 with surrogate escapes. That is not the
        name os.fsdecode gives under every locale (Latin-1 reads b"\\xe9" as "é"), so the
        file is written under the locale's form and the report's form is returned."""
        try:
            (self.repo.root / os.fsdecode(raw)).write_text(text, encoding="utf-8")
        except UnicodeError as exc:  # Windows: the name is not UTF-8, so no str names it
            self.skipTest(f"this platform cannot name {raw!r}: {exc}")
        except OSError as exc:
            # A file system that refuses the name answers EILSEQ (macOS APFS, ZFS with
            # utf8only) or EINVAL (Windows, vfat, a strict case-folding directory). Any
            # other error, such as a full disk or a denied write, fails the test: a skip
            # for it would let all three raw-name tests pass without running.
            if exc.errno not in (errno.EILSEQ, errno.EINVAL):
                raise
            self.skipTest(f"this filesystem cannot hold {raw!r}: {exc}")
        return raw.decode("utf-8", "surrogateescape")

    RAW_NAME_TESTS = ("test_a_carriage_return_in_a_name_keeps_its_identity",
                      "test_distinct_non_utf8_names_stay_distinct",
                      "test_one_non_utf8_name_on_both_sides_is_one_shared_path")

    def _no_latin1(self, why: str) -> None:
        if os.environ.get("HOLDSHORT_REQUIRE_LATIN1") == "1":
            self.fail(f"HOLDSHORT_REQUIRE_LATIN1=1, but {why}")
        self.skipTest(why)

    def test_raw_name_writes_skip_only_when_the_name_is_refused(self):
        """_write_bytes_name skips for a name the platform or file system refuses, and
        lets every other write error through: a skip for a full disk would let the
        raw-name tests pass without running."""
        write = self._write_bytes_name  # not a raw-name test: see RAW_NAME_TESTS below

        def attempt(error: BaseException, where: tuple = (Path, "write_text")) -> None:
            # An ASCII name, so the error comes from what is patched on every platform:
            # on Windows os.fsdecode itself refuses b"\xe9" before any write is tried.
            with mock.patch.object(*where, side_effect=error):
                write(b"cafe.txt", "x\n")

        # Windows: os.fsdecode refuses a name that is not UTF-8. That is a skip too, so
        # the decode has to stay inside the try that turns a refused name into one.
        with self.subTest(refused="os.fsdecode"), self.assertRaises(unittest.SkipTest):
            attempt(UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid"), (os, "fsdecode"))

        for refused in (OSError(errno.EILSEQ, "Illegal byte sequence"),
                        OSError(errno.EINVAL, "Invalid argument"),
                        UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid")):
            with self.subTest(refused=refused), self.assertRaises(unittest.SkipTest):
                attempt(refused)
        for failure in (OSError(errno.ENOSPC, "No space left on device"),
                        PermissionError(errno.EACCES, "Permission denied"),
                        PermissionError(errno.EPERM, "Operation not permitted"),
                        OSError(errno.EROFS, "Read-only file system"),
                        OSError(errno.EIO, "Input/output error"),
                        FileNotFoundError(errno.ENOENT, "No such file or directory"),
                        FileExistsError(errno.EEXIST, "File exists"),
                        OSError("no errno"),  # errno None
                        ValueError("embedded null byte")):  # not a UnicodeError
            with self.subTest(failure=failure):
                self.assertEqual(self._outcome_of(attempt, failure), "raised")
        # Every other errno this platform defines propagates too, not only those above:
        # only EILSEQ and EINVAL mean the file system refused the name.
        wrong = {errno.errorcode[code]: outcome for code in sorted(errno.errorcode)
                 if code not in (errno.EILSEQ, errno.EINVAL)
                 for outcome in [self._outcome_of(attempt, OSError(code, "x"))]
                 if outcome != "raised"}
        self.assertEqual(wrong, {})

    def _outcome_of(self, attempt, failure: BaseException) -> str:
        """"raised" if `failure` itself came out of attempt(failure), else what happened."""
        try:
            attempt(failure)
        except unittest.SkipTest as skip:  # caught here, or it would skip the test
            return f"skipped: {skip}"
        except Exception as exc:
            return "raised" if exc is failure else f"raised another error: {exc!r}"
        return "swallowed"

    def test_every_raw_name_test_is_rerun_under_latin1(self):
        """RAW_NAME_TESTS lists every test that writes a raw-byte name, so none is left
        out of the Latin-1 rerun. A test counts as a writer if its source refers to
        ._write_bytes_name at all, called directly or through an alias; the skip-policy
        test, which only mocks the write, is the one known exception. Not seen: a writer
        reached by getattr with a string or from a helper method, and a test that writes a
        raw-byte name without the helper at all; write raw names through it."""
        def refers_to_writer(method) -> bool:
            tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
            return any(isinstance(node, ast.Attribute) and node.attr == "_write_bytes_name"
                       for node in ast.walk(tree))

        writers = {name for name, method in vars(PrOverlapTests).items()
                   if name.startswith("test_") and refers_to_writer(method)}
        writers.discard("test_raw_name_writes_skip_only_when_the_name_is_refused")
        self.assertTrue(writers, "no test refers to self._write_bytes_name")
        self.assertEqual(writers, set(self.RAW_NAME_TESTS))
        self.assertEqual(len(self.RAW_NAME_TESTS), len(writers), "a test is listed twice")

    # The child asserts its own file system encoding before it runs anything: the probe
    # runs in another process, and a child that drifted to UTF-8 or ASCII would pass. It
    # reports the tests it started and each one's outcome as one JSON line on stdout, after
    # a sentinel and on a line of its own, so the verdict rests neither on unittest's
    # verbose log, whose lines colour (FORCE_COLOR on Python 3.14+), a warning or a
    # docstring can change, nor on what a test may have written to stdout before it.
    _LATIN1_CHILD = (
        "import json, runpy, sys, unittest\n"
        "REPORT = 'LATIN1-CHILD-REPORT '\n"
        "enc = sys.getfilesystemencoding()\n"
        "if enc != 'iso8859-1':\n"
        "    sys.exit(f'child file system encoding is {enc!r}, not iso8859-1')\n"
        "path, names = sys.argv[1], sys.argv[2:]\n"
        "tests = runpy.run_path(path, run_name='latin1_child')['PrOverlapTests']\n"
        "started = []\n"
        "class Result(unittest.TextTestResult):\n"
        "    def startTest(self, test):\n"
        "        started.append(test._testMethodName)\n"
        "        super().startTest(test)\n"
        "result = unittest.TextTestRunner(stream=sys.stderr, verbosity=2,\n"
        "                                 resultclass=Result).run(\n"
        "    unittest.TestSuite(tests(name) for name in names))\n"
        "def name(test):  # a subTest's own test; a class fixture error by its description\n"
        "    test = getattr(test, 'test_case', test)\n"
        "    return getattr(test, '_testMethodName', str(test))\n"
        "print('\\n' + REPORT + json.dumps({\n"
        "    'started': started,\n"
        "    'failed': sorted({name(t) for t, _ in result.failures + result.errors}),\n"
        "    'skipped': {name(t): str(why) for t, why in result.skipped},\n"
        "    'other': sorted({name(t) for t, _ in result.expectedFailures}\n"
        "                    | {name(t) for t in result.unexpectedSuccesses})}))\n"
        "# unittest counts a skip as success; a skip is not a pass here, so the exit status\n"
        "# says so too, and a second, forged report line cannot hide it.\n"
        "sys.exit(0 if result.wasSuccessful() and not result.skipped else 1)\n")

    @needs_merge_tree
    def test_latin1_rerun_ignores_the_callers_io_encoding_and_working_dir(self):
        """The Latin-1 rerun passes when its caller has PYTHONIOENCODING set to a
        BOM-writing, non-ASCII encoding and runs from a directory holding a module that
        shadows the standard library: both once made it fail with nothing wrong. It needs
        Latin-1, so it skips where the rerun skips (or fails under HOLDSHORT_REQUIRE_LATIN1,
        through the rerun itself). Interpreter settings that only change how the nested
        runs report (PYTHONPATH, PYTHONVERBOSE, colour, warning filters) are cleared, so
        the verdict rests on the rerun alone."""
        if not sys.platform.startswith("linux"):
            self.skipTest("the Latin-1 rerun runs only on Linux")
        hostile = Path(self._tmp.name) / "caller"
        hostile.mkdir()
        (hostile / "random.py").write_text("raise SystemExit('shadowed random')\n",
                                           encoding="utf-8")
        test = "PrOverlapTests.test_raw_byte_names_hold_under_a_latin1_locale"
        cleared = {"PYTHONPATH", "PYTHONVERBOSE", "PYTHONWARNINGS", "PYTHONSAFEPATH",
                   "PYTHONSTARTUP", "FORCE_COLOR", "PYTHONWARNDEFAULTENCODING"}
        base = {k: v for k, v in os.environ.items() if k not in cleared}
        base.update(NO_COLOR="1", PYTHON_COLORS="0")

        def run_rerun(cwd: Path, encoding: str) -> tuple[int, str, str]:
            """(exit status, unittest's summary line, the run's stderr) for one rerun. The
            summary is the line right after unittest's "Ran N test(s) in" line, so text a
            startup or exit hook writes to stderr afterwards is not taken for it."""
            run = subprocess.run([sys.executable, str(TOOLS / "test_pr_overlap.py"), "-v",
                                  test], stdin=subprocess.DEVNULL, capture_output=True,
                                 cwd=cwd, env=dict(base, PYTHONIOENCODING=encoding),
                                 timeout=1500)
            log = run.stderr.decode(encoding, "replace")
            lines = log.splitlines()
            ran = [i for i, line in enumerate(lines)
                   if line.startswith("Ran ") and " in " in line]
            after = [line for line in lines[ran[-1] + 1:] if line.strip()] if ran else []
            return run.returncode, after[0] if after else "", log

        code, summary, log = run_rerun(Path(self._tmp.name), "utf-8")
        self.assertEqual(code, 0, log[-3000:])
        if summary != "OK":  # the rerun skipped: Latin-1 is not available here
            why = [line for line in log.splitlines() if "... skipped" in line]
            self._no_latin1(f"the Latin-1 rerun did not run ({summary or 'no summary'}): "
                            f"{why[-1].split('... skipped', 1)[1].strip() if why else log[-300:]}")
        code, summary, log = run_rerun(hostile, "utf-16")
        self.assertEqual((code, summary), (0, "OK"), log[-3000:])

    @needs_merge_tree
    def test_raw_byte_names_hold_under_a_latin1_locale(self):
        """The raw-name tests again, in a child whose locale is Latin-1. A locale whose
        encoding is neither UTF-8 nor ASCII, such as Latin-1, makes
        os.fsdecode(b"caf\\xe9.txt") differ from the name the tool reports ("café.txt",
        not "caf\\udce9.txt"); under UTF-8 and ASCII the two agree, so a run in either
        cannot catch a test that expects the locale's form. The locale is built with
        localedef into a temp dir. Linux only: macOS and Windows file names do not follow
        the locale. Skips where it cannot be built, unless HOLDSHORT_REQUIRE_LATIN1=1 (CI's
        Linux gate jobs), where it fails instead. Like the tests it reruns, it needs git
        2.38+ (merge-tree) and skips on older git even under HOLDSHORT_REQUIRE_LATIN1."""
        if not sys.platform.startswith("linux"):
            self.skipTest("file names follow the locale only on Linux here")
        loc = Path(self._tmp.name) / "locale"
        loc.mkdir()  # localedef writes the locale's directory but not its parent
        locale_name = "en_US.ISO-8859-1"
        try:
            # localedef can exit 1 for warnings and still write the locale, so its result
            # is judged below by the encoding a child gets, not by its exit code.
            built = subprocess.run(["localedef", "-i", "en_US", "-f", "ISO-8859-1",
                                    str(loc / locale_name)], capture_output=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self._no_latin1(f"localedef cannot run: {exc}")
        # PYTHONIOENCODING is pinned so an inherited one (utf-16, utf-8-sig) cannot garble
        # the probe's answer or the report. The child runs in the test's own temp dir,
        # because `python -c` imports from its working directory first and the child
        # imports much of the stdlib (a random.py there broke it); the probe, which
        # imports only sys, runs there too so the two stay alike.
        env = dict(os.environ, LOCPATH=str(loc), LC_ALL=locale_name, PYTHONUTF8="0",
                   PYTHONCOERCECLOCALE="0", PYTHONIOENCODING="utf-8")
        workdir = self._tmp.name
        probe = subprocess.run([sys.executable, "-c",
                                "import sys; print(sys.getfilesystemencoding())"],
                               stdin=subprocess.DEVNULL, capture_output=True, env=env,
                               cwd=workdir, timeout=120)
        answer = probe.stdout.decode("ascii", "replace").strip().splitlines()
        encoding = answer[-1] if answer else ""  # the last line: a site hook may print first
        if encoding != "iso8859-1":
            # A locale glibc cannot load falls back to C, an ASCII run.
            self._no_latin1(f"a Latin-1 locale gave file system encoding {encoding!r}; "
                            f"localedef exited {built.returncode}: "
                            f"{built.stderr.decode('utf-8', 'replace').strip()[-300:]}")
        child = subprocess.run([sys.executable, "-c", self._LATIN1_CHILD,
                                str(TOOLS / "test_pr_overlap.py"), *self.RAW_NAME_TESTS],
                               stdin=subprocess.DEVNULL, capture_output=True, env=env,
                               cwd=workdir, timeout=900)
        log = child.stderr.decode("utf-8", "replace")  # PYTHONIOENCODING above
        sentinel = "LATIN1-CHILD-REPORT "
        reports = [line[len(sentinel):] for line in
                   child.stdout.decode("ascii", "replace").splitlines()
                   if line.startswith(sentinel)]
        try:
            report = json.loads(reports[-1])
        except (IndexError, ValueError):
            self.fail(f"the Latin-1 child gave no report (exit {child.returncode}): {log[-3000:]}")
        # Each named test started exactly once, and none failed or ended otherwise.
        self.assertEqual((sorted(report["started"]), report["failed"], report["other"]),
                         (sorted(self.RAW_NAME_TESTS), [], []), log[-3000:])
        if report["skipped"]:  # the file system refused the names, as it would elsewhere
            self._no_latin1(f"the raw-name tests skipped under Latin-1: {report['skipped']}")
        self.assertEqual(child.returncode, 0, log[-3000:])

    @needs_merge_tree
    def test_a_carriage_return_in_a_name_keeps_its_identity(self):
        r = self.repo
        r.branch("a"); name = self._write_bytes_name(b"cr\rname.txt", "a\n"); r.commit("a")
        r.branch("b", "main"); self._write_bytes_name(b"cr\rname.txt", "b\n"); r.commit("b"); r.done()
        report = self.report("a", "b")
        pair = report["pairs"][0]
        self.assertEqual((pair["shared"], pair["conflicted"]), ([name], [name]))
        self.assertIn("CONFLICT in cr\\rname.txt", po.render(report, 3))

    @needs_merge_tree
    def test_distinct_non_utf8_names_stay_distinct(self):
        r = self.repo
        r.branch("a"); self._write_bytes_name(b"caf\xe9.txt", "a\n"); r.commit("a")
        r.branch("b", "main"); self._write_bytes_name(b"caf\xe8.txt", "b\n"); r.commit("b")
        r.done()
        # With lossy decoding both would read as one name and overlap.
        self.assertEqual(self.report("a", "b")["pairs"], [])

    @needs_merge_tree
    def test_one_non_utf8_name_on_both_sides_is_one_shared_path(self):
        r = self.repo
        r.branch("a"); name = self._write_bytes_name(b"caf\xe9.txt", "a\n"); r.commit("a")
        r.branch("b", "main"); self._write_bytes_name(b"caf\xe9.txt", "b\n"); r.commit("b"); r.done()
        pair = self.report("a", "b")["pairs"][0]
        self.assertEqual((pair["shared"], pair["conflicted"]), ([name], [name]))
        code, out, _ = run(r.root, "a", "b")
        self.assertIn("CONFLICT in caf\\xe9.txt", out)
        code, out, _ = run(r.root, "a", "b", "--json")
        self.assertEqual(json.loads(out)["pairs"][0]["shared"], [name])

    @needs_merge_tree
    def test_an_ascii_console_gets_escaped_names_and_the_right_exit_code(self):
        r = self.repo
        name = "caf\u00e9.txt"
        r.write(name, LINES); r.commit("add a non-ASCII name")
        r.branch("a"); r.edit_line(name, 2, "a"); r.commit("a")
        r.branch("b", "main"); r.edit_line(name, 18, "b"); r.commit("b")
        r.branch("c", "main"); r.edit_line(name, 2, "c"); r.commit("c"); r.done()
        env = dict(os.environ, PYTHONIOENCODING="ascii:strict", PYTHONUTF8="0", LC_ALL="C")

        def tool(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(TOOLS / "pr_overlap.py"), "--repo",
                                   str(r.root), "--base", "main", *map(_fs, argv)],
                                  capture_output=True, env=env)

        clean = tool("a", "b", "--fail-on-conflict")
        self.assertEqual(clean.returncode, po.EXIT_OK, clean.stderr)
        self.assertIn(b"caf\\xe9.txt", clean.stdout)
        self.assertIn(b"merges cleanly", clean.stdout)
        conflict = tool("a", "c", "--fail-on-conflict")
        self.assertEqual(conflict.returncode, po.EXIT_CONFLICT, conflict.stderr)
        self.assertIn(b"CONFLICT in caf\\xe9.txt", conflict.stdout)
        self.assertEqual(conflict.stderr, b"")
        usage = tool("a", "n\u00f6-such-branch")
        self.assertEqual(usage.returncode, po.EXIT_USAGE)
        # Under LC_ALL=C Python reads the argument's UTF-8 bytes as escapes; either
        # way the message names the ref and the stream can hold it.
        self.assertIn(b"-such-branch", usage.stderr)
        self.assertNotIn(b"Traceback", usage.stderr)
        as_json = tool("a", "c", "--json")
        self.assertEqual(as_json.returncode, po.EXIT_OK, as_json.stderr)
        self.assertEqual(json.loads(as_json.stdout)["pairs"][0]["conflicted"], [name])

    @needs_merge_tree
    def test_a_non_ascii_branch_found_by_glob_works_on_an_ascii_locale(self):
        r = self.repo
        r.branch("caf\u00e9"); r.edit_line("shared.txt", 5, "from cafe"); r.commit("cafe")
        r.branch("b", "main"); r.edit_line("shared.txt", 5, "from b"); r.commit("b"); r.done()
        env = dict(os.environ, PYTHONIOENCODING="ascii:strict", PYTHONUTF8="0", LC_ALL="C")

        def tool(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(TOOLS / "pr_overlap.py"), "--repo",
                                   str(r.root), "--base", "main", "--glob", "refs/heads/*",
                                   *map(_fs, argv)], capture_output=True, env=env)

        as_json = tool("--json", "--fail-on-conflict")
        # A traceback also exits 1, so the empty stderr is what proves it ran through.
        self.assertEqual(as_json.stderr, b"")
        self.assertEqual(as_json.returncode, po.EXIT_CONFLICT)
        report = json.loads(as_json.stdout)
        # Reported as git stores it, though argv under this locale held it as escapes.
        self.assertEqual(sorted(b["name"] for b in report["branches"]), ["b", "caf\u00e9", "main"])
        self.assertEqual([(p["a"], p["b"], p["merge"]) for p in report["pairs"]],
                         [("b", "caf\u00e9", po.CONFLICT)])
        text = tool("--fail-on-conflict")
        self.assertEqual(text.returncode, po.EXIT_CONFLICT, text.stderr)
        self.assertIn(b"b + caf\\xe9: 1 shared file - CONFLICT in shared.txt", text.stdout)
        self.assertEqual(text.stderr, b"")

    def test_a_failed_commit_count_is_a_usage_error_not_zero(self):
        r = self.repo
        r.branch("low"); r.write("low.txt", "l\n"); r.commit("low")
        r.branch("high"); r.write("high.txt", "h\n"); r.commit("high")
        r.branch("other", "main"); r.write("other2.txt", "o\n"); r.commit("other"); r.done()
        real = po._git

        def failing_rev_list(repo, *args, **kwargs):
            if args and args[0] == "rev-list":
                return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: bad revision")
            return real(repo, *args, **kwargs)

        po._git = failing_rev_list
        try:
            with self.assertRaises(po.UsageError) as caught:
                po.commits_between(r.root, "main", "high")
            self.assertIn("cannot count commits", str(caught.exception))
            code, _, err = run(r.root, "high", "low", "other")
        finally:
            po._git = real
        self.assertEqual(code, po.EXIT_USAGE)
        self.assertIn("cannot count commits", err)

    @unittest.skipIf(HAS_MERGE_TREE, "this git can merge; the fallback is not used")
    def test_without_merge_tree_every_merge_is_unknown_and_fails_the_check(self):
        r = self.repo
        r.branch("a"); r.write("a.txt", "a\n"); r.commit("a")
        r.branch("b", "main"); r.write("b.txt", "b\n"); r.commit("b"); r.done()
        report = self.report("a", "b")
        self.assertEqual([b["base_merge"] for b in report["branches"]], [po.UNKNOWN, po.UNKNOWN])
        self.assertEqual([p["merge"] for p in report["pairs"]], [po.UNKNOWN])
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, po.EXIT_UNKNOWN)
        self.assertIn("merge result UNKNOWN", out)

    def test_an_unanswerable_merge_is_unknown_never_clean(self):
        r = self.repo
        r.branch("a"); r.edit_line("shared.txt", 2, "a"); r.commit("a")
        r.branch("b", "main"); r.edit_line("shared.txt", 18, "b"); r.commit("b"); r.done()

        def cannot_merge(repo, a, b):
            return po.UNKNOWN, [], "git too old for merge-tree --write-tree"

        report = self.report("a", "b", merge=cannot_merge)
        self.assertEqual(report["pairs"][0]["merge"], po.UNKNOWN)
        self.assertEqual(po.exit_code(report, fail_on_conflict=True), po.EXIT_UNKNOWN)
        self.assertEqual(po.exit_code(report, fail_on_conflict=False), po.EXIT_OK)
        self.assertIn("merge result UNKNOWN (git too old", po.render(report, 3))

    def test_real_merge_tree_error_is_reported_as_unknown(self):
        # A missing object makes git merge-tree fail with neither 0 nor 1.
        state, conflicted, reason = po.simulate_merge(self.repo.root, "0" * 40, "HEAD")
        self.assertEqual((state, conflicted), (po.UNKNOWN, []))
        self.assertTrue(reason)

    def test_hot_files_need_the_threshold(self):
        r = self.repo
        for n, line in (("a", 2), ("b", 9), ("c", 16)):
            r.branch(n, "main"); r.edit_line("shared.txt", line, n); r.commit(n)
        r.done()
        report = self.report("a", "b", "c")
        self.assertEqual(po.hot_files(report, 3), {"shared.txt": ["a", "b", "c"]})
        self.assertEqual(po.hot_files(report, 4), {})
        self.assertEqual(len(report["pairs"]), 3)
        self.assertIn("Files changed by 3 or more branches:\n  shared.txt: a, b, c",
                      po.render(report, 3))

    @needs_merge_tree
    def test_long_file_lists_are_capped_in_text_but_whole_in_json(self):
        r = self.repo
        r.branch("a")
        for i in range(5):
            r.write(f"f{i}.txt", "a\n")
        r.commit("a")
        r.branch("b", "main")
        for i in range(5):
            r.write(f"f{i}.txt", "b\n")
        r.commit("b"); r.done()
        report = self.report("a", "b")
        text = po.render(report, 3, max_lines=2)
        self.assertIn("      f1.txt\n      ... and 3 more (--json lists all)", text)
        self.assertNotIn("f2.txt\n", text.split("CONFLICT in", 1)[1].split("\n", 1)[1])
        self.assertEqual(len(report["pairs"][0]["shared"]), 5)
        self.assertEqual(po.render(report, 3, max_lines=0).count("      f"), 5)
        # Hot spots rank the most-shared files first.
        r.branch("c", "main"); r.write("f4.txt", "c\n"); r.commit("c"); r.done()
        hot = po.render(self.report("a", "b", "c"), 3, max_lines=1)
        self.assertIn("Files changed by 3 or more branches:\n  f4.txt: a, b, c", hot)

    @needs_merge_tree
    def test_glob_and_json(self):
        r = self.repo
        r.branch("pr/1"); r.edit_line("shared.txt", 5, "1"); r.commit("1")
        r.branch("pr/2", "main"); r.edit_line("shared.txt", 5, "2"); r.commit("2"); r.done()
        code, out, _ = run(r.root, "--glob", "refs/heads/pr/*", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([b["name"] for b in data["branches"]], ["pr/1", "pr/2"])
        self.assertEqual(data["pairs"][0]["merge"], po.CONFLICT)
        self.assertEqual(data["hot"], {})
        self.assertEqual(data["base"]["sha"], r.git("rev-parse", "main").strip())

    def test_usage_errors_exit_3(self):
        r = self.repo
        r.branch("a"); r.write("a.txt", "a\n"); r.commit("a"); r.done()
        code, _, err = run(r.root, "a", "no-such-branch")
        self.assertEqual(code, po.EXIT_USAGE)
        self.assertIn("no-such-branch", err)
        self.assertEqual(run(r.root, "a")[0], po.EXIT_USAGE)
        self.assertEqual(run(r.root, "a", "a")[0], po.EXIT_USAGE)  # one branch, named twice
        not_repo = Path(self._tmp.name) / "plain"
        not_repo.mkdir()
        code, _, err = run(not_repo, "a", "b")
        self.assertEqual(code, po.EXIT_USAGE)
        self.assertIn("not a git repository", err)

    @needs_merge_tree
    def test_the_run_moves_no_ref_and_leaves_worktree_and_index_alone(self):
        r = self.repo
        r.branch("a"); r.edit_line("shared.txt", 5, "a"); r.commit("a")
        r.branch("b", "main"); r.edit_line("shared.txt", 5, "b"); r.commit("b"); r.done()
        r.write("untracked.txt", "keep me\n")
        before = (r.git("for-each-ref"), r.git("rev-parse", "HEAD"),
                  r.git("status", "--porcelain=v1", "-z"), r.git("ls-files", "-s"))
        self.assertEqual(run(r.root, "a", "b", "--fail-on-conflict")[0], po.EXIT_CONFLICT)
        after = (r.git("for-each-ref"), r.git("rev-parse", "HEAD"),
                 r.git("status", "--porcelain=v1", "-z"), r.git("ls-files", "-s"))
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
