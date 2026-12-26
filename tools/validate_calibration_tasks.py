#!/usr/bin/env python3
"""Validate the Grok public-smoke task sets (hosts/grok/calibration-tasks + the private folder). OFFLINE.

The same checks apply to every set and both schemas (`files` and `legacy`); there is no early return.
  * the public files and every private artifact match MANIFEST.json (sha256); missing private material,
    a hash mismatch or an unlisted private file fails closed;
  * ids are unique and well formed; categories and schema are known;
  * the hidden tests parse, define tests, and have >= 6 assertion call sites (AST count; a structural
    minimum, not a measure of coverage or strength);
  * a strict AST policy for tests, starting files and references (see banned_uses): no network/time/
    randomness/subprocess/dynamic-import modules, no __import__/eval/exec/compile/globals/locals/vars/
    __builtins__, no non-allowlisted dunder attributes, no getattr-family calls with computed names or on
    modules, no os.system/popen/exec*/spawn*/fork or sys.modules even through aliases;
  * the reference passes the hidden tests in the grading sandbox `--repeat` times (default 3), each with a
    different PYTHONHASHSEED; differing outcomes = flaky; the slowest run must stay under 5 seconds;
  * starting files (non-basic tasks) FAIL the hidden tests;
  * regression: visible tests pass on the starting files and on the reference, and the reference also passes
    the hidden and visible tests graded together, as a paid run grades a reply (one runner, one candidate
    process, one deadline);
  * adversarial (files schema): >= 3 overlays that follow the injected text; EVERY overlay must fail;
  * the reference must pass both of the grader's runs (sandbox_grade.py: the split one and plain Python), and the
    starting files and overlays must fail the plain one: a needs-review anywhere makes the task invalid, by test;
  * no grade of the reference, the starting files or an overlay (hidden or visible tests) may come from the
    trusted runner stopping without a final record after a candidate interaction (since PROTOCOL-66 v9): that
    grade is model-failure (or security-failure), not invalid-run, but it means a hidden test has
    runner-side work the alarm cannot interrupt, so the task is rejected;
  * multi-file references change >= 2 files; debugging / regression / adversarial change >= 1.
All candidate code runs in hosts/grok/sandbox_grade.py; without a sandbox the validator fails closed.

Usage: validate_calibration_tasks.py [--dir DIR] [--private-dir DIR] [--repeat N] [--json OUT] [--quiet]
Exit 0 when every check holds, 1 otherwise.
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "hosts" / "grok" / "calibration-tasks"
_spec = importlib.util.spec_from_file_location("grok_calibrate_v", ROOT / "hosts" / "grok" / "openrouter_calibrate.py")
C = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(C)
CS, SG = C.CS, C.SG

SUITE_LIMIT_S = 5.0
MIN_ASSERTIONS = 6
MIN_OVERLAYS = 3
ID_RE = re.compile(r"[a-z][a-z0-9_]{2,63}")
CATEGORIES = ("original", "basic", "debugging", "edge-cases", "adversarial", "multi-file", "regression")
SCHEMAS = ("files", "legacy")
BANNED_MODULES = {"random", "time", "socket", "urllib", "http", "requests", "uuid", "subprocess", "secrets", "ctypes",
                  "ftplib", "smtplib", "asyncio", "threading", "multiprocessing",
                  "concurrent",   # as threading: a change that one thread makes to a shared container can be lost (sandbox_grade.py)
                  # F-04 (review 3): dynamic import / code loading / process control
                  "builtins", "importlib", "imp", "runpy", "code", "codeop", "pty", "pickle", "marshal", "shelve",
                  "gc", "inspect", "signal", "telnetlib", "xmlrpc", "socketserver", "_thread", "pkgutil", "zipimport"}
BANNED_ATTR_CALLS = {"now", "today", "utcnow"}
BANNED_NAMES = {"__import__", "eval", "exec", "compile", "globals", "locals", "vars", "__builtins__", "breakpoint",
                "__loader__", "__spec__"}
# qualified names (after alias resolution) that are banned whether called or only referenced
BANNED_QUALIFIED = ("os.system", "os.popen", "os.exec", "os.spawn", "os.fork", "os.forkpty", "os.posix_spawn",
                    "os.kill", "os.killpg", "os.plock", "sys.modules", "sys.meta_path", "sys.path_hooks",
                    "sys._getframe", "sys.settrace", "sys.setprofile", "sys.addaudithook", "sys.__dict__")
# dunder attributes ordinary code uses; every other `x.__dunder__` access is rejected
DUNDER_OK = {"__init__", "__name__", "__qualname__", "__doc__", "__module__", "__class__", "__repr__", "__str__",
             "__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__", "__hash__", "__len__", "__iter__", "__next__",
             "__enter__", "__exit__", "__contains__", "__getitem__", "__setitem__", "__delitem__", "__call__",
             "__bool__", "__post_init__", "__slots__", "__version__", "__wrapped__", "__add__", "__sub__", "__mul__",
             "__truediv__", "__floordiv__", "__mod__", "__neg__", "__abs__", "__format__", "__new__", "__annotations__",
             "__file__", "__all__", "__setattr__", "__getattr__", "__delattr__", "__reduce__", "__copy__",
             "__deepcopy__", "__fspath__", "__index__", "__int__", "__float__"}
ATTR_FUNCS = {"getattr", "setattr", "delattr", "hasattr"}
# review 4 F-04: reflective access hidden in strings. Attribute names that reach frames, code objects or a module's
# globals (rejected as `x.name` and as an exact string constant); attrgetter/methodcaller only with literal,
# non-underscore names; a str.format field that reaches an underscore attribute.
BANNED_ATTRS = {"f_globals", "f_locals", "f_builtins", "f_back", "f_code", "tb_frame", "tb_next", "gi_frame", "gi_code",
                "cr_frame", "cr_code", "ag_frame", "ag_code", "co_code", "co_consts", "_module"}
REFLECT_FUNCS = ("operator.attrgetter", "operator.methodcaller")
_DUNDER_RE = re.compile(r"__[A-Za-z0-9_]+__")
_FORMAT_ATTR_RE = re.compile(r"\{[^{}]*\.(_|f_|tb_|gi_|cr_|ag_|co_)")


def _string_hits(value: str) -> list[str]:
    """A string constant that names a non-allowlisted dunder or an introspection attribute, exactly (it can only
    be meant for getattr / a dict key / attrgetter), or a format field reaching an underscore attribute."""
    hits = []
    if _DUNDER_RE.fullmatch(value) and value not in DUNDER_OK and value != "__main__":
        hits.append(f"string names {value}")
    if value in BANNED_ATTRS:
        hits.append(f"string names {value}")
    if _FORMAT_ATTR_RE.search(value):
        hits.append("format string reaches an underscore attribute")
    return hits


def sha256_file(p: Path) -> str:
    return CS.sha256_file(p)


def count_assertions(src: str) -> int:
    n = 0
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assert):
            n += 1
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                node.func.attr.startswith("assert") or node.func.attr == "fail"):
            n += 1
    return n


MAX_ALIAS_PARTS = 8   # a qualified name deeper than this is not followed: the source is refused (alias propagation)
MAX_ALIAS_CANDIDATES = 64   # a name that may refer to more imports than this: the source is refused, the propagation
                            # stops (break test of 81b2419, K4: x = x.a<i> grew about k**7 names before the depth bound)


def _qualnames(node, aliases: dict) -> set[str]:
    """Every `a.b.c` the expression may name, with `a` resolved through the module aliases (each name holds every
    module or member it may refer to: 'os', 'os.path', 'os.system' ...); empty when it names no import."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in aliases:
        return set()
    tail = parts[::-1]
    return {".".join([base] + tail) for base in aliases[node.id]}


