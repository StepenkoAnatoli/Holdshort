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
    and every merge is checked to come back UNKNOWN (exit 2), never clean. That
    check skips on newer git, unless HOLDSHORT_REQUIRE_OLD_GIT=1 (CI's
    gate-older-toolchain job, on Git 2.34) makes it fail there instead. Only an
    old git's own answer to the probe counts as old: a probe that fails any other
    way fails both kinds of test, and HOLDSHORT_REQUIRE_MERGE_TREE=1 (CI's
    regression-gate job) fails the real-merge tests on an old git.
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
import re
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
            return subprocess.run([git, "-C", tmp, *args], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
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


def _is_raw_literal(node: ast.AST) -> bool:
    """A literal that spells a raw file name: bytes with a byte that is not printable
    ASCII (DEL included), or a str holding a surrogate escape (what os.fsdecode makes of
    such bytes) or a control character other than a tab or a line feed (a carriage
    return in a name, say: Windows refuses it, so its test must skip there, not error)."""
    if not isinstance(node, ast.Constant):
        return False
    if isinstance(node.value, bytes):
        return any(b < 0x20 or b > 0x7e for b in node.value)
    if not isinstance(node.value, str):
        return False
    return any("\ud800" <= c <= "\udfff" or (c < " " and c not in "\t\n") or c == "\x7f"
               for c in node.value)


def _target_names(target: ast.AST) -> set:
    """The names an assignment target binds: A, and each name in A, B or [A, *B]; none
    for D[key] or obj.attr, whose own names (D, key, obj) are only read."""
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    if isinstance(target, (ast.Tuple, ast.List)):
        return {name for elt in target.elts for name in _target_names(elt)}
    return set()


def raw_name_writers(source: str, class_name: str, writer: str = "_write_bytes_name") -> set:
    """The test methods of class `class_name` in `source` that write a raw-byte name.

    Parsed from the whole file, not method by method, so no method's source has to dedent
    on its own. A method writes if it refers to `writer` (as an attribute on anything, an
    alias, or getattr's string), holds a raw literal, or names a class or module constant
    whose value holds one; or if it refers to another method of the class that writes,
    followed through any number of helpers, whatever they are reached through (self,
    cls, type(self), the class, super()) and whether static, class or plain methods. A
    writing setUp or setUpClass makes every test a writer.

    It is a heuristic over names, not a data-flow analysis. Not seen: a raw name built at
    run time (bytes([0xe9]), "caf\\xe9".encode("latin-1"), a writer name assembled from
    parts), a class-body alias of the writer, a helper outside the class or inherited from
    a base, and a second class of the same name (the first is read). Over-seen, so a
    check fails loudly: a helper or constant whose name another object's attribute also
    has (a writing helper called `write`), and a test that names a writing test in a
    string."""
    tree = ast.parse(source)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)

    def holds_raw(node: ast.AST) -> bool:
        return any(_is_raw_literal(n) for n in ast.walk(node))

    def assigned(body) -> set:
        names = set()
        for stmt in body:
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None \
                    and holds_raw(stmt.value):
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                names |= {name for target in targets for name in _target_names(target)}
        return names

    raw_globals, raw_attrs = assigned(tree.body), assigned(cls.body)
    methods = {node.name: node for node in cls.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name != writer}

    def writes_directly(fn: ast.AST) -> bool:
        for node in ast.walk(fn):
            if isinstance(node, ast.Attribute) and node.attr in raw_attrs | {writer}:
                return True
            if isinstance(node, ast.Name) and node.id in raw_globals:
                return True
            if isinstance(node, ast.Constant) and node.value == writer:
                return True
            if _is_raw_literal(node):
                return True
        return False

    def referred(fn: ast.AST) -> set:
        return {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)} | \
               {n.value for n in ast.walk(fn)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)}

    writing = {name for name, fn in methods.items() if writes_directly(fn)}
    while True:  # a method that refers to a writing method writes too
        more = {name for name, fn in methods.items()
                if name not in writing and referred(fn) & writing}
        if not more:
            break
        writing |= more
    tests = {name for name in methods if name.startswith("test_")}
    if writing & {"setUp", "setUpClass"}:
        return tests
    return writing & tests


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

    # Tests raw_name_writers flags that write no raw name: the skip-policy test mocks the
    # write. The list check requires each entry to be flagged, so a stale one fails it.
    NOT_RAW_NAME_WRITERS = ("test_raw_name_writes_skip_only_when_the_name_is_refused",)

    def test_every_raw_name_test_is_rerun_under_latin1(self):
        """RAW_NAME_TESTS lists every test that writes a raw-byte name (raw_name_writers,
        run on this file), so none is left out of the Latin-1 rerun. NOT_RAW_NAME_WRITERS
        names the tests that mention the writer, or hold such bytes, for other reasons: a
        new test that holds binary data for another purpose fails this check loudly until
        it is added there."""
        source = Path(__file__).read_text(encoding="utf-8")
        flagged = raw_name_writers(source, "PrOverlapTests")
        self.assertLessEqual(set(self.NOT_RAW_NAME_WRITERS), flagged,
                             "an entry in NOT_RAW_NAME_WRITERS is no longer flagged: drop it")
        writers = flagged - set(self.NOT_RAW_NAME_WRITERS)
        self.assertTrue(writers, "no test writes a raw-byte name")
        self.assertEqual(writers, set(self.RAW_NAME_TESTS))
        self.assertEqual(len(self.RAW_NAME_TESTS), len(writers), "a test is listed twice")

    def test_raw_name_writer_detection_sees_every_path(self):
        """raw_name_writers on a class of its own, one test per way a raw name can be
        written, so each detection path is tested even when no real test takes it, and
        a method whose own source does not dedent (a column-0 line in a string) is read."""
        source = textwrap.dedent(r"""
            import os
            RAW_GLOBAL = b"caf\xe9.txt"
            class K:
                RAW = b"caf\xe9.txt"
                RAW_NAMES = (b"caf\xe9.txt",)
                RAW_ANN: bytes = b"\xe9"
                RAW_A, PLAIN_B = b"\xe9", b"b"
                PLAIN_C = b"plain.txt"
                TABLE = {}
                KEY = "k"
                TABLE[KEY] = b"\xe9"
                def _write_bytes_name(self, raw): pass
                async def _async_helper(self): self._write_bytes_name(b"x", "y")
                def _helper(self): self._write_bytes_name(b"x", "y")
                def _helper2(self): self._helper()
                @staticmethod
                def _static(root): (root / os.fsdecode(b"caf\xe9.txt")).write_text("x")
                @classmethod
                def _klass(cls): cls._helper
                def test_direct(self): self._write_bytes_name(b"x", "y")
                def test_alias(self):
                    w = self._write_bytes_name
                    w(b"x", "y")
                def test_getattr(self): getattr(self, "_write_bytes_name")(b"x", "y")
                def test_helper(self): self._helper()
                def test_helper_of_helper(self): self._helper2()
                def test_static_helper(self): K._static(self.root)
                def test_classmethod_helper(self): type(self)._klass()
                def test_super(self): super()._helper()
                def test_bytes_literal(self): os.fsdecode(b"cr\rname")
                def test_surrogate_str(self): open("caf\udce9.txt", "w")
                def test_class_constant(self): os.fsdecode(self.RAW)
                def test_module_constant(self): os.fsdecode(RAW_GLOBAL)
                def test_getattr_helper(self): getattr(self, "_helper")()
                def test_tuple_constant(self): os.fsdecode(self.RAW_NAMES[0])
                def test_annotated_constant(self): os.fsdecode(self.RAW_ANN)
                def test_unpacked_constant(self): os.fsdecode(self.RAW_A)
                def test_async_helper(self): self._async_helper()
                def test_del_byte(self): os.fsdecode(b"x\x7f")
                def test_cr_str(self): open("cr\rname.txt", "w")
                def test_del_str(self): open("x\x7f", "w")
                def test_nul_str(self): open("x\x00", "w")
                def test_col0(self):
                    note = 'COL0'
                    return note
                def test_plain(self): self.assertEqual(1, 1)
                def test_printable_bytes(self): os.fsdecode(b"plain.txt")
                def test_plain_constant(self): os.fsdecode(self.PLAIN_C)
                def test_newline_and_tab_str(self): print("a\tb\n")
                def test_reads_a_subscript_key(self): print(self.KEY)
        """).replace("'COL0'", "'''\nat column 0\n'''")
        found = raw_name_writers(source, "K")
        self.assertEqual(found, {"test_direct", "test_alias", "test_getattr", "test_helper",
                                 "test_helper_of_helper", "test_static_helper",
                                 "test_classmethod_helper", "test_super",
                                 "test_bytes_literal", "test_surrogate_str",
                                 "test_class_constant", "test_module_constant",
                                 "test_getattr_helper", "test_tuple_constant",
                                 "test_annotated_constant", "test_unpacked_constant",
                                 "test_async_helper", "test_del_byte", "test_cr_str",
                                 "test_del_str", "test_nul_str"})
        every_test = {line.split("(")[0].split()[-1] for line in source.splitlines()
                      if line.lstrip().startswith("def test_")}
        for fixture in ("    def setUp(self): self._helper()\n",
                        "    @classmethod\n    def setUpClass(cls): cls._helper2(cls)\n"):
            with self.subTest(fixture=fixture.strip()):
                with_fixture = source.replace("    def test_plain(self):",
                                              fixture + "    def test_plain(self):")
                self.assertEqual(raw_name_writers(with_fixture, "K"), every_test)

    # Interpreter settings a child Python must not inherit: each changes what the child
    # imports, prints or runs, not what the tests check (a shadowing PYTHONPATH, no
    # safe-path or a forced one, an interactive prompt, import timing, colour, warnings as
    # errors, asserts stripped, Windows file names in the ANSI code page, allocator or
    # refcount dumps, a module imported before site on debug builds; PYTHONNOUSERSITE too, so -s alone keeps the user site out and the
    # runner meta-test can tell). PYTHONHOME and
    # PYTHONPLATLIBDIR stay: an installation can need them to start at all.
    CHILD_ENV_CLEARED = ("PYTHONPATH", "PYTHONSAFEPATH", "PYTHONSTARTUP", "PYTHONINSPECT",
                         "PYTHONVERBOSE", "PYTHONWARNINGS", "PYTHONWARNDEFAULTENCODING",
                         "PYTHONPROFILEIMPORTTIME", "PYTHONDEVMODE", "FORCE_COLOR",
                         "PYTHONOPTIMIZE", "PYTHONLEGACYWINDOWSFSENCODING",
                         "PYTHONMALLOCSTATS", "PYTHONDUMPREFS", "PYTHONSHOWREFCOUNT",
                         "PYTHONNOUSERSITE", "PYTHON_PRESITE")

    @staticmethod
    def _tool_cmd() -> list:
        """The command that runs tools/pr_overlap.py in a test: -s keeps user-site hooks,
        which could write to the stderr a test requires empty, out of it."""
        return [sys.executable, "-s", str(TOOLS / "pr_overlap.py")]

    @classmethod
    def _child_env(cls, **extra: str) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in cls.CHILD_ENV_CLEARED}
        env.update(NO_COLOR="1", PYTHON_COLORS="0", PYTHONIOENCODING="utf-8")
        env.update(extra)
        return env

    # The runner every child Python uses to run tests from this file: `python -s -c
    # _TEST_RUNNER <file> <expected fs encoding, or -> <test names...>`. It drops its working
    # directory from sys.path (`-c` puts it first, and a random.py there once broke the
    # child), checks its own file system encoding before running anything when one is
    # given (the probe runs in another process), and reports the tests it started and each
    # one's outcome as one JSON line on stdout after a sentinel, on a line of its own, so
    # the verdict rests neither on unittest's log (colour, warnings, hooks writing to
    # stderr) nor on what a test wrote to stdout before it. Only a plain pass exits 0: a
    # skip or an expected failure, which unittest counts as success, exits 1, so a forged
    # report printed later (an exit hook, say) cannot hide one; `-s` keeps user-site .pth
    # hooks out. What it cannot stop: a test that prints a forged report and then calls
    # os._exit(0) runs in the same process and can forge anything.
    _TEST_RUNNER = (
        "import sys\n"
        "if sys.path and sys.path[0] in ('', '.'):\n"
        "    del sys.path[0]\n"
        "import json, runpy, unittest\n"
        "REPORT = 'TEST-RUNNER-REPORT '\n"
        "path, want, names = sys.argv[1], sys.argv[2], sys.argv[3:]\n"
        "enc = sys.getfilesystemencoding()\n"
        "if want != '-' and enc != want:\n"
        "    sys.exit(f'child file system encoding is {enc!r}, not {want}')\n"
        "tests = runpy.run_path(path, run_name='test_runner_child')['PrOverlapTests']\n"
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
        "plain = result.wasSuccessful() and not (result.skipped or result.expectedFailures)\n"
        "sys.exit(0 if plain else 1)\n")

    def _run_tests(self, path: Path, names, *, cwd, env: dict, want: str = "-",
                   timeout: int = 900) -> tuple[int, dict | None, str]:
        """Run `names` from the test file at `path` through _TEST_RUNNER: (exit status,
        the report or None if there was none, the child's stderr)."""
        # PYTHONIOENCODING may carry an error handler ("utf-8:strict"); the codec is the
        # part before it. Every caller pins it through _child_env.
        encoding = env.get("PYTHONIOENCODING", "utf-8").split(":")[0] or "utf-8"
        run = subprocess.run([sys.executable, "-s", "-c", self._TEST_RUNNER, str(path), want,
                              *names], stdin=subprocess.DEVNULL, capture_output=True,
                             cwd=cwd, env=env, timeout=timeout)
        sentinel = "TEST-RUNNER-REPORT "
        reports = [line[len(sentinel):] for line in
                   run.stdout.decode(encoding, "replace").splitlines()
                   if line.startswith(sentinel)]
        try:
            report = json.loads(reports[-1])
        except (IndexError, ValueError):
            report = None
        return run.returncode, report, run.stderr.decode(encoding, "replace")

    def test_the_test_runner_reports_what_ran_and_fails_a_skip(self):
        """_TEST_RUNNER's verdict, on a small test file of its own: a pass exits 0; a skip,
        a failure, an error, a failing subTest, an expected failure and an unexpected
        success each exit 1 and are reported; a forged report printed at exit cannot hide
        a skip; a wrong file system encoding stops it before any test runs (no test leaves
        its marker) while the child's own encoding lets them run; a random.py in its
        working directory does not shadow the stdlib the sample imports; and the child
        sees none of CHILD_ENV_CLEARED, no user site and no working directory on sys.path,
        though every one of those variables was set when its environment was made."""
        tmp = Path(self._tmp.name)
        sample = tmp / "sample_tests.py"
        marker = tmp / "ran.marker"
        # Spelled out here, not read from CHILD_ENV_CLEARED, so a name dropped from that
        # list is caught rather than dropped from the check too.
        cleared = ("PYTHONPATH", "PYTHONSAFEPATH", "PYTHONSTARTUP", "PYTHONINSPECT",
                   "PYTHONVERBOSE", "PYTHONWARNINGS", "PYTHONWARNDEFAULTENCODING",
                   "PYTHONPROFILEIMPORTTIME", "PYTHONDEVMODE", "FORCE_COLOR",
                   "PYTHONOPTIMIZE", "PYTHONLEGACYWINDOWSFSENCODING",
                   "PYTHONMALLOCSTATS", "PYTHONDUMPREFS", "PYTHONSHOWREFCOUNT",
                   "PYTHONNOUSERSITE", "PYTHON_PRESITE")
        self.assertEqual(set(self.CHILD_ENV_CLEARED), set(cleared))
        sample.write_text(textwrap.dedent(f"""\
            import atexit, os, random, sys, unittest
            MARKER = {str(marker)!r}
            CLEARED = {cleared!r}
            class PrOverlapTests(unittest.TestCase):
                def test_pass(self):
                    open(MARKER, "a").close()
                def test_skip(self): self.skipTest("why")
                def test_fail(self): self.fail("no")
                def test_error(self): raise RuntimeError("boom")
                def test_sub(self):
                    with self.subTest(i=1): self.fail("sub")
                @unittest.expectedFailure
                def test_xfail(self): self.fail("expected")
                @unittest.expectedFailure
                def test_xpass(self): pass
                def test_forge(self):
                    atexit.register(print, 'TEST-RUNNER-REPORT {{"started": ["test_forge"], '
                                    '"failed": [], "skipped": {{}}, "other": []}}')
                    self.skipTest("hidden")
                def test_env(self):
                    self.assertEqual([v for v in CLEARED if v in os.environ], [])
                    self.assertEqual(sys.flags.no_user_site, 1)
                    self.assertNotIn(sys.path[0], ("", "."))
            """), encoding="utf-8")
        (tmp / "random.py").write_text("raise SystemExit('shadowed random')\n",
                                       encoding="utf-8")
        # A variable that is not cleared rides along, so the check also shows _child_env
        # read the live environment (one copied at import would pass without it).
        with mock.patch.dict(os.environ, {"HOLDSHORT_KEPT_PROBE": "kept",
                                          **{name: "1" for name in cleared}}):
            self.assertLessEqual(set(cleared), set(os.environ))
            env = self._child_env()
        self.assertEqual([name for name in cleared if name in env], [])
        self.assertEqual(env.get("HOLDSHORT_KEPT_PROBE"), "kept")

        def verdict(*names: str, want: str = "-"):
            code, report, log = self._run_tests(sample, names, cwd=tmp, env=env, want=want)
            return code, report

        empty = {"failed": [], "skipped": {}, "other": []}
        self.assertEqual(verdict("test_pass"), (0, dict(empty, started=["test_pass"])))
        self.assertTrue(marker.exists())
        self.assertEqual(verdict("test_env"), (0, dict(empty, started=["test_env"])))
        handler_env = self._child_env(PYTHONIOENCODING="utf-8:strict")
        code, report, log = self._run_tests(sample, ["test_pass"], cwd=tmp, env=handler_env)
        self.assertEqual((code, report), (0, dict(empty, started=["test_pass"])), log)
        self.assertEqual(verdict("test_skip"),
                         (1, dict(empty, started=["test_skip"], skipped={"test_skip": "why"})))
        for failing in ("test_fail", "test_error", "test_sub"):
            self.assertEqual(verdict(failing),
                             (1, dict(empty, started=[failing], failed=[failing])))
        for other in ("test_xfail", "test_xpass"):
            self.assertEqual(verdict(other), (1, dict(empty, started=[other], other=[other])))
        code, report = verdict("test_forge")  # the forged report comes last and wins,
        self.assertEqual((code, report["skipped"]), (1, {}))  # but the exit status holds
        # A name no codec has: the child's encoding can differ from this process's (-X utf8
        # is not passed on, and the C locale turns UTF-8 mode on), so one derived from
        # sys.getfilesystemencoding() here could be the child's own. Stopped before any
        # test runs: no marker. The child's own encoding, asked of a child, runs them.
        marker.unlink()
        self.assertEqual(verdict("test_pass", want="no-such-encoding"), (1, None))
        self.assertFalse(marker.exists())
        own = subprocess.run([sys.executable, "-s", "-c",
                              "import sys; print(sys.getfilesystemencoding())"],
                             stdin=subprocess.DEVNULL, capture_output=True, env=env, cwd=tmp,
                             timeout=120).stdout.decode("ascii", "replace").split()[-1]
        self.assertEqual(verdict("test_pass", want=own), (0, dict(empty, started=["test_pass"])))
        self.assertTrue(marker.exists())

    @needs_merge_tree
    def test_latin1_rerun_ignores_the_callers_io_encoding_and_working_dir(self):
        """The Latin-1 rerun passes when its caller has PYTHONIOENCODING set to a
        BOM-writing, non-ASCII encoding and runs from a directory holding a module that
        shadows the standard library: both once made it fail with nothing wrong. It needs
        Latin-1, so it skips where the rerun skips (or fails under HOLDSHORT_REQUIRE_LATIN1,
        through the rerun itself). Each rerun goes through _TEST_RUNNER, so its verdict is
        the runner's report and exit status, not unittest's log. The working directory is
        ignored because the runner drops it from sys.path (which the second run checks);
        the rerun also runs its own children in its temp dir, which this does not check."""
        if not sys.platform.startswith("linux"):
            self.skipTest("the Latin-1 rerun runs only on Linux")
        hostile = Path(self._tmp.name) / "caller"
        hostile.mkdir()
        (hostile / "random.py").write_text("raise SystemExit('shadowed random')\n",
                                           encoding="utf-8")
        test = "test_raw_byte_names_hold_under_a_latin1_locale"
        here = TOOLS / "test_pr_overlap.py"
        code, report, log = self._run_tests(here, [test], cwd=Path(self._tmp.name),
                                            env=self._child_env(), timeout=1500)
        self.assertIsNotNone(report, log[-3000:])
        self.assertEqual((report["started"], report["failed"], report["other"]),
                         ([test], [], []), log[-3000:])
        if report["skipped"]:  # the rerun did not run its tests here
            self._no_latin1(f"the Latin-1 rerun skipped: {report['skipped'][test]}")
        self.assertEqual(code, 0, log[-3000:])
        code, report, log = self._run_tests(
            here, [test], cwd=hostile, env=self._child_env(PYTHONIOENCODING="utf-16"),
            timeout=1500)
        self.assertEqual((code, report),
                         (0, {"started": [test], "failed": [], "skipped": {}, "other": []}),
                         log[-3000:])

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
        2.38+ (merge-tree): on older git it skips, even under HOLDSHORT_REQUIRE_LATIN1, unless
        HOLDSHORT_REQUIRE_MERGE_TREE=1 (CI's regression-gate job) fails it, as a failed merge-tree
        probe does."""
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
        # The probe and the child get _child_env (PYTHONIOENCODING pinned, so an inherited
        # utf-16 cannot garble their output, and import-changing settings cleared), run
        # with -s, and run in the test's own temp dir.
        env = self._child_env(LOCPATH=str(loc), LC_ALL=locale_name, PYTHONUTF8="0",
                              PYTHONCOERCECLOCALE="0")
        workdir = self._tmp.name
        probe = subprocess.run([sys.executable, "-s", "-c",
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
        code, report, log = self._run_tests(TOOLS / "test_pr_overlap.py", self.RAW_NAME_TESTS,
                                            cwd=workdir, env=env, want="iso8859-1")
        if report is None:
            self.fail(f"the Latin-1 child gave no report (exit {code}): {log[-3000:]}")
        # Each named test started exactly once, and none failed or ended otherwise.
        self.assertEqual((sorted(report["started"]), report["failed"], report["other"]),
                         (sorted(self.RAW_NAME_TESTS), [], []), log[-3000:])
        if report["skipped"]:  # the file system refused the names, as it would elsewhere
            self._no_latin1(f"the raw-name tests skipped under Latin-1: {report['skipped']}")
        self.assertEqual(code, 0, log[-3000:])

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
        # _child_env, so an inherited PYTHONVERBOSE or PYTHONINSPECT cannot write to the
        # stderr these checks require empty.
        env = self._child_env(PYTHONIOENCODING="ascii:strict", PYTHONUTF8="0", LC_ALL="C")

        def tool(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run([*self._tool_cmd(), "--repo",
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
        # _child_env, so an inherited PYTHONVERBOSE or PYTHONINSPECT cannot write to the
        # stderr these checks require empty.
        env = self._child_env(PYTHONIOENCODING="ascii:strict", PYTHONUTF8="0", LC_ALL="C")

        def tool(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run([*self._tool_cmd(), "--repo",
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
                                  capture_output=True, text=True, encoding="utf-8", check=True).stdout
        def objects() -> str:
            return subprocess.run(["git", "--git-dir", git_dir, "count-objects", "-v"], capture_output=True, text=True, encoding="utf-8",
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

    @unittest.skipIf(sys.platform == "win32", "a bash script standing in for git is a POSIX setup")
    def test_the_merge_tree_probe_keeps_what_the_tests_git_reads(self):
        # break test of ed65670, H3: 4945744 made the probe keep every GIT_CONFIG_* and GIT_EXEC_PATH, as the tests' own
        # git does, but no test held it there: back to keeping only GIT_CONFIG_GLOBAL and GIT_CONFIG_NOSYSTEM, the suite
        # stayed green. A git standing in on PATH logs what reaches it; a repository variable must not
        import shlex
        import shutil
        import unittest.mock as mock
        real = shutil.which("git")
        self.assertIsNotNone(real)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        log = root / "env.log"
        fake = root / "git"
        fake.write_text("#!/bin/bash\n"
                        f'printf "%s|%s|%s\\n" "${{GIT_CONFIG_SYSTEM-unset}}" "${{GIT_EXEC_PATH-unset}}" '
                        f'"${{GIT_DIR-unset}}" >> {shlex.quote(str(log))}\n'
                        f'exec {shlex.quote(real)} "$@"\n', encoding="utf-8")
        fake.chmod(0o755)
        exec_path = subprocess.run([real, "--exec-path"], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
        system = root / "system.gitconfig"
        system.write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_SYSTEM": str(system), "GIT_EXEC_PATH": exec_path,
                                          "GIT_DIR": str(root / "not-a-repo")}):
            found, why = probe_merge_tree(str(fake))
        self.assertEqual(found, MERGE_TREE, why)
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines, "the probe never ran the git standing in")
        self.assertEqual(set(lines), {f"{system}|{exec_path}|unset"})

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

    def test_expected_skips_fail_a_run_whose_skips_differ(self):
        """HOLDSHORT_EXPECTED_SKIPS and the entry point's exit status: a skip mismatch,
        a failure or an error exits 1, a run with nothing run exits 5, an exact match 0;
        names are stripped; a fixture-level skip is named, not a crash; only the tests
        that ran are held to the list, but a name that is no test fails it."""
        me = self._testMethodName

        def result_with(*, skip=(), fail=False, error=False, ran=1):
            result = unittest.TestResult()
            result.testsRun = ran
            for test in skip:
                result.addSkip(test, "why")
            if fail:
                result.failures.append((self, "x"))
            if error:
                result.errors.append((self, "x"))
            return result

        skipped = result_with(skip=[self])
        self.assertEqual(_skip_mismatch(skipped, None), "")
        self.assertEqual(_skip_mismatch(skipped, me), "")
        self.assertEqual(_skip_mismatch(skipped, f" {me} , "), "")  # stripped
        self.assertIn("skipped but not expected", _skip_mismatch(skipped, ""))
        self.assertIn("expected but not skipped", _skip_mismatch(skipped, f"{me},test_other"))
        self.assertEqual(_skip_mismatch(skipped, f"{me},test_other", ran={me}), "")
        self.assertIn("named but not a test ['test_gone']",
                      _skip_mismatch(skipped, f"{me},test_gone", ran={me}, known={me}))
        holder = unittest.suite._ErrorHolder("setUpClass (PrOverlapTests)")
        self.assertIn("setUpClass (PrOverlapTests)",
                      _skip_mismatch(result_with(skip=[holder]), ""))
        self.assertEqual(_exit_code(result_with(), ""), 0)
        self.assertEqual(_exit_code(result_with(fail=True), ""), 1)
        self.assertEqual(_exit_code(result_with(error=True), ""), 1)
        self.assertEqual(_exit_code(result_with(), "mismatch"), 1)
        self.assertEqual(_exit_code(result_with(ran=0), ""), 5)
        self.assertEqual(_exit_code(result_with(ran=0, skip=[self]), ""), 0)
        self.assertEqual(_exit_code(result_with(ran=0, error=True), ""), 1)
        expected_failure = result_with()
        expected_failure.addExpectedFailure(self, (None, None, None))
        self.assertEqual(_exit_code(expected_failure, ""), 1)
        # And the file's own entry point applies it, on one plain test.
        here = TOOLS / "test_pr_overlap.py"

        def entry(expected: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, "-s", str(here),
                                   "PrOverlapTests.test_usage_errors_exit_3"],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=600,
                                  env=self._child_env(HOLDSHORT_EXPECTED_SKIPS=expected))

        other_skip = "test_without_merge_tree_every_merge_is_unknown_and_fails_the_check"
        run = entry(other_skip)  # listed, but it did not run here: no mismatch
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", "replace")[-2000:])
        run = entry("test_usage_errors_exit_3")  # ran and passed, but listed as a skip
        self.assertEqual(run.returncode, 1, run.stderr.decode("utf-8", "replace")[-2000:])
        self.assertIn(b"expected but not skipped ['test_usage_errors_exit_3']", run.stderr)
        run = entry("test_nothing")
        self.assertEqual(run.returncode, 1)
        self.assertIn(b"named but not a test ['test_nothing']", run.stderr)

    def _entry_with(self, patch: str, *args: str, expected: str | None = None) -> tuple:
        """This file's own entry point, run on a copy with `patch` put before it: its exit
        status, stderr and stdout."""
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("pr_overlap.py", "git_env.py"):
                (Path(tmp) / name).write_bytes((TOOLS / name).read_bytes())
            source = Path(__file__).read_text(encoding="utf-8")
            main = '\nif __name__ == "__main__":\n'
            self.assertEqual(source.count(main), 1)
            copy = Path(tmp) / "test_pr_overlap.py"
            copy.write_text(source.replace(main, "\n" + textwrap.dedent(patch) + "\n" + main), encoding="utf-8")
            env = self._child_env()
            env.pop("HOLDSHORT_EXPECTED_SKIPS", None)
            if expected is not None:
                env["HOLDSHORT_EXPECTED_SKIPS"] = expected
            run = subprocess.run([sys.executable, "-s", str(copy), *args], stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=600, env=env)
            return run.returncode, run.stderr.decode("utf-8", "replace"), run.stdout.decode("utf-8", "replace")

    # Two quick tests of this file, replaced in a copy by ones that print and then fail.
    FAIL_TWO = """
        def _fail(self):
            seen = "a-local"
            print("printed-by-the-test")
            self.fail("on purpose")
        PrOverlapTests.test_usage_errors_exit_3 = PrOverlapTests.test_glob_and_json = _fail
        """
    TWO = ("PrOverlapTests.test_glob_and_json", "PrOverlapTests.test_usage_errors_exit_3")

    def test_an_expected_failure_fails_the_run_and_is_named(self):
        mark = """
            for _name in ("test_glob_and_json", "test_usage_errors_exit_3"):
                setattr(PrOverlapTests, _name, unittest.expectedFailure(getattr(PrOverlapTests, _name)))
            """
        code, err, _ = self._entry_with(textwrap.dedent(self.FAIL_TWO) + textwrap.dedent(mark), *self.TWO)
        self.assertEqual(code, 1, err)
        self.assertIn("expected failures count as failures here: "
                      "['test_glob_and_json', 'test_usage_errors_exit_3']", err)
        code, err, _ = self._entry_with(mark, self.TWO[1])  # it passes: an unexpected success
        self.assertEqual(code, 1, err)

    def test_a_full_run_with_the_list_set_must_start_every_test(self):
        keep_one = """
            def load_tests(loader, tests, pattern):
                return unittest.TestSuite([PrOverlapTests("test_usage_errors_exit_3")])
            """
        code, err, _ = self._entry_with(keep_one, expected="")
        self.assertEqual(code, 1, err)
        self.assertIn("never ran ['test_", err)
        self.assertIn(f"'{self._testMethodName}'", err)  # one that did not run, whatever tests the class gains
        self.assertNotIn("'test_usage_errors_exit_3'", err)
        self.assertEqual(self._entry_with(keep_one)[0], 0)  # no list, no check
        for chosen in (("PrOverlapTests.test_usage_errors_exit_3",), ("-k", "test_usage_errors")):
            with self.subTest(chosen=chosen):  # a chosen part of the file is held to no more
                code, err, _ = self._entry_with("", *chosen, expected="")
                self.assertEqual(code, 0, err)
        only_one = """
            for _name in [n for n in vars(PrOverlapTests) if n.startswith("test_") and n != "test_usage_errors_exit_3"]:
                delattr(PrOverlapTests, _name)
            """
        for chosen in ((), ("PrOverlapTests",)):
            with self.subTest(chosen=chosen):
                code, err, _ = self._entry_with(only_one, *chosen, expected="")
                self.assertEqual(code, 0, err)

    def test_the_entry_point_keeps_unittests_own_options(self):
        code, err, out = self._entry_with(self.FAIL_TWO, *self.TWO)
        self.assertEqual((code, "FAILED (failures=2)" in err, "printed-by-the-test" in out), (1, True, True), err)
        self.assertIn(" ... FAIL", err)  # verbose unless -q says otherwise
        code, err, _ = self._entry_with(self.FAIL_TWO, "-f", *self.TWO)
        self.assertEqual((code, "FAILED (failures=1)" in err), (1, True), err)
        passing = 'PrOverlapTests.test_glob_and_json = lambda self: print("printed-by-the-test")'
        for option, shown in (((), True), (("-b",), False)):  # a passing test: a failing one's output is shown anyway
            code, err, out = self._entry_with(passing, *option, self.TWO[0])
            self.assertEqual((code, "printed-by-the-test" in out), (0, shown), err)
        code, err, _ = self._entry_with(self.FAIL_TWO, "--locals", *self.TWO)
        self.assertEqual((code, "seen = 'a-local'" in err), (1, True), err)
        code, err, _ = self._entry_with(self.FAIL_TWO, "-q", *self.TWO)
        self.assertEqual((code, " ... FAIL" in err), (1, False), err)

    @staticmethod
    def _ci_steps(text: str) -> list:
        """(name, HOLDSHORT_EXPECTED_SKIPS values) of each step of a workflow that runs this
        file, itself or through the gate; comment lines do not count."""
        found = []
        for step in text.split("\n      - ")[1:]:
            lines = [line.strip() for line in step.splitlines() if not line.lstrip().startswith("#")]
            # By name, whatever starts it: python3, a path with \\, -m, a loop over suites. Not test_run_regression.
            if any(re.search(r"(?<!\w)(test_pr_overlap|run_regression)\b", line) for line in lines):
                found.append((lines[0].partition("name: ")[2] or lines[0],
                              [line.partition(":")[2].partition("  #")[0].strip().strip('"')
                               for line in lines if line.startswith("HOLDSHORT_EXPECTED_SKIPS:")]))
        return found

    def _check_ci_steps(self, text: str) -> None:
        steps = self._ci_steps(text)
        self.assertGreaterEqual(len(steps), 5, f"steps that run this file are no longer found: {steps}")
        for name, lists in steps:
            self.assertEqual(len(lists), 1, (
                f"the step {name!r} runs tools/test_pr_overlap.py (itself or through tools/run_regression.py), so a "
                "new skip there would pass unseen. Add HOLDSHORT_EXPECTED_SKIPS to its env, once: the tests that may "
                "skip there, comma-separated. On Linux with git 2.38 or later that is "
                "test_without_merge_tree_every_merge_is_unknown_and_fails_the_check"))
            names = [n for n in lists[0].split(",") if n]
            self.assertEqual([n for n in names if not hasattr(PrOverlapTests, n)], [], f"no such test, in {name!r}")
            self.assertEqual(len(names), len(set(names)), f"a test is listed twice in {name!r}")

    def test_every_ci_step_that_runs_this_file_lists_its_skips(self):
        """A step that runs this file without HOLDSHORT_EXPECTED_SKIPS lets a new skip pass
        there unseen. Another step is welcome, with its own list."""
        workflow = TOOLS.parent / ".github/workflows/regression-gate.yml"
        if not workflow.exists():  # in CI, where the skips are listed, this skip fails the run
            self.skipTest("no .github/workflows/regression-gate.yml beside this copy of tools/")
        text = workflow.read_text(encoding="utf-8")
        self._check_ci_steps(text)
        skips = '          HOLDSHORT_EXPECTED_SKIPS: "test_without_merge_tree_every_merge_is_unknown_and_fails_the_check"\n'
        step = ("\n      - name: One more gate\n        env:\n          HOLDSHORT_REQUIRE_LATIN1: \"1\"\n" + skips +
                "        run: python tools/run_regression.py\n")
        self._check_ci_steps(text + step)
        for bad, says in ((step.replace(skips, ""), "'One more gate' runs .* Add HOLDSHORT_EXPECTED_SKIPS to its env"),
                          (step.replace(skips, skips + skips), "to its env, once"),
                          (step.replace("without_merge", "no_merge"), "no such test, in 'One more gate'"),
                          (step.replace('the_check"', 'the_check,test_glob_and_json,test_glob_and_json"'), "listed twice")):
            with self.subTest(says=says), self.assertRaisesRegex(AssertionError, says):
                self._check_ci_steps(text + bad)
        for command in ("python3 tools/test_pr_overlap.py", "python tools/run_regression.py", "py -3.12 tools\\test_pr_overlap.py",
                        "python -m tools.run_regression", "cd tools && ./run_regression.py",
                        "for suite in test_task_ids test_pr_overlap; do python tools/$suite.py; done"):
            with self.subTest(command=command), self.assertRaisesRegex(AssertionError, "'One more gate' runs"):
                self._check_ci_steps(text + f"\n      - name: One more gate\n        run: {command}\n")
        self._check_ci_steps(text + "\n      - name: Another test\n        run: python tools/test_run_regression.py\n")
        with self.assertRaisesRegex(AssertionError, "no longer found"):
            self._check_ci_steps(text.replace("\n      - ", "\n     - "))

    def test_the_tool_runs_in_the_ascii_console_tests_ignore_the_user_site(self):
        """The ASCII-console tests require the tool's stderr to be empty, so they start it
        through _tool_cmd, which passes -s: a user-site .pth that prints cannot reach it."""
        cmd = self._tool_cmd()
        self.assertEqual(cmd[:3], [sys.executable, "-s", str(TOOLS / "pr_overlap.py")])
        run = subprocess.run([*cmd[:2], "-c", "import sys; print(sys.flags.no_user_site)"],
                             capture_output=True, env=self._child_env(), timeout=120)
        self.assertEqual(run.stdout.strip(), b"1")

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


def _skipped_name(test) -> str:
    """A skipped test's method name: a subTest's own test, and a class or module fixture
    that skipped (an _ErrorHolder, with no method name) by its description."""
    test = getattr(test, "test_case", test)
    return getattr(test, "_testMethodName", str(test))


def _skip_mismatch(result: unittest.TestResult, expected: str | None,
                   ran: set | None = None, known: set | None = None, full: bool = False) -> str:
    """With HOLDSHORT_EXPECTED_SKIPS set (comma-separated test names, as CI sets it for
    each platform), what differs between the tests that skipped and those named; "" when
    they match or the variable is unset. A test that starts skipping on a platform, or
    stops, then fails the run instead of passing unseen. Names are stripped. Only the
    tests that ran (`ran`, when given) are held to the list, so a run of a few named
    tests is not failed for the rest; a listed name that is no test at all (`known`, when
    given) still fails it, so a renamed or deleted test cannot leave the list silently.
    A `full` run, with nothing chosen on the command line, must have run every known test.
    An empty value means no test may skip; unset means no check."""
    if expected is None:
        return ""
    want = {name.strip() for name in expected.split(",") if name.strip()}
    problems = []
    if known is not None and want - known:
        problems.append(f"named but not a test {sorted(want - known)}")
    got = {_skipped_name(test) for test, _ in result.skipped}
    if full and known is not None and ran is not None and known - ran - got:
        problems.append(f"never ran {sorted(known - ran - got)}")
    if ran is not None:
        want &= ran
    if got != want:
        problems.append(f"skipped but not expected {sorted(got - want)}, "
                        f"expected but not skipped {sorted(want - got)}")
    return "HOLDSHORT_EXPECTED_SKIPS: " + "; ".join(problems) if problems else ""


def _exit_code(result: unittest.TestResult, mismatch: str) -> int:
    """The entry point's exit status: 1 if a test failed or errored, as expected or not
    (unittest passes an expected failure, which would hide a real one), or the skips are
    not those expected; 5 if no test ran or skipped (on every Python this file supports,
    3.10 and 3.11 included, whose unittest.main exits 0 there); else 0. A class fixture
    that errors with no test run exits 1, not 5."""
    if not result.wasSuccessful() or result.expectedFailures or mismatch:
        return 1
    return 5 if result.testsRun == 0 and not result.skipped else 0


class _RecordingResult(unittest.TextTestResult):
    """A result that keeps the method name of every test it starts: unittest drops each
    test from its suite once run, so the suite cannot say afterwards what ran."""
    started: set = set()

    def startTest(self, test):
        _RecordingResult.started.add(getattr(test, "_testMethodName", str(test)))
        super().startTest(test)


class _Runner(unittest.TextTestRunner):
    """Given to unittest.main as a class: it ignores -f, -b, -q and --locals for an object."""
    resultclass = _RecordingResult


if __name__ == "__main__":
    program = unittest.main(verbosity=2, exit=False, testRunner=_Runner)
    known = {name for name in vars(PrOverlapTests) if name.startswith("test_")}
    mismatch = _skip_mismatch(program.result, os.environ.get("HOLDSHORT_EXPECTED_SKIPS"),
                              ran=_RecordingResult.started, known=known,
                              full=not program.testNames and not program.testNamePatterns)
    if mismatch:
        print(mismatch, file=sys.stderr)
    if program.result.expectedFailures:
        print("expected failures count as failures here: "
              f"{sorted({_skipped_name(test) for test, _ in program.result.expectedFailures})}", file=sys.stderr)
    sys.exit(_exit_code(program.result, mismatch))
