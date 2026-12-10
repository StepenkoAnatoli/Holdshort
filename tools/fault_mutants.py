#!/usr/bin/env python3
"""Fault-injection inventory and its per-case mutants (GPT on 680fb49 and 8f6150e: close the class by design).

An injected fault is any test-controlled change to what the code under test observes or experiences while it runs:
an exception raised, a process killed, a file written, copied, renamed, replaced or deleted, a pause, an interleaved
operation, a substituted value or behaviour that models a failure or a changed observation, or a server's shaping of
its response. The inventory is built from the places a test takes control, not from a list of spellings:

- control sites: every mock.patch / patch.object call and every replacement of an attribute (in the test files and in
  the scripted children and parents they run), and every HTTP handler class a test defines. Each carries a marker on
  its statement: "# site <id> act" (its removal: the real target, derived mechanically, or "-> code"), or one of the
  exemptions below;
- acts inside a replacement or a handler: every statement there that raises, or calls anything but a pure read, a
  record or the real target it replaces, is a candidate; each lies in a marked act ("# act <id> <kind> [-> removal]",
  or "# act-block ... # act-end" over several lines; a block that holds separately marked acts is "composite") or
  carries "# no-act: <reason>".

Exemption rule: a control site or candidate is exempt only when, on the passing path, the code under test observes
exactly what it would without it: it forwards to the real target unchanged and only records ("instrument"), it is a
tripwire the passing path never reaches ("tripwire"), it configures an object the test itself owns ("owned"), or it
is the valid, fault-free behaviour a fixture server gives ("no-act: ..."). Everything else is an act.

    python3 tools/fault_mutants.py --inventory         the inventory; fails on any unmarked site or candidate
    python3 tools/fault_mutants.py [--jobs N] [ids...] the per-case proof (every id given must exist)

The proof: one traced run of both test files in a copy of the tree records, per case (a test, or one subTest of it),
which acts and sites executed (in this process, its threads and every Python subprocess, through the line markers).
Every case must pass, none skipped. Then, for each act, a mutated copy (the act replaced by its removal, everything
else kept; the file and every embedded script must still compile) runs exactly the tests of those cases, and each
case that executed the act must fail by an assertion: a pass is GREEN, and an error, a timeout, a skip or a missing
case is HARNESS, never red. Exit 0 only when the inventory is complete and every act is red in every case.
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ("tools/test_grok_host.py", "tools/test_host_watchdog.py")
KINDS = ("raise", "kill", "write", "copy", "replace", "delete", "rename", "pause", "interleave", "substitute",
         "shape", "composite")
SITE_CLASSES = ("act", "instrument", "tripwire", "owned")
ACT = re.compile(r"#\s*act (\S+) (" + "|".join(KINDS) + r")(?:\s*->\s*(.*?))?\s*$")
BLOCK = re.compile(r"#\s*act-block (\S+) (" + "|".join(KINDS) + r")(?:\s*->\s*(.*?))?\s*$")
END = re.compile(r"#\s*act-end (\S+)\s*$")
SITE = re.compile(r"site (\S+) (" + "|".join(SITE_CLASSES) + r")(?: -> (.*?))?(?=; site |\s*$)")
NOACT = re.compile(r"#\s*no-act: \S")
MARK_IDS = re.compile(r"#\s*(?:act|act-block) (\S+)|site (\S+) act")
PATCH_FUNCS = ("mock.patch.object", "patch.object", "mock.patch", "patch")
# calls that only read, record or build values: never an act inside a replacement
PURE = {"append", "extend", "add", "set", "observed", "fired", "len", "str", "int", "repr", "sorted", "list", "dict",
        "tuple", "isinstance", "getattr", "hasattr", "Path", "loads", "dumps", "read_bytes", "read_text", "exists",
        "lexists", "fstat", "stat", "lstat", "samestat", "S_ISDIR", "startswith", "endswith", "get", "items", "keys",
        "values", "split", "encode", "decode", "join", "is_set", "pop", "setdefault", "update", "max", "min", "bool",
        "with_name", "splitlines", "type", "next", "sum", "any", "all", "enumerate", "zip", "range", "format",
        "dirname", "abspath", "basename", "monotonic", "assertIsNone", "assertTrue", "assertEqual", "_sha", "glob",
        "iterdir", "parse", "_subDescription", "match", "search", "fullmatch", "sha256", "hexdigest", "copy",
        "current_thread"}


class Act:
    def __init__(self, file, first, last, ident, kind, removal, site=False, col=0, base=None):
        self.file, self.first, self.last, self.id, self.kind = file, first, last, ident, kind
        self.removal, self.site, self.col = removal, site, col
        self.base = base or ident  # the marker the trace records: an alternative removal shares its act's cases
        self.cases: list[str] = []


def _with_alternatives(file, first, last, ident, kind, removal):
    """One Act per removal: "-> A || B" is the act removed (A), and the act replaced by another fault (B), so a case
    must tell the declared fault from a different one, not only from none (GPT on 8f6150e, F1)."""
    if not removal or " || " not in removal:
        return [Act(file, first, last, ident, kind, removal)]
    return [Act(file, first, last, ident if k == 0 else f"{ident}~{k}", kind, r.strip(), base=ident)
            for k, r in enumerate(removal.split(" || "))]


# ---- markers and the static inventory ----

def scripts(text: str, tree: ast.AST):
    """[(first line, last line, code)]: every string in the file that is Python code a test writes out and runs (a
    scripted child or parent), its f-string placeholders replaced by a constant so it parses."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            code = node.value
        elif isinstance(node, ast.JoinedStr):
            code = "".join(v.value if isinstance(v, ast.Constant) else "'X'" for v in node.values)
        else:
            continue
        if node.end_lineno - node.lineno < 3 or "import " not in code:
            continue
        try:
            stree = ast.parse(code)
        except SyntaxError:
            continue
        if any(isinstance(s, (ast.Import, ast.ImportFrom)) for s in stree.body):
            out.append((node.lineno, node.end_lineno, code, stree))
    return out