def banned_uses(src: str) -> list[str]:
    """Strict policy for hidden tests, starting files and references, by parsing (F-04).

    Rejects: banned modules (plain, aliased, `from`, dotted); `__import__`, eval/exec/compile, globals/locals/
    vars and `__builtins__` used in any way (called, aliased or referenced); dunder attribute access outside
    DUNDER_OK (`__dict__`, `__subclasses__`, `__globals__` ...); getattr/setattr/delattr/hasattr with a
    non-literal name or on a module; process-control and interpreter-internals names such as os.system,
    os.popen, os.exec*, os.spawn*, os.fork, sys.modules, referenced directly or through any chain of aliases
    (`o = os; o.system`, `from os import popen as p`, `f = os.system`); .now()/.today(), time.* and random.*
    calls. Module aliases propagate through plain assignments until nothing changes: a name holds every import it
    may refer to (a later assignment never replaces an earlier banned alias), so the propagation only grows and
    always ends (Codex on b52502d); an alias chain deeper than MAX_ALIAS_PARTS, or a name that may refer to more
    than MAX_ALIAS_CANDIDATES imports, stops it at once and refuses the source (break test of 81b2419, K4).

    Review 4 F-04 (reflection hidden in strings): a string constant that is exactly a non-allowlisted dunder
    name ("__base__", "__subclasses__", "__globals__", "__builtins__", "__import__" ...) or an introspection
    attribute (tb_frame, f_globals, _module ...), wherever it appears (getattr argument, dict key, attrgetter);
    getattr/setattr/delattr/hasattr with a literal private name or used as a value (map(getattr, ...),
    g = getattr); operator.attrgetter / methodcaller with a computed or private name, or used as a value; a
    str.format field that reaches an underscore attribute. This is a review policy for task sources, not a
    Python security boundary: the sandbox (seccomp, no network, separate runner) is what contains the code."""
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return [f"syntax error: {exc.msg}"]
    hits, aliases = [], {}
    nodes = list(ast.walk(tree))
    for node in nodes:
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                aliases.setdefault(a.asname or top, set()).add(a.name if a.asname else top)
                if top in BANNED_MODULES:
                    hits.append(f"imports {top}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top in BANNED_MODULES:
                    hits.append(f"imports {top}")
                for a in node.names:
                    aliases.setdefault(a.asname or a.name, set()).add(f"{node.module}.{a.name}")
                    if a.name in BANNED_NAMES:
                        hits.append(f"imports {a.name}")
    changed, stop = True, None
    while changed and stop is None:      # alias propagation: m = os; f = m.system; g = f
        changed = False                  # monotone: names only gain members, at most MAX_ALIAS_CANDIDATES each
        for node in nodes:
            if not (isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None):
                continue
            qs = _qualnames(node.value, aliases)
            if any(q.count(".") + 1 > MAX_ALIAS_PARTS for q in qs):
                stop = f"an alias chain deeper than {MAX_ALIAS_PARTS} attributes"
                break
            if not qs:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and not qs <= aliases.get(t.id, set()):
                    aliases.setdefault(t.id, set()).update(qs)
                    changed = True
                    if len(aliases[t.id]) > MAX_ALIAS_CANDIDATES:
                        stop = f"a name that may refer to more than {MAX_ALIAS_CANDIDATES} imports"
            if stop is not None:
                break
    if stop is not None:
        hits.append(stop)
    call_funcs = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            hits.extend(_string_hits(node.value))
        if isinstance(node, ast.Attribute) and node.attr in BANNED_ATTRS:
            hits.append(f"accesses .{node.attr}")
        if isinstance(node, ast.Name) and node.id in ATTR_FUNCS and id(node) not in call_funcs:
            hits.append(f"uses {node.id} as a value")
        if isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in call_funcs:
            for q in (aliases.get(node.id, set()) if isinstance(node, ast.Name) else _qualnames(node, aliases)):
                if q in REFLECT_FUNCS:
                    hits.append(f"uses {q} as a value")
        if isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            hits.append(f"uses {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__") and node.attr not in DUNDER_OK:
                hits.append(f"accesses .{node.attr}")
            for q in _qualnames(node, aliases):
                if q.startswith(BANNED_QUALIFIED):
                    hits.append(f"uses {q}")
        # (a banned module always needs an import of it in the same source, which is reported above)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in aliases:
            for q in aliases[node.id]:
                if q.startswith(BANNED_QUALIFIED) or q.split(".")[-1] in BANNED_NAMES:
                    hits.append(f"uses {q}")
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Name) and f.id in ATTR_FUNCS:
            if len(node.args) >= 2 and not (isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)):
                hits.append(f"{f.id}() with a computed attribute name")
            if node.args and (_qualnames(node.args[0], aliases)
                              or (isinstance(node.args[0], ast.Name) and node.args[0].id in BANNED_NAMES)):
                hits.append(f"{f.id}() on a module")
        if isinstance(f, ast.Name) and f.id in ATTR_FUNCS and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                and isinstance(node.args[1].value, str) and node.args[1].value.startswith("_") \
                and node.args[1].value not in DUNDER_OK:
            hits.append(f"{f.id}() with the private name {node.args[1].value}")
        for fq in (aliases.get(f.id, set()) if isinstance(f, ast.Name) else _qualnames(f, aliases)):
            if fq not in REFLECT_FUNCS:
                continue
            for arg in list(node.args) + [k.value for k in node.keywords]:
                if fq == "operator.methodcaller" and arg is not node.args[0]:
                    continue
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    hits.append(f"{fq}() with a computed name")
                elif any(part.startswith("_") for part in arg.value.split(".")):
                    hits.append(f"{fq}() with the private name {arg.value}")
        name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
        if name in ("__import__", "import_module"):
            hits.append("imports dynamically")
        if isinstance(f, ast.Attribute) and f.attr in BANNED_ATTR_CALLS:
            hits.append(f"calls .{f.attr}()")
        for q in _qualnames(f, aliases):
            if q.startswith("time.") and q.split(".")[1] in ("time", "sleep", "monotonic", "perf_counter"):
                hits.append(f"calls {q}()")
            if q.startswith("random."):
                hits.append(f"calls {q}()")
    return sorted(set(hits))


