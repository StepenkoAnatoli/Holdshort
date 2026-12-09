"""Every test the regression gate's suites define is one unittest collects (the coordinator on #187, after #185's q57 to
q62 were merged into a function of test_grok_host.py and never ran).

For each unittest suite of the grok and watchdog hosts that the gate runs (SUITES; other suites in the gate run their
checks at import and are not unittest modules):
- a function named test* whose immediate parent is a function is never collected: refused. A method of a class defined
  inside a function (a case the test itself runs, such as test_model_comparison's Leak) is not this: allowed;
- every test* method written at class level in a module-level class must be collected under some class of that module
  (its own class or a subclass): a method written but collected nowhere, removed everywhere included, is refused.

    python3 tools/check_test_collection.py [tools/test_x.py ...]

Exit 0 when every suite is clean, 1 otherwise, naming each test that would never run."""
import ast
import importlib.util
import os
import sys
import unittest

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)


SUITES = ("tools/test_grok_host.py", "tools/test_grok_review_fixes.py", "tools/test_grok_openrouter.py",
          "tools/test_generic_host.py", "tools/test_openrouter_comparison.py", "tools/test_host_watchdog.py")


def nested_in_function(tree):
    out = []

    def visit(node, parent):
        for child in ast.iter_child_nodes(node):
            if (isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test")
                    and isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef))):
                out.append(f"{child.name} (line {child.lineno}) is nested in function {parent.name}")
            visit(child, child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else parent)
    visit(tree, tree)
    return out


def written_methods(tree):
    return {(cls.name, f.name, f.lineno) for cls in tree.body if isinstance(cls, ast.ClassDef)
            for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name.startswith("test")}


def collected(path):
    spec = importlib.util.spec_from_file_location(f"collect_{os.path.basename(path)[:-3]}", path)
    module = importlib.util.module_from_spec(spec)
    saved, sys.argv = sys.argv, [path]
    try:
        spec.loader.exec_module(module)
    finally:
        sys.argv = saved
    names = set()

    def walk(suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                names.add(t.id().rsplit(".", 1)[-1])
    walk(unittest.defaultTestLoader.loadTestsFromModule(module))
    return names


def problems(path):
    tree = ast.parse(open(path, encoding="utf-8").read(), path)
    found = nested_in_function(tree)
    got = collected(path)
    for cls, name, line in sorted(written_methods(tree)):
        if name not in got:
            found.append(f"{cls}.{name} (line {line}) is collected under no class")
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