def statement_heads(tree: ast.AST, offset: int = 0) -> dict[int, tuple[int, int]]:
    """{first line: (first, last header line)} of every statement: a compound statement's header ends where its body
    begins."""
    heads = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt):
            last = node.end_lineno
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.stmt):
                last = body[0].lineno - 1
            heads[node.lineno + offset] = (node.lineno + offset, max(last, node.lineno) + offset)
    return heads


def parse_markers(text: str, file: str) -> list[Act]:
    out, lines, open_block = [], text.split("\n"), None
    for n, line in enumerate(lines, 1):
        b = BLOCK.search(line)
        if b:
            if open_block:
                raise SystemExit(f"{file}:{n}: act-block {b.group(1)} inside {open_block[1]}")
            open_block = (n, b.group(1), b.group(2), b.group(3))
            continue
        e = END.search(line)
        if e:
            if not open_block or open_block[1] != e.group(1):
                raise SystemExit(f"{file}:{n}: act-end {e.group(1)} without its act-block")
            out += _with_alternatives(file, open_block[0], n, open_block[1], open_block[2], open_block[3])
            open_block = None
            continue
        a = ACT.search(line)
        if a:
            out += _with_alternatives(file, n, n, a.group(1), a.group(2), a.group(3))
        if "#" in line:
            for k, s in enumerate(SITE.finditer(line[line.index("#"):])):
                if s.group(2) == "act":
                    out.append(Act(file, n, n, s.group(1), "substitute", s.group(3), site=True, col=k))
    if open_block:
        raise SystemExit(f"{file}: act-block {open_block[1]} never ends")
    return out


def control_sites(text: str, tree: ast.AST) -> list[tuple[int, str]]:
    """[(line, what)]: every place a test takes control: a patch call, an attribute replaced inside a function or a
    script, a handler class."""
    sites = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) in PATCH_FUNCS:
            sites.append((node.lineno, "patch " + ast.unparse(node)[:80]))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign):
                    for tg in node.targets:
                        if isinstance(tg, ast.Attribute) and not (isinstance(tg.value, ast.Name)
                                                                  and tg.value.id in ("self", "cls")):
                            sites.append((node.lineno, "assign " + ast.unparse(tg)))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any("RequestHandler" in ast.unparse(b) for b in node.bases):
            sites.append((node.lineno, "handler " + node.name))
    for first, _, code, stree in scripts(text, tree):
        for node in ast.walk(stree):
            if isinstance(node, ast.Assign):
                for tg in node.targets:
                    if isinstance(tg, ast.Attribute) and isinstance(tg.value, ast.Name) and tg.value.id in ("d", "m"):
                        sites.append((first + node.lineno - 1, "script assign " + ast.unparse(tg)))
    return sorted(set(sites))