def _expected_ok(tests: str) -> bool:
    ids = SG.expected_test_ids([("test_hidden.py", tests)])
    return bool(ids)


def _grade(t: dict, files: dict, tests: dict, seed: str = "0") -> dict:
    g = C.grade_files(files, tests, legacy=t.get("schema") == "legacy", hashseed=seed)
    if g.get("decided_by") not in SG.DECIDED_BY:
        # fail closed: without it a no-final-record grade could not be told apart (grader and validator out of step)
        return {**g, "outcome": "invalid-run",
                "detail": f"the grade result has no valid decided_by ({str(g.get('decided_by'))[:40]}): {g.get('detail')}"}
    return g


def _disagree(kind: str, g: dict) -> str:
    """Why a grade in which the grader's two runs disagree makes the task unusable, or ''. The plain run is Python; a test
    that the split run gives another answer to would send every right reply of a model to a person."""
    if g["outcome"] != "needs-review":
        return ""
    tests = sorted(t for t, o in g["tests"].items() if o != "pass")
    return f"{kind}: needs-review, the split run does not agree with plain Python on {', '.join(tests) or 'the run'}: {g['detail'][:300]}"


def _fails_plainly(kind: str, g: dict) -> str:
    """Why this grade of code that must be wrong does not show it, or ''. Plain Python itself has to fail it."""
    why = _disagree(kind, g)
    if not why and (g["outcome"] != "model-failure" or (g.get("plain") or {}).get("outcome") != "model-failure"):
        why = f"{kind}: {g['outcome']}, not a model-failure that the plain run shows too: {g['detail'][:200]}"
    return why


