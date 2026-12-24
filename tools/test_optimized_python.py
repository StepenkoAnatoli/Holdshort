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
import py_compile
import subprocess
import sys
import tempfile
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

# The tools that build their parser from _doc() on every run, each with a command that gets
# past the parser and neither writes a file nor reaches the network.
PARSER_TOOLS = {
    "tools/eval_pool.py": ("plan",),
    "tools/openrouter_prices.py": ("--check", "no-such-sheet.json"),
    "tools/pr_overlap.py": ("--repo", "no-such-repo", "HEAD"),
    "tools/qualification_table.py": ("--check", "--table", "no-such-table.md", "no-such-folder"),
    "tools/score_reservation_fixtures.py": ("--responses", "no-such-file.json"),
    "tools/usage_snapshot.py": ("--session", "no-such-file.jsonl"),
}


# Tools left as they are, each with the reason. A frozen calibration protocol pins this file
# by hash (docs/orchestration/2026-12-01-fable-review-runs/launch/protocol-cal11.json and
# others), so changing it needs the owner's amendment; until then no run of it works under -OO.
EXEMPT = {
    "tools/calibration/observations.py": "hash pinned by frozen calibration protocols",
}


def _tool_files() -> list:
    """Every Python file under tools/ that is not a test."""
    return sorted(p for p in TOOLS.rglob("*.py")
                  if not p.name.startswith("test_") and "__pycache__" not in p.parts)


# The one _doc() every tool carries, letter for letter. The comparison covers what these
# tests cannot see on every Python: that ast.parse drops the docstring from Python 3.14 on.
# It must never raise: six tools call it on every run, so an error there would stop runs
# that need no help text at all.
REFERENCE_DOC = '''def _doc() -> str:
    """This module's docstring, also when python -OO has stripped it. Never raises.

    globals().get, not __doc__: cProfile and trace run this file without that global, and
    the bare name then finds the builtins' own docstring. compile(optimize=0), not
    ast.parse: from Python 3.14 ast.parse follows -OO and drops the docstring as well."""
    doc = globals().get("__doc__")
    if doc is None:
        try:
            doc = ast.get_docstring(compile(
                Path(__file__).read_text(encoding="utf-8"), __file__, "exec",
                ast.PyCF_ONLY_AST, dont_inherit=True, optimize=0), clean=False)
        except Exception:  # whatever is wrong with __file__, a help text must never stop a tool
            pass
    return doc or "No help text.\\n\\nPython -OO stripped it, and the source could not be read."'''


def _parse(source: str) -> ast.Module:
    """The source's tree with its docstrings, also when these tests run under -OO."""
    return compile(source, "<source>", "exec", ast.PyCF_ONLY_AST, dont_inherit=True, optimize=0)


def doc_reads(source: str) -> tuple:
    """(lines reading __doc__ outside a sound _doc(), whether a _doc function exists).

    Any read of __doc__ counts, a bare name or an attribute (cls.__doc__): under -OO each
    is None. A _doc() that is not REFERENCE_DOC counts at its def line."""
    tree = _parse(source)
    inside, bad = set(), set()
    has_doc = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_doc":
            has_doc = True
            if ast.get_source_segment(source, node) == REFERENCE_DOC:
                inside |= {id(n) for n in ast.walk(node)}
            else:
                bad.add(node.lineno)
    bad |= {n.lineno for n in ast.walk(tree) if id(n) not in inside and (
        (isinstance(n, ast.Name) and n.id == "__doc__")
        or (isinstance(n, ast.Attribute) and n.attr == "__doc__"))}
    return sorted(bad), has_doc


def _can_symlink() -> bool:
    """Whether this host makes file and folder links: Windows needs a privilege (or Developer Mode)."""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            for name, folder in (("file", False), ("folder", True)):
                (Path(tmp) / name).symlink_to(Path(tmp) / "target", folder)
        except (OSError, NotImplementedError):
            return False
        return True


