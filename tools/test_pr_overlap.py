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
    and every merge is checked to come back UNKNOWN (exit 2), never clean. That
    check skips on newer git, unless HOLDSHORT_REQUIRE_OLD_GIT=1 (CI's
    gate-older-toolchain job, on Git 2.34) makes it fail there instead. Only an
    old git's own answer to the probe counts as old: a probe that fails any other
    way fails both kinds of test, and HOLDSHORT_REQUIRE_MERGE_TREE=1 (CI's
    regression-gate job) fails the real-merge tests on an old git.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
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


def probe_merge_tree(git: str = "git") -> tuple[bool | None, str]:
    """Whether `git` can simulate a merge (`git merge-tree --write-tree`, git 2.38+). Older git is supported: the
    tool then reports every merge as UNKNOWN.

    (True, "") when it can; (False, why) only when git answers as a git before 2.38 does (its merge-tree takes
    `--write-tree` for a revision: "fatal: unknown rev --write-tree"); (None, why) when the probe failed any other
    way. None never reads as an old git: the tests that need a real merge fail on it rather than skip (break test of
    0a24e32, F2, the class of GPT's F1 there)."""
    import shutil as _shutil
    tmp = tempfile.mkdtemp()
    # no GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, GIT_OBJECT_DIRECTORY or the like from the caller: the probe's init and
    # commit go to its own temp repository, never to one those name (break test of 715b753, H4). What the tests' own git
    # reads stays: every GIT_CONFIG_* (the config isolation, a GIT_CONFIG_SYSTEM) and GIT_EXEC_PATH, so the probe meets
    # the git the tests meet (break test of 527e39a, H-B)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") or k.startswith("GIT_CONFIG_") or k == "GIT_EXEC_PATH"}
    env.update(LC_ALL="C", LANGUAGE="")  # untranslated errors
    try:
        def run(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run([git, "-C", tmp, *args], env=env, capture_output=True, text=True, errors="replace",
                                  timeout=60)
        for step in (("init", "-q"),
                     ("-c", "user.name=Probe", "-c", "user.email=probe@example.invalid",
                      "commit", "-q", "--allow-empty", "-m", "probe")):
            p = run(*step)
            if p.returncode != 0:
                return None, f"git {' '.join(step)} exit {p.returncode}: {(p.stdout + p.stderr).strip()}"
        p = run("merge-tree", "--write-tree", "HEAD", "HEAD")
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"cannot run {git}: {e!r}"
    finally:
        _shutil.rmtree(tmp, ignore_errors=True)
    if p.returncode == 0:
        return True, ""
    why = f"git merge-tree --write-tree HEAD HEAD exit {p.returncode}: {(p.stdout + p.stderr).strip()}"
    if "unknown rev --write-tree" in p.stderr:
        return False, why
    return None, why


MERGE_TREE, MERGE_TREE_WHY = probe_merge_tree()
HAS_MERGE_TREE = MERGE_TREE is True
NO_MERGE_TREE = "git merge-tree --write-tree needs git 2.38 or later"


def merge_tree_verdict(found: bool | None, why: str, environ=None) -> str | None:
    """What a test that needs a real merge does with a probe result: None to run, "skip: ..." or "fail: ..."."""
    environ = os.environ if environ is None else environ
    if found is True:
        return None
    if found is None:
        return f"fail: the merge-tree probe failed, so it is unknown whether this git can merge: {why}"
    if environ.get("HOLDSHORT_REQUIRE_MERGE_TREE") == "1":
        return f"fail: HOLDSHORT_REQUIRE_MERGE_TREE=1, but {NO_MERGE_TREE}: {why}"
    return f"skip: {NO_MERGE_TREE}"


def needs_merge_tree(test):
    """Tests that check a real merge result need git 2.38+. On older git they are skipped, and the test that runs
    only there checks the UNKNOWN fallback instead. A failed probe, or HOLDSHORT_REQUIRE_MERGE_TREE=1 (CI's
    regression-gate job) on an old git, fails them."""
    import functools

    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        verdict = merge_tree_verdict(MERGE_TREE, MERGE_TREE_WHY)
        if verdict is not None:
            kind, _, message = verdict.partition(": ")
            if kind == "skip":
                raise unittest.SkipTest(message)
            raise AssertionError(message)
        return test(*args, **kwargs)
    return wrapper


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
        name = os.fsdecode(raw)
        try:
            (self.repo.root / name).write_text(text, encoding="utf-8")
        except (OSError, UnicodeError) as exc:  # e.g. macOS or Windows reject the name
            self.skipTest(f"this filesystem cannot hold {raw!r}: {exc}")
        return name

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

    def test_without_merge_tree_every_merge_is_unknown_and_fails_the_check(self):
        if MERGE_TREE is None:
            self.fail(f"the merge-tree probe failed, so it is unknown whether this git can merge: {MERGE_TREE_WHY}")
        if HAS_MERGE_TREE:
            if os.environ.get("HOLDSHORT_REQUIRE_OLD_GIT") == "1":
                self.fail("HOLDSHORT_REQUIRE_OLD_GIT=1, but this git can run "
                          "`git merge-tree --write-tree`, so the fallback is not tested")
            self.skipTest("this git can merge; the fallback is not used")
        r = self.repo
        r.branch("a"); r.write("a.txt", "a\n"); r.commit("a")
        r.branch("b", "main"); r.write("b.txt", "b\n"); r.commit("b"); r.done()
        report = self.report("a", "b")
        self.assertEqual([b["base_merge"] for b in report["branches"]], [po.UNKNOWN, po.UNKNOWN])
        self.assertEqual([p["merge"] for p in report["pairs"]], [po.UNKNOWN])
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, po.EXIT_UNKNOWN)
        self.assertIn("merge result UNKNOWN", out)

    @unittest.skipIf(sys.platform == "win32", "a bash script standing in for git is a POSIX setup")
    def test_only_git_answering_as_before_2_38_reads_as_an_old_git(self):
        # break test of 0a24e32, F2: the probe read any failure as a git before 2.38, so on a new git whose merge-tree
        # failed for another reason every real-merge test skipped and the suite passed. Now only an old git's own
        # answer is an old git; every other failure is None, which those tests fail on
        import shlex
        import shutil
        real = shutil.which("git")
        self.assertIsNotNone(real)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)

        def fake(name: str, body: str) -> str:
            path = root / name
            path.write_text(f"#!/bin/bash\n{body}\nexec {shlex.quote(real)} \"$@\"\n", encoding="utf-8")
            path.chmod(0o755)
            return str(path)
        on = 'for a in "$@"; do [ "$a" = {} ] && {{ echo "{}" >&2; exit {}; }}; done'
        old = fake("old-git", on.format("merge-tree", "fatal: unknown rev --write-tree", 128))
        broken = fake("broken-git", on.format("merge-tree", "fatal: something else", 128))
        no_init = fake("no-init-git", on.format("init", "fatal: cannot init", 128))
        no_commit = fake("no-commit-git", on.format("commit", "fatal: no commit", 128))
        found, why = probe_merge_tree(old)
        self.assertEqual(found, False, why)
        self.assertIn("unknown rev --write-tree", why)
        for git, said in ((broken, "something else"), (no_init, "cannot init"), (no_commit, "no commit")):
            found, why = probe_merge_tree(git)
            self.assertIsNone(found, f"{git}: {why}")
            self.assertIn(said, why)
        found, why = probe_merge_tree(str(root / "no-such-git"))
        self.assertIsNone(found, why)
        self.assertIsNone(merge_tree_verdict(True, "", {}))
        self.assertTrue(merge_tree_verdict(None, "x", {}).startswith("fail: "))
        self.assertTrue(merge_tree_verdict(False, "x", {}).startswith("skip: "))
        self.assertTrue(merge_tree_verdict(False, "x", {"HOLDSHORT_REQUIRE_MERGE_TREE": "1"}).startswith("fail: "))

    def test_the_merge_tree_probe_writes_to_no_repository_the_caller_names(self):
        # break test of 715b753, H4: the probe inherited GIT_DIR, so `GIT_DIR=<a repository> python
        # tools/test_pr_overlap.py` made its "probe" commit on that repository's branch
        import unittest.mock as mock
        r = self.repo
        r.branch("a"); r.edit_line("shared.txt", 2, "a"); r.commit("a"); r.done()
        git_dir = str(r.root / ".git")

        def state() -> str:
            return subprocess.run(["git", "--git-dir", git_dir, "for-each-ref", "--format=%(refname) %(objectname)"],
                                  capture_output=True, text=True, check=True).stdout
        def objects() -> str:
            return subprocess.run(["git", "--git-dir", git_dir, "count-objects", "-v"], capture_output=True, text=True,
                                  check=True).stdout
        before, objects_before = state(), objects()
        self.assertIn("refs/heads/a ", before)
        # every variable that names a repository or its parts, not only the three that move HEAD: with
        # GIT_OBJECT_DIRECTORY alone the probe's commit lands in the caller's object store (break test of 527e39a, H-A)
        with mock.patch.dict(os.environ, {"GIT_DIR": git_dir, "GIT_WORK_TREE": str(r.root),
                                          "GIT_INDEX_FILE": str(r.root / ".git" / "index"),
                                          "GIT_OBJECT_DIRECTORY": str(r.root / ".git" / "objects"),
                                          "GIT_COMMON_DIR": git_dir}):
            found, why = probe_merge_tree()
        self.assertEqual(found, MERGE_TREE, why)
        self.assertEqual(state(), before)
        self.assertEqual(objects(), objects_before)
        with mock.patch.dict(os.environ, {"GIT_OBJECT_DIRECTORY": str(r.root / ".git" / "objects")}):
            found, why = probe_merge_tree()
        self.assertEqual(found, MERGE_TREE, why)
        self.assertEqual(objects(), objects_before)

    def test_a_failed_merge_tree_probe_fails_a_real_merge_test_never_skips_it(self):
        # break test of 715b753, H3: the fake gits above check what the probe answers and what merge_tree_verdict makes
        # of it, but not what a test marked needs_merge_tree does with it. Each answer, run through the decorator
        # itself: a failed probe fails the test and runs none of it, never skips it
        import unittest.mock as mock
        ran = []
        marked = needs_merge_tree(lambda: ran.append(1))

        def outcome() -> str:
            try:
                marked()
            except unittest.SkipTest:
                return "skip"
            except AssertionError:
                return "fail"
            return "ran"
        for found, require, want in ((True, False, "ran"), (None, False, "fail"), (None, True, "fail"),
                                     (False, True, "fail"), (False, False, "skip")):
            ran.clear()
            with self.subTest(found=found, require=require), \
                    mock.patch.dict(needs_merge_tree.__globals__, {"MERGE_TREE": found, "MERGE_TREE_WHY": "the probe"}), \
                    mock.patch.dict(os.environ):
                os.environ.pop("HOLDSHORT_REQUIRE_MERGE_TREE", None)
                if require:
                    os.environ["HOLDSHORT_REQUIRE_MERGE_TREE"] = "1"
                self.assertEqual(outcome(), want)
                self.assertEqual(ran, [1] if want == "ran" else [])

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