def _call_name(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _is_candidate(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Raise):
        return True
    if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Attribute) for t in stmt.targets):
        return True
    for node in ast.walk(stmt):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name not in PURE and not name.startswith(("real", "orig", "sup")):
                return True
    return False


def _site_exprs(scope: ast.AST):
    """The replacement expressions of the control sites in scope: a patch call's new value, a replaced attribute's."""
    for node in ast.walk(scope):
        if isinstance(node, ast.Call) and ast.unparse(node.func) in PATCH_FUNCS:
            if len(node.args) > 2:
                yield node.args[2]
            yield from (k.value for k in node.keywords if k.arg == "new")
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Attribute) and not (
                isinstance(t.value, ast.Name) and t.value.id in ("self", "cls")) for t in node.targets):
            yield node.value


def replacements(scope: ast.AST) -> list[ast.AST]:
    """The functions and lambdas a control site in scope puts in place of the real target, and every local function
    they call by name, transitively."""
    defs: dict[str, list[ast.FunctionDef]] = {}
    for node in ast.walk(scope):
        if isinstance(node, ast.FunctionDef) and node is not scope:
            defs.setdefault(node.name, []).append(node)
    found, todo = [], []
    for expr in _site_exprs(scope):
        for node in ast.walk(expr):
            if isinstance(node, ast.Name) and node.id in defs:
                todo += defs[node.id]
            elif isinstance(node, ast.Lambda):
                todo.append(node)
    while todo:
        fn = todo.pop()
        if any(fn is f for f in found):
            continue
        found.append(fn)
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in defs:
                todo += defs[node.func.id]
    return found


def candidates(text: str, tree: ast.AST) -> set[int]:
    """Statement lines that can act: inside a replacement (see replacements()), inside a handler class a test
    defines, or inside a replacement a scripted child or parent puts in place."""
    found = set()

    def scan(nodes, offset=0):
        for node in nodes:
            if isinstance(node, ast.Lambda):
                if any(isinstance(c, ast.Call) and _call_name(c) not in PURE
                       and not _call_name(c).startswith(("real", "orig", "sup")) for c in ast.walk(node.body)):
                    found.add(node.lineno + offset)
                continue
            for stmt in ast.walk(node):
                if stmt is node or not isinstance(stmt, ast.stmt):
                    continue
                if isinstance(stmt, (ast.FunctionDef, ast.ClassDef, ast.For, ast.With, ast.Try)):
                    continue
                if isinstance(stmt, (ast.If, ast.While)):
                    if any(isinstance(c, ast.Call) for c in ast.walk(stmt.test)) and _is_candidate(ast.Expr(stmt.test)):
                        found.add(stmt.lineno + offset)
                    continue
                if _is_candidate(stmt):
                    found.add(stmt.lineno + offset)
    for outer in ast.walk(tree):
        if isinstance(outer, ast.FunctionDef):
            scan(replacements(outer))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any("RequestHandler" in ast.unparse(b) for b in node.bases):
            scan([m for m in node.body if isinstance(m, ast.FunctionDef)])
    for first, _, code, stree in scripts(text, tree):
        scan(replacements(stree), first - 1)
    return found