# The caller's PYTHON* settings that a child run keeps: where Python lives and where it writes
# bytecode. The others (PYTHONVERBOSE, PYTHONINSPECT, PYTHONWARNINGS, ...) change what a run
# prints or how it ends, which these tests compare.
KEPT_SETTINGS = {"PYTHONHOME", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX"}


def _python(args: list, cwd: Path = REPO) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON") or k.upper() in KEPT_SETTINGS}
    env.update(PYTHONIOENCODING="utf-8", COLUMNS="80")  # argparse wraps its help to COLUMNS
    return subprocess.run([sys.executable, *args], cwd=cwd, env=env, capture_output=True, stdin=subprocess.DEVNULL,
                          encoding="utf-8", errors="replace", timeout=120)


def _run(rel: str, *args: str, optimize: bool) -> subprocess.CompletedProcess:
    return _python([*(["-OO"] if optimize else []), str(REPO / rel), *args])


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
                                    "read it through a _doc() that is REFERENCE_DOC")
        self.assertEqual(uses_doc, set(DOC_TOOLS), "DOC_TOOLS must list every tool with a _doc()")
        for rel in EXEMPT:  # an exemption that no longer holds is dropped, not kept
            self.assertTrue(doc_reads((REPO / rel).read_text(encoding="utf-8"))[0], rel)

    def test_the_check_sees_every_kind_of_docstring_read(self):
        src = ('"""Doc."""\n' + REFERENCE_DOC + '\n'
               'a = __doc__.split()\n'
               'class K:\n    """K."""\n'
               'b = K.__doc__\n'
               'def f():\n    print(__doc__)\n')
        after = 2 + REFERENCE_DOC.count("\n")  # the line _doc() ends on
        self.assertEqual(doc_reads(src), ([after + 1, after + 4, after + 6], True))
        self.assertEqual(doc_reads('x = 1\n'), ([], False))

    def test_only_the_reference_doc_is_accepted(self):
        self.assertEqual(doc_reads(REFERENCE_DOC), ([], True))
        call = REFERENCE_DOC[REFERENCE_DOC.index("compile(\n"):REFERENCE_DOC.index(", clean=False)")]
        read = 'Path(__file__).read_text(encoding="utf-8")'
        dummy = '    compile("pass", "x", "exec", optimize=0)\n'
        first = '    doc = globals().get("__doc__")\n'
        for name, unsound in {
            "ast.parse": REFERENCE_DOC.replace(call, f"ast.parse({read})"),
            "a dummy compile, then parse by name": REFERENCE_DOC.replace(call, f"parse({read})").replace(
                first, dummy + "    from ast import parse\n" + first),
            "a dummy compile, no fallback": "def _doc() -> str:\n" + dummy + "    return __doc__",
            "no optimize": REFERENCE_DOC.replace(", optimize=0)", ")"),
            "optimize=2": REFERENCE_DOC.replace("optimize=0)", "optimize=2)"),
            "the bare name": REFERENCE_DOC.replace('globals().get("__doc__")', "__doc__"),
            "a list of errors": REFERENCE_DOC.replace("except Exception:", "except (OSError, ValueError):"),
        }.items():
            with self.subTest(name):
                self.assertNotEqual(unsound, REFERENCE_DOC)
                bad, has_doc = doc_reads(unsound)
                self.assertEqual((bad[:1], has_doc), ([1], True))

    def test_help_is_the_same_under_python_oo(self):
        for rel in DOC_TOOLS:
            with self.subTest(tool=rel):
                plain = _run(rel, "--help", optimize=False)
                optimized = _run(rel, "--help", optimize=True)
                self.assertEqual(plain.returncode, 0, plain.stderr)
                self.assertEqual((optimized.returncode, optimized.stdout, optimized.stderr),
                                 (plain.returncode, plain.stdout, plain.stderr))
                source = (REPO / rel).read_text(encoding="utf-8")
                first = ast.get_docstring(_parse(source), clean=False).split("\n")[0]
                self.assertIn(first.split()[0], optimized.stdout)

    def test_profilers_show_the_tools_own_help_under_python_oo(self):
        for rel in DOC_TOOLS:
            first = ast.get_docstring(_parse((REPO / rel).read_text(encoding="utf-8")), clean=False).split()[:3]
            with tempfile.TemporaryDirectory() as tmp:
                for launcher in (["-m", "cProfile"], ["-m", "trace", "--count", "-C", tmp]):
                    with self.subTest(tool=rel, launcher=launcher[1]):
                        run = _python(["-OO", *launcher, str(REPO / rel), "--help"])
                        self.assertEqual(run.returncode, 0, run.stderr)
                        self.assertIn(" ".join(first), " ".join(run.stdout.split()))
                        self.assertNotIn("Built-in functions", run.stdout)

    @unittest.skipUnless(_can_symlink(), "this host cannot make a symlink (Windows without the privilege or "
                                         "Developer Mode)")
    def test_a_tool_without_its_source_still_runs_under_python_oo(self):
        with tempfile.TemporaryDirectory() as tmp:
            # the repository by links, with each tool's -OO .pyc beside its source: __file__ is
            # then the .pyc, which is all _doc() sees when there is no source
            root = Path(tmp).resolve() / "repo"
            (root / "tools" / "calibration").mkdir(parents=True)
            for top in (Path("."), Path("tools"), Path("tools/calibration")):
                for entry in (REPO / top).iterdir():
                    if entry.name not in (".git", "__pycache__", "tools", "calibration") and entry.suffix != ".pyc":
                        (root / top / entry.name).symlink_to(entry, entry.is_dir())
            for rel in DOC_TOOLS:
                pyc = root / (rel + "c")
                py_compile.compile(str(REPO / rel), cfile=str(pyc), doraise=True, optimize=2)
                with self.subTest(tool=rel, run="--help"):
                    run = _python(["-OO", str(pyc), "--help"], cwd=root)
                    self.assertEqual((run.returncode, run.stderr), (0, ""))
                    self.assertIn("No help text.", run.stdout)
                if rel in PARSER_TOOLS:
                    with self.subTest(tool=rel, run="a command"):
                        plain = _python([str(root / rel), *PARSER_TOOLS[rel]], cwd=root)
                        self.assertNotIn("Traceback", plain.stderr)
                        run = _python(["-OO", str(pyc), *PARSER_TOOLS[rel]], cwd=root)
                        self.assertEqual((run.returncode, run.stdout, run.stderr),
                                         (plain.returncode, plain.stdout, plain.stderr))
            run = _python(["-OO", str(root / "tools/calibration/provenance.pyc"), "x"], cwd=root)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertIn("the source could not be read", run.stderr)

    def test_doc_never_raises_whatever_file_says(self):
        """Six tools call _doc() on every run, so an error there would stop runs that need no help."""
        with tempfile.TemporaryDirectory() as tmp:
            binary, broken = Path(tmp) / "binary.py", Path(tmp) / "broken.py"
            binary.write_bytes(b"\xf3\x00")
            broken.write_text("def (", encoding="utf-8")
            files = {"None": None, "a number": 7, "missing": tmp + "/none.py", "a folder": tmp,
                     "binary": str(binary), "not Python": str(broken), "a null byte": "a\0b"}
            for rel in DOC_TOOLS:
                source = (REPO / rel).read_text(encoding="utf-8")
                func = next(n for n in _parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "_doc")
                for name, file in {**files, "not set": None}.items():
                    with self.subTest(tool=rel, file=name):
                        scope = {"ast": ast, "Path": Path} if name == "not set" else \
                            {"ast": ast, "Path": Path, "__file__": file}
                        exec(ast.get_source_segment(source, func), scope)
                        self.assertTrue(scope["_doc"]().startswith("No help text.\n\n"))

    def test_a_tool_run_by_other_code_still_runs_under_python_oo(self):
        # the tools that need __file__ for nothing but _doc(), so they run without a real one
        for rel in ("tools/calibration/provenance.py", "tools/openrouter_prices.py", "tools/pr_overlap.py",
                    "tools/usage_snapshot.py"):
            for scope in ("{'__name__': '__main__'}", "{'__name__': '__main__', '__file__': None}"):
                with self.subTest(tool=rel, scope=scope):
                    code = f"from pathlib import Path; exec(Path({rel!r}).read_text(encoding='utf-8'), {scope})"
                    run = _python(["-OO", "-c", code, "--help"])
                    self.assertEqual((run.returncode, run.stderr), (0, ""))
                    self.assertIn("No help text.", run.stdout)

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
