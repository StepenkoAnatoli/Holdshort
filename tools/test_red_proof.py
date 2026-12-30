#!/usr/bin/env python3
"""Tests for tools/red_proof.py, which shows that a regression test fails without its fix and passes with it.

Every case runs the real command on a throwaway repository of two commits: `calc.py` (or `calc.mjs`) with a bug, then
the fix with its test. Proven are only a test that fails at the named assertion on the old commit and passes on the
fix; a missing, doubled, skipped or expected-to-fail test, an import, set-up or tear-down error, another assertion, one
in the code under test, a time-out and a run without a result are inconclusive, whatever the test prints. The user's
checkout and .git stay as they were, no process and no temporary folder is left, also after a signal, and the report
names no local path. One case proves a real fix of this repository. The Node cases skip without Node, except on CI.
"""
from __future__ import annotations

import contextlib
import importlib.util
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
TOOL = TOOLS / "red_proof.py"

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location("git_env", TOOLS / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

BUG = "def add(a, b):\n    return a - b\n"
FIX = "def add(a, b):\n    return a + b\n"
WANT = "self.assertEqual(calc.add(1, 2), 3)"
CANARY = "not passed on"
# an object that lives until Python takes the modules apart, after the result is written
LAST = "class Last:\n    __del__ = {}\nsys.last = Last()"


def suite(body: str, *, top: str = "", methods: str = "") -> str:
    """A test file with one class T and one test, test_add."""
    return (f"import os, sys, time, unittest\nimport calc\n{textwrap.dedent(top)}\nclass T(unittest.TestCase):\n"
            f"{textwrap.indent(textwrap.dedent(methods), '    ')}\n"
            f"    def test_add(self):\n{textwrap.indent(textwrap.dedent(body), '        ')}\n")


class Repo(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="test-red-proof-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(os.path.realpath(folder.name))
        self.repo, self.tmp = self.folder / "user's repo", self.folder / "tmp"
        self.repo.mkdir()
        self.tmp.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.invalid")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict) -> str:
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def two(self, test: str, *, bug: str = BUG, fix: str = FIX, name: str = "test_calc.py", code: str = "calc.py") -> None:
        self.old = self.commit({code: bug})
        self.new = self.commit({code: fix, name: test})

    def command(self, *args: str, test: str = "test_calc.py::T.test_add", text: str = WANT, fix: str = "HEAD") -> list[str]:
        return [sys.executable, str(TOOL), "--test", test, "--assert", text, "--fix", fix, *args]

    def env(self) -> dict:
        # a caller's PYTHONUNBUFFERED would hide what happens to buffered output
        return {**{k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}, "TMPDIR": str(self.tmp), "TEMP": str(self.tmp), "TMP": str(self.tmp),
                "ANTHROPIC_API_KEY": CANARY, "LC_CANARY": CANARY, "LC_TIME": "C", "PYTHONPATH": str(self.repo)}

    def prove(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
        p = subprocess.run(self.command(*args, **kwargs), cwd=self.repo, env=self.env(), capture_output=True, text=True,
                           encoding="utf-8", timeout=300)
        self.assertNotIn("Traceback", p.stdout)
        self.assertNotIn(str(self.folder), p.stdout, "a local path in the report")
        self.assertEqual(os.listdir(self.tmp), [], "the temporary folder is left")
        return p

    def expect(self, code: int, words: str, *args: str, **kwargs) -> subprocess.CompletedProcess:
        p = self.prove(*args, **kwargs)
        said = f"{p.stdout}\n{p.stderr}"
        self.assertEqual(p.returncode, code, said)
        self.assertIn(words, p.stdout, said)
        self.assertEqual("PROVEN:" in p.stdout, code == 0, said)
        return p


class Python(Repo):
    def test_a_fix_is_proven_with_both_full_hashes(self):
        self.two(suite(WANT))
        p = self.expect(0, "red proof: PROVEN: fails without the fix, passes with it")
        self.assertIn(f"without:   {self.old} (the fix's first parent): it fails at the intended assertion", p.stdout)
        self.assertIn(f"with:      {self.new}: it passes", p.stdout)
        self.assertIn("test_calc.py::T.test_add", p.stdout)
        self.assertRegex(p.stdout, r"test file: test_calc\.py of the fix, sha256 [0-9a-f]{64}")
        # a bare name, and a commit named by a short hash with an --old further back
        self.commit({"other.txt": "x"})
        self.expect(0, self.old, "--old", self.old[:12], test="test_calc.py::test_add", fix="HEAD~1")

    def test_a_test_that_passes_without_the_fix_proves_nothing(self):
        self.two(suite("self.assertEqual(calc.add(0, 0), 0)"))
        self.expect(1, "it passes", text="self.assertEqual(calc.add(0, 0), 0)")

    def test_a_fix_that_fails_its_test_is_not_proven(self):
        self.two(suite(WANT), fix="def add(a, b):\n    return 7\n")
        p = self.expect(1, "NOT PROVEN")
        self.assertIn(f"{self.new}: it fails at the intended assertion", p.stdout)

    def test_another_assertion_is_inconclusive(self):
        self.two(suite(f"self.assertEqual(calc.add(5, 5), 10)\n{WANT}"))
        self.expect(2, "another assertion")

    def test_an_assertion_of_the_code_under_test_is_not_the_intended_one(self):
        # the named line is in the stack, as the caller, but did not raise; also where the two have one line number
        line = suite(WANT).split("\n").index("        " + WANT) + 1
        for lines_before in (0, line - 2):
            with self.subTest(lines_before):
                self.two(suite(WANT), bug="\n" * lines_before + "def add(a, b):\n    assert a > b\n")
                self.expect(2, "another assertion")
                self.git("rm", "-q", "test_calc.py")

    def test_errors_are_inconclusive(self):
        for what, test, words in (
                ("import", suite(WANT, top="import nowhere_at_all"), "could not be loaded"),
                ("exit on import", suite(WANT, top="sys.exit(0)"), "could not be loaded"),
                ("error in the test", suite(f"calc.nothing\n{WANT}"), "an error"),
                ("setUp", suite(WANT, methods="def setUp(self):\n    raise OSError('x')"), "an error"),
                ("setUpClass", suite(WANT, methods="@classmethod\ndef setUpClass(cls):\n    raise OSError('x')"), "an error"),
                ("tearDown beside the assertion", suite(WANT, methods="def tearDown(self):\n    raise OSError('x')"), "an error"),
                ("tearDownClass", suite(WANT, methods="@classmethod\ndef tearDownClass(cls):\n    raise OSError('x')"), "an error"),
                ("tearDown asserts", suite(WANT, methods="def tearDown(self):\n    self.assertTrue(calc.add(0, 0))"), "in a set-up, a tear-down"),
                ("no result", suite(f"os._exit(0)\n{WANT}"), "without a result")):
            with self.subTest(what):
                self.two(test)
                self.expect(2, words)
                self.git("rm", "-q", "test_calc.py")

    def test_a_test_that_does_not_run_as_one_is_inconclusive(self):
        for what, test, words in (
                ("skip", suite(f"self.skipTest('x')\n{WANT}"), "skipped"),
                ("skip in setUpClass", suite(WANT, methods="@classmethod\ndef setUpClass(cls):\n    raise unittest.SkipTest('x')"), "skipped"),
                ("a skipped part", suite(f"with self.subTest(1):\n    self.skipTest('x')\n{WANT}"), "skipped"),
                ("expectedFailure", suite(WANT).replace("    def test_add", "    @unittest.expectedFailure\n    def test_add"), "expected failure"),
                ("defined twice", suite(WANT) + f"\n    def test_add(self):\n        {WANT}\n", "more than one test"),
                ("missing", suite(WANT).replace("test_add", "test_other"), "not in the test file's class")):
            with self.subTest(what):
                self.two(test)
                self.expect(2, words)
                self.git("rm", "-q", "test_calc.py")

    def test_the_intended_assertion_counts_only_while_the_test_runs(self):
        # Codex on b02258b8: the named line failed in setUpClass, and a test that never ran was "proven"
        check = "def check(self=None):\n    unittest.TestCase().assertEqual(calc.add(1, 2), 3)"
        line = "unittest.TestCase().assertEqual(calc.add(1, 2), 3)"
        for what, methods, body in (
                ("setUpClass", "@classmethod\ndef setUpClass(cls):\n    check()", "check()"),
                ("tearDownClass", "@classmethod\ndef tearDownClass(cls):\n    check()", "pass"),
                ("setUp", "def setUp(self):\n    check()", "check()"),
                ("tearDown", "def tearDown(self):\n    check()", "pass"),
                ("tearDown beside the test", "def tearDown(self):\n    check()", "check()"),
                ("addCleanup", "", "self.addCleanup(check)"),
                ("doCleanups", "", "self.addCleanup(check)\nself.doCleanups()"),
                ("tearDown calls the test's code", "done = 0\ndef tearDown(self):\n    type(self).test_add(self)",
                 "if self.done:\n    check()\nself.done = 1"),
                ("subTest in setUp", "def setUp(self):\n    with self.subTest():\n        check()", "check()")):
            with self.subTest(what):
                self.two(suite(body, top=check, methods=methods))
                self.expect(2, "in a set-up, a tear-down", text=line)
                self.git("rm", "-q", "test_calc.py")
        for what, top in (("setUpModule", "def setUpModule():\n    check()"), ("tearDownModule", "def tearDownModule():\n    check()"),
                          ("a decorator", "def deco(f):\n    def g(self):\n        check()\n        f(self)\n    return g")):
            with self.subTest(what):
                test = suite("check()", top=f"{check}\n{top}")
                self.two(test.replace("    def test_add", "    @deco\n    def test_add") if "deco" in top else test)
                self.expect(2, "in a set-up, a tear-down", text=line)
                self.git("rm", "-q", "test_calc.py")
        # the same helper called by the test alone, through a decorator too
        for top, mark in ((check, ""), (check + "\nfrom unittest import mock", "    @mock.patch('os.getcwd')\n"),
                          (check + "\ndef deco(f):\n    return lambda self: f(self)", "    @deco\n")):
            with self.subTest(mark):
                self.two(suite("check()", top=top).replace("    def test_add(self", mark + "    def test_add(self" + (", _" if "mock" in mark else "")))
                self.expect(0, "PROVEN", text=line)
                self.git("rm", "-q", "test_calc.py")

    def test_asynchronous_tests(self):
        def case(body, methods="", base="unittest.IsolatedAsyncioTestCase"):
            return suite(body, methods=methods).replace("unittest.TestCase", base).replace("def test_add", "async def test_add")
        self.two(case(f"import asyncio\nawait asyncio.sleep(0)\n{WANT}"))
        self.expect(0, "PROVEN")
        self.git("rm", "-q", "test_calc.py")
        self.two(case("await self.check()", f"async def check(self):\n    {WANT}\nasync def asyncSetUp(self):\n    await self.check()"))
        self.expect(2, "in a set-up, a tear-down")
        # never awaited: the body does not run, and unittest passes it (an error from Python 3.14 on for a generator)
        for test in (case(WANT, base="unittest.TestCase"), suite(f"{WANT}\nyield")):
            self.git("rm", "-q", "test_calc.py")
            self.two(test)
            self.expect(2, "INCONCLUSIVE")

    def test_an_inherited_test_is_judged_as_the_classs_own(self):
        # Codex on 80b2ccbf: it had no bounds, so a failure in its decorator was proof, and its subTest() was refused
        check = "import functools\ndef check():\n    unittest.TestCase().assertEqual(calc.add(1, 2), 3)\n"
        text = "unittest.TestCase().assertEqual(calc.add(1, 2), 3)"
        plain = "def deco(f):\n    def g(self):\n        {}\n        f(self)\n    return g\n"
        wrapped = plain.replace("    def g", "    @functools.wraps(f)\n    def g")
        kinds = {"": (0, "PROVEN"), plain.format("check()"): (2, "in a set-up, a tear-down"),
                 wrapped.format("check()"): (2, "in a set-up, a tear-down"), plain.format("pass"): (0, "PROVEN"),
                 wrapped.format("pass"): (0, "PROVEN"),
                 # on the fix it leaves the test out, and returns as if it had passed
                 plain.format("if calc.add(1, 2) == 3: return"): (2, "did not run to its end")}
        for asynchronous in (False, True):
            for body in ("self.want()", "with self.subTest(1):\n    self.want()"):
                for top, (code, words) in kinds.items():
                    if asynchronous and "wraps" not in top and top:
                        continue
                    base = suite(body, top=check + top)
                    base = base.replace("class T(", "class Base(").replace("    def test_add", ("    @deco\n" if top else "") + "    def test_add")
                    if asynchronous:
                        base = (base.replace("unittest.TestCase)", "unittest.IsolatedAsyncioTestCase)").replace("def test_add", "async def test_add")
                                .replace("def g", "async def g").replace(" f(self)", " await f(self)"))
                    own = "class T({}Base):\n    def want(self):\n        check()\n"
                    head = "import unittest\nimport base, calc\n" + check
                    with self.subTest(body, top=top, asynchronous=asynchronous, file="the same"):
                        self.two(base + "\n" + own.format(""))
                        self.expect(code, words, text=text)
                    with self.subTest(body, top=top, asynchronous=asynchronous, file="another"):
                        self.git("rm", "-q", "test_calc.py")
                        self.commit({"base.py": base, "calc.py": BUG})
                        self.new = self.commit({"calc.py": FIX, "test_calc.py": head + own.format("base.")})
                        # a decorator of the other file fails there, not at a line of the test file
                        self.expect(code, words, text=text)
                    self.git("rm", "-q", "test_calc.py")

    def test_a_test_whose_own_code_cannot_be_told_is_inconclusive(self):
        made = f"def made(self):\n    {WANT}"
        for what, test in (("set by code", suite("pass", top=made).replace("test_add", "test_b") + "\nT.test_add = made\n"),
                           ("one of two", "import unittest\nimport calc\nclass Base(unittest.TestCase):\n    if calc:\n        def test_add(self):\n"
                            f"            {WANT}\n    else:\n        def test_add(self):\n            pass\nclass T(Base):\n    pass\n"),
                           ("set on a subclass", suite("pass", top=made).replace("test_add", "test_b") + "\nclass U(T):\n    pass\nU.test_add = made\nT = U\n")):
            with self.subTest(what):
                self.two(test)
                self.expect(2, "own code cannot be told")
                self.git("rm", "-q", "test_calc.py")

    def test_the_run_waits_for_the_tests_threads(self):
        # Codex on 80b2ccbf: the result was written first, and the failure of a thread that ended later was lost
        late = "import threading\ndef late():\n    time.sleep(0.5)\n    {}\n"
        for what, top, words in (
                ("a thread", late.format("assert False"), "a thread or a callback of the test failed"),
                ("a thread of a thread", late.format("threading.Thread(target=calc.nothing).start()"), "a thread or a callback"),
                ("one that ends well", late.format("pass"), "PROVEN")):
            with self.subTest(what):
                self.two(suite(f"threading.Thread(target=late).start()\n{WANT}", top=top))
                self.expect(0 if words == "PROVEN" else 2, words)
                self.git("rm", "-q", "test_calc.py")
        # an assertion whose failure Python only prints
        self.two(suite(f"class X:\n    def __del__(x):\n        self.fail('x')\nX()\n{WANT}"))
        self.expect(2, "a thread or a callback")

    def test_a_failure_while_python_shuts_down_is_not_lost(self):
        # Codex on d733a0fd: an assertion in a __del__, after the result was written, was lost
        last = "class Last:\n    def __del__(self):\n        {}\n{} = Last()"
        for what, top, code, words in (
                ("a global", last.format("assert False", "last"), 2, "exit code 1"),
                ("a cycle", last.format("assert False", "last") + "\nlast.me = last", 2, "exit code 1"),
                ("another error, which Python ignores", last.format("raise OSError('x')", "last"), 0, "PROVEN"),
                ("nothing", last.format("pass", "last"), 0, "PROVEN")):
            with self.subTest(what):
                self.two(suite(WANT, top=top))
                self.expect(code, words)
                self.git("rm", "-q", "test_calc.py")

    def test_a_run_whose_end_does_not_fit_its_result_is_inconclusive(self):
        # Codex on b02258b8: the exit code was not read
        for what, top, words in (
                ("exit code", LAST.format("lambda self, end=os._exit: end(7)"), "exit code 7"),
                ("signal", LAST.format("lambda self, kill=os.kill, pid=os.getpid(): kill(pid, 15)"), "exit code"),
                ("before the result", "import atexit\natexit.register(os._exit, 0)", "without a result")):
            with self.subTest(what):
                self.two(suite(WANT, top=top))
                self.expect(2, words)
                self.git("rm", "-q", "test_calc.py")

    def test_a_test_that_did_not_run_once_to_its_end_is_inconclusive(self):
        swallow = "def run(self, result=None):\n    result.startTest(self)\n    try:\n        self.test_add()\n    except AssertionError:\n        pass"
        fake = f"def run(self, result=None):\n    result.startTest(self)\n    try:\n        {WANT}\n    except AssertionError:\n        result.addFailure(self, sys.exc_info())"
        again = "def run(self, result=None):\n    result.startTest(self)\n    try:\n        self.test_add()\n    except AssertionError:\n        try:\n            self.test_add()\n        except AssertionError:\n            result.addFailure(self, sys.exc_info())"
        for what, test, words in (
                ("run() swallows the failure", suite(WANT, methods=swallow), "INCONCLUSIVE"),
                ("run() never calls the test", suite("pass", methods=fake), "INCONCLUSIVE"),
                ("run() calls it twice", suite(WANT, methods="def run(self, result=None):\n    super().run(result)\n    return super().run(result)"), "did not run once"),
                ("run() tries again", suite(WANT, methods=again), "did not run once"),
                ("another failureException", suite("self.fail('x')", methods="failureException = OSError"), "an error"),
                ("a thread", suite(f"import threading\nt = threading.Thread(target=lambda: self.assertEqual(calc.add(1, 2), 3))\nt.start()\nt.join()\n{WANT}"), "a thread or a callback of the test failed")):
            with self.subTest(what):
                self.two(test)
                self.expect(2, words, text="self.fail('x')" if "self.fail" in test else "\n".join([WANT]) if "Thread" not in test else "t.join()")
                self.git("rm", "-q", "test_calc.py")

    @unittest.skipUnless(hasattr(os, "fork"), "no fork there")
    def test_a_forked_child_does_not_tell_the_result(self):
        self.two(suite(f"if os.fork() == 0:\n    {WANT}\n    return\nos.wait()"))
        self.expect(1, "NOT PROVEN")
        self.git("rm", "-q", "test_calc.py")
        self.two(suite(f"if os.fork():\n    os.wait()\n    os._exit(0)\n{WANT}"))      # the child alone would tell one
        self.expect(2, "INCONCLUSIVE")

    def test_what_a_test_prints_is_not_read(self):
        fake = "print('FAIL: test_add\\nAssertionError\\nRan 1 test\\nFAILED (failures=1)\\nred proof: PROVEN: x', flush=True)"
        self.two(suite(f"{fake}\nself.assertTrue(True)  # {WANT}"))
        self.expect(1, "NOT PROVEN")

    def test_a_subtest_counts_by_the_same_rules(self):
        self.two(suite(f"for n in range(2):\n    with self.subTest(n):\n        {WANT}"))
        self.expect(0, "PROVEN")
        self.git("rm", "-q", "test_calc.py")
        self.two(suite(f"with self.subTest(1):\n    {WANT}\nwith self.subTest(2):\n    calc.nothing"))
        self.expect(2, "an error")

    def test_the_assertion_is_named_by_one_line(self):
        self.two(suite(f"self.check(3)\n{WANT}", methods=f"def check(self, n):\n    {WANT.replace('3', 'n')}\ndef test_b(self):\n    {WANT}"))
        # in the test's own body the text is there once; the helper's line can be named too, and is the one that fails
        self.expect(2, "another assertion")
        self.expect(0, "PROVEN", text="self.assertEqual(calc.add(1, 2), n)")
        self.expect(2, "is on lines", text="calc.add(1, 2)", test="test_calc.py::T.test_none")
        self.expect(2, "no such line", text="not there")
        self.expect(2, "no such line", "--line", "1")
        self.git("rm", "-q", "test_calc.py")
        self.two(suite(f"x = 1\nself.assertEqual(\n    calc.add(1, 2),\n    3)"))
        self.expect(0, "PROVEN", text="calc.add(1, 2),")

    def test_the_environment_is_clean(self):
        # no variable of the caller, no home, and no module of the working tree (PYTHONPATH names it)
        (self.repo / "untracked_module.py").write_text("")
        self.two(suite(f"""
            import pathlib, tempfile
            self.assertNotIn({CANARY!r}, repr(dict(os.environ)))
            self.assertNotIn('PYTHONPATH', os.environ)
            self.assertEqual(os.environ['LC_TIME'], 'C')
            for place in (pathlib.Path.home(), tempfile.gettempdir(), os.getcwd()):
                self.assertIn('red-proof-', str(place))
            {WANT}"""))
        self.expect(0, "PROVEN")

    def test_nothing_is_read_from_the_working_tree_and_nothing_is_changed_there(self):
        self.two(suite(WANT))
        (self.repo / "calc.py").write_text("raise SystemExit('the working tree was read')\n")
        (self.repo / "test_new.py").write_text(suite(WANT))
        self.git("add", "calc.py")

        def state():
            return {str(p.relative_to(self.repo)): (p.stat().st_mtime_ns, p.read_bytes()) for p in self.repo.rglob("*") if p.is_file()}
        before = state()
        self.expect(0, "PROVEN")
        self.expect(2, "uncommitted files are not read", test="test_new.py::T.test_add")
        self.assertEqual(state(), before)

    def test_a_helper_of_the_fix_is_laid_only_where_it_is_named(self):
        self.old = self.commit({"calc.py": BUG})
        self.new = self.commit({"calc.py": FIX, "h.py": "THREE = 3\n", "test_calc.py": suite("import h\nself.assertEqual(calc.add(1, 2), h.THREE)")})
        text = "self.assertEqual(calc.add(1, 2), h.THREE)"
        self.expect(2, "an error", text=text)
        p = self.expect(0, "PROVEN", "--with", "h.py", text=text)
        self.assertRegex(p.stdout, r"also laid: h\.py of the fix, sha256 [0-9a-f]{64}")
        for path in ("../h.py", "/h.py", "none.py", "."):
            self.expect(2, "--with", "--with", path, text=text)

    def test_commits_that_cannot_be_compared_are_refused(self):
        self.two(suite(WANT))
        self.expect(2, "--fix is not a commit", fix="no-such-commit")
        self.expect(2, "--old is not a commit", "--old", "0" * 40)
        self.expect(2, "the same commit", "--old", "HEAD")
        self.expect(2, "first parent is not a commit", fix="HEAD~1", test="calc.py::T.test_add")
        shallow = self.folder / "shallow"
        self.git("clone", "-q", "--depth", "1", self.repo.as_uri(), str(shallow))
        whole, self.repo = self.repo, shallow
        self.expect(2, "whose history is shallow")
        self.repo = whole

    def test_a_linked_worktree_and_a_commit_no_branch_holds(self):
        self.two(suite(WANT))
        linked = self.folder / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked), self.old)
        self.git("reset", "-q", "--hard", self.old)
        whole, self.repo = self.repo, linked
        self.expect(0, "PROVEN", fix=self.new)
        self.repo = whole

    def test_folders_a_test_locked_are_removed_and_the_callers_stays_as_it_was(self):
        # break test of 936f5957; as root nothing here is locked: InProcess tests the removal as another user
        self.tmp.chmod(0o755)
        self.two(suite(f"import tempfile\nd = tempfile.mkdtemp()\nos.makedirs(d + '/a')\nopen(d + '/a/f', 'w').close()\n"
                       f"os.chmod(d + '/a', 0o500)\nos.chmod(d, 0)\n{WANT}"))
        self.expect(0, "PROVEN")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.tmp.stat().st_mode), 0o755)

    def test_a_very_deep_folder_costs_neither_the_report_nor_the_folder(self):
        # break test of ce7081d5: up to Python 3.12 the removal raised RecursionError before the report was printed
        self.two(suite(f"import tempfile\nhere = os.getcwd()\nos.chdir(tempfile.mkdtemp())\nfor n in range(1100):\n"
                       f"    os.mkdir('d')\n    os.chdir('d')\nos.chdir(here)\n{WANT}"))
        self.expect(0, "PROVEN")

    def test_the_reader_is_told_what_else_the_fix_changes(self):
        # break test of 936f5957: a helper that only the fix has made the test fail at its assertion, which is "proven"
        self.old = self.commit({"calc.py": BUG})
        want = "self.assertEqual(p.returncode, 0)"
        self.new = self.commit({"calc.py": BUG, "show.py": "print(1)\n", "a\u202eb.txt": "x", "test_calc.py": suite(
            f"import subprocess\np = subprocess.run([sys.executable, 'show.py'], capture_output=True)\n{want}")})
        p = self.expect(0, "PROVEN", text=want)
        self.assertIn("AssertionError: 2 != 0", p.stderr)
        self.assertIn("\n  a\\u202eb.txt\n  show.py\n", p.stderr)
        self.assertIn("name it with --with", p.stderr)
        self.assertNotIn("test_calc.py\n", p.stderr.split("--with")[0].split("also changes")[1])
        p = self.expect(1, "NOT PROVEN", "--with", "show.py", text=want)
        self.assertNotIn("  show.py\n", p.stderr)
        self.new = self.commit({"calc.py": BUG, **{f"many/{n:02}": "x" for n in range(30)}, "test_calc.py": suite(WANT)})
        p = self.prove()
        self.assertIn("\n  many/09\n  and 20 more\n", p.stderr)

    @unittest.skipIf(os.name == "nt", "another kind of pipe there")
    def test_lost_output_is_no_verdict(self):
        # break test of 936f5957, and its check on 04c5198f: exit code 1, which means not proven, or Python's own 120
        self.two(suite(WANT))
        usage = [sys.executable, str(TOOL), "--no-such-option"]
        refused = self.command(fix="no-such-commit")
        asked = [sys.executable, str(TOOL), "--help"]
        cases = [("plain", None, None, 0), ("stdout gone", "gone", None, 2), ("both gone", "gone", "gone", 2),
                 ("stderr gone", None, "gone", 2), ("stdout shut", "shut", None, 2), ("stderr shut", None, "shut", 0)]
        if os.path.exists("/dev/full"):
            cases += [("stdout full", "full", None, 2), ("stderr full", None, "full", 2), ("both full", "full", "full", 2)]

        def end(how, fd):       # in the child, before Python starts
            if how == "shut":
                os.close(fd)
            elif how == "full":
                os.dup2(os.open("/dev/full", os.O_WRONLY), fd)
            elif how == "gone":
                read, write = os.pipe()
                os.close(read)
                os.dup2(write, fd)
        whole = {}
        for unbuffered in ({}, {"PYTHONUNBUFFERED": "1"}):
            for what, out, err, code in cases:
                for command, want in ((self.command(), code), (usage, 2), (refused, 2), (asked, 2 if out else 0)):
                    with self.subTest(what, command=command[2], unbuffered=unbuffered, want=want):
                        p = subprocess.run(command, cwd=self.repo, env={**self.env(), **unbuffered}, text=True, timeout=300,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           preexec_fn=lambda: (end(out, 1), end(err, 2)))
                        self.assertEqual(p.returncode, want, p.stdout + p.stderr)
                        self.assertNotIn("Exception ignored", p.stderr)
                        self.assertNotIn("may hold local paths", p.stdout)
                        if not out:     # break test of ce7081d5: a second verdict, for a lost stderr
                            self.assertEqual(p.stdout, whole.setdefault(tuple(command), p.stdout))
                            self.assertEqual(p.stdout.count("red proof: "), 0 if command in (usage, asked) else 1)
                        self.assertEqual(os.listdir(self.tmp), [])
                        if out and not err and command == self.command():
                            self.assertRegex(p.stderr.splitlines()[-1], "^red_proof: the report is not complete")

    def test_a_test_reads_an_empty_stdin(self):
        self.two(suite(f"self.assertEqual(sys.stdin.read(), '')\n{WANT}"))
        read, write = os.pipe()         # never closed while the tool runs
        try:
            p = subprocess.run(self.command("--timeout", "20"), cwd=self.repo, env=self.env(), stdin=read,
                               capture_output=True, text=True)
        finally:
            os.close(read)
            os.close(write)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_the_time_limit_ends_the_whole_tree(self):
        mark = self.folder / "pid"
        self.two(suite(f"""
            import subprocess
            p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
            open({str(mark)!r}, 'w').write(str(p.pid))
            time.sleep(600)
            {WANT}"""))
        self.expect(2, "the time limit of 5 s passed", "--timeout", "5")
        self.gone(int(mark.read_text()))

    def gone(self, pid: int) -> None:
        if os.name == "nt":
            return      # the Job Object's end is tested with host_execution
        until = time.monotonic() + 20
        while time.monotonic() < until:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            with contextlib.suppress(OSError):      # a zombie nobody reaps in a container has ended
                if Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z":
                    return
            time.sleep(0.05)
        self.fail(f"process {pid} still runs")

    @unittest.skipIf(os.name == "nt", "a signal cannot be sent to one process there")
    def test_a_signal_ends_the_run_and_removes_the_copies(self):
        for sent, code in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(sent):
                mark = self.folder / f"pid-{int(sent)}"
                self.two(suite(f"open({str(mark)!r}, 'w').write(str(os.getpid()) + '.')\ntime.sleep(600)\n{WANT}"))
                p = subprocess.Popen(self.command(), cwd=self.repo, env=self.env(), stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True,
                                     # a shell's background job, which may run this test, ignores Ctrl-C
                                     preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
                self.addCleanup(lambda p=p: p.poll() is None and p.terminate())
                until = time.monotonic() + 60
                while not (mark.exists() and mark.read_text().endswith(".")):
                    self.assertLess(time.monotonic(), until)
                    self.assertIsNone(p.poll())
                    time.sleep(0.05)
                p.send_signal(sent)
                out, err = p.communicate(timeout=60)
                self.assertEqual((p.returncode, out), (code, ""), err)
                self.assertIn("nothing is proven", err)
                self.assertEqual(os.listdir(self.tmp), [])
                self.gone(int(mark.read_text()[:-1]))
                self.git("rm", "-q", "test_calc.py")


NODE = shutil.which("node")


@unittest.skipUnless(NODE or os.environ.get("GITHUB_ACTIONS"), "node is not installed")
class Node(Repo):
    WANT = "assert.equal(add(1, 2), 3)"

    def pair(self, body: str, *, bug: str = "return a - b;", top: str = "") -> None:
        def code(line):
            return f"import assert from 'node:assert/strict';\nexport function add(a, b) {{ {line} }}\nexport {{ assert }};\n"
        test = f"import test, {{ describe, it, after }} from 'node:test';\nimport assert from 'node:assert/strict';\nimport {{ add }} from './calc.mjs';\n{top}\n{body}\n"
        self.two(test, bug=code(bug), fix=code("return a + b;"), name="calc.test.mjs", code="calc.mjs")

    def said(self, code: int, words: str, title: str = "adds (1/2)", text: str | None = None, *args: str):
        return self.expect(code, words, *args, test=f"calc.test.mjs::{title}", text=text or self.WANT)

    def test_a_fix_is_proven(self):
        for what, body in (("a test", f"test('adds (1/2)', () => {{\n  {self.WANT};\n}});"),
                           ("in a suite", f"describe('s', () => {{ it('adds (1/2)', async () => {{\n  {self.WANT};\n}}); }});"),
                           ("a subtest", f"test('adds (1/2)', async (t) => {{ await t.test('in', () => {{\n  {self.WANT};\n}}); }});"),
                           ("beside another failure", f"test('adds (1/2)', () => {{\n  {self.WANT};\n}});\ntest('adds (1/2) more', () => {{ throw 1; }});")):
            with self.subTest(what):
                self.pair(body)
                self.said(0, "PROVEN")
                self.git("rm", "-q", "calc.test.mjs")

    def test_the_rest_is_inconclusive(self):
        body = f"test('adds (1/2)', () => {{\n  {self.WANT};\n}});"
        for what, test, words in (
                ("missing", body.replace("adds (1/2)", "other"), "did not run"),
                ("a title that only holds it", body.replace("adds (1/2)", "adds (1/2) more"), "did not run"),
                ("twice", body + "\ntest('adds (1/2)', () => {});", "more than one test"),
                ("skip", body.replace("', ()", "', { skip: true }, ()"), "skipped"),
                ("todo", body.replace("', ()", "', { todo: true }, ()"), "skipped or is a todo"),
                ("import", "import './nowhere.mjs';\n" + body, "did not run"),
                ("error", body.replace("=> {", "=> {\n  add.x.y;"), "an error"),
                ("after hook", body + "\nafter(() => { throw new Error('x'); });", "an error"),
                ("another assertion", body.replace("=> {", "=> {\n  assert.equal(add(5, 5), 10);"), "another assertion"),
                ("no result", "process.exit(0);\n" + body, "did not run")):
            with self.subTest(what):
                self.pair(test)
                self.said(2, words)
                self.git("rm", "-q", "calc.test.mjs")

    def test_a_subtest_cannot_be_named(self):
        self.pair(f"test('outer', async (t) => {{ await t.test('adds (1/2)', () => {{ {self.WANT}; }}); }});")
        self.said(2, "name its outer test")
        self.said(0, "PROVEN", "outer")

    def test_the_intended_assertion_counts_only_while_the_test_runs(self):
        def deep(n):
            return f"const check = (n = {n}) => {{ if (n) return check(n - 1);\n  {self.WANT}; }};\n"
        for what, body in (
                ("before", "describe('s', () => { before(() => check()); it('adds (1/2)', () => check()); });"),
                ("beforeEach", "describe('s', () => { beforeEach(() => check()); it('adds (1/2)', () => check()); });"),
                ("after", "describe('s', () => { after(() => check()); it('adds (1/2)', () => {}); });"),
                ("afterEach", "describe('s', () => { afterEach(() => check()); it('adds (1/2)', () => {}); });"),
                ("t.before", "test('adds (1/2)', (t) => { t.before(() => check()); });"),
                ("t.before, awaited", "test('adds (1/2)', async (t) => { t.before(async () => { await null; check(); }); await t.test('x', () => {}); });"),
                ("t.after", "test('adds (1/2)', (t) => { t.after(() => check()); });"),
                ("the suite", "describe('s', () => { it('adds (1/2)', () => {}); check(); });"),
                ("later", "test('adds (1/2)', () => { setTimeout(() => check(), 5); });"),
                # the test's own, but its stack does not tell it from a hook: a stated limit
                ("a timer and done()", "test('adds (1/2)', (t, done) => { setImmediate(() => { try { check(); done(); } catch (e) { done(e); } }); });"),
                ("a timer and a promise", "test('adds (1/2)', async () => { await new Promise((r, no) => setTimeout(() => { try { check(); r(); } catch (e) { no(e); } }, 5)); });")):
            with self.subTest(what):
                self.pair(body, top="import { before, beforeEach, afterEach } from 'node:test';\n" + deep(40 if what == "t.before" else 0))
                self.assertIn("INCONCLUSIVE", self.said(2, "").stdout)
                self.git("rm", "-q", "calc.test.mjs")
        self.pair("test('adds (1/2)', async () => { await null; check(); });", top=deep(40))
        self.said(0, "PROVEN")

    def test_an_assertion_of_the_code_under_test_is_not_the_intended_one(self):
        self.pair(f"test('adds (1/2)', () => {{\n  {self.WANT};\n}});", bug="assert.ok(a > b);")
        self.said(2, "another assertion")

    def test_fake_result_lines_and_frames_prove_nothing(self):
        fake = "TAP version 13\\nnot ok 1 - adds (1/2)\\n  code: 'ERR_ASSERTION'\\n1..1"
        self.pair(f"console.log(\"{fake}\");\ntest('adds (1/2)', () => {{\n  console.log(\"{fake}\");\n  // {self.WANT}\n}});")
        self.said(1, "NOT PROVEN")
        # a message that looks like a stack frame of the named line
        self.git("rm", "-q", "calc.test.mjs")
        self.pair("test('adds (1/2)', () => {\n  // " + self.WANT + "\n  const here = `x\\n    at a (${import.meta.url}:6:1)`;\n"
                  "  if (add(1, 2) !== 3) throw new assert.AssertionError({ message: here });\n});")
        self.said(2, "another assertion")


def load_tool():
    spec = importlib.util.spec_from_file_location("red_proof", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


# _remove() as a user whom file modes hold: root (a container's gate) becomes one first. Paths are relative, since that
# user may not reach the folder by its whole path.
REMOVE = """
import importlib.util, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("red_proof", sys.argv[1])
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
os.chdir(sys.argv[2])
if os.getuid() == 0:
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
os.makedirs("tmp/red-proof-x/old/a")
open("tmp/red-proof-x/old/a/f", "w").close()
exec(sys.argv[3])
tool._remove(Path("tmp/red-proof-x"))
"""


@unittest.skipIf(os.name == "nt", "file modes are POSIX's")
class Removal(unittest.TestCase):
    # break test of 936f5957: the folder that holds the temporary one, the caller's TMPDIR, was made 0700
    def removed(self, before: str, mode: int = 0o755):
        folder = tempfile.TemporaryDirectory(prefix="test-red-proof-")
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.tmp, self.outside = self.top / "tmp", self.top / "outside"
        self.tmp.mkdir()
        self.outside.mkdir()
        (self.outside / "f").write_text("x")
        if os.getuid() == 0:
            for path in (self.top, self.tmp, self.outside, self.outside / "f"):
                os.chown(path, 65534, 65534)
        (self.outside / "f").chmod(0o400)
        self.outside.chmod(0o555)
        self.addCleanup(self.outside.chmod, 0o755)
        self.addCleanup(self.tmp.chmod, 0o755)
        p = subprocess.run([sys.executable, "-c", REMOVE, str(TOOL), str(self.top), f"{before}\nos.chmod('tmp', {mode})"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout), (0, ""), p.stderr)
        self.assertEqual(stat.S_IMODE(self.tmp.stat().st_mode), mode, "the caller's folder was changed")
        self.assertEqual(stat.S_IMODE(self.outside.stat().st_mode), 0o555)
        self.assertEqual(stat.S_IMODE((self.outside / "f").stat().st_mode), 0o400)
        return p.stderr

    def test_locked_folders_are_removed_whole(self):
        for before in ("os.chmod('tmp/red-proof-x/old/a', 0o500); os.chmod('tmp/red-proof-x/old', 0)",
                       "os.chmod('tmp/red-proof-x/old/a', 0); os.chmod('tmp/red-proof-x', 0)"):
            with self.subTest(before):
                self.assertEqual(self.removed(before), "")
                self.assertEqual(os.listdir(self.tmp), [])

    def test_what_cannot_be_deleted_is_named_and_nothing_else_is_changed(self):
        self.assertIn("could not be removed whole", self.removed("", mode=0o555))
        self.assertEqual(os.listdir(self.tmp), ["red-proof-x"])
        # an error of another kind in the removal costs nothing either, nor does a stderr that takes no message
        fail = "def fail(*a, **k): raise RecursionError\ntool.shutil.rmtree = tool.subprocess.run = fail\n"
        self.assertIn("could not be removed whole", self.removed(fail))
        if os.path.exists("/dev/full"):
            self.assertEqual(self.removed(fail + "os.dup2(os.open('/dev/full', os.O_WRONLY), 2)"), "")

    def test_a_link_out_of_the_folder_is_removed_and_its_target_is_left(self):
        links = "".join(f"os.symlink(os.path.abspath('outside{f}'), 'tmp/red-proof-x/old/{n}')\n" for n, f in (("b", ""), ("c", "/f")))
        self.assertEqual(self.removed(links + "os.chmod('tmp/red-proof-x/old', 0o500)"), "")
        self.assertEqual(os.listdir(self.tmp), [])
        self.assertEqual(os.listdir(self.outside), ["f"])
        # also where the test put a link in the place of a folder of the tool's
        put = "import shutil\nshutil.rmtree('tmp/red-proof-x')\nos.symlink(os.path.abspath('outside'), 'tmp/red-proof-x')"
        self.assertIn("could not be removed whole", self.removed(put))
        self.assertEqual(os.listdir(self.outside), ["f"])


class InProcess(unittest.TestCase):
    def test_a_node_run_that_ends_otherwise_than_its_result_says_is_inconclusive(self):
        # a test file cannot make node --test itself end otherwise, so the reader is called with such an end
        tool, file = load_tool(), Path("x.test.mjs")
        event = {"name": "t", "nesting": 0, "file": str(file), "suite": False, "skip": False, "todo": False}
        failed = {**event, "type": "test:fail", "failure": "testCodeFailure", "code": "ERR_ASSERTION", "caller": "Test",
                  "frames": [[str(file), 3]], "text": ""}
        for last, right in ((failed, 1), ({**event, "type": "test:pass"}, 0)):
            rows = [{"node": "v24.0.0"}, {**event, "type": "test:start"}, last, {"end": True}]
            for code in (0, 1, 7, -15, None):
                with self.subTest(last["type"], code=code):
                    state = tool._read_node([dict(r) for r in rows], "t", code, file, (3, 3)).state
                    self.assertEqual(state == "inconclusive", code != right, state)

    def test_the_environment_is_restored_also_where_the_folder_is_gone(self):
        # Codex on b02258b8: going back to the folder came first, and its error left the run's environment in place
        tool = load_tool()
        before, was = dict(os.environ), os.getcwd()
        real = os.chdir
        with tempfile.TemporaryDirectory() as folder:
            try:
                with self.assertRaises(OSError), tool._clean_process({"ONLY": "this"}, Path(folder)):
                    self.assertEqual(dict(os.environ), {"ONLY": "this"})
                    os.chdir = lambda path: (_ for _ in ()).throw(FileNotFoundError(path))
                self.assertEqual(dict(os.environ), before)
            finally:
                os.chdir = real
                os.environ.clear()
                os.environ.update(before)
                os.chdir(was)


class ThisRepository(unittest.TestCase):
    def test_a_known_fix_of_this_repository_is_proven(self):
        fix = "e89dd88efc79224d5684c3baeccc4c9dc9fbcbea"
        if subprocess.run(["git", "cat-file", "-e", fix + "^{commit}"], cwd=ROOT, capture_output=True).returncode:
            if os.environ.get("GITHUB_ACTIONS"):
                self.fail("CI's checkout has the whole history, and this commit is not in it")
            self.skipTest("this clone's history does not hold the commit")
        p = subprocess.run([sys.executable, str(TOOL), "--fix", fix, "--assert", r'self.assertNotIn("\nforged"',
                            "--test", "tools/test_watch_app_db_secrets.py::test_w22_a_line_break_in_a_path_forges_no_line"],
                           cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=600)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("without:   99b925609b77e1c3c70532a3013fd5512bbb543d (the fix's first parent): it fails at the intended", p.stdout)
        self.assertIn(f"with:      {fix}: it passes", p.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