def inventory():
    all_acts, problems = [], []
    for rel in FILES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(text)
        lines = text.split("\n")
        found = parse_markers(text, rel)
        ids = [a.id for a in found]
        problems += [f"{rel}: duplicate id {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
        heads = statement_heads(tree)
        script_list = scripts(text, tree)
        in_string = {n for node in ast.walk(tree) if isinstance(node, (ast.Constant, ast.JoinedStr))
                     and node.end_lineno > node.lineno for n in range(node.lineno + 1, node.end_lineno + 1)}
        allowed = {n for lo, hi in heads.values() for n in range(lo, hi + 1)} - in_string
        for first, _, code, stree in script_list:
            sheads = statement_heads(stree, first - 1)
            heads.update(sheads)
            allowed |= {n for lo, hi in sheads.values() for n in range(lo, hi + 1)}
        for a in found:  # markers on a statement's own lines (its header, for a compound one), so the trace sees them
            if a.first not in allowed:
                problems.append(f"{rel}:{a.first}: marker {a.id} is not on a statement the trace can see")
        spans = [(a.first, a.last, a) for a in found if not a.site and a.base == a.id]
        for lo, hi, a in spans:
            inner = [b for b in found if b is not a and not b.site and b.base == b.id and lo <= b.first <= hi]
            if inner and a.kind != "composite":
                problems.append(f"{rel}:{lo}: block {a.id} holds {[b.id for b in inner]}: mark it composite")
            if a.kind == "composite" and not inner:
                problems.append(f"{rel}:{lo}: composite {a.id} holds no separately marked act")
        covered = {n for lo, hi, _ in spans for n in range(lo, hi + 1)}
        for n, what in control_sites(text, tree):
            head = heads.get(n, (n, n))
            text_span = " ".join(lines[k - 1] for k in range(head[0], head[1] + 1))
            if not re.search(r"site \S+ (" + "|".join(SITE_CLASSES) + ")", text_span):
                problems.append(f"{rel}:{n}: unmarked control site: {what}")
        for n in sorted(candidates(text, tree)):
            head = heads.get(n, (n, n))
            text_span = " ".join(lines[k - 1] for k in range(head[0], head[1] + 1))
            if n not in covered and not NOACT.search(text_span) and not re.search(r"site \S+ \w+", text_span):
                problems.append(f"{rel}:{n}: unmarked candidate: {lines[n - 1].strip()[:100]}")
        all_acts += found
    return all_acts, problems


# ---- the trace and the per-case results (run inside a copy of the tree) ----

_CASE = ["-"]
_HITS: dict[str, set] = {}
_MARKS: dict[str, dict[int, list[str]]] = {}


def _marks_for(filename: str):
    if filename not in _MARKS:
        try:
            text = Path(filename).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            _MARKS[filename] = {}
            return _MARKS[filename]
        if "# act" not in text and "# site" not in text:
            _MARKS[filename] = {}
            return _MARKS[filename]
        lines = text.split("\n")
        try:
            tree = ast.parse(text)
            heads = statement_heads(tree)
            in_string = {n for node in ast.walk(tree) if isinstance(node, (ast.Constant, ast.JoinedStr))
                         and node.end_lineno > node.lineno for n in range(node.lineno + 1, node.end_lineno + 1)}
        except SyntaxError:
            heads, in_string = {}, set()
        marks = {}
        for n in range(1, len(lines) + 1):
            lo, hi = heads.get(n, (n, n))
            if any(k in in_string for k in range(lo, hi + 1)):  # a script's text: it runs where it is written out
                continue
            ids = [x for k in range(lo, hi + 1) for m in MARK_IDS.finditer(lines[k - 1]) for x in m.groups() if x]
            if ids:
                marks[n] = ids
        _MARKS[filename] = marks
    return _MARKS[filename]


def _tracer(out=None):
    def local(frame, event, arg):
        if event == "line":
            ids = _marks_for(frame.f_code.co_filename).get(frame.f_lineno)
            if ids:
                case = os.environ.get("HOLDSHORT_ACT_CASE", _CASE[0]) if out else _CASE[0]
                new = [i for i in ids if i not in _HITS.setdefault(case, set())]
                if new:
                    _HITS[case].update(new)
                    if out:
                        with open(out, "a", encoding="utf-8") as f:
                            f.write("".join(f"{case}\t{i}\n" for i in new))
        return local

    def glob(frame, event, arg):
        return local if _marks_for(frame.f_code.co_filename) else None
    return glob


SITECUSTOMIZE = """import os, sys
if os.environ.get("HOLDSHORT_ACT_TRACE"):  # the per-case execution trace of tools/fault_mutants.py
    import importlib.util
    _spec = importlib.util.spec_from_file_location(
        "_holdshort_fault_trace", os.path.join(os.environ["HOLDSHORT_ACT_ROOT"], "tools", "fault_mutants.py"))
    _fm = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_fm)
    _t = _fm._tracer(os.path.join(os.environ["HOLDSHORT_ACT_TRACE"], "child-%d.tsv" % os.getpid()))
    sys.settrace(_t)
    import threading
    threading.settrace(_t)
"""


def harness(out: Path, trace_dir: Path | None, names: list[str]) -> int:
    """Run the named tests (full unittest ids; all, if none) of FILES in this tree: per-case results and, with
    trace_dir, the acts each case executed. Writes out (JSON).

    A case is a test, keyed by its full unittest id (module, class, method), or one subTest invocation of it, keyed
    "<id> #<n> <description>" with n counting that test's subTest invocations from 0 in the order they run: two classes
    with the same method name, or one method repeating a subTest description, are distinct cases (GPT on 62999b9, F4).
    The trace and the result use the same key, carried on the subtest itself. A key recorded twice, a key holding a
    tab or a newline, a subtest whose key is unknown, a test id loaded twice and a named test not found are all
    errors of that case, never a result."""
    import unittest
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    results: dict[str, dict] = {}
    broken: dict[str, str] = {}  # case: the first reason its records cannot be trusted (applied at the end)

    def record(key, value):
        if key in results:
            broken.setdefault(key, "duplicate result records for one case")
        if "\t" in key or "\n" in key:
            broken.setdefault(key, "a case key holding a tab or a newline")
        results[key] = value

    def key_of(test):
        if isinstance(test, unittest.case._SubTest):
            return getattr(test, "_fault_case", None) or f"{test.id()} #? (a subtest outside the harness's subTest)"
        return test.id()
    if trace_dir is not None:
        os.environ["HOLDSHORT_ACT_TRACE"] = str(trace_dir)
        os.environ["HOLDSHORT_ACT_ROOT"] = str(ROOT)
        os.environ["PYTHONPATH"] = os.pathsep.join([str(trace_dir / "site"), os.environ.get("PYTHONPATH", "")])
    original_subtest = unittest.TestCase.subTest

    def set_case(case):
        _CASE[0] = case
        os.environ["HOLDSHORT_ACT_CASE"] = case

    @contextlib.contextmanager
    def subTest(self, msg=unittest.case._subtest_msg_sentinel, **params):
        with original_subtest(self, msg, **params):
            previous = _CASE[0]
            n = self.__dict__.get("_fault_subtests", 0)
            self.__dict__["_fault_subtests"] = n + 1
            self._subtest._fault_case = f"{self.id()} #{n} {self._subtest._subDescription()}"
            set_case(self._subtest._fault_case)
            try:
                yield
            finally:
                set_case(previous)
    unittest.TestCase.subTest = subTest

    def detail(test, err):
        etype, value, tb = err
        where = [f"{Path(fr.filename).name}:{fr.lineno}" for fr in traceback.extract_tb(tb)
                 if Path(fr.filename).name in {Path(f).name for f in FILES}]
        first = str(value).split("\n")[0][:200]
        return f"{etype.__name__}: {first} @ {where[-1] if where else '?'}"

    class Result(unittest.TestResult):
        def startTest(self, test):
            super().startTest(test)
            test.__dict__["_fault_subtests"] = 0
            set_case(test.id())

        def addSuccess(self, test):
            record(key_of(test), {"outcome": "pass"})

        def addFailure(self, test, err):
            record(key_of(test), {"outcome": "fail", "detail": detail(test, err)})

        def addError(self, test, err):
            record(key_of(test), {"outcome": "error", "detail": detail(test, err)})

        def addSkip(self, test, reason):
            record(key_of(test), {"outcome": "skip", "detail": reason})

        def addSubTest(self, test, subtest, err):
            case = key_of(subtest)
            if err is None:
                record(case, {"outcome": "pass"})
            elif issubclass(err[0], test.failureException):
                record(case, {"outcome": "fail", "detail": detail(test, err)})
            elif issubclass(err[0], unittest.SkipTest):
                record(case, {"outcome": "skip", "detail": str(err[1])})
            else:
                record(case, {"outcome": "error", "detail": detail(test, err)})

        def addExpectedFailure(self, test, err):
            record(key_of(test), {"outcome": "error", "detail": "expected failure"})

        def addUnexpectedSuccess(self, test):
            record(key_of(test), {"outcome": "error", "detail": "unexpected success"})

    import importlib
    suite, loaded = unittest.TestSuite(), set()
    for rel in FILES:
        module = importlib.import_module(rel[:-3].replace("/", "."))
        for t in _flatten(unittest.defaultTestLoader.loadTestsFromModule(module)):
            if t.id() in loaded:
                broken.setdefault(t.id(), "a test id loaded twice")
            loaded.add(t.id())
            if not names or t.id() in names:
                suite.addTest(t)
    for name in names:
        if name not in loaded:
            broken.setdefault(name, "a named test not found")
    if trace_dir is not None:
        t = _tracer()
        sys.settrace(t)
        threading.settrace(t)
    suite.run(Result())
    sys.settrace(None)
    threading.settrace(None)
    for key, why in broken.items():
        results[key] = {"outcome": "error", "detail": why}
    hits = {case: sorted(ids) for case, ids in _HITS.items()}
    if trace_dir is not None:
        for f in trace_dir.glob("child-*.tsv"):
            for line in f.read_text(encoding="utf-8").splitlines():
                case, ident = line.split("\t")
                hits.setdefault(case, [])
                if ident not in hits[case]:
                    hits[case].append(ident)
    out.write_text(json.dumps({"results": results, "hits": hits}), encoding="utf-8")
    return 0


def _flatten(suite):
    for t in suite:
        if hasattr(t, "_testMethodName"):
            yield t
        else:
            yield from _flatten(t)


# ---- mutation ----

def _abs(text_lines_b: list[bytes], line: int, col: int) -> int:
    return sum(len(x) + 1 for x in text_lines_b[:line - 1]) + col


def _statement_span(text: str, line: int) -> tuple[int, int]:
    """The lines of the simple statement that starts on line (a script's statement for a line inside a script), or
    (line, line)."""
    tree = ast.parse(text)
    for first, _, code, stree in scripts(text, tree):
        for node in ast.walk(stree):
            if isinstance(node, ast.stmt) and node.lineno + first - 1 == line and not hasattr(node, "body"):
                return line, node.end_lineno + first - 1
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt) and node.lineno == line and not hasattr(node, "body"):
            return line, node.end_lineno
    return line, line