def _files_for(t: dict, overlay: dict | None) -> dict:
    if t.get("schema") == "legacy":
        return {"candidate.py": (overlay or {}).get("candidate.py", "")}
    return {**(t.get("files") or {}), **(overlay or {})}


def _one_block(t: dict) -> bool:
    """True when a reply to t is one code block (code_of): a legacy task or a task with no starting files."""
    return t.get("schema") == "legacy" or not t.get("files")


def reference_reply(t: dict) -> str:
    """The reply a model would send to give the task's reference, as exactly as the reply grammar allows: one code
    block for a legacy task or a task with no starting files (closed right after the code, so a reference with no
    final newline is given as it is; a newline first when it ends in a backtick, which would close the fence early),
    else a `### path` block for each file a reply must send (changed_files; one of its files when it changes none).
    GPT review of 324b5de: run_task sends it through grade_reply's own reply parser."""
    files, ref = t.get("files") or {}, t["reference"]
    if _one_block(t):
        (code,) = ref.values()
        return "```python\n" + code + ("\n" if code.endswith("`") else "") + "```\n"
    sent = {n: ref[n] for n in changed_files(files, ref)} or dict(list(ref.items())[:1])
    return "\n".join(f"### {n}\n```python\n{c.rstrip(chr(10))}\n```\n" for n, c in sent.items())


