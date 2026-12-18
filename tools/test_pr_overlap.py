#!/usr/bin/env python3
"""Tests for tools/pr_overlap.py, the clash check for branches built in parallel.

Every fixture is a throwaway repository under a temp dir, built with real git
commits, so the stacking, diff and merge answers are git's own:

  * branches that change different files are reported as not overlapping (exit 0);
  * two branches that change the same line are a CONFLICT naming that path, and
    --fail-on-conflict exits 1;
  * two branches that change different parts of one file overlap but merge cleanly;
  * a file that changed in base after a branch was cut is that branch's conflict
    with the base, not the pair's, and still fails --fail-on-conflict;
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
  * a path with spaces and non-ASCII letters arrives intact;
  * when git cannot simulate a merge the pair is UNKNOWN, never clean, and
    --fail-on-conflict exits 2;
  * files changed by three or more branches are listed as hot spots;
  * long file lists are capped in the text report, never in --json;
  * --glob picks up refs by pattern, and --json prints the same answers;
  * an unknown ref, a non-repository and fewer than two branches exit 3;
  * the run moves no ref and leaves the index and worktree as they were.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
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
        proc = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True,
                              text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
        return proc.stdout

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def branch(self, name: str, start: str = "HEAD") -> None:
        """Start a branch from `start`, by default from the branch checked out now."""
        self.git("switch", "-q", "-c", name, start)

    def edit_line(self, path: str, number: int, text: str) -> None:
        lines = (self.root / path).read_text(encoding="utf-8").splitlines(keepends=True)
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

    def test_disjoint_branches_do_not_overlap(self):
        r = self.repo
        r.branch("a"); r.write("a.txt", "a\n"); r.commit("a")
        r.branch("b", "main"); r.write("b.txt", "b\n"); r.commit("b"); r.done()
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, 0)
        self.assertIn("No two independent branches change the same file.", out)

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

    def test_same_file_different_regions_merges_cleanly(self):
        r = self.repo
        r.branch("a"); r.edit_line("shared.txt", 2, "from a"); r.commit("a")
        r.branch("b", "main"); r.edit_line("shared.txt", 18, "from b"); r.commit("b"); r.done()
        pair = self.report("a", "b")["pairs"][0]
        self.assertEqual((pair["shared"], pair["merge"]), (["shared.txt"], po.CLEAN))
        code, out, _ = run(r.root, "a", "b", "--fail-on-conflict")
        self.assertEqual(code, 0)
        self.assertIn("merges cleanly", out)

    def test_a_conflict_with_newer_base_is_the_branch_s_own_not_the_pair_s(self):
        r = self.repo
        r.branch("old"); r.edit_line("shared.txt", 5, "old"); r.write("both.txt", "1\n2\n3\n4\n5\n")
        r.commit("old")
        r.git("switch", "-q", "main"); r.edit_line("shared.txt", 5, "main moved"); r.commit("main moves")
        r.branch("new"); r.write("both.txt", "1\n2\n3\n4\n5\nsix\n"); r.commit("new"); r.done()
        report = self.report("old", "new")
        pair = report["pairs"][0]
        self.assertEqual((pair["shared"], pair["merge"], pair["conflicted"]),
                         (["both.txt"], po.CONFLICT, ["both.txt"]))
        old = next(b for b in report["branches"] if b["name"] == "old")
        new = next(b for b in report["branches"] if b["name"] == "new")
        self.assertEqual((old["base_merge"], old["base_conflicted"]), (po.CONFLICT, ["shared.txt"]))
        self.assertEqual((new["base_merge"], new["base_conflicted"]), (po.CLEAN, []))
        # shared.txt conflicts too when the two branches are merged with each other,
        # but it is old's clash with main, so it is not listed as theirs.
        self.assertNotIn("shared.txt", pair["conflicted"])
        out = run(r.root, "old", "new")[1]
        self.assertIn("Already conflict with the base on their own (rebase these first):\n"
                      "  old: CONFLICT in shared.txt", out)

    def test_base_drift_alone_leaves_the_pair_clean_but_still_fails_the_check(self):
        r = self.repo
        r.branch("old"); r.edit_line("shared.txt", 5, "old"); r.write("both.txt", "a\n" * 10)
        r.commit("old")
        r.git("switch", "-q", "main"); r.edit_line("shared.txt", 5, "main moved"); r.commit("main moves")
        r.branch("new"); r.write("both.txt", "a\n" * 10); r.commit("new"); r.done()
        report = self.report("old", "new")
        pair = report["pairs"][0]
        self.assertEqual((pair["merge"], pair["conflicted"]), (po.CLEAN, []))
        self.assertEqual(po.exit_code(report, fail_on_conflict=True), po.EXIT_CONFLICT)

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

    def test_stacked_branch_overlaps_an_independent_branch_through_its_own_files(self):
        r = self.repo
        r.branch("low"); r.write("low.txt", "l\n"); r.commit("low")
        r.branch("high"); r.edit_line("shared.txt", 3, "high"); r.commit("high")
        r.branch("side", "main"); r.edit_line("shared.txt", 3, "side"); r.commit("side"); r.done()
        pairs = self.report("low", "high", "side")["pairs"]
        self.assertEqual([(p["a"], p["b"], p["merge"]) for p in pairs],
                         [("high", "side", po.CONFLICT)])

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

    def test_path_with_spaces_and_non_ascii_letters_arrives_intact(self):
        r = self.repo
        name = "docs/מסמך with space.md"
        r.branch("a"); r.write(name, "a\n"); r.commit("a")
        r.branch("b", "main"); r.write(name, "b\n"); r.commit("b"); r.done()
        pair = self.report("a", "b")["pairs"][0]
        self.assertEqual((pair["shared"], pair["conflicted"]), ([name], [name]))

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