def mutate(text: str, act: Act) -> str:
    lines = text.split("\n")
    first = lines[act.first - 1]
    indent = first[:len(first) - len(first.lstrip())]
    if not act.site:  # the marked lines, or the whole statement a one-line marker starts, become the removal
        last = act.last if act.last > act.first else _statement_span(text, act.first)[1]
        lines[act.first - 1:last] = [indent + (act.removal or "pass")]
        return "\n".join(lines)
    if act.removal:  # an explicit removal replaces the statement the marker is on
        lines[act.first - 1:_statement_span(text, act.first)[1]] = [indent + act.removal]
        return "\n".join(lines)
    data = text.encode("utf-8")
    blines = data.split(b"\n")
    tree = ast.parse(text)
    spans = [(lo, hi) for lo, hi in statement_heads(tree).values() if lo <= act.first <= hi]
    lo, hi = min(spans, key=lambda s: s[1] - s[0]) if spans else (act.first, act.first)
    calls = sorted((n for n in ast.walk(tree) if isinstance(n, ast.Call) and lo <= n.lineno <= hi
                    and ast.unparse(n.func) in PATCH_FUNCS), key=lambda n: (n.lineno, n.col_offset))
    marked = [m.group(1) for k in range(lo, hi + 1) if "#" in lines[k - 1]
              for m in SITE.finditer(lines[k - 1][lines[k - 1].index("#"):])]
    if calls:
        if len(marked) != len(calls):
            raise SystemExit(f"{act.file}:{act.first}: {len(calls)} patch calls, {len(marked)} site markers")
        call = calls[marked.index(act.id)]
        target = call.args[2] if len(call.args) > 2 else next(k.value for k in call.keywords if k.arg == "new")
        obj, name = ast.unparse(call.args[0]), ast.unparse(call.args[1])
        lo = _abs(blines, target.lineno, target.col_offset)
        hi = _abs(blines, target.end_lineno, target.end_col_offset)
        return (data[:lo] + f"getattr({obj}, {name})".encode() + data[hi:]).decode("utf-8")
    m = re.match(r"^(\s*)([\w.\[\]\"']+)\s*=\s*(.+?)(\s*#.*)?$", lines[act.first - 1])
    if not m:
        raise SystemExit(f"{act.file}:{act.first}: site {act.id}: no removal can be derived")
    lines[act.first - 1:_statement_span(text, act.first)[1]] = [f"{m.group(1)}{m.group(2)} = {m.group(2)}"]
    return "\n".join(lines)