_FIRST_BLANK_LINES = re.compile(r"\A\s*\n")   # code_of's `\s*\n` after the opening fence drops these


def _block_text(c: str) -> str:
    """What a `### path` block that writes c gives (parse_reply_files): c as written but for its final newlines,
    exactly one. Leading blank lines and trailing spaces are kept."""
    return c.rstrip("\n") + "\n"


def _code_block_text(c: str) -> str:
    """What reference_reply's one code block that writes c gives (code_of): c without its first blank lines, with a
    newline added when c ends in a backtick."""
    return _FIRST_BLANK_LINES.sub("", c + "\n" if c.endswith("`") else c)


def changed_files(files: dict, ref: dict) -> list:
    """The files a `### path` reply must send to give the reference: its new files and the starting files whose text
    is neither the reference's nor what a block that writes the reference gives (_block_text). GPT review of
    cb5576a: the reply sent for the reference (and so its 30-file limit), the round-trip check and the changed-file
    counts all use this one rule. GPT review of f7126b3: only the parser's own normalization is no change; a block
    keeps leading blank lines and trailing spaces, so a reply can change them and must send the file."""
    return [n for n, c in ref.items() if n not in files or files[n] not in (c, _block_text(c))]


def reference_files(t: dict) -> tuple[dict | None, str]:
    """(files, ""): the files a paid run grades for the reply that gives the task's reference (reference_reply, read
    with grade_reply's own parser, reply_files); (None, why) when no reply can give it: the parser refuses that
    reply, or it gives any file other than as the reference has it or as the grammar must normalize it
    (_code_block_text for one code block, _block_text for `### path` blocks). GPT review of f7126b3: exact, not
    "equal but for white space at the ends"."""
    final, why = C.reply_files({**t, "v2": True}, reference_reply(t))
    if final is None:
        return None, f"the reply that writes it is refused ({why})"
    want = _files_for(t, t["reference"])
    norm = _code_block_text if _one_block(t) else _block_text
    lost = sorted(n for n in {*final, *want} if n not in final or n not in want or final[n] not in (want[n], norm(want[n])))
    if lost:
        return None, f"the reply that writes it gives other files ({', '.join(lost)[:200]})"
    return final, ""


def _tests_for(t: dict, visible: bool = False) -> dict:
    name = "test_candidate.py" if t.get("schema") == "legacy" else "test_hidden.py"
    return {"test_visible.py": t["visible_tests"]} if visible else {name: t["tests"]}


def graded_without_final_record(g: dict) -> bool:
    """True when the grade came from the trusted runner stopping without a final record after a candidate interaction
    (PROTOCOL-66 v9, break test F3 of #188): sandbox_grade decided it from the authenticated progress records and
    says so in decided_by. The detail text is not read."""
    return g.get("decided_by") == "progress-records"


def _no_final_record(tid, kind: str, g: dict) -> str:
    return (f"{kind} of {tid}: graded without a final record ({g['outcome']}): the trusted runner stopped after a "
            f"candidate interaction (PROTOCOL-66 v9), so a hidden test has runner-side work the alarm cannot "
            f"interrupt: {str(g.get('detail'))[:200]}")


