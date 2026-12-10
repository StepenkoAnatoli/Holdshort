#!/usr/bin/env python3
"""tools/fault_mutants.py on synthetic suites: what its per-case proof keys, and what its inventory must see.

Each test builds a small tree (tools/__init__.py, a copy of tools/fault_mutants.py and a fixture suite) and runs the
tool on it as the host suites are run, so the tool is judged by what it reports, not by its internals.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
TOOL = TOOLS / "fault_mutants.py"

# Two classes with the same method name and the same subtest description, and one method repeating a subtest
# description. In each pair the act runs in the first case only, which passes without it; the second case fails
# without it although it never runs the act. Keyed by method name and description, the two share one record and
# the second's failure reads as the first's red (GPT on 62999b9, F4).
SAME_NAMES = '''
import unittest


class State:
    flag = False
    twice = 0


def arm():
    State.flag = True  # site fx/flag act


def bump():
    State.twice = 1  # site fx/twice act


class A(unittest.TestCase):
    def test_one(self):
        with self.subTest("x"):
            arm()


class B(unittest.TestCase):
    def test_one(self):
        with self.subTest("x"):
            self.assertTrue(State.flag)


class C(unittest.TestCase):
    def test_two(self):
        for n in range(2):
            with self.subTest("y"):
                if n == 0:
                    bump()
                else:
                    self.assertEqual(State.twice, 1)
'''

# One test loaded twice: two result records for one case.
LOADED_TWICE = '''
import unittest


class State:
    seen = 0


def mark():
    State.seen = 1  # site dup/seen act


class D(unittest.TestCase):
    def test_once(self):
        mark()
        self.assertEqual(State.seen, 1)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([D("test_once"), D("test_once")])
'''


class Tree:
    def __init__(self, suites: dict[str, str]):
        self.dir = Path(tempfile.mkdtemp(prefix="fault-mutants-fixture-"))
        (self.dir / "tools").mkdir()
        (self.dir / "tools" / "__init__.py").write_text("", encoding="utf-8")
        shutil.copy2(TOOL, self.dir / "tools" / "fault_mutants.py")
        self.files = []
        for name, text in suites.items():
            (self.dir / "tools" / name).write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
            self.files.append(f"tools/{name}")

    def run(self, *args: str, timeout: int = 300) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "PYTHONPATH")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run([sys.executable, str(self.dir / "tools" / "fault_mutants.py"), "--files", *self.files,
                               *args], cwd=self.dir, env=env, capture_output=True, text=True, timeout=timeout)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def rows(output: str) -> dict[str, tuple[str, dict[str, str]]]:
    """{act id: (overall verdict, {case: verdict})} from the proof's report."""
    out, current = {}, None
    for line in output.splitlines():
        if line.startswith("    ") and current:
            verdict, case = line.strip().split("\t")[:2]
            out[current][1][case] = verdict
        elif "\t" in line and not line.startswith(("SKIPPED", "PROBLEM")):
            verdict, ident = line.split("\t")[:2]
            current = ident
            out[ident] = (verdict, {})
    return out


class CaseKeys(unittest.TestCase):
    """GPT on 62999b9, F4: results keyed by method name and subtest description let one case's failure stand for
    another's red. A case is now the full unittest id, or that id with the subtest's invocation number."""

    def test_the_harness_keys_each_case_by_its_full_id_and_invocation(self):
        tree = Tree({"fx_suite.py": SAME_NAMES})
        self.addCleanup(tree.close)
        out = tree.dir / "h.json"
        trace = tree.dir / "trace"
        (trace / "site").mkdir(parents=True)
        p = tree.run("--harness", str(out), "--trace-dir", str(trace))
        self.assertEqual(p.returncode, 0, p.stderr)
        doc = json.loads(out.read_text(encoding="utf-8"))
        m = "tools.fx_suite"
        self.assertEqual(doc["results"], {
            f"{m}.A.test_one #0 [x]": {"outcome": "pass"}, f"{m}.A.test_one": {"outcome": "pass"},
            f"{m}.B.test_one #0 [x]": {"outcome": "pass"}, f"{m}.B.test_one": {"outcome": "pass"},
            f"{m}.C.test_two #0 [y]": {"outcome": "pass"}, f"{m}.C.test_two #1 [y]": {"outcome": "pass"},
            f"{m}.C.test_two": {"outcome": "pass"}})
        self.assertEqual({k: v for k, v in doc["hits"].items() if v},
                         {f"{m}.A.test_one #0 [x]": ["fx/flag"], f"{m}.C.test_two #0 [y]": ["fx/twice"]})

    def test_a_case_that_passes_without_its_act_is_green_whatever_another_case_of_its_name_does(self):
        tree = Tree({"fx_suite.py": SAME_NAMES})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        got = rows(p.stdout)
        m = "tools.fx_suite"
        self.assertEqual(got.get("fx/flag"), ("GREEN", {f"{m}.A.test_one #0 [x]": "GREEN"}), p.stdout + p.stderr)
        self.assertEqual(got.get("fx/twice"), ("GREEN", {f"{m}.C.test_two #0 [y]": "GREEN"}), p.stdout + p.stderr)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_case_recorded_twice_is_an_error_never_a_result(self):
        tree = Tree({"fx_twice.py": LOADED_TWICE})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        self.assertIn("tools.fx_twice.D.test_once\terror\ta test id loaded twice", p.stdout, p.stdout + p.stderr)
        self.assertEqual(rows(p.stdout).get("dup/seen", ("?",))[0], "BASE-NOT-PASSING", p.stdout)
        self.assertNotIn("RED\tdup/seen", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)


if __name__ == "__main__":
    unittest.main()