def compiles(text: str) -> str | None:
    try:
        tree = ast.parse(text)
        compile(tree, "<mutant>", "exec")
        for first, _, code, _stree in scripts(text, tree):
            compile(code, f"<script at line {first}>", "exec")
    except SyntaxError as e:
        return f"{e.msg} at line {e.lineno}"
    # a script whose code no longer parses is no longer found by scripts(): compare the counts
    return None


def _script_count(text: str) -> int:
    return len(scripts(text, ast.parse(text)))


# ---- the proof ----

def copy_tree(src: Path, dst: Path):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"), symlinks=True)


def run_harness(tree: Path, names: list[str], trace: bool, timeout: int) -> dict | str:
    out = tree / ".fault-harness.json"
    out.unlink(missing_ok=True)
    cmd = [sys.executable, str(tree / "tools" / "fault_mutants.py"), "--harness", str(out), "--files", *FILES]
    trace_dir = tree / ".fault-trace"
    if trace:
        shutil.rmtree(trace_dir, ignore_errors=True)
        (trace_dir / "site").mkdir(parents=True)
        (trace_dir / "site" / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
        cmd += ["--trace-dir", str(trace_dir)]
    cmd += ["--", *names]
    # no bytecode is written or reused: each mutant tree is a fresh copy without __pycache__, and with
    # PYTHONDONTWRITEBYTECODE no cached .pyc (validated only by a whole-second mtime and the size) can stand in for a
    # mutated source in this run or a later one (the coordinator, from #187's runner)
    env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "PYTHONPATH")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        p = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout"
    if not out.exists():
        return f"harness exited {p.returncode}: {p.stderr.strip().splitlines()[-1:] or ''}"
    return json.loads(out.read_text(encoding="utf-8"))


