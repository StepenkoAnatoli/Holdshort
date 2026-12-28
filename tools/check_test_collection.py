"""Every test the regression gate's suites define is one unittest collects (the coordinator on #187, after #185's q57 to
q62 were merged into a function of test_grok_host.py and never ran).

For each unittest suite of the grok and watchdog hosts that the gate runs (SUITES; other suites in the gate run their
checks at import and are not unittest modules), every function named test* is located, and only these places are
accepted (GPT round 25 on #187, F7: any other place is refused, never ignored):
- in a module-level class, directly in its body or inside any statement of it (if, try, with, for, while, match/case
  ...; every node is walked, GPT round 26 on #187, F2: match/case branches were not): the definition
  itself must be collected. A collected test counts for a definition only when its method resolves (through
  decorators' __wrapped__) to that definition's code, by file and first line, so a name collected under another class,
  a definition a later one replaced, or one set to None in its own class while another class keeps the name, is
  refused (GPT round 25 on #187, F3: names alone were compared);
- in a class defined inside a function (a case the test itself runs, such as test_model_comparison's Leak): allowed,
  unittest never collects it;
- anywhere else (directly in a function, at module level, in a class nested in a class): never collected, refused.

    python3 tools/check_test_collection.py [tools/test_x.py ...]

Exit 0 when every suite is clean, 1 otherwise, naming each test that would never run."""
import ast
import importlib.util
import inspect
import os
import sys
import unittest

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)


SUITES = ("tools/test_grok_host.py", "tools/test_grok_review_fixes.py", "tools/test_grok_openrouter.py",
          "tools/test_generic_host.py", "tools/test_openrouter_comparison.py", "tools/test_host_watchdog.py",
          "tools/test_watchdog_locale.py", "tools/test_watchdog_report.py",
          "tools/test_check_test_collection.py", "tools/test_grading_sandbox.py", "tools/test_calibration_tasks.py",
          "tools/test_grok_run_checks.py", "tools/test_grok_evidence.py", "tools/test_claude_anthropic.py",
          "tools/test_claude_calibration.py")


FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def first_line(node):
    """The first line of a definition as its code object records it: its first decorator's, else the def's."""
    return min([node.lineno] + [d.lineno for d in node.decorator_list])


def written_tests(tree):
    """(owner, name, first line, problem or None) for every function named test* in the module. owner is the
    module-level class it belongs to, or None. problem names a place unittest never collects from."""
    out = []

    def visit(node, chain):
        # every child node, whatever field holds it (a match statement's branches are in .cases, not .body: GPT round
        # 26 on #187, F2); the chain keeps every enclosing node, of which place() reads the definitions
        for child in ast.iter_child_nodes(node):
            if isinstance(child, FUNCS) and child.name.startswith("test"):
                out.append(place(child, chain))
            visit(child, chain + [child])

    def place(fn, chain):
        line = first_line(fn)
        defs = [n for n in chain if isinstance(n, FUNCS + (ast.ClassDef,))]
        if not defs:
            return None, fn.name, line, f"{fn.name} (line {fn.lineno}) is a module-level function"
        parent = defs[-1]
        if isinstance(parent, FUNCS):
            return None, fn.name, line, f"{fn.name} (line {fn.lineno}) is nested in function {parent.name}"
        if any(isinstance(n, FUNCS) for n in defs[:-1]):
            return None, fn.name, line, None  # a class defined inside a function: the test that owns it runs it
        if len(defs) > 1:
            return None, fn.name, line, (f"{fn.name} (line {fn.lineno}) is in class {parent.name}, nested in class "
                                         f"{defs[-2].name}")
        return parent.name, fn.name, line, None
    visit(tree, [])
    return out


def collected(path):
    """(names, definitions): the collected test ids' method names, and the (file, first line) of the code each
    collected test runs, through decorators' __wrapped__."""
    spec = importlib.util.spec_from_file_location(f"collect_{os.path.basename(path)[:-3]}", path)
    module = importlib.util.module_from_spec(spec)
    saved, sys.argv = sys.argv, [path]
    try:
        spec.loader.exec_module(module)
    finally:
        sys.argv = saved
    names, defs = set(), set()

    def walk(suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                walk(t)
                continue
            names.add(t.id().rsplit(".", 1)[-1])
            fn = getattr(type(t), getattr(t, "_testMethodName", ""), None)
            fn = inspect.unwrap(fn) if callable(fn) else None
            code = getattr(fn, "__code__", None)
            if code is not None:
                defs.add((os.path.realpath(code.co_filename), code.co_firstlineno))
    walk(unittest.defaultTestLoader.loadTestsFromModule(module))
    return names, defs


def problems(path):
    tree = ast.parse(open(path, encoding="utf-8").read(), path)
    _, defs = collected(path)
    real = os.path.realpath(path)
    found = []
    for owner, name, line, problem in sorted(written_tests(tree), key=lambda w: (w[2], w[1])):
        if problem:
            found.append(problem)
        elif owner is not None and (real, line) not in defs:
            found.append(f"{owner}.{name} (line {line}) is collected under no class: no collected test runs it")
    return found


def main(argv):
    suites = argv or SUITES
    bad = 0
    for rel in suites:
        path = rel if os.path.isabs(rel) else os.path.join(ROOT, rel)
        for p in problems(path):
            print(f"{rel}: {p}")
            bad += 1
    print(f"{len(suites)} suite(s): " + ("every written test is collected" if not bad else f"{bad} never run"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
