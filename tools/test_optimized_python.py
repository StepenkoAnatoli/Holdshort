#!/usr/bin/env python3
"""The tools run under python -OO, which strips every docstring (__doc__ is None).

A tool that builds its help from its module docstring reads it through its own _doc(),
which falls back to the source file, so -OO gives the same --help as a plain run.
These tests run every such tool both ways and compare, and refuse a new direct use of
__doc__ in a tool, which -OO would turn into a crash or an empty help text.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOLS = REPO / "tools"

# Every tool whose help comes from its docstring; the list check below keeps it complete.
DOC_TOOLS = (
    "tools/calibration/provenance.py",
    "tools/check_calibration_evidence.py",
    "tools/eval_pool.py",
    "tools/openrouter_prices.py",
    "tools/pr_overlap.py",
    "tools/qualification_table.py",
    "tools/score_reservation_fixtures.py",
    "tools/usage_snapshot.py",
)


# Tools left as they are, each with the reason. A frozen calibration protocol pins this file
# by hash (docs/orchestration/2026-12-01-fable-review-runs/launch/protocol-cal11.json and
# others), so changing it needs the owner's amendment; until then its --help fails under -OO.
EXEMPT = {
    "tools/calibration/observations.py": "hash pinned by frozen calibration protocols",
}


def _tool_files() -> list:
    """Every Python file under tools/ that is not a test."""
    return sorted(p for p in TOOLS.rglob("*.py")
                  if not p.name.startswith("test_") and "__pycache__" not in p.parts)


def _reads_source_unoptimized(func: ast.FunctionDef) -> bool:
    """Whether a _doc() parses its source with compile(..., optimize=0). From Python 3.14
    ast.parse follows -OO and drops the docstring too, so it does not count."""
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call)]
    compiles = any(isinstance(c.func, ast.Name) and c.func.id == "compile"
                   and any(k.arg == "optimize" and isinstance(k.value, ast.Constant)
                           and k.value.value == 0 for k in c.keywords) for c in calls)
    parses = any(isinstance(c.func, ast.Attribute) and c.func.attr == "parse" for c in calls)
    return compiles and not parses


def doc_reads(source: str) -> tuple:
    """(lines reading __doc__ outside a sound _doc(), whether a _doc function exists).

    Any read of __doc__ counts, a bare name or an attribute (cls.__doc__): under -OO each
    is None. A _doc() that does not read its source unoptimized counts at its def line."""
    tree = ast.parse(source)
    inside, bad = set(), set()
    has_doc = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_doc":
            has_doc = True
            if _reads_source_unoptimized(node):
                inside |= {id(n) for n in ast.walk(node)}
            else:
                bad.add(node.lineno)
    bad |= {n.lineno for n in ast.walk(tree) if id(n) not in inside and (
        (isinstance(n, ast.Name) and n.id == "__doc__")
        or (isinstance(n, ast.Attribute) and n.attr == "__doc__"))}
    return sorted(bad), has_doc


def _run(rel: str, *args: str, optimize: bool) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONOPTIMIZE"}
    env["PYTHONIOENCODING"] = "utf-8"
    flags = ["-OO"] if optimize else []
    return subprocess.run([sys.executable, *flags, str(REPO / rel), *args], cwd=REPO, env=env,
                          capture_output=True, encoding="utf-8", errors="replace", timeout=120)


class OptimizedPythonTests(unittest.TestCase):
    def test_no_tool_reads_its_docstring_directly(self):
        found, uses_doc = {}, set()
        for path in _tool_files():
            bad, has_doc = doc_reads(path.read_text(encoding="utf-8"))
            rel = path.relative_to(REPO).as_posix()
            if bad and rel not in EXEMPT:
                found[rel] = bad
            if has_doc:
                uses_doc.add(rel)
        self.assertEqual(found, {}, "these read __doc__, which python -OO sets to None; "
                                    "read it through a _doc() like tools/pr_overlap.py's")
        self.assertEqual(uses_doc, set(DOC_TOOLS), "DOC_TOOLS must list every tool with a _doc()")
        for rel in EXEMPT:  # an exemption that no longer holds is dropped, not kept
            self.assertTrue(doc_reads((REPO / rel).read_text(encoding="utf-8"))[0], rel)

    def test_the_check_sees_every_kind_of_docstring_read(self):
        sound = ('def _doc():\n'
                 '    return __doc__ or ast.get_docstring(compile(s, f, "exec", 1024, optimize=0))\n')
        src = ('"""Doc."""\n' + sound +
               'a = __doc__.split()\n'
               'class K:\n    """K."""\n'
               'b = K.__doc__\n'
               'def f():\n    print(__doc__)\n')
        self.assertEqual(doc_reads(src), ([4, 7, 9], True))
        self.assertEqual(doc_reads('x = 1\n'), ([], False))
        for unsound in ('def _doc():\n    return __doc__ or ast.get_docstring(ast.parse(s))\n',
                        'def _doc():\n    return __doc__ or ast.get_docstring(compile(s, f, "exec", 1024))\n',
                        'def _doc():\n    return __doc__ or ast.get_docstring(compile(s, f, "exec", 1024, optimize=2))\n',
                        'def _doc():\n    return __doc__\n'):
            with self.subTest(unsound=unsound):
                self.assertEqual(doc_reads(unsound), ([1, 2], True))

    def test_help_is_the_same_under_python_oo(self):
        for rel in DOC_TOOLS:
            with self.subTest(tool=rel):
                plain = _run(rel, "--help", optimize=False)
                optimized = _run(rel, "--help", optimize=True)
                self.assertEqual(plain.returncode, 0, plain.stderr)
                self.assertEqual((optimized.returncode, optimized.stdout, optimized.stderr),
                                 (plain.returncode, plain.stdout, plain.stderr))
                source = (REPO / rel).read_text(encoding="utf-8")
                first = ast.get_docstring(ast.parse(source), clean=False).split("\n")[0]
                self.assertIn(first.split()[0], optimized.stdout)

    def test_provenance_usage_error_is_the_same_under_python_oo(self):
        rel = "tools/calibration/provenance.py"
        plain = _run(rel, "only-one-argument", optimize=False)
        optimized = _run(rel, "only-one-argument", optimize=True)
        self.assertEqual(plain.returncode, 2, plain.stderr)
        self.assertIn("usage: provenance.py", plain.stderr)
        self.assertEqual((optimized.returncode, optimized.stdout, optimized.stderr),
                         (plain.returncode, plain.stdout, plain.stderr))


if __name__ == "__main__":
    unittest.main(verbosity=2)