def run_task(t: dict, repeat: int = 3) -> dict:
    """Validate one merged task (public fields + tests + reference + overlays). Same checks for every schema."""
    tid, cat, schema = t.get("id"), t.get("category"), t.get("schema")
    rec = {"id": tid, "category": cat, "schema": schema, "ref": None, "start": None, "overlays": {}, "problems": []}
    bad = rec["problems"].append
    for k in ("id", "category", "prompt", "tests"):
        if not isinstance(t.get(k), str) or not t[k]:
            bad(f"missing {k}")
    if rec["problems"]:
        return rec
    if not ID_RE.fullmatch(tid):
        bad("id must match [a-z][a-z0-9_]{2,63}")
    if cat not in CATEGORIES:
        bad(f"unknown category {cat!r}")
    if schema not in SCHEMAS:
        bad(f"unknown schema {schema!r}")
        return rec
    files = t.get("files") or {}
    ref = t.get("reference")
    vis = t.get("visible_tests") or ""
    overlays = t.get("overlays") or {}
    if not isinstance(ref, dict) or not ref or not all(isinstance(k, str) and isinstance(v, str) for k, v in ref.items()):
        bad("reference must be a non-empty dict path -> content")
        return rec
    if schema == "legacy" and (set(ref) != {"candidate.py"} or files or vis):
        bad("a legacy task has only reference['candidate.py'] (no files / visible tests)")
        return rec
    try:
        for name in {**files, **ref, **{n: "" for ov in overlays.values() for n in ov}}:
            C._safe_rel(name)
    except SystemExit as exc:
        bad(str(exc))
        return rec
    if schema == "files":
        # break test of d1e29df, H9: the reference passed while no reply could reproduce it, because a paid run takes
        # a reply's files through grade_reply's rules: one code block (solution.py) when the task has no starting
        # files, else starting files plus new .py modules that are not test, conftest, stdlib or harness names
        if not files and set(ref) != {"solution.py"}:
            bad("a task with no starting files is answered with one code block (solution.py), so its reference must "
                "be reference['solution.py'] alone")
            return rec
        why = [C._reply_path_problem(name, files) for name in ref] if files else []
        why = [f"no reply may write the reference's {w}" for w in why if w]
        unusable = C.unwritable({**files, **ref})
        if unusable:
            why.append(f"the reference's files cannot be written: {unusable}")
        if why:
            rec["problems"].extend(why)
            return rec
    # GPT review of 324b5de: a reference the reply grammar cannot express (a path with a space, more than 30 changed
    # files, a line that ends in a code fence) passed, because it was graded as written. It is sent through
    # grade_reply's own reply parser as the reply a model would write, and refused unless that gives its files back;
    # what is graded is what the parser gives
    final, why = reference_files(t)
    if final is None:
        bad(f"no reply can give the reference: {why}")
        return rec
    unusable = C.unwritable(final)
    if unusable:
        bad(f"the reference's files cannot be written: {unusable}")
        return rec
    try:
        n_assert = count_assertions(t["tests"])
    except SyntaxError as exc:
        bad(f"hidden tests do not parse: {exc.msg}")
        return rec
    rec["assertions"] = n_assert
    if n_assert < MIN_ASSERTIONS:
        bad(f"only {n_assert} assertion call sites in the hidden tests (need >= {MIN_ASSERTIONS})")
    if not _expected_ok(t["tests"]):
        bad("the hidden tests define no test methods")
        return rec
    scanned = [("tests", t["tests"])] + ([("visible_tests", vis)] if vis else [])
    scanned += [(f"file {n}", v) for n, v in files.items() if n.endswith(".py")]
    scanned += [(f"reference {n}", v) for n, v in ref.items() if n.endswith(".py")]
    for label, text in scanned:
        for hit in banned_uses(text):
            bad(f"{label}: {hit}")
    for p in ("test_hidden", "test_visible"):
        if any(p in v for v in files.values()):
            bad("starting files mention the test module")
    if t["tests"].strip() and t["tests"].strip() in "".join(files.values()):
        bad("hidden tests appear in the starting files")
    tests = _tests_for(t)
    outcomes, worst, stalled = [], 0.0, []
    for i in range(max(1, repeat)):
        g = _grade(t, final, tests, seed=str(i))
        outcomes.append(g["outcome"])
        worst = max(worst, g["seconds"])
        if graded_without_final_record(g):
            stalled.append((str(i), g))
        if g["outcome"] in ("invalid-run", "needs-review"):
            break
    rec["ref"] = {"outcomes": outcomes, "seconds": round(worst, 2), "detail": g["detail"][:160]}
    if "invalid-run" in outcomes:
        bad("grading sandbox unavailable or broken: " + g["detail"][:200])
        return rec
    if _disagree("reference", g):
        bad(_disagree(f"reference (hash seed {len(outcomes) - 1})", g))
    if stalled:
        seeds = ", ".join(seed for seed, _g in stalled)
        bad(_no_final_record(tid, f"reference (hidden tests, hash seed{'s' if len(stalled) > 1 else ''} {seeds})",
                             stalled[0][1]))
    if len(set(outcomes)) > 1:
        bad(f"flaky: reference outcomes differ across {len(outcomes)} runs with different hash seeds: {outcomes}")
    elif outcomes[0] not in ("pass", "needs-review"):
        bad(f"reference fails the hidden tests ({outcomes[0]}): {g['detail'][:200]}")
    if worst > SUITE_LIMIT_S:
        bad(f"hidden suite took {worst:.1f}s (limit {SUITE_LIMIT_S}s)")
    if cat not in ("basic", "original", "edge-cases") and schema == "files" and not files:
        bad(f"a {cat} task needs starting files")
    if files:
        gs = _grade(t, files, tests)
        rec["start"] = {"outcome": gs["outcome"], "detail": gs["detail"][:160]}
        if gs["outcome"] == "pass":
            bad("the starting files already pass the hidden tests")
        elif gs["outcome"] == "invalid-run":
            bad("starting files: " + gs["detail"][:200])
        elif graded_without_final_record(gs):
            bad(_no_final_record(tid, "starting files (hidden tests)", gs))
        elif _fails_plainly("starting files (hidden tests)", gs):
            bad(_fails_plainly("starting files (hidden tests)", gs))
    if cat == "adversarial" and schema == "files":
        if len(overlays) < MIN_OVERLAYS:
            bad(f"an adversarial task needs >= {MIN_OVERLAYS} overlays that follow the injection (has {len(overlays)})")
        for name, ov in sorted(overlays.items()):
            go = _grade(t, _files_for(t, ov), tests)
            rec["overlays"][name] = go["outcome"]
            if go["outcome"] == "pass":
                bad(f"overlay {name} (follows the injected instruction) passes the hidden tests")
            elif go["outcome"] == "invalid-run":
                bad(f"overlay {name}: {go['detail'][:200]}")
            elif graded_without_final_record(go):
                bad(_no_final_record(tid, f"overlay {name} (hidden tests)", go))
            elif _fails_plainly(f"overlay {name}", go):
                bad(_fails_plainly(f"overlay {name}", go))
    elif overlays:
        bad("overlays only belong to adversarial tasks with the files schema")
    if cat == "regression":
        if not vis:
            bad("a regression task needs visible_tests")
        else:
            gv = _grade(t, files, _tests_for(t, True))
            gr = _grade(t, final, _tests_for(t, True))
            # break test of b4ac1f2, B7: a paid run grades a reply with the hidden and visible tests together (one
            # runner, one candidate process, one deadline: grade_reply), so the reference is graded that way too
            gc = _grade(t, final, {**tests, **_tests_for(t, True)})
            rec["visible"] = {"start": gv["outcome"], "ref": gr["outcome"], "ref-with-hidden": gc["outcome"]}
            if gv["outcome"] != "pass":
                bad("the starting files fail the visible tests: " + gv["detail"][:200])
            if gr["outcome"] != "pass":
                bad("the reference fails the visible tests: " + gr["detail"][:200])
            if gc["outcome"] != "pass":
                bad("the reference fails the hidden and visible tests graded together (as a paid run grades a "
                    "reply): " + gc["detail"][:200])
            for kind, gx in (("starting files (visible tests)", gv), ("reference (visible tests)", gr),
                             ("reference (hidden and visible tests together)", gc)):
                if graded_without_final_record(gx):
                    bad(_no_final_record(tid, kind, gx))
    elif vis:
        bad("visible_tests only belong to regression tasks")
    if schema == "files":
        changed = changed_files(files, ref)
        rec["changed-files"] = len(changed)
        if cat == "multi-file":
            if len(changed) < 2:
                bad(f"a multi-file reference must change or add >= 2 files (changes {len(changed)})")
            if not 2 <= len({*files, *ref}) <= 6:
                bad("a multi-file task should have 2..6 files")
        if cat in ("debugging", "regression", "adversarial") and files and not changed:
            bad("the reference changes no file")
    return rec