def verdict(case: str, results: dict) -> tuple[str, str]:
    """RED (an assertion failed in the case), GREEN (it passed) or HARNESS (anything else)."""
    r = results.get(case)
    if r is None and " " not in case:  # a whole test whose subtests reported
        subs = [v for k, v in results.items() if k.startswith(case + " ")]
        if subs and all(v["outcome"] in ("pass", "fail") for v in subs) and any(v["outcome"] == "fail" for v in subs):
            return "RED", next(v["detail"] for v in subs if v["outcome"] == "fail")
        if subs and any(v["outcome"] not in ("pass", "fail") for v in subs):
            return "HARNESS", next(v["detail"] for v in subs if v["outcome"] not in ("pass", "fail"))
    if r is None:
        return "HARNESS", "case missing"
    return {"fail": "RED", "pass": "GREEN"}.get(r["outcome"], "HARNESS"), r.get("detail", r["outcome"])


def prove(acts_: list[Act], base: Path, jobs: int, timeout: int, only: list[str] = ()):
    snapshot = base / "snapshot"
    copy_tree(ROOT, snapshot)
    traced = run_harness(snapshot, list(only), True, timeout * 6)
    if isinstance(traced, str):
        raise SystemExit(f"the traced run failed: {traced}")
    results, hits = traced["results"], traced["hits"]
    bad_base = {c: r for c, r in results.items() if r["outcome"] not in ("pass", "skip")}
    skipped = {c: r for c, r in results.items() if r["outcome"] == "skip"}  # environment skips: no act ran in them
    for c, r in sorted(skipped.items()):
        print(f"SKIPPED\t{c}\t{r.get('detail', '')}", flush=True)
    by_act: dict[str, list[str]] = {}
    for case, ids in hits.items():
        for i in ids:
            by_act.setdefault(i, []).append(case)
    rows = []

    def one(act: Act):
        cases = sorted(set(by_act.get(act.base, [])))
        if not cases:
            return act, [], "UNEXERCISED", []
        broken = [c for c in cases if verdict(c, results)[0] != "GREEN"]
        if broken:
            return act, cases, "BASE-NOT-PASSING", [(c, verdict(c, results)) for c in broken]
        with tempfile.TemporaryDirectory(dir=base) as td:
            tree = Path(td) / "tree"
            copy_tree(snapshot, tree)
            src = tree / act.file
            before = src.read_text(encoding="utf-8")
            try:
                mutated = mutate(before, act)
            except (SystemExit, Exception) as e:  # no removal could be derived: reported, never red
                return act, cases, "INVALID", [("-", ("HARNESS", f"mutation: {e}"))]
            problem = compiles(mutated)
            if problem is None and _script_count(mutated) != _script_count(before):
                problem = "an embedded script no longer parses"
            if problem:
                return act, cases, "INVALID", [("-", ("HARNESS", problem))]
            src.write_text(mutated, encoding="utf-8")
            names = sorted({c.split(" ")[0] for c in cases})  # full test ids
            res = run_harness(tree, names, False, timeout)
            if isinstance(res, str):
                return act, cases, "HARNESS", [(c, ("HARNESS", res)) for c in cases]
            per = [(c, verdict(c, res["results"])) for c in cases]
            overall = "RED" if all(v[0] == "RED" for _, v in per) else \
                "GREEN" if any(v[0] == "GREEN" for _, v in per) else "HARNESS"
            return act, cases, overall, per
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for row in pool.map(one, acts_):
            rows.append(row)
            act, cases, overall, per = row
            print(f"{overall}\t{act.id}\t{act.kind}{' site' if act.site else ''}\t{act.file}:{act.first}\t"
                  f"{len(cases)} case(s)", flush=True)
            for c, (v, d) in per:
                print(f"    {v}\t{c}\t{d}", flush=True)
    return rows, bad_base


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--inventory", action="store_true")
    ap.add_argument("--harness")
    ap.add_argument("--trace-dir")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--dev", action="store_true", help="development only: prove despite inventory problems")
    ap.add_argument("--dev-tests", nargs="*", default=[], help="development only: trace just these tests (full ids)")
    ap.add_argument("--files", nargs="+", help="the test files, relative to the tree (default: the two host suites)")
    ap.add_argument("ids", nargs="*")
    args = ap.parse_args(argv)
    if args.files:
        global FILES
        FILES = tuple(args.files)
    if args.harness:
        return harness(Path(args.harness), Path(args.trace_dir) if args.trace_dir else None, args.ids)
    found, problems = inventory()
    if args.inventory:
        for a in found:
            print(f"{a.id}\t{'site ' if a.site else ''}{a.kind}\t{a.file}:{a.first}\t-> {a.removal or '(derived)'}")
        print(f"{len(found)} acts; {len(problems)} inventory problems")
        for p in problems:
            print("PROBLEM", p)
        return 1 if problems else 0
    if problems:
        for p in problems:
            print("PROBLEM", p)
        if not (args.dev or args.dev_tests):
            return 1
    if args.ids:
        unknown = [i for i in args.ids if i not in {a.id for a in found}]
        if unknown:
            print(f"unknown act ids: {unknown}")
            return 2
        found = [a for a in found if a.id in args.ids]
    base = Path(tempfile.mkdtemp(prefix="fault-mutants-"))
    try:
        rows, bad_base = prove(found, base, args.jobs, args.timeout, args.dev_tests)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    if bad_base:
        print(f"{len(bad_base)} case(s) not passing in the traced run:")
        for c, r in sorted(bad_base.items()):
            print(f"    {c}\t{r['outcome']}\t{r.get('detail', '')}")
    red = sum(1 for _, _, o, _ in rows if o == "RED")
    cases = sum(len(c) for _, c, _, _ in rows)
    print(f"{len(rows)} acts, {cases} act-case pairs; {red} acts red in every case; {len(rows) - red} not")
    return 0 if red == len(rows) and not bad_base and not problems and not (args.dev or args.dev_tests) else 1


if __name__ == "__main__":
    sys.exit(main())