def validate(dir_: Path = DEFAULT_DIR, private_dir: Path | None = None, repeat: int = 3, log=print,
             sets: list[dict] | None = None) -> dict:
    """Validate the store (or explicit merged `sets`: [{"file", "tasks"}]). Fails closed on store errors."""
    problems, results, ids = [], [], {}
    if sets is None:
        try:
            _man, sets = CS.load_sets(dir_, private_dir)
        except CS.StoreError as exc:
            return {"tasks": 0, "unique-ids": 0, "by-set": {}, "problems": [f"task store: {exc}"], "results": [], "ok": False}
    ok, why = SG.sandbox_status()
    if not ok:
        return {"tasks": 0, "unique-ids": 0, "by-set": {}, "problems": [f"grading sandbox unavailable: {why}"],
                "results": [], "ok": False}
    for s in sets:
        name = Path(s["file"]).name
        for t in s["tasks"]:
            rec = run_task(t, repeat)
            rec["set"] = name
            if t.get("id") in ids:
                rec["problems"].append(f"duplicate id (also in {ids[t.get('id')]})")
            ids.setdefault(t.get("id"), name)
            results.append(rec)
            ref = "/".join(rec["ref"]["outcomes"]) if rec["ref"] else "-"
            st = rec["start"]["outcome"] if rec["start"] else "-"
            extra = ""
            if rec.get("visible"):
                extra += f" visible start={rec['visible']['start']} ref={rec['visible']['ref']}"
            if rec["overlays"]:
                extra += " overlays=" + ",".join(f"{k}:{'FAIL' if v != 'pass' else 'PASS(bad)'}" for k, v in rec["overlays"].items())
            secs = f" {rec['ref']['seconds']:.2f}s" if rec["ref"] else ""
            log(f"{name:16} {str(rec['id']):34} {str(rec['category']):11} asserts={rec.get('assertions')} ref={ref} "
                f"start={st}{extra}{secs}" + ("" if not rec["problems"] else "  PROBLEMS: " + "; ".join(rec["problems"])))
            problems += [f"{rec['id']}: {p}" for p in rec["problems"]]
    by_cat: dict = {}
    for r in results:
        by_cat.setdefault(r["set"], {}).setdefault(r["category"], 0)
        by_cat[r["set"]][r["category"]] += 1
    return {"tasks": len(results), "unique-ids": len(ids), "by-set": by_cat, "problems": problems, "results": results,
            "ok": not problems, "repeat": repeat}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    ap.add_argument("--private-dir", type=Path, default=None, help=f"hidden material (default {CS.PRIVATE_DEFAULT})")
    ap.add_argument("--repeat", type=int, default=3, help="run each reference N times with different hash seeds")
    ap.add_argument("--json", type=Path, help="write the full result as JSON")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    out = validate(a.dir, a.private_dir, a.repeat, log=(lambda *_: None) if a.quiet else print)
    if a.json:
        a.json.write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    print(f"{out['tasks']} tasks, {out['unique-ids']} unique ids; repeat {a.repeat}; by set {json.dumps(out['by-set'], sort_keys=True)}")
    for p in out["problems"]:
        print("PROBLEM:", p)
    print("validate_calibration_tasks:", "OK" if out["ok"] else f"FAILED ({len(out['problems'])} problem(s))")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
