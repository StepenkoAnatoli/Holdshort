#!/usr/bin/env python3
"""tools/fault_mutants.py on synthetic suites: what its per-case proof keys, and what its inventory must see.

Each test builds a small tree (tools/__init__.py, a copy of tools/fault_mutants.py and a fixture suite) and runs the
tool on it as the host suites are run, so the tool is judged by what it reports, not by its internals.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath

TOOLS = Path(__file__).resolve().parent
TOOL = TOOLS / "fault_mutants.py"
# Fixed bounds on the tool's subprocesses (the coordinator, after #187's 3.10 runner timed out on the host-suite
# inventory). The host suites' full inventory took 298 s on 3.10 and 163 s on 3.13 here before each scope's bindings
# were indexed once (Resolver._bound, _statement_ends); it now takes 41 s and 19 s: the bound is over ten times that.
# A fixture suite's inventory or proof takes under a second here; its bound stays 300 s.
HOST_INVENTORY_TIMEOUT = 600
FIXTURE_RUN_TIMEOUT = 300

# Two classes with the same method name and the same subtest description, and one method repeating a subtest
# description at two call sites. In each pair the act runs in the first case only, which passes without it; the
# second case fails without it although it never runs the act. Keyed by method name and description, the two share
# one record and the second's failure reads as the first's red (GPT on 62999b9, F4).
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
        with self.subTest("y"):
            bump()
        with self.subTest("y"):
            self.assertEqual(State.twice, 1)
'''

# GPT on eb84b1a, F3, exactly: a conditional subtest. Without the act, the second "x" never runs and the third takes
# its place; counted by invocation, the third's failure reads as the second's red. By call site, the second is missing.
CONDITIONAL = '''
import unittest
class State:
    flag = False
def arm():
    State.flag = True  # site fx/flag act
class T(unittest.TestCase):
    def test_one(self):
        with self.subTest("x"):
            arm()
            self.assertTrue(State.flag)
        if State.flag:
            with self.subTest("x"):
                arm()
        with self.subTest("x"):
            self.assertTrue(State.flag)
'''

# GPT on ccac7d5, F2, exactly: one helper opens the row for two branches of the test. Without the act the first call
# never runs and the second fails; by the helper's own line alone the two rows share a key.
SHARED_HELPER = '''
import unittest

class State:
    flag = False

def arm():
    State.flag = True  # site fx/flag act

class T(unittest.TestCase):
    def row(self, fn):
        with self.subTest("x"):
            fn()

    def test_one(self):
        arm()
        if State.flag:
            self.row(arm)
        else:
            self.row(lambda: self.fail("different row"))
'''

# Two helper files with one name, in two directories, each opening the same row from the same line of the test:
# told apart by their paths, not by their basename.
SAME_BASENAME = {
    "fx_basename.py": '''
import unittest

import tools.hx.helper
import tools.hy.helper


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        arm()
        helper = tools.hx.helper if State.flag else tools.hy.helper
        helper.row(self, arm if State.flag else (lambda: self.fail("other")))
''',
    "hx/helper.py": '''
def row(test, fn):
    with test.subTest("x"):
        fn()
''',
    "hy/helper.py": '''
def row(test, fn):
    with test.subTest("x"):
        fn()
''',
}

# GPT on 4298e71, F2: two outer rows open at one line with different labels, and each calls the same helper from one
# line, which opens "check". Without the act the outer row changes; by the child's own chain and description alone the
# two "check" rows share a key.
NESTED = '''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def check(self, fn):
        with self.subTest("check"):
            fn()

    def test_one(self):
        arm()
        with self.subTest("a" if State.flag else "b"):
            self.check(arm if State.flag else (lambda: self.fail("other branch")))
'''

# The same, three levels deep: only the outermost row differs.
DEEP = '''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def inner(self, fn):
        with self.subTest("leaf"):
            fn()

    def middle(self, fn):
        with self.subTest("mid"):
            self.inner(fn)

    def test_one(self):
        arm()
        with self.subTest("a" if State.flag else "b"):
            self.middle(arm if State.flag else (lambda: self.fail("other branch")))
'''

# Two rows at one line that differ only in their params.
PARAMS = '''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        arm()
        with self.subTest(row=1 if State.flag else 2):
            if State.flag:
                arm()
            else:
                self.fail("other row")
'''

# GPT on b484f44, F2, exactly: at one subTest call site, params {'x': 1, 'y': 2} and {'x=1, y': 2} both display
# "(x=1, y=2)". Without the act the other row runs and fails; keyed by display text it reads as the first row's red.
DISPLAY_TWINS = '''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        arm()
        params = {"x": 1, "y": 2} if State.flag else {"x=1, y": 2}
        with self.subTest(**params):
            if State.flag:
                arm()
            else:
                self.fail("other row")
'''

# A param with no canonical form (an object whose repr is its id): never a key, so never a result.
UNKEYABLE = '''
import unittest


class State:
    flag = False


class Opaque:
    pass


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        with self.subTest(thing=Opaque()):
            arm()
            self.assertTrue(State.flag)
'''

# The coordinator's addendum: two objects of a class whose __repr__ is fixed share every display text; such a value
# is no literal, so the case is an error, never a key.
SHARED_REPR = '''
import unittest


class State:
    flag = False


class Same:
    def __init__(self, n):
        self.n = n

    def __repr__(self):
        return "1"


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        arm()
        with self.subTest(v=Same(1) if State.flag else Same(2)):
            if State.flag:
                arm()
            else:
                self.fail("other row")
'''

# GPT on cc3d645, F2, exactly: at one call site, no message (empty kwargs) in one run and msg=None in the other.
MSG_PRESENCE = '''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        arm()
        kwargs = {} if State.flag else {"msg": None}
        with self.subTest(**kwargs):
            if State.flag:
                arm()
            else:
                self.fail("other row")
'''

# GPT on cc3d645, F2, exactly: U+1F600 in one run and the two explicit surrogates U+D83D U+DE00 in the other, at
# one call site, as a message, as a param's value and as a param's key. Escaped here, so the file holds only ASCII.
SURROGATES = r'''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


ONE, TWO = "\U0001F600", "\ud83d\ude00"


class T(unittest.TestCase):
    def row(self):
        if State.flag:
            arm()
        else:
            self.fail("other row")

    def test_message(self):
        arm()
        with self.subTest(ONE if State.flag else TWO):
            self.row()

    def test_value(self):
        arm()
        with self.subTest(v=ONE if State.flag else TWO):
            self.row()

    def test_key(self):
        arm()
        with self.subTest(**{ONE if State.flag else TWO: 1}):
            self.row()
'''

# GPT on 0383ee1, F4, exactly: one call site, {"a": 1, "b": 2} in the baseline and {"b": 2, "a": 1} in the mutant;
# the body asserts the order. Equal dicts, different rows: sorted, they shared a key.
DICT_ORDER = '''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        arm()
        value = {"a": 1, "b": 2} if State.flag else {"b": 2, "a": 1}
        with self.subTest(v=value):
            arm()
            self.assertEqual(list(value), ["a", "b"])
'''

# GPT on 56f2d59, F3, exactly: one call site, **{"a": 1, "b": 2} in the baseline and **{"b": 2, "a": 1} in the
# mutant; the body asserts the kwargs' order. Sorted, the top-level params shared a key.
KWARGS_ORDER = '''
import unittest


class State:
    flag = False


def arm():
    State.flag = True  # site fx/flag act


class T(unittest.TestCase):
    def test_one(self):
        arm()
        kwargs = {"a": 1, "b": 2} if State.flag else {"b": 2, "a": 1}
        with self.subTest(**kwargs):
            arm()
            self.assertEqual(list(kwargs), ["a", "b"])
'''

# A test id holding whitespace: the case key's levels begin at " @", so such an id is an error, never a result.
SPACED_ID = '''
import unittest


class T(unittest.TestCase):
    def id(self):
        return "tools.fx_spaced.T.test one"

    def test_one(self):
        self.assertTrue(True)
'''

# One call site giving one description twice: the two cases cannot be told apart, in any run.
REPEATED = '''
import unittest


class State:
    n = 0


def tick():
    State.n = State.n + 1  # site rep/tick act


class R(unittest.TestCase):
    def test_loop(self):
        for _ in range(2):
            with self.subTest("z"):
                tick()
        self.assertEqual(State.n, 2)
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
    tests.addTest(D("test_once"))  # the loader's suite already holds it: loaded twice (no unittest.TestSuite: F4)
    return tests
'''


# Places a test takes control that a spelling list misses: the patch API under an alias, a rebinding builtin, a
# namespace item, a deletion, a loop target, a method's self in a nested replacement, a helper named like patching;
# and what the inventory cannot follow (the API used as a value, a wildcard import). Each line marked EXPECT must be
# an inventory problem, and no other line (GPT on 62999b9, F2).
ALIASED = '''
import os
import time
import unittest
import unittest.mock as um  # EXPECT
from unittest import mock as m2  # EXPECT
from unittest.mock import patch as patcher  # EXPECT
from unittest.mock import *  # EXPECT


class Clock:
    now = staticmethod(time.time)


def fake():
    return 0.0


def monkeypatch_clock(cls):
    cls.now = staticmethod(fake)  # site fx/helper-body act


class T(unittest.TestCase):
    def test_aliased_patch(self):
        with patcher.object(Clock, "now", fake):  # EXPECT
            self.assertEqual(Clock.now(), 0.0)

    def test_module_alias(self):
        with um.patch.object(Clock, "now", fake):  # EXPECT
            self.assertEqual(Clock.now(), 0.0)

    def test_from_alias(self):
        with m2.patch.object(Clock, "now", fake):  # EXPECT
            self.assertEqual(Clock.now(), 0.0)

    def test_marked(self):
        with patcher.object(Clock, "now", fake):  # site fx/marked act
            self.assertEqual(Clock.now(), 0.0)

    def test_rebinding_builtin(self):
        real = Clock.now
        setattr(Clock, "now", fake)  # EXPECT
        try:
            self.assertEqual(Clock.now(), 0.0)
        finally:
            setattr(Clock, "now", real)  # EXPECT

    def test_side_effect_is_a_replacement(self):
        def boom(*a):
            raise OSError(5, "injected")  # EXPECT
        with patcher.object(os, "fsync", side_effect=boom):  # site fx/fsync act -> if True:
            with self.assertRaises(OSError):
                os.fsync(0)

    def test_the_api_as_a_value(self):
        p = um.patch.object  # EXPECT
        self.assertIsNotNone(p)

    def test_namespace_item(self):
        vars(Clock)["extra"] = 1  # EXPECT

    def test_deletion(self):
        Clock.extra2 = 1  # EXPECT
        del Clock.extra2  # EXPECT

    def test_loop_target(self):
        for Clock.tick in range(2):  # EXPECT
            pass

    def test_self_in_a_nested_replacement(self):
        def fake_init(self):
            self.ready = True  # EXPECT
        with patcher.object(Clock, "__init__", fake_init):  # EXPECT  # site fx/init act
            self.assertTrue(Clock().ready)

    def test_a_helper_named_like_patching(self):
        monkeypatch_clock(Clock)  # EXPECT
'''


# GPT on eb84b1a, F2, exactly: the mock module bound to another name, then patched through it.
MODULE_ALIAS = '''
import unittest
import unittest.mock as m
alias = m
class State:
    flag = False
class T(unittest.TestCase):
    def test_one(self):
        with alias.patch.object(State, "flag", True):
            self.assertTrue(State.flag)
'''

# Every other way to let a watched module, builtin or namespace escape (GPT on eb84b1a, F2): each EXPECT line is a
# problem, either a site found through the alias or a refusal; the reads at the end are not.
ESCAPES = '''
import builtins
import sys
import unittest
from builtins import vars as namespace  # EXPECT
from unittest import mock


class State:
    flag = False


class T(unittest.TestCase):
    def test_namespace_bound(self):
        ns = vars(State)  # EXPECT
        ns["flag"] = True

    def test_namespace_builtin_alias(self):
        namespace(State)["flag"] = True  # EXPECT

    def test_namespace_through_the_module(self):
        builtins.vars(State)["flag"] = True  # EXPECT

    def test_dict_bound(self):
        d = State.__dict__  # EXPECT
        self.assertIn("flag", d)

    def test_getattr_dict(self):
        getattr(State, "__dict__")["flag"] = True  # EXPECT

    def test_sys_modules_bound(self):
        mods = sys.modules  # EXPECT
        self.assertIn("sys", mods)

    def test_container_alias(self):
        u = unittest  # EXPECT
        self.assertIsNotNone(u.mock)

    def test_stored(self):
        self.m = mock  # EXPECT

    def test_passed(self):
        self.assertIsNotNone(getattr(mock, "patch"))  # EXPECT

    def test_builtin_alias(self):
        v = vars  # EXPECT
        self.assertIsNotNone(v)

    def test_reads(self):
        self.assertTrue("flag" in vars(State))  # EXPECT
        self.assertEqual(sorted(k for k in vars(State) if k == "flag"), ["flag"])
        self.assertTrue(hasattr(sys, "modules"))
        self.assertIsNotNone(sys.modules.get("os"))  # EXPECT
'''


# GPT on ccac7d5, F1, exactly: the mock module read out of sys.modules, then patched through.
MODULES_ITEM = '''
import sys
import unittest
import unittest.mock

class State:
    flag = False

class T(unittest.TestCase):
    def test_one(self):
        alias = sys.modules["unittest.mock"]
        with alias.patch.object(State, "flag", True):
            self.assertTrue(State.flag)
'''

# Every other way to read a watched object out of a mapping or an import (GPT on ccac7d5, F1): each EXPECT line is a
# problem; the reads at the end, by constant keys naming nothing watched or used only in comparisons, are not.
ITEM_READS = '''
import builtins
import importlib.util
import sys
import unittest
import unittest.mock  # EXPECT


class State:
    flag = False


class T(unittest.TestCase):
    def test_get(self):
        alias = sys.modules.get("unittest.mock")  # EXPECT
        self.assertIsNotNone(alias)

    def test_pop(self):
        alias = sys.modules.pop("unittest.mock")  # EXPECT
        sys.modules["unittest.mock"] = alias  # EXPECT

    def test_getattr_of_an_item(self):
        p = getattr(sys.modules["unittest.mock"], "patch")  # EXPECT
        self.assertIsNotNone(p)

    def test_import_module(self):
        m = importlib.import_module("unittest.mock")  # EXPECT
        self.assertIsNotNone(m)

    def test_dunder_import(self):
        m = __import__("unittest.mock")  # EXPECT
        self.assertIsNotNone(m)

    def test_an_importer_alias(self):
        fetch = importlib.import_module
        m = fetch("unittest.mock")  # EXPECT
        self.assertIsNotNone(m)

    def test_a_dynamic_key(self):
        name = "unittest" + ".mock"
        m = sys.modules[name]  # EXPECT
        self.assertIsNotNone(m)

    def test_a_dynamic_import(self):
        name = "unittest" + ".mock"
        m = importlib.import_module(name)  # EXPECT
        self.assertIsNotNone(m)

    def test_a_builtin_by_key(self):
        rebind = builtins.__dict__["setattr"]  # EXPECT
        self.assertIsNotNone(rebind)

    def test_a_global_by_key(self):
        g = globals()["unittest"]  # EXPECT
        self.assertIsNotNone(g)

    def test_reads(self):
        self.assertTrue("unittest.mock" in sys.modules)  # EXPECT
        self.assertIsNotNone(sys.modules["os"])  # EXPECT
        self.assertTrue(vars(State)["flag"] is False)  # EXPECT (vars(x) by key: not resolved; b0804b5, F3)
        name = "flag"
        self.assertTrue(vars(State)[name] is False)  # EXPECT (a local key: no accepted form; GPT on 0383ee1, F1)
        self.assertEqual(len(vars(State)), len(dict(vars(State))))  # EXPECT
        self.assertIsNotNone(importlib.import_module("json"))
'''


# GPT on 4298e71, F1: the mock module imported by a name relative to its package.
RELATIVE_IMPORT = '''
import importlib.util
import unittest

class State:
    flag = False

class T(unittest.TestCase):
    def test_one(self):
        alias = importlib.import_module(".mock", package="unittest")
        with alias.patch.object(State, "flag", True):
            self.assertTrue(State.flag)
'''

# Every import form resolved as importlib resolves it, and what cannot be resolved statically (GPT on 4298e71, F1):
# each EXPECT line is a problem; the controls, the same forms in an unrelated package, are not.
IMPORT_FORMS = '''
import importlib.util
import importlib.util
import pkgutil  # EXPECT
import sys
import unittest
import unittest.mock  # EXPECT


class T(unittest.TestCase):
    def test_relative_by_keyword(self):
        m = importlib.import_module(".mock", package="unittest")  # EXPECT
        self.assertIsNotNone(m)

    def test_relative_positionally(self):
        m = importlib.import_module(".mock", "unittest")  # EXPECT
        self.assertIsNotNone(m)

    def test_two_levels_up(self):
        m = importlib.import_module("..mock", "unittest.case")  # EXPECT
        self.assertIsNotNone(m)

    def test_relative_without_a_package(self):
        m = importlib.import_module(".mock")  # EXPECT
        self.assertIsNotNone(m)

    def test_relative_with_a_dynamic_package(self):
        package = "unit" + "test"
        m = importlib.import_module(".mock", package=package)  # EXPECT
        self.assertIsNotNone(m)

    def test_dunder_import_at_a_level(self):
        m = __import__("mock", None, None, (), 1)  # EXPECT
        self.assertIsNotNone(m)

    def test_dunder_import_with_a_fromlist(self):
        m = __import__("unittest", fromlist=["mock"])  # EXPECT
        self.assertIsNotNone(m)

    def test_find_spec(self):
        spec = importlib.util.find_spec("unittest.mock")  # EXPECT
        self.assertIsNotNone(spec)

    def test_relative_find_spec(self):
        spec = importlib.util.find_spec(".mock", "unittest")  # EXPECT
        self.assertIsNotNone(spec)

    def test_pkgutil_resolve_name(self):
        p = pkgutil.resolve_name("unittest.mock:patch")  # EXPECT
        self.assertIsNotNone(p)

    def test_a_watched_module_s_own_file(self):
        path = unittest.mock.__file__  # EXPECT
        self.assertIsNotNone(path)

    def test_a_watched_module_s_file_by_path(self):
        spec = importlib.util.spec_from_file_location("m", "/usr/lib/python3/unittest/mock.py")  # EXPECT
        self.assertIsNotNone(spec)

    def test_a_watched_module_s_file_by_path_through_an_alias(self):  # GPT on b484f44, F1, exactly
        load = importlib.util.spec_from_file_location
        spec = load("m", "/usr/lib/python3/unittest/mock.py")  # EXPECT
        self.assertIsNotNone(spec)

    def test_a_key_built_by_a_join(self):
        m = sys.modules["unittest" + ".mock"]  # EXPECT
        self.assertIsNotNone(m)

    def test_reload(self):
        importlib.reload(unittest.mock)  # EXPECT

    def test_controls(self):
        self.assertIsNotNone(importlib.import_module(".server", package="http"))
        self.assertIsNotNone(importlib.import_module("..server", "http.client"))
        self.assertIsNotNone(__import__("contextlib", fromlist=["redirect_stdout"]))
        self.assertIsNotNone(importlib.util.find_spec("json"))
        self.assertIsNotNone(importlib.util.find_spec(".server", "http"))
        self.assertIsNotNone(pkgutil.resolve_name("json:loads"))  # EXPECT
        self.assertTrue("unittest" + ".mock" in sys.modules)  # EXPECT
'''


# Every member of every kind in the tool's WATCHED_CALLABLES, called as a test would to take control or load a
# watched module ("{f}" is the callee). A kind or member added to the table without a row here fails the matrix test,
# so no kind can be judged when called directly but not through an alias, an import, a value or a mapping (GPT on
# b484f44, F1).
CALLS = {
    "unittest.mock.patch": '{f}("os.getcwd", lambda: "/")',
    "unittest.mock.patch.object": '{f}(os, "getcwd", lambda: "/")',
    "unittest.mock.patch.dict": '{f}("os.environ", {"A": "1"})',
    "unittest.mock.patch.multiple": '{f}("os", getcwd=lambda: "/")',
    "setattr": '{f}(os, "sep", "/")',
    "delattr": '{f}(os, "sep")',
    "builtins.setattr": '{f}(os, "sep", "/")',
    "builtins.delattr": '{f}(os, "sep")',
    "object.__setattr__": '{f}(os, "sep", "/")',
    "object.__delattr__": '{f}(os, "sep")',
    "type.__setattr__": '{f}(T, "x", 1)',
    "type.__delattr__": '{f}(T, "x")',
    "vars": '{f}(os)["sep"] = "/"',
    "builtins.vars": '{f}(os)["sep"] = "/"',
    "globals": '{f}()["x"] = 1',
    "builtins.globals": '{f}()["x"] = 1',
    "locals": '{f}()["x"] = 1',
    "builtins.locals": '{f}()["x"] = 1',
    "getattr": '{f}(os, "__dict__")["sep"] = "/"',
    "builtins.getattr": '{f}(os, "__dict__")["sep"] = "/"',
    "__import__": '{f}("unittest.mock")',
    "builtins.__import__": '{f}("unittest.mock")',
    "importlib.import_module": '{f}("unittest.mock")',
    "importlib.__import__": '{f}("unittest.mock")',
    "importlib.util.find_spec": '{f}("unittest.mock")',
    "pkgutil.resolve_name": '{f}("unittest.mock:patch")',
    "importlib.util.spec_from_file_location": '{f}("m", "/usr/lib/python3/unittest/mock.py")',
    "importlib.machinery.SourceFileLoader": '{f}("m", "/usr/lib/python3/unittest/mock.py")',
}
IMPORTABLE = ("builtins", "importlib", "importlib.util", "importlib.machinery", "pkgutil", "unittest.mock")


def load_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("fault_mutants_under_test", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOKEN_REFUSED = (re.compile(r"""['"]__\w+__['"]"""), re.compile(r"^\s*\w+ = __import__\s*$"),
                 re.compile(r"\bpkgutil\."), re.compile(r"\b(?:builtins|importlib)\.__import__\("))


def token_marked(lines: list[str]) -> list[str]:
    """The generated lines, each holding a form the token rule refuses marked EXPECT: a dunder string, __import__
    bound to a name, a name of pkgutil (a module no host suite imports), an __import__ attribute called. These are
    the forms the matrices below emit that no host suite uses (GPT on de1295d, F4, F5); the rule itself is tested on
    TOKEN_USES and against the host suites."""
    return [line + "  # EXPECT" if "# EXPECT" not in line and any(r.search(line.split("  #")[0])
                                                                  for r in TOKEN_REFUSED) else line for line in lines]


def watched_matrix(table) -> str:
    """A fixture holding, for every member of every kind: a direct call; a call through a name imported from its
    module under another name; an alias (refused where its kind refuses aliases, else followed: its call judged); the
    member escaping as a value; and the member read out of its module's namespace. Every line marked EXPECT must be
    an inventory problem (an unmarked site or an error), and no other line."""
    head = ["import builtins", "import importlib.machinery  # EXPECT", "import importlib.util", "import os",
            "import pkgutil  # EXPECT", "import unittest", "import unittest.mock  # EXPECT"]  # no host suite's imports
    body = ["", "", "class T(unittest.TestCase):"]
    for k, (kind, spec) in enumerate((kind, spec) for kind in sorted(table) for spec in [table[kind]]):
        for j, member in enumerate(sorted(spec["members"])):
            n = f"{k}_{j}"
            call = CALLS[member]
            prefix, _, last = member.rpartition(".")
            module = prefix or "builtins"
            body += [f"    def test_{n}_direct(self):  # {kind}: {member}",
                     f"        {call.replace('{f}', member)}  # EXPECT", ""]
            if module in IMPORTABLE:
                head.append(f"from {module} import {last} as imported_{n}  # EXPECT")  # under another name
                body += [f"    def test_{n}_imported(self):",
                         f"        {call.replace('{f}', f'imported_{n}')}  # EXPECT", ""]
            follow = spec["alias"] == "follow"
            body += [f"    def test_{n}_alias(self):",
                     f"        alias_{n} = {member}" + ("" if follow else "  # EXPECT"),
                     f"        {call.replace('{f}', f'alias_{n}')}" + ("  # EXPECT" if follow else ""), "",
                     f"    def test_{n}_escape(self):",
                     f"        kept = [{member}]  # EXPECT",
                     f"        self.assertTrue(kept)", "",
                     f"    def test_{n}_mapping(self):",
                     f"        found = vars({module})[{last!r}]  # EXPECT",
                     f"        self.assertTrue(found)", ""]
    return "\n".join(token_marked(head + body)) + "\n"


# GPT on cc3d645, F1, exactly: the watched file's path given to the loader through a local variable, beside the
# direct literal it already refused; and the same through the followed alias, each with a watched and an unrelated
# path. A local is no accepted form (GPT on 0383ee1, F1), so each is refused, whatever it holds. Never run: the
# inventory judges it.
LOADER_LOCATIONS = '''
import importlib.util
import unittest


class T(unittest.TestCase):
    def test_direct_literal(self):
        spec = importlib.util.spec_from_file_location("m", "/usr/lib/python3/unittest/mock.py")  # EXPECT
        self.assertIsNotNone(spec)

    def test_direct_variable(self):
        path = "/usr/lib/python3/unittest/mock.py"
        spec = importlib.util.spec_from_file_location("m", path)  # EXPECT
        self.assertIsNotNone(spec)

    def test_direct_unrelated(self):
        path = "/usr/lib/python3/json/decoder.py"
        spec = importlib.util.spec_from_file_location("m", path)  # EXPECT
        self.assertIsNotNone(spec)

    def test_direct_unrelated_literal(self):
        spec = importlib.util.spec_from_file_location("m", "/usr/lib/python3/json/decoder.py")
        self.assertIsNotNone(spec)

    def test_alias_variable(self):
        load = importlib.util.spec_from_file_location
        path = "/usr/lib/python3/unittest/mock.py"
        spec = load("m", path)  # EXPECT
        self.assertIsNotNone(spec)

    def test_alias_unrelated(self):
        load = importlib.util.spec_from_file_location
        path = "/usr/lib/python3/json/decoder.py"
        spec = load("m", path)  # EXPECT
        self.assertIsNotNone(spec)
'''

# GPT on 0383ee1, F1, exactly: a parameter whose value Python binds differently from a naive reading. (1) A
# positional-only parameter with a watched default, called with that name as a keyword (which goes to **kwargs); (2)
# a default naming a module constant that the function shadows with a local. Both are refused; a plain parameter
# every call passes positionally is resolved.
BINDING = '''
import unittest
from importlib import import_module  # EXPECT

target = "unittest.mock"


def load(name="unittest.mock", /, **kwargs):
    return import_module(name)  # EXPECT


def load_default(name=target):
    target = "json"
    return import_module(name)  # EXPECT


def load_plain(name):
    return import_module(name)


load(name="json")
load_default()
load_plain("json")


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''

# GPT on 0383ee1, F2, exactly: getattr given its object and name unpacked, so its second written argument is the
# default, not the name; and the forms beside it: unpacked alone, by keyword, the namespace through unpacking. The
# plain two- and three-argument forms with an unrelated name are not problems.
GETATTR_FORMS = '''
import unittest


class Holder:
    now = 1


def unpacked_with_default():
    args = (Holder, "setattr")
    return getattr(*args, "fallback")  # EXPECT


def unpacked():
    args = (Holder, "now")
    return getattr(*args)  # EXPECT


def by_keyword():
    return getattr(Holder, "now", **{"default": None})  # EXPECT


def namespace_unpacked():
    args = (Holder, "__dict__")  # EXPECT
    found = getattr(*args)  # EXPECT
    return found


def plain():
    return getattr(Holder, "now"), getattr(Holder, "now", None)


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(plain())
'''

# GPT on 0383ee1, F3, exactly: a spec given a loader and no location, which importlib takes from the loader's own
# filename; beside it a load with no location at all, a loader beside an explicit location, and an import given a
# keyword it does not take. An explicit unrelated location with submodule_search_locations is no problem.
LOADER_KEYWORDS = '''
import importlib.util
import importlib.util
import unittest


def spec(loader):
    return importlib.util.spec_from_file_location("alias", loader=loader)  # EXPECT


def no_location():
    return importlib.util.spec_from_file_location("alias")  # EXPECT


def loader_beside_a_location(loader):
    return importlib.util.spec_from_file_location("m", "/usr/lib/python3/json/decoder.py", loader=loader)  # EXPECT


def unknown_keyword():
    return importlib.import_module("json", packages="x")  # EXPECT


def ordinary():
    return importlib.util.spec_from_file_location("m", "/usr/lib/python3/json/decoder.py",
                                                  submodule_search_locations=None)


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(ordinary)
'''

# GPT on 56f2d59, F1, exactly: a function's local named __file__ given to a loader, beside the same with an ordinary
# local name; and __file__ as a parameter. Each is refused; the module's own unbound __file__ is not a problem (as a
# sibling's location: the test file itself is never loaded, GPT on 76088b5, F2).
FILE_SHADOW = '''
import importlib.util
import unittest
from pathlib import Path


def ordinary():
    path = "/usr/lib/python3/json/decoder.py"
    return importlib.util.spec_from_file_location("m", path)  # EXPECT


def shadowed():
    __file__ = "/usr/lib/python3/json/decoder.py"  # EXPECT
    return importlib.util.spec_from_file_location("m", __file__)  # EXPECT


def parameter(__file__):  # EXPECT
    return importlib.util.spec_from_file_location("m", __file__)  # EXPECT


def own():
    return importlib.util.spec_from_file_location("m", str(Path(__file__).parent / "decoder.py"))


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(own)
'''


def conformance_cases():
    """[(form, case, source, resolves)]: for each accepted form, (a) the form itself, which resolves; (b) its spelling
    shadowed by a local, a parameter, a module-level rebinding or a global declaration, which must be refused; (c) a
    part or sibling argument that is not an accepted form, which must be refused. Each source gives one value to a
    file loader as its location, an unrelated file whenever it resolves (GPT on 56f2d59, F1-F2)."""
    head = ("import importlib.util\nimport os\nfrom pathlib import Path\n\n"
            'D = "/usr/lib/python3/json"\nF = "/usr/lib/python3/json/decoder.py"\n')

    def source(expr, body="", params="", call="()", prelude=""):
        lines = [head + prelude, "", f"def probe({params}):"]
        lines += [f"    {line}" for line in body.split("\n") if line]
        lines += [f'    return importlib.util.spec_from_file_location("m", {expr})', ""]
        if call is not None:
            lines.append(f"probe{call}")
        return "\n".join(lines) + "\n"
    out = []
    for form, accepted, refused in [
        ("constant", ['"/usr/lib/python3/json/decoder.py"'], []),
        ("f-string", [], [("refused", 'f"{D}/decoder.py"', "", "", "()")]),  # no longer accepted forms
        ("+", [], [("refused", 'D + "/decoder.py"', "", "", "()")]),
        ("os.path.join()", [], [("refused", 'os.path.join(D, "decoder.py")', "", "", "()")]),
        ("/", ['str(Path(D) / "decoder.py")'], [("part", "str(Path(D) / v)", 'v = "decoder.py"', "", "()"),
                                                ("part", 'D + "/decoder.py"', "", "", "()"),
                                                ("part", 'str(D / "decoder.py")', "", "", "()")]),
        ("str()", ["str(F)"], [("local", "str(F)", "str = repr", "", "()"), ("parameter", "str(F)", "", "str", None),
                               ("part", "str(v)", "v = F", "", "()")]),
        ("pathlib path", ["str(Path(F))"],
         [("local", "str(Path(F))", "Path = pathlib.PurePath", "", "()"),
          ("refused", "str(pathlib.Path(F))", "", "", "()"), ("refused", 'str(Path(D, "decoder.py"))', "", "", "()"),
          ("parameter", "str(Path(F))", "", "Path", None), ("part", "str(Path(v))", "v = F", "", "()")]),
        (".resolve()", ["str(Path(__file__).resolve().parent / 'decoder.py')"],  # not the test file itself (F2)
         [("part", "str(Path(F).resolve())", "", "", "()"),
          ("part", 'str(Path("decoder.py").resolve())', "", "", "()")]),
        (".parent", ['str(Path(F).parent / "decoder.py")'], [("part", "str(Path(v).parent)", "v = F", "", "()"),
                                                              ("part", "str(F.parent)", "", "", "()")]),
        (".parents[k]", ['str(Path(F).parents[0] / "decoder.py")'],
         [("part", "str(Path(v).parents[0])", "v = F", "", "()"), ("part", "str(Path(F).parents[99])", "", "", "()")]),
        ("__file__", ["str(Path(__file__).parent / 'decoder.py')"],  # not the test file itself (76088b5, F2)
         [("local", "__file__", "__file__ = F", "", "()"),
                                    ("parameter", "__file__", "", "__file__", None)]),
        ("module name", ["F"], [("local", "F", 'F = "/usr/lib/python3/json/decoder.py"', "", "()"),
                                ("parameter", "F", "", "F", None), ("part", "G", "", "", "()")]),
        ("plain parameter", [], []),
    ]:
        for k, expr in enumerate(accepted):
            out.append((form, f"accepted {k}", source(expr), True))
        for case, expr, body, params, call in refused:
            prelude = "G = F.upper()\n" if (form, case) == ("module name", "part") else ""
            out.append((form, case, source(expr, body, params, call, prelude), False))
    out.append(("plain parameter", "accepted", source("p", params="p", call="(F)"), True))
    out.append(("plain parameter", "two constants", source("p", params="p, q", call='(F, "x")'), True))
    out.append(("plain parameter", "sibling local", source("p", params="p, q", call=None)
                + "\n\ndef caller():\n    v = F\n    probe(F, v)\n", False))
    out.append(("plain parameter", "sibling call", source("p", params="p, q", call="(F, D.upper())"), False))
    out.append(("__file__", "module", source("__file__", prelude="__file__ = F\n"), False))
    out.append(("__file__", "global", source("__file__", body="global __file__"), False))
    out.append(("pathlib path", "module", source("str(Path(F))", prelude="Path = pathlib.PurePath\n"), False))
    out.append(("module name", "twice", source("F", prelude='F = "/usr/lib/python3/json/decoder.py"\n'), False))
    out.append(("module name", "unpacked", source("U", prelude='U, V = (F, "x")\n'), True))
    out.append(("module name", "unpacked sibling", source("U", prelude="U, V = (F, F.upper())\n"), False))
    return out


# GPT on 56f2d59, F2, exactly: a helper whose first parameter is an import name, called with the unrelated "json"
# and a caller-local as its second argument: refused, since every argument of every call must be an accepted form;
# its two-constant control is not a problem.
PARAM_SIBLING = '''
import unittest
from importlib import import_module  # EXPECT


def load(name, other):
    return import_module(name)  # EXPECT


def control(name, other):
    return import_module(name)


def caller():
    local = "x"
    load("json", local)


control("json", "y")


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(caller)
'''


# GPT on 3da4cd2, F1, exactly: a parameter's annotation is evaluated in the enclosing scope, where NAME is "sys";
# beside it the other places the inventory resolves nothing: a default, a decorator, a return annotation, a class
# base, a lambda, a comprehension. Module-level and function-body calls with an unrelated name are not problems.
CONTEXTS = '''
import importlib.util
import unittest

NAME = "sys"


def f(NAME: importlib.import_module(NAME)):  # EXPECT
    pass


f("json")


def default(x=importlib.import_module("json")):  # EXPECT
    return x


def decorate(fn):
    return fn


@decorate(importlib.import_module("json"))  # EXPECT
def decorated():
    pass


def returns() -> importlib.import_module("json"):  # EXPECT
    pass


class Based(importlib.import_module("json").JSONDecoder):  # EXPECT
    pass


later = lambda: importlib.import_module("json")  # EXPECT
every = [importlib.import_module(n) for n in ("json",)]  # EXPECT
at_module = importlib.import_module("json")


def body():
    return importlib.import_module("json")


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(body)
'''


# GPT on 3da4cd2, F2, exactly: a wildcard import whose module could export NAME = "sys", after a plain NAME =
# "json"; and two imports binding one name to two meanings (GPT's os, and Path, the callee the resolver accepts).
# Never run: the inventory judges it.
WILDCARD = '''
import importlib.util
import unittest

NAME = "json"
from fixture_values import *  # EXPECT
importlib.import_module(NAME)  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''

BINDINGS = '''
import importlib.util
import os
import alternate_os as os  # EXPECT
import unittest
from pathlib import Path
from alternate_pathlib import Path  # EXPECT


def through_path():
    return importlib.import_module(str(Path("json")))  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(os)
'''

# A judged call's callee rebound otherwise than by its import (a parameter, an assignment), and a module holding a
# watched callable used as a value.
CALLEES = '''
import importlib.util
import unittest


def through_a_parameter(importlib):
    return importlib.import_module("json")  # EXPECT


held = importlib  # EXPECT
importlib.import_module("json")  # the parameter above binds only in its own function's scope chain (b0804b5, F1)


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(held)
'''


# GPT on 3da4cd2, F3, exactly: a tuple unpacking whose other element is no accepted form; and its all-constant
# control.
TUPLE_UNPACKING = '''
import importlib.util
import unittest

NAME, unused = ("json", object())
importlib.import_module(NAME)  # EXPECT
OTHER, TOO = ("json", "decoder")
importlib.import_module(OTHER)


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(TOO)
'''


# GPT on 3da4cd2, F4, exactly: Path("sys/") is "sys" to pathlib, so str(Path("sys/")) names a watched module; with
# the other normalisations pathlib makes, and the operations a str does not have ("/" and .parent of __file__). An
# unrelated path normalised alike is not a problem.
PATH_VALUES = '''
import importlib.util
import unittest
from pathlib import Path

importlib.import_module(str(Path("sys/")))  # EXPECT
importlib.import_module(str(Path("./sys")))  # EXPECT
importlib.import_module(str(Path("sys//")))  # EXPECT
importlib.import_module(str(Path("json/")))
HERE = __file__  # EXPECT
importlib.util.spec_from_file_location("m", str(HERE / "x.py"))  # EXPECT
importlib.util.spec_from_file_location("m", str(HERE.parent))  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(HERE)
'''


# GPT on 5fdb3ed, F1, exactly: a default calling __import__ under a parameter of that name (the default runs in
# the enclosing scope, where __import__ is the builtin); and a judged call in a class body. Both are refused.
DEFAULT_SHADOW = '''
import importlib.util
import unittest


def f(__import__=__import__("sys")):  # EXPECT
    pass


class Suite(unittest.TestCase):
    found = importlib.import_module("json")  # EXPECT

    def test_nothing(self):
        self.assertTrue(importlib.import_module("json"))
'''

# Python 3.12 type aliases and type parameters: evaluated lazily, in their own scope. Refused.
TYPE_SCOPES = '''
import importlib.util
import unittest

type Alias = importlib.import_module("json")  # EXPECT


def generic[T: importlib.import_module("json")](x):  # EXPECT
    return x


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(generic)
'''


# GPT on 5fdb3ed, F2, exactly: from json import loads as read, then from .provider import read and read("sys"); and
# an import local to an unrelated function hiding a genuine module-level __import__("sys"). With them: an import in
# a class body, one bound through a global declaration, and followed aliases whose right-hand side is an import of an
# unrelated scope or a parameter. Never run: the inventory judges them.
RELATIVE = '''
import unittest
from json import loads as read  # EXPECT
from .provider import read  # EXPECT
read("sys")


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''

SCOPES = '''
import unittest


def unrelated():
    from json import loads as __import__  # EXPECT
    return __import__("json")


class Holder:
    from json import loads as __import__  # EXPECT


def declares():
    global held  # EXPECT
    from importlib import import_module as held  # EXPECT


def other():
    import importlib.util
    return importlib.import_module("json")


fetch = importlib.import_module  # EXPECT
__import__("sys")  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''

ALIAS_RHS = '''
import unittest


def through_a_parameter(importlib):
    loader = importlib.import_module  # EXPECT
    return loader


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on 5fdb3ed, F3, exactly: other = importlib.import_module("importlib"), then other.import_module("sys"); with
# it, the other judges reading the same modules: a namespace key and a loader's location. Never run.
WATCHED_ONE_SET = '''
import importlib.util
import importlib.util
import sys
import unittest

other = importlib.import_module("importlib")  # EXPECT
other.import_module("sys")
held = sys.modules["pkgutil"]  # EXPECT
spec = importlib.util.spec_from_file_location("copy", "vendor/importlib/util.py")  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on 5fdb3ed, F4, exactly: NAME, (x, y) = ("json", "a") was accepted; with it, a nested list target. Only a
# flat tuple of plain names is accepted. Never run: the inventory judges it.
NESTED_TUPLE = '''
import importlib.util
import unittest

NAME, (x, y) = ("json", "a")
importlib.import_module(NAME)  # EXPECT
OTHER, [p, q] = ("json", "ab")
importlib.import_module(OTHER)  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on 5fdb3ed, F5, exactly: importlib.import_module(Path("json")) was accepted (it raises: an import's name is a
# str); and a script's {P!r} placeholder with P = Path("json") became the str "json" (its text is PosixPath('json')).
# With them, a path as a package, a getattr name and a namespace key. Never run: the inventory judges them.
PATH_KINDS = '''
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

P = Path("json")
importlib.import_module(Path("json"))  # EXPECT
importlib.import_module(".decoder", Path("json"))  # EXPECT
getattr(P, Path("parent"))  # EXPECT
held = sys.modules[Path("json")]  # EXPECT
SCRIPT = f"""  # EXPECT
import importlib.util
importlib.import_module({P!r})  # EXPECT
importlib.import_module("json")
"""


def run():
    return subprocess.run([sys.executable, "-c", SCRIPT], check=True)


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on 5fdb3ed, F6, exactly: importlib.import_module(str(Path("sys\\"))) is "sys" on Windows, where a backslash is a
# separator; with it, a NUL, and paths whose drive gives Windows another path: a parent and a "/" whose right-hand
# side carries a drive. Never run: the inventory judges them.
PATH_FLAVORS = '''
import importlib.util
import importlib.util
import unittest
from pathlib import Path

importlib.import_module(str(Path("sys\\\\")))  # EXPECT
importlib.import_module("json\\x00")  # EXPECT
importlib.import_module(str(Path("C:/sys").parent))  # EXPECT
spec = importlib.util.spec_from_file_location("copy", Path("lib") / "C:importlib/util.py")  # EXPECT
importlib.import_module(str(Path("json/decoder").parent))


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on 5fdb3ed, F7, exactly: spec_from_file_location("m", str(Path(""))) crashed the inventory (with_suffix on a
# path with no name). It is no watched file: no problem. Never run: the inventory judges it.
NAMELESS_PATH = '''
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("m", str(Path("")))


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''

# Odd constants in every judge's value, and in every path form the resolver computes (F7: the inventory never
# crashes; whatever it cannot classify is a problem, never a traceback).
ODD_VALUES = ["", ".", "..", "/", "\\", "\x00", "C:", "C:/", "//", "//s/share", "a/..", "./", "~", ".py", "a.", ":"]
ODD_FORMS = ['importlib.import_module({v})', 'importlib.import_module(".x", {v})', '__import__({v})',
             'pkgutil.resolve_name({v})', 'importlib.util.find_spec({v})', 'getattr(Path, {v})',
             'held = sys.modules[{v}]', 'importlib.util.spec_from_file_location("m", {v})',
             'importlib.machinery.SourceFileLoader("m", {v})', 'importlib.import_module(str(Path({v})))',
             'importlib.util.spec_from_file_location("m", str(Path({v})))',
             'importlib.util.spec_from_file_location("m", Path({v}).parent)',
             'importlib.util.spec_from_file_location("m", Path({v}).parents[0])',
             'importlib.util.spec_from_file_location("m", Path("a") / {v})',
             'importlib.util.spec_from_file_location("m", Path({v}) / "x.py")']


# The classification each form gives each value (GPT on b0804b5, F7: the fuzz checks each one, not only that the scan
# finishes): the values that are a problem, by form. From Python's own semantics, not the tool's: a value holding a
# backslash or NUL is no accepted form; import_module and find_spec need a package for a relative name;
# resolve_name(".x", package) needs a package it can resolve against; str() of a path read by a str-only judge must
# hold no separator (and be no relative name); every pathlib step must give the same path under the POSIX and the
# Windows flavor (C:/, a UNC root and a drive change it), and .parents[0] of a path with no parent raises.
ODD_PROBLEMS = [
    [".", "..", "\\", "\x00", "./", ".py"],
    ["", "\\", "\x00"],
    ["\\", "\x00"],
    ["\\", "\x00"],
    [".", "..", "\\", "\x00", "./", ".py"],
    ["\\", "\x00"],
    list(ODD_VALUES),  # sys.modules[v]: every namespace read is refused (the direction on 76088b5)
    ["\\", "\x00"],
    ["\\", "\x00"],
    ["", ".", "..", "/", "\\", "\x00", "C:/", "//", "//s/share", "a/..", "./", ".py"],
    ["\\", "\x00", "C:/", "//s/share"],
    ["\\", "\x00", "C:", "C:/", "//s/share"],
    ["", ".", "/", "\\", "\x00", "C:", "C:/", "//", "//s/share", "./"],
    ["\\", "\x00", "C:", "C:/", "//s/share"],
    ["\\", "\x00", "C:", "C:/", "//s/share"],
]
# "//" is the one value whose Windows path depends on the running pathlib: 3.10's and 3.11's PureWindowsPath make it
# the root "/" (POSIX keeps "//": no one path, a problem), 3.13's keeps "//" (the same path). Where they differ, the
# four forms that compute a path from it without a separator check of their own are problems too.
if PureWindowsPath("//").as_posix() != PurePosixPath("//").as_posix():
    for _form in (10, 11, 13, 14):
        ODD_PROBLEMS[_form] = ODD_PROBLEMS[_form] + ["//"]
# An import call may name only a module the host suites import by statement, none of which is an odd value: every
# value is a problem in each import form, resolved or not (GPT on de1295d, F5).
for _form in (0, 1, 2, 3, 4, 9):
    ODD_PROBLEMS[_form] = list(ODD_VALUES)


def odd_values_fixture():
    lines = ["import importlib.machinery  # EXPECT", "import importlib.util", "import pkgutil  # EXPECT",
             "import sys", "import unittest", "from pathlib import Path", ""]  # no host suite's imports (de1295d, F6)
    lines += [form.format(v=repr(v)) + ("  # EXPECT" if v in ODD_PROBLEMS[f] else "")
              for f, form in enumerate(ODD_FORMS) for v in ODD_VALUES]
    lines += ["", "", "class T(unittest.TestCase):", "    def test_nothing(self):", "        self.assertTrue(True)", ""]
    return "\n".join(lines)


# GPT on b0804b5, F1, exactly: a parameter beside a local import of the same name, the import called; with its
# control, the parameter alone. The class: every other binding form beside a watched import of the callee's name
# (each call reads an unrelated module, so only the binding can be the problem), a builtin's name bound, and the
# import alone (no problem). Never run: the inventory judges it.
CALLEE_BINDINGS = """
import unittest
from importlib import import_module as fetch_g  # EXPECT


def f(fetch):
    from importlib import import_module as fetch  # EXPECT
    return fetch("sys")  # EXPECT


f(None)


def control_parameter(fetch):
    return fetch("sys")


def control_import():
    from importlib import import_module as fetch  # EXPECT
    return fetch("json")


def positional_only(fetch, /):
    from importlib import import_module as fetch  # EXPECT
    return fetch("json")  # EXPECT


def keyword_only(*, fetch):
    from importlib import import_module as fetch  # EXPECT
    return fetch("json")  # EXPECT


def star(*fetch):
    from importlib import import_module as fetch  # EXPECT
    return fetch("json")  # EXPECT


def star_star(**fetch):
    from importlib import import_module as fetch  # EXPECT
    return fetch("json")  # EXPECT


def assigned():
    from importlib import import_module as fetch  # EXPECT
    fetch = None
    return fetch("json")  # EXPECT


def augmented():
    from importlib import import_module as fetch  # EXPECT
    fetch += None
    return fetch("json")  # EXPECT


def annotated():
    from importlib import import_module as fetch  # EXPECT
    fetch: object = None
    return fetch("json")  # EXPECT


def loop():
    from importlib import import_module as fetch  # EXPECT
    for fetch in ():
        pass
    return fetch("json")  # EXPECT


def within():
    from importlib import import_module as fetch  # EXPECT
    with open(__file__) as fetch:  # EXPECT
        pass
    return fetch("json")  # EXPECT


def caught():
    from importlib import import_module as fetch  # EXPECT
    try:
        pass
    except Exception as fetch:
        pass
    return fetch("json")  # EXPECT


def walrus():
    from importlib import import_module as fetch  # EXPECT
    (fetch := None)  # EXPECT
    return fetch("json")  # EXPECT


def comprehension():
    from importlib import import_module as fetch  # EXPECT
    [0 for fetch in ()]
    return fetch("json")  # EXPECT


def deleted():
    from importlib import import_module as fetch  # EXPECT
    del fetch
    return fetch("json")  # EXPECT


def defined():
    from importlib import import_module as fetch  # EXPECT

    def fetch():
        pass
    return fetch("json")  # EXPECT


def classed():
    from importlib import import_module as fetch  # EXPECT

    class fetch:
        pass
    return fetch("json")  # EXPECT


def imported_otherwise():
    from importlib import import_module as fetch  # EXPECT
    from json import loads as fetch  # EXPECT
    return fetch("json")  # EXPECT


def matched():
    from importlib import import_module as fetch  # EXPECT
    match 0:  # EXPECT
        case fetch:  # EXPECT
            pass
    return fetch("json")  # EXPECT


def outer():
    from importlib import import_module as fetch  # EXPECT

    def inner():
        nonlocal fetch  # EXPECT
        fetch = None
    inner()
    return fetch("json")  # EXPECT


def rebinds_the_global():
    global fetch_g  # EXPECT
    fetch_g = None


fetch_g("json")  # EXPECT
lam = lambda fetch_g: fetch_g("json")  # EXPECT


def builtin_parameter(__import__):  # EXPECT
    return __import__("json")  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""


# GPT on b0804b5, F2, exactly: an alias whose base, in Python, is a closer parameter, not the module's import. The
# class: every other name the inventory relies on, beside a closer binding: an alias's base bound by assignment or by
# another import; a watched module read as a value or by attribute beside a parameter of its name. Controls: an
# unrelated parameter read and called (no problem). Never run: the inventory judges it.
NAME_BINDINGS = '''
import importlib.util
import unittest


def f(importlib):
    loader = importlib.import_module  # EXPECT
    return loader("json")


f(object())


def base_assigned():
    importlib = object()
    loader = importlib.import_module  # EXPECT
    return loader("json")


def base_imported_otherwise():
    import json as importlib  # EXPECT
    loader = importlib.import_module  # EXPECT
    return loader("json")


def value_beside_parameter(sys):
    import sys
    return sys  # EXPECT


def attribute_beside_parameter(importlib):
    return importlib.util  # EXPECT


def control(handle):
    return handle.import_module("json"), handle


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''

# GPT on b0804b5, F2, the second hole exactly: a type parameter named as a module constant, the constant read in the
# generic function's body; with a generic class and a type alias. Every generic scope is refused (Python 3.12).
GENERIC_SCOPES = '''
import importlib.util
import unittest

NAME = "json"


def f[NAME]():  # EXPECT
    return importlib.import_module(NAME)  # EXPECT


class Box[T]:  # EXPECT
    pass


type Alias = int  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on b0804b5, F3, exactly: a local import read back out of locals() by key and called. The class: every namespace
# read by key: locals() by subscript and by .get, vars() given nothing, globals() of a module alias, vars(x),
# x.__dict__ and getattr(x, "__dict__") (never resolved: errors); controls: an unrelated local and module constant
# read out of locals() and globals(), sys.modules and builtins.__dict__ by an unrelated key (no problem).
NAMESPACE_KEYS = '''
import builtins
import sys
import unittest
from importlib import import_module as fetch_g  # EXPECT

CONST = 1


class Holder:
    now = 1


def f():
    from importlib import import_module as fetch  # EXPECT
    return locals()["fetch"]("sys")  # EXPECT


f()


def by_get():
    from importlib import import_module as fetch  # EXPECT
    return locals().get("fetch")("json")  # EXPECT


def by_vars():
    from importlib import import_module as fetch  # EXPECT
    return vars()["fetch"]("json")  # EXPECT


def by_globals():
    return globals()["fetch_g"]("json")  # EXPECT


def other_namespaces():
    a = vars(Holder)["now"]  # EXPECT
    b = Holder.__dict__["now"]  # EXPECT
    c = getattr(Holder, "__dict__")["now"]  # EXPECT
    return a, b, c


def controls():
    value = 1
    return locals()["value"], globals()["CONST"], sys.modules["json"], builtins.__dict__["len"], value  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on b0804b5, F4, exactly: a watched package's submodule bound by import and stored as a value. The class: the
# same module bound by a from-import, read as an attribute, and other watched submodules (errors); every other judge
# given the same submodule (already errors: an import by call, a sys.modules key, a loader's location); controls: an
# ordinary member of a watched module (unittest.TestCase, sys.argv) as a value (no problem). Never run.
WATCHED_SUBMODULES = '''
import importlib.util
import importlib.metadata  # EXPECT
import importlib.resources as resources  # EXPECT
import importlib.util
import sys
import unittest
import unittest.case  # EXPECT
from importlib import resources as found  # EXPECT

saved = resources  # EXPECT
held = found  # EXPECT
meta = importlib.metadata  # EXPECT
case = unittest.case  # EXPECT
by_call = importlib.import_module("importlib.resources")  # EXPECT
by_key = sys.modules["importlib.resources"]  # EXPECT
by_file = importlib.util.spec_from_file_location("copy", "lib/importlib/resources/__init__.py")  # EXPECT
base = unittest.TestCase
argv = sys.argv


class T(base):
    def test_nothing(self):
        self.assertTrue(argv)
'''


# GPT on b0804b5, F5, exactly: a duplicate keyword beside a positional name, a duplicate location, and a float level.
# The class: every judged callee that reads a value, given an argument Python would refuse (an extra positional, a
# duplicate, a missing one, a bool level); controls: the same calls bound correctly (no problem). Never run.
SIGNATURE_BINDING = '''
import importlib.util
import importlib.machinery  # EXPECT
import importlib.util
import pkgutil  # EXPECT
import unittest


class Holder:
    now = 1


importlib.import_module("json", name="sys")  # EXPECT
importlib.util.spec_from_file_location("m", "a.py", location="sys.py")  # EXPECT
__import__("json", level=0.0)  # EXPECT
importlib.import_module("json", None, None)  # EXPECT
importlib.util.find_spec("json", None, None)  # EXPECT
importlib.__import__("json", None, None, (), 0, 1)  # EXPECT
__import__("json", level=True)  # EXPECT
pkgutil.resolve_name("json:loads", "extra")  # EXPECT
importlib.machinery.SourceFileLoader("m", "a.py", path="b.py")  # EXPECT
importlib.util.spec_from_file_location()  # EXPECT
getattr(Holder)  # EXPECT
vars(Holder, Holder)  # EXPECT
globals(Holder)  # EXPECT
importlib.import_module("json", package=None)
importlib.util.spec_from_file_location("m", location="a.py")
__import__("json", None, None, (), 0)
__import__("json", level=0)
importlib.machinery.SourceFileLoader("m", path="a.py")
pkgutil.resolve_name("json:loads")  # EXPECT
getattr(Holder, "now", None)


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on b0804b5, F6, exactly: a loader's location under a case-insensitive Windows installation, spelled IMPORTLIB.
# The class: every path comparison: mixed case in the package and the module, under a drive and relative (errors);
# an unrelated module in upper case (no problem); and str() of a path read by a str-only judge: with a separator
# (its Windows text differs: an error) and without (the same text: no problem). Never run.
CASE_AND_TEXT = '''
import importlib.util
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("copy", "C:/Python313/Lib/IMPORTLIB/util.py")  # EXPECT
mixed = importlib.util.spec_from_file_location("copy", "lib/ImportLib/Machinery.py")  # EXPECT
upper = importlib.util.spec_from_file_location("copy", "lib/UNITTEST/MOCK.PY")  # EXPECT
unrelated = importlib.util.spec_from_file_location("copy", "C:/Python313/Lib/JSON/decoder.py")
importlib.import_module(str(Path("json/decoder")))  # EXPECT
importlib.import_module(str(Path("json")))


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on b0804b5, F8, exactly: a -c argument of one physical line holding two script lines (escaped), the second a
# watched import; and a short two-line script. The class: every script carrier, each holding a watched import: a
# one-line -c argument, a -c argument named by a module constant, exec, eval and compile, a literal written to a
# .py file (errors where the import is); a -c argument the inventory cannot read, one that does not parse, and any
# runpy call (errors); controls: harmless one-line -c scripts (no problem). Never run: the inventory judges it.
SCRIPT_CARRIERS = """
import runpy  # EXPECT
import subprocess
import sys
import unittest
from pathlib import Path

CODE = "import importlib.util; importlib.import_module('sys')"  # EXPECT


def run():
    return subprocess.run([sys.executable, "-c",
                           "import importlib\\nimportlib.import_module('sys')"],  # EXPECT
                          check=True)


def short():
    return subprocess.run([sys.executable, "-c", '''import importlib.util
importlib.import_module('sys')'''], check=True)  # EXPECT


def one_line():
    return subprocess.run([sys.executable, "-c", "import importlib.util; importlib.import_module('sys')"])  # EXPECT


def named():
    return subprocess.run([sys.executable, "-c", CODE])


def runners():
    exec("import importlib.util; importlib.import_module('sys')")  # EXPECT
    eval("__import__('sys')")  # EXPECT
    return compile("import importlib.util; importlib.import_module('sys')", "<s>", "exec")  # EXPECT


def written(root):
    (Path(root) / "x.py").write_text("import importlib.util; importlib.import_module('sys')")  # EXPECT


def unreadable(code):
    return subprocess.run([sys.executable, "-c", code])  # EXPECT


def unparsed():
    return subprocess.run([sys.executable, "-c", "def ("])  # EXPECT


def through_runpy():
    return runpy.run_path("x.py")  # EXPECT


def controls():
    subprocess.run([sys.executable, "-c", "import time; time.sleep(0)"])
    return subprocess.run([sys.executable, "-c", "print('ok')"])


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""


# GPT on 76088b5, F1, exactly: an assignment expression in a parameter's annotation, evaluated in the enclosing scope,
# rebinding a watched import's name. Closed by the syntax allowlist (the coordinator's direction on 76088b5): no host
# suite uses an assignment expression, and an annotation holds only names, attributes, subscripts, constants, tuples
# and |. The class: an assignment expression in each place one is evaluated (a return annotation, a default, a
# decorator, a lambda's default, a body), an annotation holding a call, a lambda or a list (errors); the host's own
# annotation forms (no problem). Never run: the inventory judges it.
ANNOTATION_FORMS = """
import unittest
from importlib import import_module as fetch  # EXPECT


def f(a: (fetch := str)):  # EXPECT
    pass


fetch("json")


def returns() -> (held := int):  # EXPECT
    pass


def default(a=(held := 1)):  # EXPECT
    pass


@(held := staticmethod)  # EXPECT
def decorated():
    pass


lam = lambda a=(held := 1): a  # EXPECT


def body():
    (held := 1)  # EXPECT
    return held


def called(a: list()):  # EXPECT
    pass


def lambda_note(a: (lambda: int)):  # EXPECT
    pass


def list_note(a: [int]):  # EXPECT
    pass


def host_forms(a: int, b: "str", c: unittest.TestCase, d: list[int], e: dict[str, int], f: int | None) -> tuple[int]:
    pass


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""

# GPT on 76088b5, F3, exactly: globals() copied by dict() and the watched module read out of the copy; and F5,
# exactly: a namespace key reader over-given. Closed by the direction: no namespace is read, copied, viewed or passed
# on, but vars(<a module-level class>) iterated for its keys (the host's test collection), and globals() and locals()
# are refused in any form. The class: every copy, view, membership test, length, key reader and escape of every
# namespace (sys.modules, builtins.__dict__, x.__dict__, getattr(x, "__dict__"), vars(x), vars(), locals())
# (errors); vars of a module-level class, and of a module-level loop over such classes, iterated for its keys (no
# problem). Never run.
NAMESPACE_USES = """
import builtins
import importlib as loader  # EXPECT
import sys
import unittest


class Holder:
    now = 1


snapshot = dict(globals())  # EXPECT
saved = snapshot["loader"]
globals().get("ordinary", None, None)  # EXPECT
modules = dict(sys.modules)  # EXPECT
copied = sys.modules.copy()  # EXPECT
values = list(vars(Holder).values())  # EXPECT
items = vars(Holder).items()  # EXPECT
own = Holder.__dict__.values()  # EXPECT
viewed = getattr(Holder, "__dict__").items()  # EXPECT
present = "now" in vars(Holder)  # EXPECT
size = len(vars(Holder))  # EXPECT
got = sys.modules.get("json", None, None)  # EXPECT
item = vars(Holder).__getitem__("now")  # EXPECT
known = builtins.__dict__.get("len")  # EXPECT
scope = vars()  # EXPECT


def local_names():
    value = 1
    return locals(), value  # EXPECT


for name in vars(Holder):
    pass
for _cls in (Holder, T):
    for name in [n for n in vars(_cls)]:
        pass
del _cls


def local_class():
    class Inner:
        pass
    return [n for n in vars(Inner)]  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""

# GPT on 76088b5, F6, exactly: runpy's run_path imported under another name, and exec imported under another name,
# called with a parameter; and a bytes literal written to a .py file. Closed by the direction: a script runner only
# as exec, eval or compile by its own unbound builtin name, called with a literal; runpy under any name; a watched
# callable or runner imported only under its own name; no bytes script. The class: each runner through builtins, as
# a value, imported under its own name, and runpy imported or called (errors); exec, eval and compile called with
# literals (no problem). Never run.
RUNNER_BINDINGS = """
import builtins
import subprocess
import sys
import unittest
from pathlib import Path
from runpy import run_path as run  # EXPECT
from builtins import exec as execute  # EXPECT


def through_aliases(source, root):
    run("child.py")  # EXPECT
    execute(source)  # EXPECT
    (Path(root) / "x.py").write_bytes(b"import importlib.util; importlib.import_module('sys')")  # EXPECT


def through_builtins():
    builtins.exec("pass")  # EXPECT
    held = eval  # EXPECT
    return held


def controls():
    exec("pass")  # EXPECT
    eval("1")  # EXPECT
    return compile("1", "<s>", "eval")  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""

# GPT on 76088b5, F7, exactly: a script given to exec as an f-string whose field is a parameter. Closed by the
# direction: a script's f-string field must be !r, with no format spec, resolved to literal strings, and stand as a
# literal of its own. The class: the same in a -c argument; a field without !r, with !s, with a format spec, and a
# resolved !r field inside another string literal (errors); a resolved !r field standing alone (no problem). Never
# run.
SCRIPT_FIELDS = """
import subprocess
import sys
import unittest

NAME = "json"


def run(source):
    exec(f"{source}")  # EXPECT
    subprocess.run([sys.executable, "-c", f"{source}"])  # EXPECT


def fields():
    exec(f"import importlib.util; importlib.import_module({NAME})")  # EXPECT
    exec(f"import importlib.util; importlib.import_module({NAME!s})")  # EXPECT
    exec(f"import importlib.util; importlib.import_module({NAME!r:>10})")  # EXPECT
    exec(f"print('a{NAME!r}')")  # EXPECT
    exec(f"import importlib.util; importlib.import_module({NAME!r})")  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""


# One snippet for every concrete node type of Python 3.10-3.13's ast module that a parse of a file can produce, each
# a function body's statements (the coordinator's direction on 76088b5: the class audit made mechanical). NODE_NEVER
# are the node types no parse of a file produces: the other parse modes' roots, the type-comment marker (only with
# type_comments=True), and the deprecated stand-ins Python stopped producing in 3.8 and 3.9.
NODE_SNIPPETS = {
    "Module": "pass", "FunctionDef": "def f():\n    pass", "AsyncFunctionDef": "async def f():\n    pass",
    "ClassDef": "class C:\n    pass", "Return": "return 1", "Delete": "x = 1\ndel x", "Assign": "x = 1",
    "TypeAlias": "type X = int", "AugAssign": "x = 1\nx += 1", "AnnAssign": "x: int = 1",
    "For": "for x in ():\n    pass", "AsyncFor": "async def f():\n    async for x in y:\n        pass",
    "While": "while False:\n    pass", "If": "if True:\n    pass", "With": "with x:\n    pass",
    "AsyncWith": "async def f():\n    async with x:\n        pass", "Match": "match x:\n    case 1:\n        pass",
    "Raise": "raise ValueError", "Try": "try:\n    pass\nexcept ValueError:\n    pass",
    "TryStar": "try:\n    pass\nexcept* ValueError:\n    pass", "Assert": "assert x",
    "Import": "import os", "ImportFrom": "from os import path", "Global": "global x",
    "Nonlocal": "x = 1\n\ndef g():\n    nonlocal x", "Expr": "x", "Pass": "pass",
    "Break": "for x in ():\n    break", "Continue": "for x in ():\n    continue",
    "BoolOp": "x and y", "NamedExpr": "(x := 1)", "BinOp": "x + y", "UnaryOp": "-x", "Lambda": "lambda: 1",
    "IfExp": "x if y else z", "Dict": "{1: 2}", "Set": "{1}", "ListComp": "[x for x in y]",
    "SetComp": "{x for x in y}", "DictComp": "{x: x for x in y}", "GeneratorExp": "(x for x in y)",
    "Await": "async def f():\n    await x", "Yield": "yield 1", "YieldFrom": "yield from x", "Compare": "x < y",
    "Call": "f()", "FormattedValue": "f'{x}'", "JoinedStr": "f'{x}'", "Constant": "1", "Attribute": "x.y",
    "Subscript": "x[1]", "Starred": "f(*x)", "Name": "x", "List": "[1]", "Tuple": "(1, 2)", "Slice": "x[1:2]",
    "Load": "x", "Store": "x = 1", "Del": "x = 1\ndel x", "And": "x and y", "Or": "x or y", "Add": "x + y",
    "Sub": "x - y", "Mult": "x * y", "MatMult": "x @ y", "Div": "x / y", "Mod": "x % y", "Pow": "x ** y",
    "LShift": "x << y", "RShift": "x >> y", "BitOr": "x | y", "BitXor": "x ^ y", "BitAnd": "x & y",
    "FloorDiv": "x // y", "Invert": "~x", "Not": "not x", "UAdd": "+x", "USub": "-x", "Eq": "x == y",
    "NotEq": "x != y", "Lt": "x < y", "LtE": "x <= y", "Gt": "x > y", "GtE": "x >= y", "Is": "x is y",
    "IsNot": "x is not y", "In": "x in y", "NotIn": "x not in y", "comprehension": "[x for x in y]",
    "ExceptHandler": "try:\n    pass\nexcept ValueError:\n    pass", "arguments": "def f(a):\n    pass",
    "arg": "def f(a):\n    pass", "keyword": "f(a=1)", "alias": "import os", "withitem": "with x:\n    pass",
    "match_case": "match x:\n    case 1:\n        pass", "MatchValue": "match x:\n    case 1:\n        pass",
    "MatchSingleton": "match x:\n    case None:\n        pass",
    "MatchSequence": "match x:\n    case [a]:\n        pass",
    "MatchMapping": "match x:\n    case {1: a}:\n        pass", "MatchClass": "match x:\n    case C():\n        pass",
    "MatchStar": "match x:\n    case [*r]:\n        pass", "MatchAs": "match x:\n    case a:\n        pass",
    "MatchOr": "match x:\n    case 1 | 2:\n        pass", "TypeVar": "def f[T]():\n    pass",
    "ParamSpec": "def f[**P]():\n    pass", "TypeVarTuple": "def f[*Ts]():\n    pass",
}
NODE_NEVER = {"Expression", "Interactive", "FunctionType", "TypeIgnore", "Suite", "Param", "AugLoad", "AugStore",
              "Index", "ExtSlice", "Ellipsis", "Num", "Str", "Bytes", "NameConstant"}


def node_types() -> set[str]:
    """Every concrete node type of the running Python's ast module: each class whose base is AST or one of its
    abstract categories, and is no category itself. Constant is one (parsing makes it), though older Pythons give it
    deprecated subclasses (Num, Str, Bytes, NameConstant, Ellipsis), which no parse makes and which are not (GPT on
    de1295d, F1)."""
    import ast
    categories = {getattr(ast, n) for n in ("AST", "mod", "stmt", "expr", "expr_context", "boolop", "operator",
                                            "unaryop", "cmpop", "excepthandler", "type_ignore", "pattern",
                                            "type_param", "slice") if hasattr(ast, n)}
    return {c.__name__ for c in vars(ast).values()
            if isinstance(c, type) and issubclass(c, ast.AST) and c not in categories
            and any(b in categories for b in c.__bases__)}


def node_fixture() -> tuple[str, dict]:
    """(source, {node type: (first line, last line, of its function in the file and of its copy in a -c script)})
    for every node type the running Python parses: each snippet the body of its own function, in the file and, again,
    in a script run by -c."""
    import ast
    lines, spans = ["import subprocess", "import sys", "import unittest", ""], {}
    usable = {}
    for name, snippet in sorted(NODE_SNIPPETS.items()):
        if name not in node_types():
            continue
        if not any(type(n).__name__ == name for n in ast.walk(ast.parse(snippet))):
            raise AssertionError(f"{name}'s snippet holds no {name}")
        usable[name] = snippet
    for name, snippet in usable.items():
        first = len(lines) + 1
        lines += [f"def node_{name}():"] + ["    " + s for s in snippet.split("\n")] + [""]
        spans[name] = [(first, len(lines) - 1)]
    lines += ["", "", 'SCRIPT = """']
    for name, snippet in usable.items():
        first = len(lines) + 1
        lines += [f"def node_{name}():"] + ["    " + s for s in snippet.split("\n")] + [""]
        spans[name].append((first, len(lines) - 1))
    lines += ['"""', "", "", "def run():", '    return subprocess.run([sys.executable, "-c", SCRIPT])', "", "",
              "class T(unittest.TestCase):", "    def test_nothing(self):", "        self.assertTrue(True)", ""]
    return "\n".join(lines), spans


# GPT on 76088b5, F2: a function whose parameter the resolver reads, called through a namespace (closed by the
# direction: globals() is refused). The rest of its class: every way to reach that function without its name: the
# test file's own module imported (under its name, through its package, from its package, by call), its own file
# loaded, a function's globals and a frame's, gc and ctypes (errors); the direct call (no problem). Never run.
SELF_REFERENCES = '''
import importlib.util
import importlib.util
import sys
import unittest
from pathlib import Path
import fx_self_references as me  # EXPECT
import tools.fx_self_references  # EXPECT
from tools import fx_self_references  # EXPECT
import gc  # EXPECT


def helper(name):
    return importlib.import_module(name)


def elsewhere():
    return 1


helper("json")
copy = importlib.import_module("fx_self_references")  # EXPECT
spec = importlib.util.spec_from_file_location("copy", Path(__file__))  # EXPECT
held = elsewhere.__globals__  # EXPECT
frame = sys._getframe(0).f_globals  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(me)
'''


# GPT on 76088b5, F4, exactly: a re-export of a watched module (importlib.util.sys) imported and stored, and the same
# through an attribute (unittest.case.sys). The class: every member of a watched module the host suites do not use,
# by from-import or attribute, called or as a value: another sys member, a submodule (imported or read), a member of
# a member (errors); the members the host suites use, called and as values (no problem). Never run.
WATCHED_MEMBER_USES = '''
import importlib.util
import importlib.util
import sys
import unittest
import unittest.case  # EXPECT
from importlib.util import sys as exported  # EXPECT
from importlib import resources  # EXPECT

saved = exported  # EXPECT
held = unittest.case.sys  # EXPECT
path = sys.path  # EXPECT
version = sys.version_info.major  # EXPECT
found = importlib.machinery  # EXPECT
frames = sys._getframe(0)  # EXPECT
argv = sys.argv
first = sys.argv.pop
loader = importlib.util.module_from_spec


class T(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "posix only")
    def test_nothing(self):
        self.assertTrue(sys.executable)  # EXPECT
'''


# GPT on 76088b5, F8, exactly: a test file holding "return" outside any function (ast.parse accepts it, Python does
# not compile it); and eval given a statement. The class: each context error a parse accepts and compiling rejects
# ("return", "break" outside a loop, "await" outside an async function, "yield" at module level), in the file (a
# problem at its line; the file is judged no further) and in a script (exec, -c, eval of a statement, compile in
# "eval" mode of a statement, compile in a mode that is no literal) (errors); each runner given source that compiles
# in its mode (no problem). Never run.
CONTEXT_RETURN = "import unittest\n\nreturn 1\n"
CONTEXT_BREAK = "import unittest\n\nbreak\n"
CONTEXT_AWAIT = "import unittest\n\n\ndef f():\n    await f()\n"
CONTEXT_YIELD = "import unittest\n\nyield 1\n"
SCRIPT_MODES = """
import subprocess
import sys
import unittest

MODE = "eval"


def scripts():
    exec("return 1")  # EXPECT
    exec("break")  # EXPECT
    subprocess.run([sys.executable, "-c", "yield 1"])  # EXPECT
    eval("x = 1")  # EXPECT
    compile("x = 1", "<s>", "eval")  # EXPECT
    compile("x = 1", "<s>", MODE)  # EXPECT
    exec("x = 1")  # EXPECT
    eval("1 + 1")  # EXPECT
    compile("x = 1", "<s>", "exec")  # EXPECT
    return compile("1", "<s>", mode="eval")  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""


# The coordinator, for #187 (which stacks on this change): module-level key iteration over a class namespace stays
# accepted, the shape #187 adds and the host suites use: a list of a module-level class's test_ names, each set to
# None on a class (a marked owned site, as in the host suites), directly and through a module-level loop over a
# tuple of such classes (no problem). Its near neighbours stay errors: the class bound twice, the name bound in a
# function, the loop over a list, vars() of an attribute, the namespace kept as a value. Never run.
CLASS_KEY_ITERATION = '''
import unittest


class IncompleteMock(unittest.TestCase):
    def test_one(self):
        self.assertTrue(True)


class Skipped(IncompleteMock):
    pass


class Twice:
    pass


Twice = IncompleteMock
for _name in [n for n in vars(IncompleteMock) if n.startswith("test_")]:
    setattr(Skipped, _name, None)  # site reshuffle/Skipped-1 owned
for _cls in (IncompleteMock, Skipped):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(_cls, _name, None)  # site reshuffle/each-1 owned
del _cls
for _name in [n for n in vars(Twice) if n.startswith("test_")]:  # EXPECT
    pass
for _each in [IncompleteMock]:
    for _name in [n for n in vars(_each) if n.startswith("test_")]:  # EXPECT
        pass
for _name in [n for n in vars(unittest.TestCase) if n.startswith("test_")]:  # EXPECT
    pass
held = vars(IncompleteMock)  # EXPECT


def inside():
    IncompleteMock = Skipped
    return [n for n in vars(IncompleteMock)]  # EXPECT
'''


# GPT on de1295d, F1, exactly: an async list comprehension (its comprehension's is_async is 1; no AsyncFor node), in
# an async function; and the rest of its class: the set, dict and generator forms, in the file and again in a -c
# script (errors); and every other flag field outside the values the host suites use: a relative import's level,
# a parenthesized annotated target's simple, an f-string field's !s and !a, a u-prefixed constant's kind (errors);
# the synchronous forms and the host's own values (no problem). Never run.
FLAG_FIELDS_USED = '''
import subprocess
import sys
import unittest


async def comprehensions(xs):
    listed = [x async for x in xs]  # EXPECT
    kept = {x async for x in xs}  # EXPECT
    keyed = {x: x async for x in xs}  # EXPECT
    made = (x async for x in xs)  # EXPECT
    plain = [x for x in listed]
    return listed, kept, keyed, made, plain


def others(x, value):
    from . import sibling  # EXPECT
    from .. import parent  # EXPECT
    (value): int = 1  # EXPECT
    value: int = 1
    shown = f"{x!s}"  # EXPECT
    asked = f"{x!a}"  # EXPECT
    fine = f"{x!r} {x}"
    old = u"text"  # EXPECT
    return sibling, parent, shown, asked, fine, old


SCRIPT = """
async def comprehensions(xs):
    listed = [x async for x in xs]  # EXPECT
    kept = {x async for x in xs}  # EXPECT
    keyed = {x: x async for x in xs}  # EXPECT
    made = (x async for x in xs)  # EXPECT
    return listed, kept, keyed, made, [x for x in xs]
"""


def run():
    return subprocess.run([sys.executable, "-c", SCRIPT])


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''
# Every flag field (FLAG_FIELDS' keys) with a snippet setting it, and every value the running Python's parser can
# give it (a type_comment only None: the inventory parses without type comments), each snippet the body of an async
# function (GPT on de1295d, F1).
FLAG_SNIPPETS = {("comprehension", "is_async"): "[x for x in y]", ("ImportFrom", "level"): "from os import path",
                 ("AnnAssign", "simple"): "x: int = 1", ("FormattedValue", "conversion"): "f'{x}'",
                 ("Constant", "kind"): "'text'", ("alias", "asname"): "import os",
                 ("Assign", "type_comment"): "x = 1", ("AsyncFunctionDef", "type_comment"): "async def f():\n    pass",
                 ("For", "type_comment"): "for x in y:\n    pass",
                 ("FunctionDef", "type_comment"): "def f():\n    pass",
                 ("With", "type_comment"): "with x:\n    pass", ("arg", "type_comment"): "def f(a):\n    pass"}
FLAG_VALUES = {
    ("comprehension", "is_async", 0): "[x for x in y]",
    ("comprehension", "is_async", 1): "[x async for x in y]\n{x async for x in y}\n{x: x async for x in y}\n"
                                      "(x async for x in y)",
    ("ImportFrom", "level", 0): "from os import path", ("ImportFrom", "level", 1): "from . import path",
    ("ImportFrom", "level", 2): "from .. import path",
    ("AnnAssign", "simple", 1): "x: int = 1", ("AnnAssign", "simple", 0): "(x): int = 1",
    ("FormattedValue", "conversion", -1): "f'{x}'", ("FormattedValue", "conversion", 114): "f'{x!r}'",
    ("FormattedValue", "conversion", 115): "f'{x!s}'", ("FormattedValue", "conversion", 97): "f'{x!a}'",
    ("Constant", "kind", None): "'text'", ("Constant", "kind", "u"): "u'text'",
    ("alias", "asname", None): "import os", ("alias", "asname", "other"): "import os as other",
    ("Assign", "type_comment", None): "x = 1", ("AsyncFunctionDef", "type_comment", None): "async def f():\n    pass",
    ("For", "type_comment", None): "for x in y:\n    pass",
    ("FunctionDef", "type_comment", None): "def f():\n    pass",
    ("With", "type_comment", None): "with x:\n    pass", ("arg", "type_comment", None): "def f(a):\n    pass",
}


# GPT on de1295d, F5 and F6, exactly: __import__ of runpy and of gc; the test file's own module through
# __import__'s fromlist; an unused import of unittest.loader; an unused `from builtins import exec`; sys re-exported
# through os and held. The rest of the class: any import statement outside the host suites' own forms (another
# submodule, another member of an allowed module, a module never imported), and any import call whose module is no
# module the host suites import by statement, or whose fromlist names a member they never import from it, or that
# the inventory cannot resolve (errors); the host suites' own forms, and __import__ of a module they import, with a
# fromlist they import from it (no problem). Never run.
IMPORT_ALLOWLIST_USES = '''
import contextlib
import json
import os
import sys
import unittest
import unittest.loader  # EXPECT
from builtins import exec  # EXPECT
from os import sys as other_sys  # EXPECT
from os import path  # EXPECT
import importlib  # EXPECT
import runpy  # EXPECT
from contextlib import redirect_stdout
held = other_sys
fine = __import__("json")
also = __import__("os")
runner = __import__("runpy")  # EXPECT
reacher = __import__("gc")  # EXPECT
own = __import__("tools", fromlist=("fx_import_allowlist_uses",))  # EXPECT
listed = __import__("os", fromlist=("path",))  # EXPECT
member = __import__("contextlib", fromlist=("redirect_stdout",))
unknown = __import__(sys.argv[1])  # EXPECT


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on de1295d, F4 (first half), exactly: a function's globals read by getattr with the name as a string, and the
# bare __builtins__ name held. The rest of the class, by the token rule (the coordinator's direction on de1295d): any
# dunder identifier or string outside the exact positions the host suites use one (a frame's attribute by getattr,
# __dict__, __class__, __globals__ as an attribute, __builtins__, a dunder method the host never defines, __file__
# outside Path(), __name__ outside the main check), and any identifier or string naming a standard module the host
# suites never import (gc, runpy, ctypes, inspect, as a string or a name) (errors); the host suites' own positions:
# a method __init__ and __call__, Path(__file__), __name__ == "__main__", __import__ of a module they import, and
# the names they use that happen to be module names (cmd, code) (no problem). Never run.
TOKEN_USES = '''
import sys
import unittest
from pathlib import Path


def f():
    pass


held = getattr(f, "__globals__")  # EXPECT
kept = __builtins__  # EXPECT
frame = getattr(sys, "_getframe")  # EXPECT
caller = getattr(frame, "f_back")  # EXPECT
scope = getattr(frame, "f_globals")  # EXPECT
own = f.__dict__  # EXPECT
kind = f.__class__  # EXPECT
named = "gc"  # EXPECT
runner = "runpy"  # EXPECT
inspect = 1  # EXPECT
where = __file__  # EXPECT
here = Path(__file__)
cmd = ["a"]
code = 1


class Thing:
    def __init__(self):
        self.value = 1

    def __call__(self):
        return self.value

    def __repr__(self):  # EXPECT
        return "thing"


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(Thing()())


if __name__ == "__main__":
    unittest.main()
'''


# GPT on de1295d, F4 (second half), exactly: a marked mutator site on an ordinary object's namespace whose result is
# kept. The rest of the class, by the coordinator's direction on de1295d (a marked mutator site's result may only be
# discarded): pop, setdefault and popitem results kept, passed on, tested or returned, and an item read and set back by
# an augmented assignment (errors); each mutator called as a statement, an item set and deleted (no problem). Never
# run.
MUTATOR_RESULTS = '''
import unittest


class Holder:
    def __init__(self):
        self.value = 1


def sample():
    c = Holder()
    vars(c).pop("value", None)  # site sample/pop owned
    vars(c)["value"] = 1  # site sample/set owned
    del vars(c)["value"]  # site sample/del owned
    vars(c).update(value=1)  # site sample/update owned
    held = vars(c).pop("value", None)  # EXPECT  # site sample/held owned
    kept = [vars(c).setdefault("value", 1)]  # EXPECT  # site sample/kept owned
    tested = vars(c).popitem() or None  # EXPECT  # site sample/tested owned
    vars(c)["value"] += 1  # EXPECT  # site sample/augmented owned
    return held, kept, tested, vars(c).pop("value", None)  # EXPECT  # site sample/returned owned


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
'''


# GPT on de1295d, F7, exactly: an f-string field in a comment of the script, beside a literal spelling the old
# placeholder (exec, as GPT wrote it, and as a -c script). The rest of the class: a field inside another string of the
# script, a literal spelling this file's own sentinel (its salt moves past it, so the field is still judged where it
# stands), a field standing beside such a literal in a comment (errors); a field standing as a string literal of its
# own, beside a literal spelling a sentinel (no problem). Never run.
FIELD_STANDING = """
import subprocess
import sys
import unittest

NAME = "json"


def run():
    exec(f"# {NAME!r}\\n'__fault_mutants_placeholder_0__'")  # EXPECT
    subprocess.run([sys.executable, "-c", f"# {NAME!r}\\n'__fault_mutants_placeholder_0__'"])  # EXPECT
    subprocess.run([sys.executable, "-c", f"x = '''a {NAME!r} b'''"])  # EXPECT
    subprocess.run([sys.executable, "-c", f"# {NAME!r}\\nx = 'fault-mutants-field:0:0'"])  # EXPECT
    subprocess.run([sys.executable, "-c", f"x = {NAME!r}\\ny = 'fault-mutants-field:0:0'"])
    subprocess.run([sys.executable, "-c", f"x = {NAME!r}"])


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""


# GPT on de1295d, F2 and F8, exactly: an exec whose source holds another exec of a statement that does not compile
# there; and eval of a source with leading spaces, which eval strips (falsely rejected as unexpected indent). By the
# coordinator's direction on de1295d, the host suites run no exec, eval or compile, so each is refused in any form,
# and no script carries another. The rest of the class: exec, eval and compile given sources that compile (errors,
# runners); a -c script that launches another -c script, writes a .py file's content, or holds a scripted literal
# (errors, nested); a -c script that carries none (no problem). Never run.
NESTED_RUNNERS = """
import subprocess
import sys
import unittest

LAUNCHER = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'pass'])"  # EXPECT


def run():
    exec("exec('return 1')")  # EXPECT
    eval("  1 + 1")  # EXPECT
    exec("x = 1")  # EXPECT
    compile("x = 1", "<s>", "exec")  # EXPECT
    subprocess.run([sys.executable, "-c", LAUNCHER])
    subprocess.run([sys.executable, "-c", "from pathlib import Path; Path('x.py').write_text('pass')"])  # EXPECT
    subprocess.run([sys.executable, "-c", "import sys; SOURCE = 'import os'; sys.exit(0)"])  # EXPECT
    subprocess.run([sys.executable, "-c", "import sys; sys.exit(0)"])


class T(unittest.TestCase):
    def test_nothing(self):
        self.assertTrue(True)
"""


# GPT on de1295d, F3, exactly: a -c flag held by a name, and a Path bound to a .py name and written. The rest of the
# class, by the coordinator's direction on de1295d (item 4, (b) and (C1)): a helper's parameter written with one call
# passing what the inventory cannot name; a local rebound to such a value; self.<attr> rebound outside setUp; a -c
# script's sys.argv[1] whose launch list is not the literal it stands in; an unpinned suffix; an unnamed write not in
# UNNAMED_WRITES; one in it but no accounted act; one in the function that launches a carrier; a carrier launched in
# another function than the one that writes it; self.<attr> bound once in setUp, a form the host suites do not use
# (errors). Controls: each accepted shape (no problem). Never run.
WRITE_RULES = '''
import subprocess
import sys
import unittest
from pathlib import Path

FLAG = "-c"
CHILD = "import sys\\nsys.exit(0)\\n"


def named_flag():
    subprocess.run([sys.executable, FLAG, "return 1"])  # EXPECT


def named_path():
    p = Path("child.py")
    p.write_text("return 1")  # EXPECT


def helper(target):
    target.write_text("{}")  # EXPECT


def calls(other):
    helper(Path("a.json"))
    helper(other)


def rebound(x):
    p = Path("a.json")
    p = x
    p.write_text("{}")  # EXPECT


def argv_appended():
    cmd = [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close()"]  # EXPECT
    cmd.append(str(Path("m.txt")))  # EXPECT
    return subprocess.run(cmd)


def argv_literal():
    return subprocess.run([sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close()",
                           str(Path("m.txt"))])


def unpinned():
    Path("a.yaml").write_text("x")  # EXPECT


def pinned():
    Path("a.json").write_text("{}")


def unnamed_not_listed(p):
    p.write_text("x")  # EXPECT


def listed_not_accounted(policy, saved):
    policy.write_bytes(saved)  # EXPECT


def listed_accounted(policy, saved):
    policy.write_bytes(saved)  # no-act: a fixture's own  # EXPECT


def launches_beside_unnamed(policy, saved):
    script = Path("run.py")
    script.write_text(CHILD)
    policy.write_bytes(saved)  # no-act: beside a launch  # EXPECT
    subprocess.run([sys.executable, str(script)])  # EXPECT


def writes_carrier():
    Path("other.py").write_text(CHILD)


def launches_elsewhere():
    subprocess.run([sys.executable, str(Path("other.py"))])  # EXPECT


def writes_and_launches():
    script = Path("own.py")
    script.write_text(CHILD)
    subprocess.run([sys.executable, str(script)])


class Holder(unittest.TestCase):
    def setUp(self):
        self.out = Path("b.json")
        self.kept = Path("k.json")

    def test_rebinds(self):
        self.out = Path("c.json")
        self.out.write_text("{}")  # EXPECT

    def test_kept(self):
        self.kept.write_text("{}")  # EXPECT
'''

# Every WRITE_NAME_FORMS form with its precondition held (no problem), and broken (an error: a field after the
# suffix, an unpinned suffix, an unpacking of a name, a loop target rebound in its body or a loop over a name, a nested
# function, called or escaping, and an if-else (forms the host suites do not use), a separator in with_name's
# literal or an unresolved base, a method held as a value); and form (g), a class attribute bound once to a str
# literal, as a written .py file's judged content: rebound in a subclass, set on self, set by setattr (errors) (the
# coordinator on de1295d).
WRITE_FORMS = '''
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = "import sys\\nsys.exit(0)\\n"
PAIR = (Path("p.json"), Path("q.json"))


def suffix(x):
    Path(f"{x}.json").write_text("{}")
    (Path("d") / (x + ".txt")).write_text("x")
    Path(f"a.json{x}").write_text("{}")  # EXPECT
    Path(f"{x}.yaml").write_text("x")  # EXPECT


def unpacking(z):
    a, b = Path("a.json"), Path("b.txt")
    a.write_text("{}")
    c, d = z
    c.write_text("{}")  # EXPECT


def loops(other):
    for f in (Path("a.json"), Path("b.txt")):
        f.write_text("x")
    for g, text in ((Path("a.json"), "{}"), (Path("b.txt"), "x")):
        g.write_text(text)
    for h in (Path("a.json"),):
        h = other
        h.write_text("x")  # EXPECT


def nested():
    def inner(path):
        path.write_text("{}")  # EXPECT
    inner(Path("a.json"))

    def escaped(path):
        path.write_text("{}")  # EXPECT
    escaped(Path("a.json"))
    return [escaped]


def choices(flag, other):
    (Path("a.json") if flag else Path("b.txt")).write_text("x")  # EXPECT
    (Path("a.json") if flag else other).write_text("x")  # EXPECT


def renamed(other):
    Path("a.json").with_name("b.json").write_text("{}")
    Path("a.json").with_name(Path("a.json").name + ".lock").write_text("")
    Path("a.json").with_name("d/b.json").write_text("{}")  # EXPECT
    other.with_name("b.json").write_text("{}")  # EXPECT


class Writer(unittest.TestCase):
    RUNNER = "import sys\\nsys.exit(0)\\n"
    SHADOWED = "import sys\\nsys.exit(0)\\n"
    ASSIGNED = "import sys\\nsys.exit(0)\\n"
    SET = "import sys\\nsys.exit(0)\\n"

    def setUp(self):
        self.dir = Path("work")
        self.ASSIGNED = "x"

    def write(self, name):
        (self.dir / name).write_text("{}")

    def put(self, name):
        (self.dir / name).write_text("{}")  # EXPECT

    def test_writes(self):
        self.write("a.json")
        self.put("a.json")
        handle = self.put
        handle("b.json")

    def test_class_scripts(self):
        script = self.dir / "run.py"
        script.write_text(self.RUNNER)
        subprocess.run([sys.executable, str(script)])  # EXPECT (r36 F7: Writer, passed to setattr, reaches put)
        (self.dir / "s.py").write_text(self.SHADOWED)  # EXPECT
        (self.dir / "a.py").write_text(self.ASSIGNED)  # EXPECT
        (self.dir / "t.py").write_text(Writer.SET)  # EXPECT
        setattr(Writer, "SET", SCRIPT)  # EXPECT


class Sub(Writer):
    SHADOWED = "x"


def module_names():
    for p in PAIR:
        p.write_text("{}")  # EXPECT
'''


UNPACKING = '''
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path


class T(unittest.TestCase):
    def test_gpt_open_star(self):
        open(*[Path("probe.csv"), "w"]).close()  # EXPECT

    def test_gpt_open_double_star(self):
        open("probe.csv", **{"mode": "w"}).close()  # EXPECT

    def test_read_control(self):
        open("probe.json").close()
        open(Path("probe.json"), "r").close()

    def test_class(self):
        args = ("probe.txt", os.O_WRONLY | os.O_CREAT)
        os.close(os.open(*args))  # EXPECT
        Path("probe.txt").write_text(**{"data": "x"})  # EXPECT
        subprocess.run(*[[sys.executable, "-c", "pass"]])  # EXPECT
        shutil.copy(*("a.txt", "b.txt"))  # EXPECT
        Path("a.txt").replace(*["b.txt"])  # EXPECT
        os.replace(*("a.txt", "b.txt"))  # EXPECT

    def test_an_unpinned_wrapper(self):
        def wrapper(*a, **k):
            return len(*a, **k)  # EXPECT
        self.assertEqual(wrapper("ab"), 2)
        self.assertEqual(dict({"a": 1}, **{"b": 2}), {"a": 1, "b": 2})  # EXPECT
'''


LAUNCHES = '''
import os
import subprocess
import sys
import unittest


def helper(cmd):
    cmd.append("x")


class T(unittest.TestCase):
    def test_gpt_another_executable(self):
        subprocess.run(["python3", "-V"])  # EXPECT

    def test_gpt_r35_an_alias_of_a_runner(self):
        runner = subprocess.run  # EXPECT
        runner(["no-such-fixture-program"])

    def test_gpt_r35_an_alias_of_popen_or_call(self):
        start, wait = subprocess.Popen, subprocess.call  # EXPECT
        start(["no-such-fixture-program"])
        wait(["no-such-fixture-program"])

    def test_gpt_r35_a_runner_passed_on(self):
        helper(subprocess.run)  # EXPECT

    def test_gpt_r35_the_executable_keyword(self):
        subprocess.run([sys.executable, "-c", "pass"], executable="no-such-fixture-program")  # EXPECT
        subprocess.Popen([sys.executable, "-c", "pass"], executable="no-such-fixture-program")  # EXPECT
        subprocess.call([sys.executable, "-c", "pass"], executable="no-such-fixture-program")  # EXPECT

    def test_gpt_r36_a_positional_executable(self):
        subprocess.Popen([sys.executable, "-c", "pass"], -1, "no-such-fixture-program")  # EXPECT
        subprocess.run([sys.executable, "-c", "pass"], -1)  # EXPECT
        subprocess.call([sys.executable, "-c", "pass"], -1)  # EXPECT
        subprocess.run(args=[sys.executable, "-c", "pass"])  # EXPECT

    def test_r35_shell_and_an_unknown_keyword(self):
        subprocess.run([sys.executable, "-c", "pass"], shell=True)  # EXPECT
        subprocess.run([sys.executable, "-c", "pass"], preexec_fn=None)  # EXPECT

    def test_r35_the_accepted_keywords_control(self):
        subprocess.run([sys.executable, "-c", "pass"], capture_output=True, text=True, timeout=5, cwd=".", env={})
        subprocess.Popen([sys.executable, "-c", "pass"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_gpt_an_element_replaced(self):
        cmd = [sys.executable, "-c", "pass"]
        cmd[2] = "print(1)"  # EXPECT
        subprocess.run(cmd)

    def test_gpt_the_command_reassigned(self):
        cmd = [sys.executable, "-c", "pass"]  # EXPECT
        cmd = [sys.executable, "-c", "print(1)"]  # EXPECT
        subprocess.run(cmd)  # EXPECT

    def test_class_changes(self):
        a = [sys.executable, "-c", "pass"]
        a.append("x")  # EXPECT
        subprocess.run(a)
        b = [sys.executable, "-c", "pass"]  # EXPECT
        b += ["x"]
        subprocess.run(b)  # EXPECT
        c = [sys.executable, "-c", "pass"]
        del c[2]  # EXPECT
        subprocess.run(c)
        d = [sys.executable, "-c", "pass"]
        helper(d)  # EXPECT
        subprocess.run(d)

    def test_class_runners(self):
        os.system("true")  # EXPECT
        os.execv(sys.executable, [sys.executable, "-c", "pass"])  # EXPECT
        subprocess.check_output([sys.executable, "-c", "pass"])  # EXPECT
        e = sys.executable  # EXPECT
        subprocess.run([e, "-c", "pass"])  # EXPECT
        subprocess.run(" ".join([sys.executable, "-c", "pass"]))  # EXPECT
        unused = [sys.executable, "-c", "pass"]  # EXPECT

    def test_controls(self):
        subprocess.run([sys.executable, "-c", "pass"])
        f = [sys.executable, "-c", "pass"]
        subprocess.run(f)
        subprocess.run(f + ["--x"])
        g = [sys.executable, "-c", "pass"] if self else [sys.executable, "-c", "pass", "y"]
        subprocess.Popen(g).wait()
        for name, command in (("a", [sys.executable, "-c", "pass"]), ("b", [sys.executable, "-c", "pass"])):
            subprocess.call(command)
        subprocess.run(self.command(1))
        extra = ("--a", "--b")
        subprocess.run([sys.executable, "-c", "pass", *extra])

    def command(self, n):
        return [sys.executable, "-c", "pass", str(n)]
'''

LAUNCH_CONTEXTS = '''
import subprocess
import sys
import unittest
from unittest import mock


class Box:
    def supervise(self, cmd):
        return 0


class T(unittest.TestCase):
    def test_forwarded(self):
        def supervise(cmd, *a, **k):
            return subprocess.run(cmd)  # no-act: runs the code under test's own command
        with mock.patch.object(Box, "supervise", supervise):  # site fx/supervise act
            Box().supervise([sys.executable, "-c", "pass"])

    def test_not_installed(self):
        def run(cmd):
            return subprocess.run(cmd)  # EXPECT
        run([sys.executable, "-c", "pass"])  # EXPECT

    def test_installed_but_rebound(self):
        def supervise(cmd, *a, **k):
            cmd = [sys.executable, "-c", "print(1)"]  # EXPECT
            return subprocess.run(cmd)  # EXPECT
        with mock.patch.object(Box, "supervise", supervise):  # site fx/rebound act
            Box().supervise([sys.executable, "-c", "pass"])

    def test_r35_a_saved_supervisor_in_a_wrapper(self):  # #187's h7 shape: the original kept beside another name
        orig, pol = Box.supervise, None

        def wrapped(cmd, task_id):
            return orig(cmd, task_id)  # no-act: forwards the code under test's own command
        with mock.patch.object(Box, "supervise", wrapped):  # site fx/wrapped act
            Box().supervise([sys.executable, "-c", "pass"])

    def test_r35_a_saved_supervisor_given_another_command(self):
        orig, pol = Box.supervise, None

        def swapped(cmd, task_id):
            return orig(["python3", "-V"], task_id)  # EXPECT
        with mock.patch.object(Box, "supervise", swapped):  # site fx/swapped act
            Box().supervise([sys.executable, "-c", "pass"])

    def test_a_script_runs_its_arguments(self):
        subprocess.run([sys.executable, "-c", "import subprocess, sys; subprocess.call(sys.argv[1:])", sys.executable,
                        "-c", "pass"])
        subprocess.run([sys.executable, "-c", "import subprocess, sys; subprocess.call(sys.argv[1:])",  # EXPECT
                        "python3", "-V"])
'''


CREATING = '''
import os
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path


def move_aside():
    os.rename("data.txt", "child.py")  # EXPECT


class T(unittest.TestCase):
    def test_gpt_os_replace(self):
        Path("child.py").write_text("pass")
        Path("data.txt").write_text("print(1)")
        os.replace("data.txt", "child.py")  # EXPECT
        subprocess.run([sys.executable, "child.py"])

    def test_gpt_path_replace(self):
        Path("child.py").write_text("pass")
        Path("data.txt").write_text("print(1)")
        Path("data.txt").replace(Path("child.py"))  # EXPECT
        subprocess.run([sys.executable, "child.py"])

    def test_gpt_r35_path_replace_by_keyword(self):  # (CREATING imports datetime for the control below)
        Path("child.py").write_text("pass")
        Path("data.txt").write_text("print(1)")
        Path("data.txt").replace(target=Path("child.py"))  # EXPECT
        Path("data.txt").rename(target=Path("child.py"))  # EXPECT
        subprocess.run([sys.executable, "child.py"])

    def test_r35_other_replace_shapes(self):
        Path("data.txt").replace(*[Path("child.py")])  # EXPECT
        self.assertEqual("ab".replace("a", "b", 1), "bb")  # shapes pathlib's replace(target) cannot bind: no write
        self.assertEqual(b"ab".replace(b"a", b"b", 1), b"bb")
        self.assertIsNotNone(datetime.now(timezone.utc).replace(microsecond=0))

    def test_gpt_r35_a_copy_into_a_directory(self):
        shutil.copy(Path("payload.py"), Path("out"))  # EXPECT
        shutil.move(Path("payload.py"), Path("out"))  # EXPECT
        shutil.copy2(Path("data.txt"), Path("kept.json"))

    def test_gpt_a_nested_helper_renames(self):
        Path("child.py").write_text("pass")
        Path("data.txt").write_text("print(1)")
        move_aside()
        subprocess.run([sys.executable, "child.py"])

    def test_string_replace_control(self):
        self.assertEqual("a.txt".replace(".txt", ".json"), "a.json")
        Path("data.txt").write_text("x".replace("x", "y"))

    def test_class(self):
        shutil.copy("data.txt", "c.py")  # EXPECT
        shutil.copy2("data.txt", Path("d.py"))  # EXPECT
        os.link("data.txt", "e.py")  # EXPECT
        os.symlink("data.txt", "f.py")  # EXPECT
        Path("g.py").symlink_to("data.txt")  # EXPECT
        Path("h.py").hardlink_to("data.txt")  # EXPECT
        Path("i.py").touch()  # EXPECT
        shutil.move("data.txt", "j.py")  # EXPECT
        shutil.copy("data.txt", "k.fixture-unwritten")  # EXPECT: a suffix no host suite will write
        os.rename("data.txt", self.where())  # EXPECT
        shutil.copy("data.txt", "kept.json")

    def where(self):
        return "x.json"
'''


METHOD_CALLS = '''
import unittest
from pathlib import Path


class GPT(unittest.TestCase):
    def emit(self, path):
        path.write_text("fixture")  # EXPECT

    def test_it(self):
        self.emit(Path("known.txt"))
        GPT.emit(self, Path("unexpected.csv"))


class Stored(unittest.TestCase):
    def put(self, path):
        path.write_text("fixture")  # EXPECT

    def test_it(self):
        self.put(Path("known.txt"))
        f = self.put
        f(Path("unexpected.csv"))


class Base(unittest.TestCase):
    def keep(self, path):
        path.write_text("fixture")  # EXPECT


class Middle(Base):
    def keep(self, path):
        super().keep(Path("other.csv"))


class Leaf(Middle):
    def test_it(self):
        self.keep(Path("known.txt"))


class ByName(unittest.TestCase):
    def save(self, path):
        path.write_text("fixture")  # EXPECT

    def test_it(self):
        self.save(Path("known.txt"))
        getattr(self, "save")(Path("unexpected.csv"))


class ByType(unittest.TestCase):
    def store(self, path):
        path.write_text("fixture")  # EXPECT

    def test_it(self):
        self.store(Path("known.txt"))
        type(self).store(self, Path("unexpected.csv"))


class Made(unittest.TestCase):
    def dump(self, path):
        path.write_text("fixture")  # EXPECT

    def test_it(self):
        self.dump(Path("known.txt"))
        Made("test_it").dump(Path("unexpected.csv"))


class Control(unittest.TestCase):
    def record(self, path):
        path.write_text("fixture")

    def test_it(self):
        self.record(Path("known.txt"))
        self.record(Path("other.json"))


class Another(unittest.TestCase):
    def send(self, path):
        path.write_text("fixture")  # EXPECT

    def test_gpt_r35_another_receiver(self):
        self.send(Path("known.txt"))
        other = self
        other.send(Path("unexpected.csv"))


class Described(unittest.TestCase):
    @property
    def other(self):
        return self

    def put_it(self, path):
        path.write_text("fixture")  # EXPECT

    def test_gpt_r36_a_property_returning_self(self):
        self.put_it(Path("known.txt"))
        self.other.put_it(Path("different.csv"))


class Skipped(unittest.TestCase):
    @unittest.skipIf(False, "never skipped")
    def emit_skipped(self, path):
        path.write_text("fixture")

    def test_r35_a_skip_decorator_control(self):
        self.emit_skipped(Path("known.txt"))


class Decorated(unittest.TestCase):
    @staticmethod
    def put_static(name, path):
        path.write_text("fixture")  # EXPECT

    def test_r35_a_static_method(self):
        self.put_static(Path("known.txt"), Path("unexpected.csv"))
'''


RECEIVERS = '''
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


class C:
    SCRIPT = "pass"


class D:
    KEPT = "pass"


class E:
    STATIC = "pass"

    @staticmethod
    def emit(self):
        Path("child.py").write_text(self.STATIC)  # EXPECT

    @classmethod
    def emit_class(self):
        Path("child.py").write_text(self.STATIC)  # EXPECT

    def emit_rebound(self):
        try:
            raise ValueError
        except ValueError as self:
            Path("child.py").write_text(self.STATIC)  # EXPECT

    def emit_kept(self):
        Path("child.py").write_text(self.STATIC)

    @unittest.skipIf(False, "never skipped")
    def emit_skipped(self):
        Path("child.py").write_text(self.STATIC)


class G:
    SHOWN = "pass"

    def emit_shown(self):
        Path("child.py").write_text(self.SHOWN)  # EXPECT


class H(unittest.TestCase):
    KEPT_H = "pass"

    def emit_h(self):
        Path("child.py").write_text(self.KEPT_H)

    def test_r36_self_calls_only_control(self):
        self.emit_h()


class K:
    KS = "pass"

    def emit_k(self):
        Path("child.py").write_text(self.KS)  # EXPECT


class L:
    LS = "pass"

    def emit_l(self):
        Path("child.py").write_text(self.LS)


def through_a_parameter(C):
    Path("p.py").write_text(C.SCRIPT)  # EXPECT


class T(unittest.TestCase):
    CHILD = "pass"

    def test_gpt_a_local_shadows_the_class(self):
        C = SimpleNamespace(SCRIPT="print(1)")
        Path("child.py").write_text(C.SCRIPT)  # EXPECT
        subprocess.run([sys.executable, "child.py"])

    def test_self_rebound(self):
        self = SimpleNamespace(CHILD="print(1)")
        Path("child.py").write_text(self.CHILD)  # EXPECT

    def test_a_nested_function_with_its_own_self(self):
        def write(self):
            Path("child.py").write_text(self.CHILD)  # EXPECT
        write(SimpleNamespace(CHILD="print(1)"))

    def test_controls(self):
        Path("child.py").write_text(self.CHILD)
        Path("d.py").write_text(D.KEPT)
        subprocess.run([sys.executable, "child.py"])

    def test_gpt_r35_a_static_method(self):
        E.emit(SimpleNamespace(STATIC="print(1)"))
        E.emit_class()
        E().emit_rebound()
        E().emit_kept()
        E().emit_skipped()

    def test_gpt_r36_an_unbound_call_given_another_object(self):
        G.emit_shown(SimpleNamespace(SHOWN="print(2)"))

    def test_r36_an_instance_made_elsewhere(self):  # only <Class>().<method>() inline is the class's own instance
        k = K()
        k.emit_k()
        L().emit_l()


class U(T):
    def test_a_subclass_control(self):
        Path("child.py").write_text(self.CHILD)
'''


PROPAGATED = '''
import subprocess
import sys
import unittest
from pathlib import Path


def truncate(p):
    open(p, "w").close()  # EXPECT


class T(unittest.TestCase):
    CHILD = "import sys\\nsys.exit(0)\\n"

    def test_gpt_the_marker_truncates_the_carrier(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        marker = [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close()"]  # EXPECT
        subprocess.run(marker + [str(child)])
        subprocess.run([sys.executable, str(child)])

    def test_a_helper_writes_unnamed(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        self.helper()
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def helper(self):
        truncate(self.target)

    def test_a_script_writes_unnamed(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        subprocess.run([sys.executable, "-c",
                        "import sys; open(sys.argv[1] + sys.argv[2], 'w').close()", "a", "b"])  # EXPECT
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_control(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        Path("data.json").write_text("{}")
        subprocess.run([sys.executable, str(child)])
'''

PINNED_PROPAGATED = """
import subprocess
import sys
import unittest
from pathlib import Path


class Recorder:
    def __init__(self, test):
        self.test = test

    def __call__(self):
        self.test.record()


RECORDER = Recorder(None)


class T(unittest.TestCase):
    CHILD = "import sys\\nsys.exit(0)\\n"

    def record(self):
        with open(self.log, "a", encoding="utf-8") as f:  # no-act: a pinned line, reused in a helper
            f.write("x")

    def test_a_helper_writes_unnamed(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        self.record()
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_gpt_r36_a_callable_instance(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        Recorder(self)()
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_r36_an_instance_kept_in_a_module_name(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        RECORDER()
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_r36_an_instance_entered(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        with Entered(self):
            pass
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_gpt_r35_the_class_receiver(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        T.record(self)
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_a_script_writes_unnamed(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        subprocess.run([sys.executable, "-c", '''from pathlib import Path
for f in [Path(p) for p in sys.argv[1:]]:
    f.write_text(text)  # no-act: a pinned line, reused in a script
'''])
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_r38_a_name_its_function_binds(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        Log()([1])
        subprocess.run([sys.executable, str(child)])

    def test_r38_a_comprehension_target_is_no_module_name(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        reads_n()
        subprocess.run([sys.executable, str(child)])

    def test_r38_a_module_name_a_function_reads(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        reads_kept()
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_r38_a_class_named_in_annotations_only(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        annotated(None)
        subprocess.run([sys.executable, str(child)])  # EAGER-EXPECT (Holder | None, list[Holder]: evaluated: F8)

    def test_r39_a_class_subscribed_in_an_annotation(self):
        child = Path("child.py")
        child.write_text(self.CHILD)

        def inner(x: Indexed[int]) -> None:
            return None
        inner(None)
        subprocess.run([sys.executable, str(child)])  # EAGER-EXPECT (Indexed.__class_getitem__ runs: F8)

    def test_r39_a_class_named_bare_in_an_annotation(self):
        child = Path("child.py")
        child.write_text(self.CHILD)

        def inner(x: Indexed) -> None:
            return None
        inner(None)
        subprocess.run([sys.executable, str(child)])

    def test_r38_an_annotation_that_calls(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        computed(None)
        subprocess.run([sys.executable, str(child)])  # EXPECT

    def test_control(self):
        child = Path("child.py")
        child.write_text(self.CHILD)
        subprocess.run([sys.executable, str(child)])


def annotated(server: Holder, *rest: Holder | None, **kw: list[Holder]) -> Holder:
    kept: Holder = server
    return kept


def kind_of():
    return Holder()


def computed(server: kind_of()) -> None:  # EXPECT (a Call in an annotation: refused; reach follows it)
    return None


class Log:  # #187's ServerLog shape: n is this function's own; Python never reads the module's comprehension's n
    def __call__(self, items):
        for n in items:
            mine = [r for r in items if r == n]
        return mine


class Holder:  # reaches the pinned unnamed write
    def holder_write(self):
        self.test.record()


class Indexed:  # Indexed[int] calls __class_getitem__ where it is evaluated (GPT on c53d5cc, F8)
    def __class_getitem__(cls, item):  # EXPECT (a dunder no host suite defines: refused on its own)
        RECORDER()
        return cls


def reads_n():
    return [n]  # no module binding: the reshuffle's n is its comprehension's own


KEPT = Holder()


def reads_kept():
    return KEPT  # a module name: what its value refers to (Holder's methods)


for _cls in (Holder,):  # the host suites' reshuffle: a comprehension over vars(<class>) at module level
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        pass


class Entered(Recorder):  # a context manager: entering and leaving it runs __enter__ and __exit__
    def __enter__(self):  # EXPECT (a dunder no host suite defines: refused on its own, GPT on de1295d, F4)
        return self

    def __exit__(self, *exc):  # EXPECT
        self()
"""

BORROWED_PIN = '''
import unittest


class T(unittest.TestCase):
    def record(self):
        with open(self.log, "a", encoding="utf-8") as f:  # no-act: a host pin's text, borrowed  # EXPECT
            f.write("x")
'''


FORWARDING = '''
import builtins
import os
import unittest
from pathlib import Path
from unittest import mock


class T(unittest.TestCase):
    def test_installed(self):
        real = builtins.__import__

        def importer(name, globals_=None, locals_=None, fromlist=(), level=0):
            return real(name, globals_, locals_, fromlist, level)
        with mock.patch.object(builtins, "__import__", importer):  # site fx/import act
            pass

    def test_gpt_r35_installed_then_called_directly(self):
        real = builtins.__import__

        def direct(name, globals_=None, locals_=None, fromlist=(), level=0):
            return real(name, globals_, locals_, fromlist, level)  # EXPECT
        with mock.patch.object(builtins, "__import__", direct):  # site fx/direct act
            pass
        direct(self.module)

    def test_gpt_r35_a_forwarded_list_changed_in_place(self):
        real = builtins.__import__

        def appending(name, globals_=None, locals_=None, fromlist=(), level=0):
            fromlist.append("x")
            return real(name, globals_, locals_, fromlist, level)  # EXPECT
        with mock.patch.object(builtins, "__import__", appending):  # site fx/appending act
            pass

    def test_gpt_r36_an_alias_of_a_forwarded_list_changed(self):
        real = builtins.__import__

        def aliasing(name, globals_=None, locals_=None, fromlist=(), level=0):
            items = fromlist
            items.append("extra")
            return real(name, globals_, locals_, fromlist, level)  # EXPECT
        with mock.patch.object(builtins, "__import__", aliasing):  # site fx/aliasing act
            pass

    def test_r36_an_unchanged_alias_is_still_no_recognized_wrapper(self):
        real = builtins.__import__

        def kept(name, globals_=None, locals_=None, fromlist=(), level=0):
            items = fromlist
            return real(name, globals_, locals_, fromlist, level)  # EXPECT
        with mock.patch.object(builtins, "__import__", kept):  # site fx/kept act
            pass

    def test_r36_a_guard_then_the_forwarding_control(self):  # q15's shape
        real = builtins.__import__

        def guarded(name, globals_=None, locals_=None, fromlist=(), level=0):
            """A guard, then the forwarding."""
            if name == "fx_never" and (globals_ or {}).get("__name__") == "fx":
                raise ImportError("No module named 'fx_never'")  # no-act: never raised here
            return real(name, globals_, locals_, fromlist, level)
        with mock.patch.object(builtins, "__import__", guarded):  # site fx/guarded act
            pass

    def test_r36_a_supervisor_substitution_control(self):  # #187's h7 shape: not an import replacement, out of F8
        orig = os.path.realpath

        def supervise(path):
            try:
                Path("policy.json").write_text("{}")  # no-act: the substitution's own setup
                return orig(path)
            finally:
                Path("policy.json").unlink(missing_ok=True)  # no-act: its restore
        with mock.patch.object(os.path, "realpath", supervise):  # site fx/supervise act
            pass

    def test_gpt_the_same_name_elsewhere(self):
        real = builtins.__import__

        def importer(name, globals_=None, locals_=None, fromlist=(), level=0):
            return real(name, globals_, locals_, fromlist, level)  # EXPECT
        importer(self.module)

    def test_rebound(self):
        real = builtins.__import__

        def rebinding(name, globals_=None, locals_=None, fromlist=(), level=0):
            name = "subprocess"
            return real(name, globals_, locals_, fromlist, level)  # EXPECT
        with mock.patch.object(builtins, "__import__", rebinding):  # site fx/rebound act
            pass

    def test_a_changed_argument(self):
        real = builtins.__import__

        def changed(name, globals_=None, locals_=None, fromlist=(), level=0):
            return real(name + "x", globals_, locals_, fromlist, level)  # EXPECT
        with mock.patch.object(builtins, "__import__", changed):  # site fx/changed act
            pass
'''


# Every judge that reads a value, as the tool's table names its members: the call ("{f}" the callee, "{v}" the
# value), a watched and an unrelated target, and whether the value is a path (GPT on cc3d645, F1).
JUDGED = {
    "import": ('{f}({v})', ["unittest.mock", "http.server"], False),  # http.server: a host's (de1295d, F5)
    "pkgutil.resolve_name": ('{f}({v})', ["unittest.mock:patch", "json:loads"], False),
    "file-loader": ('{f}("m", {v})', ["/usr/lib/python3/unittest/mock.py", "/usr/lib/python3/json/decoder.py"], True),
    "getattr": ('{f}(Holder, {v})', ["__setattr__", "__dict__", "now"], False),
    "namespace-key": ('vars(Holder)[{v}]', ["setattr", "now"], False),
    "namespace-get": ('vars(Holder).get({v})', ["setattr", "now"], False),
}


# GPT's reproducers on 660c1df (F1-F7), each run for real in the traced run: the runtime cross-check must flag each
# from what ran, whatever the static rules made of it, and pass each control. A line marked "# RUNTIME" is where a
# reproducer's effect stands; "# CHILD" marks a reproducer whose child runs code no judged script is.
RUNTIME = '''
import builtins
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

real_import = builtins.__import__


def forward(name, *a, **k):
    return real_import(name, *a, **k)  # RUNTIME F7


class F1(unittest.TestCase):
    def test_starred_open(self):
        with tempfile.TemporaryDirectory() as td:
            open(*[Path(td) / "probe.csv", "w"]).close()  # RUNTIME F1

    def test_keyword_unpacked_open(self):
        with tempfile.TemporaryDirectory() as td:
            open(Path(td) / "probe.csv", **{"mode": "w"}).close()  # RUNTIME F1

    def test_control_named_open(self):
        with tempfile.TemporaryDirectory() as td:
            open(Path(td) / "probe.json", "w").close()


class F2(unittest.TestCase):
    def test_another_executable(self):
        subprocess.run(["python3", "-V"], capture_output=True)  # RUNTIME F2

    def test_a_replaced_element(self):
        cmd = [sys.executable, "-c", "pass"]
        cmd[2] = "print(1)"
        subprocess.run(cmd, capture_output=True)  # RUNTIME F2 CHILD print(1)

    def test_control_launch(self):
        subprocess.run([sys.executable, "-c", "pass"], capture_output=True)


class F3(unittest.TestCase):
    def test_a_replaced_carrier(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "child.py").write_text("pass")
            (Path(td) / "data.txt").write_text("print(1)")
            os.replace(Path(td) / "data.txt", Path(td) / "child.py")  # RUNTIME F3
            subprocess.run([sys.executable, str(Path(td) / "child.py")], capture_output=True)  # CHILD print(1)

    def test_control_carrier(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "child.py").write_text("pass")
            subprocess.run([sys.executable, str(Path(td) / "child.py")], capture_output=True)


class F4(unittest.TestCase):
    def emit(self, path):
        path.write_text("fixture")  # RUNTIME F4

    def test_a_direct_class_call(self):
        with tempfile.TemporaryDirectory() as td:
            self.emit(Path(td) / "known.txt")
            F4.emit(self, Path(td) / "unexpected.csv")


class F4Control(unittest.TestCase):
    def emit_known(self, path):
        path.write_text("fixture")

    def test_self_calls_only(self):
        with tempfile.TemporaryDirectory() as td:
            self.emit_known(Path(td) / "known.txt")


class F6(unittest.TestCase):
    def test_a_marker_truncating_a_carrier(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "child.py").write_text("pass")
            marker = Path(td) / "child.py"
            cmd = [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close()", str(marker)]  # RUNTIME F6
            subprocess.run(cmd)
            subprocess.run([sys.executable, str(Path(td) / "child.py")], capture_output=True)  # CHILD (empty)

    def test_control_marker(self):
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / "ran.txt"
            cmd = [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close()", str(marker)]
            subprocess.run(cmd)


class F7(unittest.TestCase):
    def test_a_forwarded_dynamic_import(self):
        forward("tools.fx_helpers.mod")

    def test_control_import(self):
        real_import("tracemalloc")


class R36F5(unittest.TestCase):  # GPT on eeed58f, F5: a standard function importing a repository module
    def test_a_standard_call_importing_a_repository_module(self):
        import pickle  # no host suite's import (refused, and flagged at run time either way): here for its _loads
        pickle._loads(b"ctools.fx_helpers.lazy\\nX\\n.")  # RUNTIME R36F5


class R36F10(unittest.TestCase):  # GPT on eeed58f, F10: a truncation changes what a file holds
    def test_a_truncation(self):
        with tempfile.TemporaryDirectory() as td:
            open(Path(td) / "probe.json", "w").close()
            os.truncate(Path(td) / "probe.json", 8)  # RUNTIME TRUNCATION


class R36F1(unittest.TestCase):  # GPT on eeed58f, F1: the program that ran is not the command's
    def test_a_positional_executable(self):
        subprocess.Popen([sys.executable, "-c", "pass"], -1, "/bin/true").wait()  # RUNTIME R36F1


class R37F6(unittest.TestCase):  # GPT on f8771df, F6: a start that fails, as judged, is no broken record
    def test_control_a_start_that_fails(self):
        with self.assertRaises(FileNotFoundError):
            subprocess.run(["holdshort-no-such-command-xyz"])  # RUNTIME R37F6
'''

# F5 alone: its reproducer rebinds the class name C, which the inventory's method-parameter form (F4) rightly refuses
# for every method of the file.
RUNTIME_RECEIVER = '''
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


class C:
    SCRIPT = "import sys"


class D:
    KEPT = "import sys"


class F5(unittest.TestCase):
    def test_a_shadowed_receiver(self):
        C = SimpleNamespace(SCRIPT="print(1)")
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "child.py").write_text(C.SCRIPT)  # RUNTIME F5
            subprocess.run([sys.executable, str(Path(td) / "child.py")], capture_output=True)  # CHILD print(1)

    def test_control_receiver(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "child.py").write_text(D.KEPT)
            subprocess.run([sys.executable, str(Path(td) / "child.py")], capture_output=True)
'''

# An event the hook neither judges nor pins (a change of directory), from a test's own frame, fails closed; so does a
# Python child given an environment without the trace's site directory: its effects would go unseen.
UNKNOWN_EVENTS = '''
import os
import subprocess
import sys
import unittest


class T(unittest.TestCase):
    def test_a_change_of_directory(self):
        os.chdir(os.getcwd())

    def test_a_child_without_the_hook(self):
        subprocess.run([sys.executable, "-c", "pass"], env={})

    def test_gpt_r36_a_child_keeping_the_path_but_not_the_hook(self):
        subprocess.run([sys.executable, "-c", "pass"], env=dict(os.environ, HOLDSHORT_ACT_TRACE=""))

    def test_control_child(self):
        subprocess.run([sys.executable, "-c", "pass"])
'''


def judge_matrix(table) -> str:
    """A fixture driving every judge with each form of value: a literal, a module constant, "+", an f-string,
    os.path.join and a pathlib path (paths only) and a plain parameter every call passes positionally (accepted
    forms); and a local, a parameter of a helper that escapes, a positional-only parameter with a default called by
    keyword, a default naming a constant the helper shadows, a default, and a keyword call (refused: GPT on 0383ee1,
    F1); each with a watched and an unrelated target; through the direct call, a name imported under another name,
    and each followed alias. Lines marked EXPECT must be problems, and no others: a watched target is one, an
    unrelated one is not, a refused form always is."""
    head = ["import builtins", "import importlib.machinery  # EXPECT", "import importlib.util", "import os",
            "import pkgutil  # EXPECT", "import unittest", "from pathlib import Path", "", "",  # no host's imports
            "class Holder:", "    now = 1", ""]
    body = ["", "class T(unittest.TestCase):"]
    rows = []
    for kind in ("import", "file-loader", "getattr"):
        spec = table[kind]
        for member in sorted(spec["members"]):
            judge = JUDGED["pkgutil.resolve_name" if member == "pkgutil.resolve_name" else kind]
            forms = ["direct"] + (["imported", "alias"] if spec["alias"] == "follow" else [])
            rows += [(member, form, judge) for form in forms]
    rows += [(None, "direct", JUDGED["namespace-key"]), (None, "direct", JUDGED["namespace-get"])]
    n = 0
    for member, form, (call, targets, is_path) in rows:
        prefix, _, last = (member or "").rpartition(".")
        for t, target in enumerate(targets):
            watched = t < len(targets) - 1
            values = ["literal", "local", "constant", "concat", "fstring"] + (["join", "pathlib"] if is_path else [])
            refused = ["local", "escaped", "posonly", "shadowed", "default", "keyword",
                       "concat", "fstring", "join"]  # no longer accepted forms: no host suite uses them
            for value in values + ["param", "escaped", "posonly", "shadowed", "default", "keyword"]:
                n += 1
                callee = member
                if form == "imported":
                    head.append(f"from {prefix or 'builtins'} import {last} as imported_{n}  # EXPECT")
                    callee = f"imported_{n}"
                elif form == "alias":
                    head.append(f"alias_{n} = {member}")
                    callee = f"alias_{n}"
                k = len(target) // 2
                expr = {"literal": repr(target), "local": "v", "constant": f"C_{n}", "posonly": "p", "shadowed": "p",
                        "default": "p", "keyword": "p",
                        "concat": f"{target[:k]!r} + {target[k:]!r}", "fstring": f'f"{{A_{n}}}{{B_{n}}}"',
                        "join": f"os.path.join({os.path.dirname(target)!r}, {os.path.basename(target)!r})",
                        "pathlib": f"str(Path({os.path.dirname(target)!r}) / {os.path.basename(target)!r})",
                        "param": "p", "escaped": "p"}[value]
                line = call.replace("{f}", callee or "").replace("{v}", expr)
                mark = "  # EXPECT" if watched or value in refused or member is None else ""  # vars(x) by key
                # is never resolved (GPT on b0804b5, F3)
                if value == "constant":
                    head.append(f"C_{n} = {target!r}")
                if value == "fstring":
                    head += [f"A_{n} = {target[:k]!r}", f"B_{n} = {target[k:]!r}"]
                if value in ("param", "escaped", "posonly", "shadowed", "default", "keyword"):
                    signature = {"posonly": f"p={targets[0]!r}, /, **kwargs", "shadowed": f"p=S_{n}",
                                 "default": f"p={target!r}"}.get(value, "p")
                    call_args = {"posonly": f"p={target!r}", "shadowed": "", "default": "",
                                 "keyword": f"p={target!r}"}.get(value, repr(target))
                    if value == "shadowed":
                        head.append(f"S_{n} = {targets[0]!r}")
                    head += ["", "", f"def helper_{n}({signature}):"]
                    if value == "shadowed":
                        head.append(f"    S_{n} = {target!r}")
                    head += [f"    return {line}{mark}", ""]
                    if value == "escaped":
                        head.append(f"ESCAPED_{n} = [helper_{n}]")
                    body += [f"    def test_{n}(self):  # {member or 'vars'} {form} {value} {target}",
                             f"        self.assertTrue(helper_{n}({call_args}))", ""]
                    continue
                body += [f"    def test_{n}(self):  # {member or 'vars'} {form} {value} {target}"]
                if value == "local":
                    body.append(f"        v = {target!r}")
                body += [f"        found = {line}{mark}", "        self.assertTrue(found)", ""]
    return "\n".join(token_marked(head + body)) + "\n"


class Tree:
    def __init__(self, suites: dict[str, str]):
        self.dir = Path(tempfile.mkdtemp(prefix="fault-mutants-fixture-"))
        (self.dir / "tools").mkdir()
        (self.dir / "tools" / "__init__.py").write_text("", encoding="utf-8")
        shutil.copy2(TOOL, self.dir / "tools" / "fault_mutants.py")
        self.files = []
        for name, text in suites.items():
            path = self.dir / "tools" / name
            for d in list(path.relative_to(self.dir / "tools").parents)[:-1]:  # a helper's package
                (self.dir / "tools" / d).mkdir(exist_ok=True)
                (self.dir / "tools" / d / "__init__.py").touch()
            path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
            if "/" not in name:  # a test module; one in a package is a helper
                self.files.append(f"tools/{name}")

    def run(self, *args: str, timeout: int = FIXTURE_RUN_TIMEOUT) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "PYTHONPATH")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run([sys.executable, str(self.dir / "tools" / "fault_mutants.py"), "--files", *self.files,
                               *args], cwd=self.dir, env=env, capture_output=True, text=True, timeout=timeout)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def at(text: str, needle: str, nth: int = 0) -> int:
    """The line number, in the fixture as written to its tree, of the nth line holding needle."""
    hits = [n for n, line in enumerate(textwrap.dedent(text).lstrip().split("\n"), 1) if needle in line]
    return hits[nth]


def tagged(value):
    """The tool's documented canonical form, for the values these fixtures use (built here, not borrowed)."""
    if value is None:
        return ["none"]
    if type(value) is str:
        return ["str", value]
    if type(value) is int:
        return ["int", str(value)]
    if type(value) is dict:  # its items in insertion order (GPT on 0383ee1, F4)
        return ["dict", [[tagged(k), tagged(v)] for k, v in value.items()]]
    raise AssertionError(f"no fixture uses {value!r}")


ABSENT_MSG = object()  # a subTest given no message


def lvl(sites, msg=ABSENT_MSG, **params) -> str:
    """One level of a case key as the tool documents it: " @" and the JSON object of the call chain ([[path, line],
    ...]), the raw message (no "msg" member when none is given) and the params ([[key, value], ...] in key order),
    with ASCII escapes, sorted keys and no spaces."""
    level = {"at": [list(x) for x in sites], "params": tagged(dict(params))}
    if msg is not ABSENT_MSG:
        level["msg"] = tagged(msg)
    return " @" + json.dumps(level, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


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


# An injected fault that is itself a script, as MALFORMED's helper edits are: the act's removal takes the script with
# it, inside the act's own lines. The mutant is judged, not refused for a script gone (the coordinator on de1295d).
SCRIPTED_FAULT = '''
import unittest


class T(unittest.TestCase):
    def test_fault(self):
        edits = {"broken": lambda t: t + "\\nimport json\\n"}  # act fx/broken replace -> edits = {"broken": str}
        self.assertIn("import json", edits["broken"]("x = 1\\n"))
'''


# A table iterated without subTest rows (GPT on eeed58f, F9): its iterations are one case; a helper's loop runs
# inside the row calling it.
UNROWED_LOOP = '''
import unittest


class T(unittest.TestCase):
    def test_rows(self):
        for fault in (True, False):
            got = []
            if fault:
                got.append(1)  # act fx/loop write -> pass
            self.assertEqual(len(got), 1 if fault else 0)

    def test_control_rows(self):
        for fault in (True, False):
            with self.subTest(fault=fault):
                got = []
                if fault:
                    got.append(1)  # act fx/rowed write -> pass
                self.assertEqual(len(got), 1 if fault else 0)

    def test_control_a_helper_looping_inside_a_row(self):
        def each(items):
            for x in items:
                x.append(1)  # act fx/helper write -> pass
        with self.subTest("one"):
            each([[]])
'''


UNCOVERED_ROW = '''
import unittest


class T(unittest.TestCase):
    def test_rows(self):
        for label, fault in {"faulted": True, "bypassed": False}.items():
            with self.subTest(label=label):
                got = []
                if fault:
                    got.append(1)  # act fx/row write -> pass
                self.assertEqual(len(got), 1 if fault else 0)
'''


ANNOTATION_READERS = '''from __future__ import annotations

import inspect  # EXPECT
import typing  # EXPECT
import annotationlib  # EXPECT
import unittest


def helper(x: int) -> int:
    return x


class T(unittest.TestCase):
    def test_reads(self):
        typing.get_type_hints(helper)  # EXPECT
        inspect.get_annotations(helper)  # EXPECT
        annotationlib.get_annotations(helper)  # (its import is refused)
        self.assertTrue(helper.__annotations__)  # EXPECT
        self.assertTrue(getattr(helper, "__annotations__"))  # EXPECT
        self.assertTrue(vars(helper)["__annotations__"])  # EXPECT
        self.assertTrue(__import__("typing").get_type_hints(helper))  # EXPECT
'''


def problem_lines(p) -> list[int]:
    """The lines of the PROBLEM rows an inventory or a --dev proof printed."""
    return sorted(int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM "))


def unpacking_lines(tree, name) -> list[int]:
    """The lines of a fixture's calls with unpacked keyword arguments to subTest (GPT on 660c1df, F1)."""
    text = (tree.dir / "tools" / name).read_text(encoding="utf-8")
    return [n for n, line in enumerate(text.split("\n"), 1) if "subTest(**" in line]


class CaseKeys(unittest.TestCase):
    """GPT on 62999b9, F4: results keyed by method name and subtest description let one case's failure stand for
    another's red. GPT on eb84b1a, F3: an invocation number is not the same case in the baseline and the mutant. GPT
    on ccac7d5, F2: a shared helper's own line is not the row either. GPT on 4298e71, F2: nor is a child row without
    its parent. GPT on b484f44, F2: nor is unittest's display text, which two rows' params can share. A case is the
    full unittest id, or its parent's key (the test's, or the enclosing subtest's) with one level of structured JSON:
    the subtest's call chain from the test method (each site a path relative to the tree and a line), its raw message
    and its params, each value in a type-tagged canonical form; a value with none is an error."""

    def test_the_harness_keys_each_case_by_its_full_id_and_call_site(self):
        tree = Tree({"fx_suite.py": SAME_NAMES})
        self.addCleanup(tree.close)
        out = tree.dir / "h.json"
        trace = tree.dir / "trace"
        (trace / "site").mkdir(parents=True)
        p = tree.run("--harness", str(out), "--trace-dir", str(trace))
        self.assertEqual(p.returncode, 0, p.stderr)
        doc = json.loads(out.read_text(encoding="utf-8"))
        m, f = "tools.fx_suite", "tools/fx_suite.py"
        x = [lvl([(f, at(SAME_NAMES, 'subTest("x")', k))], "x") for k in range(2)]
        y = [lvl([(f, at(SAME_NAMES, 'subTest("y")', k))], "y") for k in range(2)]
        self.assertEqual(doc["results"], {
            f"{m}.A.test_one{x[0]}": {"outcome": "pass"}, f"{m}.A.test_one": {"outcome": "pass"},
            f"{m}.B.test_one{x[1]}": {"outcome": "pass"}, f"{m}.B.test_one": {"outcome": "pass"},
            f"{m}.C.test_two{y[0]}": {"outcome": "pass"}, f"{m}.C.test_two{y[1]}": {"outcome": "pass"},
            f"{m}.C.test_two": {"outcome": "pass"}})
        self.assertEqual({k: v for k, v in doc["hits"].items() if v},
                         {f"{m}.A.test_one{x[0]}": ["fx/flag"], f"{m}.C.test_two{y[0]}": ["fx/twice"]})

    def test_a_case_that_passes_without_its_act_is_green_whatever_another_case_of_its_name_does(self):
        tree = Tree({"fx_suite.py": SAME_NAMES})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        got = rows(p.stdout)
        m, f = "tools.fx_suite", "tools/fx_suite.py"
        x, y = lvl([(f, at(SAME_NAMES, 'subTest("x")'))], "x"), lvl([(f, at(SAME_NAMES, 'subTest("y")'))], "y")
        self.assertEqual(got.get("fx/flag"), ("GREEN", {f"{m}.A.test_one{x}": "GREEN"}), p.stdout + p.stderr)
        self.assertEqual(got.get("fx/twice"), ("GREEN", {f"{m}.C.test_two{y}": "GREEN"}), p.stdout + p.stderr)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_baseline_case_the_mutant_never_ran_is_missing_never_red(self):
        tree = Tree({"fx_conditional.py": CONDITIONAL})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        got = rows(p.stdout)
        m, f = "tools.fx_conditional.T.test_one", "tools/fx_conditional.py"
        first, second = (m + lvl([(f, at(CONDITIONAL, 'subTest("x")', k))], "x") for k in range(2))
        expected = {first: "RED", second: "HARNESS"}
        self.assertEqual(got.get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{second}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_row_a_shared_helper_opens_is_keyed_by_where_the_test_called_it(self):
        tree = Tree({"fx_shared.py": SHARED_HELPER})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        m, f = "tools.fx_shared.T.test_one", "tools/fx_shared.py"
        inner = at(SHARED_HELPER, 'subTest("x")')
        first = m + lvl([(f, at(SHARED_HELPER, 'self.row(arm)')), (f, inner)], "x")
        second = m + lvl([(f, at(SHARED_HELPER, 'self.row(lambda')), (f, inner)], "x")
        got = rows(p.stdout)
        self.assertEqual(got.get("fx/flag"), ("HARNESS", {m: "RED", first: "HARNESS"}), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{first}\tcase missing", p.stdout)
        self.assertNotIn(second, got.get("fx/flag", ("", {}))[1])
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_fault_that_is_itself_a_script_is_removed_with_its_act(self):
        """A removal may take a script inside the act's own lines with it (an injected fault that is a script): the
        mutant runs and is red; every script outside the act's lines must stay, and every script must compile."""
        tree = Tree({"fx_scripted_fault.py": SCRIPTED_FAULT})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        self.assertEqual(rows(p.stdout).get("fx/broken", ("?",))[0], "RED", p.stdout + p.stderr)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_a_row_that_executes_no_act_beside_one_that_does_fails_the_proof(self):
        """The coordinator on de1295d, Q2: in a test where one subTest case executes an act, a case that executes
        none is a fault-table entry that bypasses its act, unless CONTROL_CASES pins it as a control row."""
        tree = Tree({"fx_uncovered_row.py": UNCOVERED_ROW})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        self.assertEqual(rows(p.stdout).get("fx/row", ("?",))[0], "RED", p.stdout + p.stderr)
        uncovered = [line for line in p.stdout.splitlines() if line.startswith("UNCOVERED\t")]
        self.assertEqual(len(uncovered), 1, p.stdout)
        self.assertIn("tools.fx_uncovered_row.T.test_rows @", uncovered[0])
        self.assertIn('["str","bypassed"]', uncovered[0])  # the bypassing row, not the faulted one
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)

    def test_a_control_row_is_pinned_and_a_stale_pin_is_an_error(self):
        FM = load_tool()
        lv = FM.case_level([("tools/x.py", 3)], FM.ABSENT, {"label": "bypassed"})
        lv2 = FM.case_level([("tools/x.py", 3)], FM.ABSENT, {"label": "faulted"})
        results = {"m.T.t": {"outcome": "pass"}, "m.T.t" + lv: {"outcome": "pass"}, "m.T.t" + lv2: {"outcome": "pass"}}
        hits = {"m.T.t" + lv2: ["fx/row"]}
        self.assertEqual(len(FM.uncovered_cases(results, hits, {})), 1)
        pin = ("m.T.t", FM.case_label("m.T.t" + lv))
        self.assertNotIn("tools/x.py", pin[1])  # pinned by message and params, never by line
        self.assertEqual(FM.uncovered_cases(results, hits, {pin: "a control row"}), [])
        also = ("m.T.t", FM.case_label("m.T.t" + lv2))  # it ran an act: a fault table's control, not stale (F8)
        self.assertEqual(FM.uncovered_cases(results, hits, {pin: "a control row", also: "x"}), [])
        stale = ("m.T.t", '{"params":["dict",[]]}')  # names no case at all
        self.assertEqual(len(FM.uncovered_cases(results, hits, {pin: "a control row", stale: "x"})), 1)
        self.assertEqual(FM.uncovered_cases(results, hits, {pin: "a control row", ("n.T.u", "{}"): "x"}, {"m.T.t"}),
                         [])  # a pin for a test not traced is not judged
        self.assertEqual(FM.uncovered_cases(results, {}, {pin: "a control row"}), [])  # no act anywhere: still a case
        self.assertEqual(FM.uncovered_cases(results, {}, {}), [])  # a test with no act in any case is not judged

    def test_two_helper_files_with_one_name_are_told_apart_by_their_paths(self):
        tree = Tree(SAME_BASENAME)
        self.addCleanup(tree.close)
        # a helper's import is no host suite's (GPT on de1295d, F6): proved despite it, to tell the two helpers apart
        p = tree.run("--dev", "--jobs", "1", "--timeout", "120")
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ")]
        self.assertEqual(sorted(int(line.split(":")[1]) for line in problems),
                         [at(SAME_BASENAME["fx_basename.py"], "import tools.hx.helper"),
                          at(SAME_BASENAME["fx_basename.py"], "import tools.hy.helper")], p.stdout)
        m, t = "tools.fx_basename.T.test_one", SAME_BASENAME["fx_basename.py"]
        first = m + lvl([("tools/fx_basename.py", at(t, ".row(self")), ("tools/hx/helper.py", 2)], "x")
        got = rows(p.stdout)
        self.assertEqual(got.get("fx/flag"), ("HARNESS", {m: "RED", first: "HARNESS"}), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{first}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def nested(self, name, text, levels, dev=False):
        """Run the proof on a nested fixture; levels: [(needles of the call sites from the test method down to the
        row's subTest call, message, params)] from the outermost. Returns the keys of the rows of the baseline's
        branch, outermost first. dev: the fixture keys its rows by unpacked keyword arguments, an inventory error
        (GPT on 660c1df, F1): proved despite it, and its only problems are those calls."""
        tree = Tree({name: text})
        self.addCleanup(tree.close)
        p = tree.run(*(("--dev",) if dev else ()), "--jobs", "1", "--timeout", "120")
        if dev:
            self.assertEqual(problem_lines(p), unpacking_lines(tree, name), p.stdout)
        f = f"tools/{name}"
        key, keys = f"tools.{name[:-3]}.T.test_one", []
        for needles, msg, params in levels:
            key += lvl([(f, at(text, n)) for n in needles], msg, **params)
            keys.append(key)
        return p, keys

    def test_a_child_row_is_keyed_under_the_parent_row_it_opened_in(self):
        p, keys = self.nested("fx_nested.py", NESTED, [
            (['self.subTest("a"'], "a", {}),
            (["self.check(", 'subTest("check")'], "check", {})])
        expected = {"tools.fx_nested.T.test_one": "RED", keys[-1]: "HARNESS"}  # the act runs in the innermost row
        self.assertEqual(rows(p.stdout).get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{keys[1]}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_rows_three_levels_deep_are_keyed_by_the_whole_stack(self):
        p, keys = self.nested("fx_deep.py", DEEP, [
            (['self.subTest("a"'], "a", {}),
            (["self.middle(", 'subTest("mid")'], "mid", {}),
            (["self.middle(", "self.inner(fn)", 'subTest("leaf")'], "leaf", {})])
        expected = {"tools.fx_deep.T.test_one": "RED", keys[-1]: "HARNESS"}  # the act runs in the innermost row
        self.assertEqual(rows(p.stdout).get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_rows_that_differ_only_in_params_stay_distinct(self):
        p, keys = self.nested("fx_params.py", PARAMS, [(["self.subTest(row="], ABSENT_MSG, {"row": 1})])
        expected = {"tools.fx_params.T.test_one": "RED", keys[0]: "HARNESS"}
        self.assertEqual(rows(p.stdout).get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_rows_whose_params_display_alike_are_distinct_cases(self):
        p, keys = self.nested("fx_twins.py", DISPLAY_TWINS,
                              [(["self.subTest(**params)"], ABSENT_MSG, {"x": 1, "y": 2})], dev=True)
        expected = {"tools.fx_twins.T.test_one": "RED", keys[0]: "HARNESS"}  # the baseline's row is missing, not red
        self.assertEqual(rows(p.stdout).get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{keys[0]}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_param_with_no_canonical_form_is_an_error_never_a_result(self):
        tree = Tree({"fx_unkeyable.py": UNKEYABLE})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        self.assertRegex(p.stdout, r"\terror\ta subtest whose message, params or call chain cannot be keyed: a "
                                   r"tools\.fx_unkeyable\.Opaque value has no canonical form", p.stdout + p.stderr)
        self.assertEqual(rows(p.stdout).get("fx/flag", ("?",))[0], "BASE-NOT-PASSING", p.stdout)
        self.assertNotIn("RED\tfx/flag", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_no_message_and_msg_none_are_distinct_cases(self):
        p, keys = self.nested("fx_presence.py", MSG_PRESENCE, [(["self.subTest(**kwargs)"], ABSENT_MSG, {})], dev=True)
        expected = {"tools.fx_presence.T.test_one": "RED", keys[0]: "HARNESS"}  # the baseline's row is missing
        self.assertEqual(rows(p.stdout).get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{keys[0]}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_character_and_its_surrogate_pair_are_never_one_case(self):
        tree = Tree({"fx_surrogates.py": SURROGATES})
        self.addCleanup(tree.close)
        p = tree.run("--dev", "--jobs", "1", "--timeout", "120")  # its rows are keyed by unpacked keyword arguments,
        self.assertEqual(problem_lines(p), unpacking_lines(tree, "fx_surrogates.py"), p.stdout)  # an error (F1)
        f, m = "tools/fx_surrogates.py", "tools.fx_surrogates.T"
        one = "\U0001F600"
        baseline = {
            "test_message": lvl([(f, at(SURROGATES, "subTest(ONE if State.flag else TWO)"))], one),
            "test_value": lvl([(f, at(SURROGATES, "subTest(v=ONE"))], v=one),
            "test_key": lvl([(f, at(SURROGATES, "subTest(**{ONE"))], **{one: 1})}
        got = rows(p.stdout).get("fx/flag", ("?", {}))
        self.assertNotEqual(got[0], "RED", p.stdout)
        for test, level in baseline.items():
            with self.subTest(test):
                self.assertEqual(got[1].get(f"{m}.{test}{level}"), "HARNESS", p.stdout + p.stderr)
                self.assertIn(f"    HARNESS\t{m}.{test}{level}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_dicts_in_different_orders_are_different_cases(self):
        p, keys = self.nested("fx_dict_order.py", DICT_ORDER, [(["self.subTest(v=value)"], ABSENT_MSG,
                                                                {"v": {"a": 1, "b": 2}})])
        expected = {"tools.fx_dict_order.T.test_one": "RED", keys[0]: "HARNESS"}  # the baseline's row is missing
        self.assertEqual(rows(p.stdout).get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{keys[0]}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_kwargs_in_different_orders_are_different_cases(self):
        p, keys = self.nested("fx_kwargs_order.py", KWARGS_ORDER, [(["self.subTest(**kwargs)"], ABSENT_MSG,
                                                                    {"a": 1, "b": 2})], dev=True)
        expected = {"tools.fx_kwargs_order.T.test_one": "RED", keys[0]: "HARNESS"}  # the baseline's row is missing
        self.assertEqual(rows(p.stdout).get("fx/flag"), ("HARNESS", expected), p.stdout + p.stderr)
        self.assertIn(f"    HARNESS\t{keys[0]}\tcase missing", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_two_values_sharing_a_repr_are_an_error_never_a_key(self):
        tree = Tree({"fx_shared_repr.py": SHARED_REPR})
        self.addCleanup(tree.close)
        # a __repr__ is no host suite's dunder (GPT on de1295d, F4): proved despite it, to key its subtest
        p = tree.run("--dev", "--jobs", "1", "--timeout", "120")
        self.assertEqual([int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")],
                         [at(SHARED_REPR, "def __repr__")], p.stdout)
        self.assertRegex(p.stdout, r"\terror\ta subtest whose message, params or call chain cannot be keyed: a "
                                   r"tools\.fx_shared_repr\.Same value has no canonical form", p.stdout + p.stderr)
        self.assertEqual(rows(p.stdout).get("fx/flag", ("?",))[0], "BASE-NOT-PASSING", p.stdout)
        self.assertNotIn("RED\tfx/flag", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_test_id_holding_whitespace_is_an_error(self):
        tree = Tree({"fx_spaced.py": SPACED_ID})
        self.addCleanup(tree.close)
        out = tree.dir / "h.json"
        p = tree.run("--harness", str(out))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["results"],
                         {"tools.fx_spaced.T.test one": {"outcome": "error", "detail": "a test id holding whitespace"}})

    def test_the_key_decodes_to_exactly_what_was_encoded_and_is_injective(self):
        """decode_case(encode(x)) == x, with exact types, over a generated adversarial set, and every key distinct
        (GPT on b484f44, F2; on cc3d645, F2)."""
        tool = load_tool()
        absent = tool.ABSENT

        def strict(x):  # equality that tells types and order apart: 1, True and 1.0; -0.0 and 0.0; list and
            t = type(x)  # tuple; a dict's insertion order (GPT on 0383ee1, F4)
            if t in (list, tuple):
                return t.__name__, tuple(strict(v) for v in x)
            if t is dict:
                return "dict", tuple((strict(k), strict(v)) for k, v in x.items())
            return t.__name__, repr(x)
        here = [("tools/x.py", 3)]
        forged = tool.case_level(here, absent, {})
        msgs = [absent, None, "", "None", "\U0001F600", "x" + forged, ["no-msg"], -0.0, 0.0, 1, True, 1.0, b"", (),
                [], {}, {"a": 1, "b": 2}, {"b": 2, "a": 1}, "\x00\u2028", complex(1, 2), 10 ** 40]
        params = [{}, {"x": 1, "y": 2}, {"y": 2, "x": 1}, {"x=1, y": 2}, {"v": 1}, {"v": "1"}, {"v": True},
                  {"v": 1.0}, {"v": -0.0},
                  {"v": 0.0}, {"v": (1,)}, {"v": [1]}, {"v": b"1"}, {"v": None}, {"v": {1: 2}},
                  {"v": {"a": 1, "b": 2}}, {"v": {"b": 2, "a": 1}}, {"v": {1: "a", "1": "b"}},
                  {"v": [(1, [True, {"k": -0.0}])]}, {"\U0001F600": 1}, {"": 1},
                  {" @": 1}, {'a"b': 1}, {"v": "\U0001F600"}, {"v": {"\U0001F600": b"\xff"}}, {"msg": None}]
        chains = [here, [("tools/x.py:3", 1)], [("tools/x.py", 31)], [("tools/x.py", 3), ("tools/y.py", 4)],
                  [("/tmp/\u00fc \U0001F600.py", 1)], None]
        rows_ = [(here, m, p) for m in msgs for p in params] + [(c, absent, {}) for c in chains]
        keys = {}
        for chain, msg, given in rows_:
            key = "t.T.test_one" + tool.case_level(chain, msg, given)
            test, levels = tool.decode_case(key)
            self.assertEqual(test, "t.T.test_one")
            self.assertEqual(len(levels), 1, key)
            self.assertEqual(strict(levels[0]), strict((chain, msg, given)), key)
            keys.setdefault(key, set()).add(repr(strict((chain, msg, given))))
        self.assertEqual([k for k, inputs in keys.items() if len(inputs) > 1], [])  # no two inputs share a key
        self.assertEqual(len(keys), len({repr(strict(r)) for r in rows_}))
        nested = "t.T.test_one" + tool.case_level(here, "x", {}) + forged
        self.assertEqual(len(tool.decode_case(nested)[1]), 2)  # a parent and a child: two levels, never one row
        self.assertNotIn(nested, keys)
        two = "\ud83d\ude00"
        for chain, msg, given in [(here, two, {}), (here, absent, {"v": two}), (here, absent, {two: 1}),
                                  ([("tools/" + two, 1)], absent, {}), (here, absent, {"v": ["a", {"k": two}]}),
                                  (here, absent, {"v": {two: 1}}), (here, "\ud83d", {})]:
            with self.assertRaises(tool.Unkeyable, msg=repr((chain, msg, given))):
                tool.case_level(chain, msg, given)
        fixed = type("Fixed", (), {"__repr__": lambda self: "1"})
        for value in (object(), Path("x"), type("Int", (int,), {})(1), type("Real", (float,), {})(1.0),
                      unittest.TestCase, fixed(), [fixed()], {"k": fixed()}, float("nan"), float("inf"),
                      -float("inf"), complex(float("nan"), 0), (1, float("nan")), {float("inf")},
                      complex(0, -0.0), complex(-0.0, -0.0), complex(1, -0.0), complex(-0.0, 1),  # their
                      {1, 2}, frozenset({1, 2}), set(), [frozenset()]):  # reprs read back as another signed
            # zero; a set's order is not its value's
            with self.assertRaises(tool.Unkeyable, msg=repr(value)):
                tool.case_level(here, absent, {"v": value})
        loop = []
        loop.append(loop)
        with self.assertRaises(tool.Unkeyable):
            tool.case_level(here, loop, {})

    def test_the_live_call_chain_and_every_harness_key_round_trip(self):
        """GPT on 0383ee1, F5: the chain the harness makes is the one form the key takes and gives back, and every
        key the harness writes decodes and re-encodes to itself."""
        tool = load_tool()

        def probe(test):
            return tool._call_chain(test)
        chain, line = probe(self), sys._getframe().f_lineno
        self.assertIs(type(chain), list)
        self.assertEqual([tuple(type(x) for x in site) for site in chain], [(str, int)])
        self.assertTrue(all(type(site) is tuple for site in chain))
        self.assertEqual(chain, [("tools/test_fault_mutants.py", line)])
        _, levels = tool.decode_case(self.id() + tool.case_level(chain, tool.ABSENT, {}))
        self.assertTrue(levels[0][0] == chain and all(type(site) is tuple for site in levels[0][0]))
        with self.assertRaises(TypeError):  # the list form the harness used to make
            tool.case_level([["tools/test_fault_mutants.py", line]], tool.ABSENT, {})
        tree = Tree({"fx_nested.py": NESTED, "fx_suite.py": SAME_NAMES})
        self.addCleanup(tree.close)
        out = tree.dir / "h.json"
        p = tree.run("--harness", str(out))
        self.assertEqual(p.returncode, 0, p.stderr)
        keys = list(json.loads(out.read_text(encoding="utf-8"))["results"])
        self.assertEqual(sum(1 for k in keys if " @" in k), 6, keys)
        for key in keys:
            test, levels = tool.decode_case(key)
            self.assertEqual(test + "".join(tool.case_level(*level) for level in levels), key)
            self.assertTrue(all(type(site) is tuple for level in levels for site in level[0]), key)

    def test_one_call_site_giving_one_description_twice_is_an_error_never_a_result(self):
        tree = Tree({"fx_repeated.py": REPEATED})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        key = "tools.fx_repeated.R.test_loop" + lvl([("tools/fx_repeated.py", at(REPEATED, "subTest("))], "z")
        self.assertIn(f"    {key}\terror\tduplicate result records for one case", p.stdout, p.stdout + p.stderr)
        self.assertEqual(rows(p.stdout).get("rep/tick", ("?",))[0], "BASE-NOT-PASSING", p.stdout)
        self.assertNotIn("RED\trep/tick", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_a_case_recorded_twice_is_an_error_never_a_result(self):
        tree = Tree({"fx_twice.py": LOADED_TWICE})
        self.addCleanup(tree.close)
        p = tree.run("--jobs", "1", "--timeout", "120")
        self.assertIn("tools.fx_twice.D.test_once\terror\ta test id loaded twice", p.stdout, p.stdout + p.stderr)
        self.assertEqual(rows(p.stdout).get("dup/seen", ("?",))[0], "BASE-NOT-PASSING", p.stdout)
        self.assertNotIn("RED\tdup/seen", p.stdout)
        self.assertEqual(p.returncode, 1, p.stdout)


class Inventory(unittest.TestCase):
    """GPT on 62999b9, F2: the inventory recognised patch calls by their exact spelling, so an aliased patch was
    neither a site nor a root for its replacements. Sites are now found by what names resolve to, any attribute
    rebinding is one, and a form the inventory cannot follow is an error. GPT on eb84b1a, F2: an alias of the mock
    module itself, or of a namespace, was still invisible; such a value is now refused wherever it escapes. GPT on
    ccac7d5, F1: so is a watched object read out of a mapping (sys.modules, a namespace) or imported by a call. GPT on
    4298e71, F1: an import call is resolved as importlib resolves it (a relative name against its package, __import__'s
    level), and refused when it cannot be. GPT on b484f44, F1: a file loader was judged only when called directly; every
    watched callable is now one table that every rule reads, and every member is tried in every form."""

    def test_every_form_of_taking_control_is_a_site_or_an_error(self):
        tree = Tree({"fx_inventory.py": ALIASED})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_inventory.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ")]
        got = {int(line.split(":")[1]) for line in problems}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)
        self.assertEqual(p.returncode, 1)

    def test_a_watched_module_bound_to_another_name_is_refused(self):
        tree = Tree({"fx_module_alias.py": MODULE_ALIAS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ")]
        self.assertEqual(sorted({int(line.split(":")[1]) for line in problems}),
                         [at(MODULE_ALIAS, "import unittest.mock as m"), at(MODULE_ALIAS, "alias = m")], p.stdout)
        first = [line for line in problems if int(line.split(":")[1]) == at(MODULE_ALIAS, "import unittest.mock as m")]
        self.assertTrue(any("asname 'm'" in line for line in first), first)  # under another name (GPT on de1295d, F1)
        self.assertTrue(any("an import no host suite makes" in line for line in first), first)  # (F6)
        self.assertIn("used as a value", problems[-1])
        self.assertEqual(p.returncode, 1)

    def test_every_escape_of_a_watched_name_or_namespace_is_a_site_or_an_error(self):
        tree = Tree({"fx_escapes.py": ESCAPES})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_escapes.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)
        self.assertEqual(p.returncode, 1)

    def test_a_watched_module_read_out_of_sys_modules_is_refused(self):
        tree = Tree({"fx_modules_item.py": MODULES_ITEM})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ")]
        self.assertEqual([int(line.split(":")[1]) for line in problems],
                         [at(MODULES_ITEM, "import unittest.mock"),  # no host suite's import (GPT on de1295d, F6)
                          at(MODULES_ITEM, 'alias = sys.modules["unittest.mock"]')], p.stdout)
        self.assertIn("read, copied, viewed or passed on", problems[1])  # any sys.modules read (76088b5's direction)
        self.assertEqual(p.returncode, 1)

    def test_every_read_of_a_watched_object_from_a_mapping_or_an_import_is_refused(self):
        tree = Tree({"fx_item_reads.py": ITEM_READS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_item_reads.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)
        self.assertEqual(p.returncode, 1)

    def test_a_watched_module_imported_by_a_relative_name_is_refused(self):
        tree = Tree({"fx_relative_import.py": RELATIVE_IMPORT})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ")]
        self.assertEqual([int(line.split(":")[1]) for line in problems],
                         [at(RELATIVE_IMPORT, 'import_module(".mock"')], p.stdout)
        self.assertIn("'unittest.mock' by call returns a watched module", problems[0])
        self.assertEqual(p.returncode, 1)

    def test_every_import_form_is_resolved_or_refused(self):
        tree = Tree({"fx_import_forms.py": IMPORT_FORMS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_import_forms.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)
        self.assertEqual(p.returncode, 1)

    def test_every_watched_callable_is_judged_in_every_form(self):
        tool = load_tool()
        members = {m for spec in tool.WATCHED_CALLABLES.values() for m in spec["members"]}
        self.assertEqual(sorted(members), sorted(CALLS), "every watched callable needs its row in CALLS, and no more")
        self.assertEqual({spec["alias"] for spec in tool.WATCHED_CALLABLES.values()} - {"refuse", "follow"}, set())
        source = watched_matrix(tool.WATCHED_CALLABLES)
        tree = Tree({"fx_matrix.py": source})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_matrix.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        missing = sorted(expected - got)
        self.assertEqual(missing, [], "\n".join(text[n - 1] for n in missing))
        self.assertEqual(sorted(got - expected), [], p.stdout)
        self.assertEqual(p.returncode, 1)

    def test_a_loader_location_is_resolved_or_refused(self):
        tree = Tree({"fx_loader_locations.py": LOADER_LOCATIONS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_loader_locations.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_every_judge_classifies_every_form_of_value_or_refuses_it(self):
        tool = load_tool()
        self.assertEqual({"import", "file-loader", "getattr", "namespace"} - set(tool.WATCHED_CALLABLES), set())
        source = judge_matrix(tool.WATCHED_CALLABLES)
        tree = Tree({"fx_judges.py": source})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_judges.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        missing, extra = sorted(expected - got), sorted(got - expected)
        self.assertEqual(missing, [], "\n".join(f"{n}: {text[n - 1].strip()}" for n in missing))
        self.assertEqual(extra, [], "\n".join(line for line in p.stdout.splitlines() if line.startswith("PROBLEM ")
                                               and int(line.split(":")[1]) in extra))
        self.assertGreater(len(expected), 400)  # the matrix is not empty

    def test_getattr_is_judged_only_in_its_plain_positional_form(self):
        tree = Tree({"fx_getattr_forms.py": GETATTR_FORMS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_getattr_forms.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_load_must_name_its_location_and_a_judged_call_take_only_its_own_keywords(self):
        tool = load_tool()
        judged = {m for kind in ("import", "file-loader", "getattr") for m in tool.WATCHED_CALLABLES[kind]["members"]}
        self.assertEqual(set(tool.JUDGED_KEYWORDS), judged)  # every judged call has its keywords listed
        tree = Tree({"fx_loader_keywords.py": LOADER_KEYWORDS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_loader_keywords.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_shadowed_file_name_is_refused_like_any_local(self):
        tree = Tree({"fx_file_shadow.py": FILE_SHADOW})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_file_shadow.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_every_accepted_form_resolves_only_with_its_whole_precondition(self):
        """For each accepted form: the form itself resolves; shadowed (a local, a parameter, a module rebinding, a
        global declaration) or with a part that is not accepted, it is an inventory error (GPT on 56f2d59, F1-F2)."""
        import ast
        tool = load_tool()
        self.assertEqual(set(tool.PRECONDITIONS), set(tool.ACCEPTED_FORMS))
        cases = conformance_cases()
        forms = {form for form, *_ in cases}
        self.assertEqual(set(tool.ACCEPTED_FORMS) - forms, {"placeholder"})  # a script's: the host suites use it
        self.assertLessEqual(forms - set(tool.ACCEPTED_FORMS), {"f-string", "+", "os.path.join()"})  # refused now
        for form, case, source, resolves in cases:
            with self.subTest(form=form, case=case):
                used = set()
                _, errors = tool.control_sites(source, ast.parse(source), "tools/fx_conformance.py", used)
                loads = [n for n, line in enumerate(source.split("\n"), 1) if "spec_from_file_location" in line]
                if resolves:
                    self.assertEqual(errors, [], source)
                    self.assertIn(form, used, source)
                    self.assertIn(form, tool.ACCEPTED_FORMS)
                else:  # a global declaration is itself refused syntax now (the direction on 76088b5), and a dunder
                    # bound (__file__ shadowed) is no host suite's position for one (GPT on de1295d, F4)
                    declared = [n for n, line in enumerate(source.split("\n"), 1) if line.strip().startswith("global ")]
                    bound = [n.lineno for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Name)
                             and n.id == "__file__" and isinstance(n.ctx, ast.Store)
                             or isinstance(n, ast.arg) and n.arg == "__file__"]
                    self.assertEqual(sorted({n for n, _ in errors}), sorted(set(loads) | set(declared) | set(bound)),
                                     source)

    def test_a_judged_call_is_resolved_only_in_module_level_or_function_body_code(self):
        tree = Tree({"fx_contexts.py": CONTEXTS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_contexts.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_name_is_resolved_only_when_its_binding_is_its_exact_import(self):
        for name, text in (("fx_wildcard.py", WILDCARD), ("fx_bindings.py", BINDINGS), ("fx_callees.py", CALLEES)):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_tuple_unpacking_resolves_only_when_every_element_does(self):
        tree = Tree({"fx_tuple_unpacking.py": TUPLE_UNPACKING})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_tuple_unpacking.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_path_value_is_pathlib_s_own_and_a_str_has_no_path_operations(self):
        tree = Tree({"fx_path_values.py": PATH_VALUES})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_path_values.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_parameter_shadows_nothing_outside_its_function_s_body(self):
        tree = Tree({"fx_default_shadow.py": DEFAULT_SHADOW})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_default_shadow.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    @unittest.skipIf(sys.version_info < (3, 12), "type aliases and type parameters are Python 3.12 syntax")
    def test_type_aliases_and_type_parameters_are_refused(self):
        tree = Tree({"fx_type_scopes.py": TYPE_SCOPES})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_type_scopes.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_an_import_binds_only_in_its_own_scope_and_a_relative_import_is_refused(self):
        for name, text in (("fx_relative.py", RELATIVE), ("fx_scopes.py", SCOPES), ("fx_alias_rhs.py", ALIAS_RHS)):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_one_watched_set_serves_every_judge(self):
        for name, text in (("fx_watched_one_set.py", WATCHED_ONE_SET),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_tuple_unpacking_resolves_only_into_a_flat_tuple_of_plain_names(self):
        for name, text in (("fx_nested_tuple.py", NESTED_TUPLE),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_an_import_name_a_getattr_name_and_a_namespace_key_must_be_a_str(self):
        for name, text in (("fx_path_kinds.py", PATH_KINDS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_path_is_accepted_only_when_posix_and_windows_compute_the_same_one(self):
        for name, text in (("fx_path_flavors.py", PATH_FLAVORS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_path_with_no_name_is_judged_without_a_crash(self):
        tree = Tree({"fx_nameless_path.py": NAMELESS_PATH})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertIn("acts; 0 inventory problems", p.stdout, p.stdout + p.stderr)

    def test_the_inventory_never_crashes_on_an_odd_value_in_any_judge(self):
        tree = Tree({"fx_odd_values.py": odd_values_fixture()})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertRegex(p.stdout, r"\d+ acts; \d+ inventory problems", p.stdout[-2000:] + p.stderr[-2000:])
        self.assertNotIn("the inventory failed", p.stdout, p.stdout)
        lines = (tree.dir / "tools" / "fx_odd_values.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_an_exception_judging_a_node_is_an_inventory_error_at_its_line(self):
        tool = load_tool()  # its own module: the judge replaced below is this copy's alone

        def failing_judge(location):
            raise RuntimeError("judge failed")
        tool._watched_file = failing_judge
        tree = tool.ast.parse('import importlib.util\n\nspec = importlib.util.spec_from_file_location("m", "a.py")\n')
        sites, errors = tool.site_nodes(tree, tool.Names(tree), tool._methods(tree), tool._parents(tree))
        self.assertEqual(sites, [])
        self.assertEqual([line for line, _ in errors], [3], errors)
        self.assertIn("the inventory failed judging this code (RuntimeError: judge failed)", errors[0][1])

    def test_a_name_relied_on_has_one_binding_in_its_whole_scope_chain(self):
        for name, text in (("fx_callee_bindings.py", CALLEE_BINDINGS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_every_name_relied_on_has_one_binding_and_an_alias_base_its_import(self):
        tree = Tree({"fx_name_bindings.py": NAME_BINDINGS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        lines = (tree.dir / "tools" / "fx_name_bindings.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    @unittest.skipIf(sys.version_info < (3, 12), "PEP 695 syntax needs Python 3.12")
    def test_a_generic_scope_is_refused(self):
        tree = Tree({"fx_generic_scopes.py": GENERIC_SCOPES})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        lines = (tree.dir / "tools" / "fx_generic_scopes.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_namespace_key_is_resolved_in_the_scope_the_namespace_holds(self):
        for name, text in (("fx_namespace_keys.py", NAMESPACE_KEYS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_watched_submodule_never_escapes_as_a_value(self):
        for name, text in (("fx_watched_submodules.py", WATCHED_SUBMODULES),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_judged_call_binds_to_its_callee_s_pinned_signature(self):
        for name, text in (("fx_signature_binding.py", SIGNATURE_BINDING),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_windows_locations_compare_case_folded_and_a_path_s_text_needs_one_text(self):
        for name, text in (("fx_case_and_text.py", CASE_AND_TEXT),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_file_that_cannot_be_read_or_parsed_is_a_problem_never_a_crash(self):
        tree = Tree({"fx_broken.py": "import unittest\n\n\ndef broken(:\n    pass\n", "fx_bytes.py": "pass\n"})
        self.addCleanup(tree.close)
        (tree.dir / "tools" / "fx_bytes.py").write_bytes(b"import unittest\nNAME = '\xff\xfe'\n")
        p = tree.run("--inventory")
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ")]
        self.assertEqual(len(problems), 2, p.stdout)
        self.assertTrue(problems[0].startswith("PROBLEM tools/fx_broken.py:4: the inventory failed on this file "
                                               "(SyntaxError"), problems)
        self.assertTrue(problems[1].startswith("PROBLEM tools/fx_bytes.py:1: the inventory failed on this file "
                                               "(UnicodeDecodeError"), problems)
        p = tree.run("--inventory", "--files", "tools/missing.py")
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("PROBLEM tools/missing.py:1: the inventory failed on this file (FileNotFoundError", p.stdout)

    def test_a_stage_that_raises_is_a_problem_and_an_interruption_propagates(self):
        tool = load_tool()  # its own module: the stage replaced below is this copy's alone
        root = Path(tempfile.mkdtemp(prefix="fault-mutants-stage-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "tools").mkdir()
        (root / "tools" / "fx_stage.py").write_text("import unittest\n", encoding="utf-8")
        tool.ROOT, tool.FILES = root, ("tools/fx_stage.py",)

        def failing(*args):
            raise RuntimeError("stage failed")
        tool.candidates = failing
        found, problems = tool.inventory()
        self.assertEqual(found, [])
        self.assertEqual(problems, ["tools/fx_stage.py:1: the inventory failed on this file (RuntimeError: stage "
                                    "failed); nothing in it is judged"])

        def interrupted(*args):
            raise KeyboardInterrupt
        tool.candidates = interrupted
        with self.assertRaises(KeyboardInterrupt):
            tool.inventory()

    def test_every_script_a_test_runs_is_judged_whatever_its_line_count(self):
        for name, text in (("fx_script_carriers.py", SCRIPT_CARRIERS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_an_annotation_holds_only_the_host_suites_forms(self):
        tree = Tree({"fx_annotation_forms.py": ANNOTATION_FORMS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        lines = (tree.dir / "tools" / "fx_annotation_forms.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_namespace_is_used_only_as_the_host_suites_use_one(self):
        for name, text in (("fx_namespace_uses.py", NAMESPACE_USES), ("fx_runner_bindings.py", RUNNER_BINDINGS),
                           ("fx_script_fields.py", SCRIPT_FIELDS)):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_use_exactly_the_allowed_syntax(self):
        """ALLOWED_SYNTAX and ANNOTATION_SYNTAX are exactly what the host suites and the scripts they run use: no form
        is allowed for a fixture's sake alone (the coordinator's direction on 76088b5)."""
        import ast
        tool = load_tool()
        used, notes = set(), set()
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            for t in [tree] + [s[3] for s in tool.scripts(text, tree)]:
                for node in ast.walk(t):
                    used.add(type(node).__name__)
                    for note in ([node.annotation] if isinstance(node, (ast.arg, ast.AnnAssign)) and node.annotation
                                 else []) + ([node.returns] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                                             and node.returns else []):
                        notes |= {type(n).__name__ for n in ast.walk(note)}
        self.assertEqual(sorted(used), sorted(tool.ALLOWED_SYNTAX))
        self.assertEqual(sorted(notes), sorted(tool.ANNOTATION_SYNTAX))

    def test_every_node_type_is_refused_unless_allowed_in_a_file_and_in_a_script(self):
        """Every concrete node type of the running Python's ast module has a snippet here, or is one no parse of a
        file produces; each snippet, in the file and in a -c script, is a syntax problem exactly when its type is
        outside ALLOWED_SYNTAX."""
        tool = load_tool()
        self.assertEqual(sorted(node_types() - set(NODE_SNIPPETS) - NODE_NEVER), [])
        source, spans = node_fixture()
        tree = Tree({"fx_node_types.py": source})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ") and "syntax no host" in line]
        for name, places in spans.items():
            for first, last in places:
                with self.subTest(node=name, at=first):
                    hit = [line for line in problems
                           if first <= int(line.split(":")[1]) <= last and f" a {name} (syntax" in line]
                    if name in tool.ALLOWED_SYNTAX:
                        self.assertEqual(hit, [])
                    else:
                        self.assertTrue(hit, f"{name} at {first}-{last}: no problem\n" + p.stdout[-3000:])

    def test_the_test_file_s_own_module_and_globals_are_never_reached(self):
        for name, text in (("fx_self_references.py", SELF_REFERENCES),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_watched_module_s_member_is_accepted_only_if_the_host_suites_use_it(self):
        tree = Tree({"fx_watched_member_uses.py": WATCHED_MEMBER_USES})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        lines = (tree.dir / "tools" / "fx_watched_member_uses.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_use_exactly_the_accepted_watched_members(self):
        """WATCHED_MEMBERS is exactly the members of watched modules the host suites and their scripts use."""
        import ast
        tool = load_tool()
        used = set()
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            for t in [tree] + [s[3] for s in tool.scripts(text, tree)]:
                names, parents = tool.Names(t), tool._parents(t)
                for node in ast.walk(t):
                    if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
                        parent = parents.get(id(node))
                        if not (isinstance(parent, ast.Attribute) and parent.value is node):
                            used.add(names.resolve(node))
                    elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                        used |= {f"{tool.Names._module(node.module)}.{a.name}" for a in node.names}
        self.assertEqual(sorted(m for m in used if tool._watched_member(m)), sorted(tool.WATCHED_MEMBERS))

    def test_a_file_or_script_that_does_not_compile_in_its_context_is_a_problem(self):
        for name, text, line in (("fx_context_return.py", CONTEXT_RETURN, 3), ("fx_context_break.py", CONTEXT_BREAK, 3),
                                 ("fx_context_await.py", CONTEXT_AWAIT, 5), ("fx_context_yield.py", CONTEXT_YIELD, 3)):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                self.assertNotIn("Traceback", p.stdout + p.stderr)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                problems = [x for x in p.stdout.splitlines() if x.startswith("PROBLEM ")]
                self.assertEqual(len(problems), 1, p.stdout)
                self.assertTrue(problems[0].startswith(f"PROBLEM tools/{name}:{line}: the inventory failed on this "
                                                       "file (SyntaxError"), problems)
        tree = Tree({"fx_script_modes.py": SCRIPT_MODES})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        lines = (tree.dir / "tools" / "fx_script_modes.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_module_level_key_iteration_over_a_class_namespace_stays_accepted(self):
        for name, text in (("fx_class_key_iteration.py", CLASS_KEY_ITERATION),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_flag_field_holds_only_the_values_the_host_suites_use(self):
        for name, text in (("fx_flag_fields_used.py", FLAG_FIELDS_USED),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_use_exactly_the_flag_values_and_text_fields_allowed(self):
        """FLAG_FIELDS' values are exactly those the host suites and their scripts use, and every field they set that
        is no node, list or None is a flag or judged text (GPT on de1295d, F1)."""
        import ast
        tool = load_tool()
        flags, texts, other = {}, set(), set()
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            for t in [tree] + [s[3] for s in tool.scripts(text, tree)]:
                for node in ast.walk(t):
                    for field, value in ast.iter_fields(node):
                        key = (type(node).__name__, field)
                        if key in tool.FLAG_FIELDS:
                            flags.setdefault(key, set()).add(value)
                        elif not (value is None or isinstance(value, (ast.AST, list))):
                            (texts if key in tool.TEXT_FIELDS else other).add(key)
        self.assertEqual(flags, {k: set(v) for k, v in tool.FLAG_FIELDS.items()})
        self.assertEqual(sorted(texts), sorted(tool.TEXT_FIELDS))
        self.assertEqual(sorted(other), [])

    def test_every_field_of_every_allowed_node_type_is_a_node_a_flag_or_judged_text(self):
        """Every field of every allowed node type, by the running Python's own field types where it has them (3.13 and
        later): a node, a list of them, or optional; else a flag in FLAG_FIELDS or text in TEXT_FIELDS (GPT on
        de1295d, F1)."""
        import ast
        tool = load_tool()
        if not hasattr(ast.Constant, "_field_types"):
            self.skipTest("this Python's ast gives no field types (3.13 and later do)")
        unclassified = []
        for name in sorted(tool.ALLOWED_SYNTAX):
            for field, kind in getattr(getattr(ast, name), "_field_types", {}).items():
                text = str(kind)
                structural = (isinstance(kind, type) and issubclass(kind, ast.AST)) or text.startswith("list[") or (
                    "|" in text and all(part.strip() == "None" or isinstance(
                        getattr(ast, part.strip().removeprefix("ast."), None), type) for part in text.split("|")))
                if not structural and (name, field) not in tool.FLAG_FIELDS and (name, field) not in tool.TEXT_FIELDS:
                    unclassified.append((name, field, text))
        self.assertEqual(unclassified, [])

    def test_every_value_of_every_flag_field_is_refused_unless_allowed_in_a_file_and_in_a_script(self):
        """Each flag field's every value, in a function of the file and again in a -c script: a problem exactly when
        the value is outside FLAG_FIELDS (GPT on de1295d, F1)."""
        import ast
        tool = load_tool()
        self.assertEqual(sorted(set(FLAG_SNIPPETS)), sorted({(k[0], k[1]) for k in FLAG_VALUES}))
        self.assertEqual(sorted(set(FLAG_SNIPPETS)), sorted(tool.FLAG_FIELDS))
        lines, spans = ["import subprocess", "import sys", "import unittest", ""], {}
        for key, snippet in sorted(FLAG_VALUES.items(), key=repr):
            found = {getattr(n, key[1], "-") for n in ast.walk(ast.parse(snippet)) if type(n).__name__ == key[0]}
            self.assertEqual(found, {key[2]}, (key, snippet))
            first = len(lines) + 1
            lines += [f"async def flag_{len(spans)}():"] + ["    " + s for s in snippet.split("\n")] + [""]
            spans[key] = [(first, len(lines) - 1)]
        lines += ["", "", 'SCRIPT = """']
        for key, snippet in sorted(FLAG_VALUES.items(), key=repr):
            first = len(lines) + 1
            lines += [f"async def flag_{len(lines)}():"] + ["    " + s for s in snippet.split("\n")] + [""]
            spans[key].append((first, len(lines) - 1))
        lines += ['"""', "", "", "def run():", '    return subprocess.run([sys.executable, "-c", SCRIPT])', "", "",
                  "class T(unittest.TestCase):", "    def test_nothing(self):", "        self.assertTrue(True)", ""]
        tree = Tree({"fx_flag_values.py": "\n".join(lines)})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        problems = [line for line in p.stdout.splitlines() if line.startswith("PROBLEM ") and "F1)" in line
                    and "de1295d" in line]
        for (name, field, value), places in spans.items():
            for first, last in places:
                with self.subTest(node=name, field=field, value=value, at=first):
                    hit = [line for line in problems if first <= int(line.split(":")[1]) <= last
                           and f" a {name} with {field} {value!r} " in line]
                    if value in tool.FLAG_FIELDS[name, field]:
                        self.assertEqual(hit, [])
                    else:
                        self.assertTrue(hit, f"{name}.{field}={value!r} at {first}-{last}: no problem\n"
                                        + p.stdout[-3000:])

    def test_constant_is_a_concrete_node_type(self):
        """Parsing makes Constant; the node generator counts it, whatever subclasses older Pythons give it (GPT on
        de1295d, F1)."""
        self.assertIn("Constant", node_types())
        self.assertNotIn("Num", node_types())

    def test_an_import_is_accepted_only_as_the_host_suites_make_one(self):
        for name, text in (("fx_import_allowlist_uses.py", IMPORT_ALLOWLIST_USES),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_make_exactly_the_allowed_imports(self):
        """IMPORT_ALLOWLIST is exactly the import statements the host suites and their scripts make, and every module
        their import calls name is one they import by statement (GPT on de1295d, F5, F6)."""
        import ast
        tool = load_tool()
        made, called = set(), set()
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            for t in [tree] + [s[3] for s in tool.scripts(text, tree)]:
                for node in ast.walk(t):
                    made |= set(tool.import_forms(node))
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "__import__"
                            and node.args and isinstance(node.args[0], ast.Constant)):
                        called.add(node.args[0].value)
        self.assertEqual(sorted(made), sorted(tool.IMPORT_ALLOWLIST))
        self.assertTrue(called)
        self.assertEqual(sorted(called - tool.IMPORTED_MODULES), [])

    def test_a_dunder_or_a_module_s_name_stands_only_where_the_host_suites_put_one(self):
        for name, text in (("fx_token_uses.py", TOKEN_USES),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_use_exactly_the_allowed_dunders_and_module_names(self):
        """DUNDER_POSITIONS and MODULE_NAME_TOKENS are exactly the host suites' and their scripts' own (the
        coordinator's direction on de1295d; GPT on de1295d, F4, F5)."""
        import ast
        tool = load_tool()
        dunders, modules = set(), set()
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            for t in [tree] + [s[3] for s in tool.scripts(text, tree)]:
                parents = tool._parents(t)
                for node in ast.walk(t):
                    for kind, token in tool._tokens(node):
                        if tool._dunder(token):
                            dunders.add((kind, token, tool.token_position(node, parents)))
                        elif kind != "alias" and tool._module_named(token):
                            modules.add((kind, token))
        self.assertEqual(sorted(dunders), sorted(tool.DUNDER_POSITIONS))
        self.assertEqual(sorted(modules), sorted(tool.MODULE_NAME_TOKENS))
        self.assertEqual(sorted(set(sys.stdlib_module_names) - tool.STANDARD_MODULES), [])  # the running Python's

    def test_a_namespace_mutator_s_result_is_only_discarded(self):
        for name, text in (("fx_mutator_results.py", MUTATOR_RESULTS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_each_f_string_field_of_a_script_stands_as_its_own_string_literal(self):
        for name, text in (("fx_field_standing.py", FIELD_STANDING),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_no_script_runner_in_any_form_and_no_script_carries_another(self):
        for name, text in (("fx_nested_runners.py", NESTED_RUNNERS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_written_file_is_named_and_a_launched_script_judged(self):
        for name, text in (("fx_write_rules.py", WRITE_RULES), ("fx_write_forms.py", WRITE_FORMS)):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_write_exactly_the_pinned_forms_suffixes_and_unnamed_lines(self):
        """WRITE_NAME_FORMS, WRITTEN_SUFFIXES, UNNAMED_WRITES (with their counts) and PRODUCTION_COPY_WRITES are
        exactly what the host suites and their scripts write; the fixtures exercise every form (the coordinator's
        direction on de1295d, item 4; GPT on de1295d, F3)."""
        import ast
        import collections
        tool = load_tool()
        seen = {}
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tool.control_sites(text, ast.parse(text), rel, written=seen)
        self.assertEqual(sorted(seen["forms"]), sorted(tool.WRITE_NAME_FORMS))
        self.assertEqual(sorted(seen["suffixes"]), sorted(tool.WRITTEN_SUFFIXES))
        self.assertEqual(collections.Counter(seen["unnamed"]),
                         collections.Counter({code: entry[0] for code, entry in tool.UNNAMED_WRITES.items()}))
        self.assertEqual(sorted(seen["production"]), sorted(tool.PRODUCTION_COPY_WRITES))
        exercised = {}
        for text in (WRITE_RULES, WRITE_FORMS):
            text = textwrap.dedent(text).lstrip()
            tool.control_sites(text, ast.parse(text), "tools/fx_forms.py", written=exercised)
        self.assertEqual(sorted(set(tool.WRITE_NAME_FORMS) - exercised["forms"]), [])

    def test_every_edit_written_into_a_production_copy_is_an_act(self):
        """Each PRODUCTION_COPY_WRITES entry's content comes only from edits that are marked acts with its ids: every
        edit tree() is given comes from self.BREAKAGES or self.MALFORMED, and every entry of those, and of the bt742
        test's breakages, lies inside such an act (the coordinator on de1295d, item 4 (i), point 2)."""
        import ast
        tool = load_tool()
        text = (TOOLS / "test_grok_host.py").read_text(encoding="utf-8")
        tree = ast.parse(text)
        acts = tool.parse_markers(text, "tools/test_grok_host.py")
        prefixes = {entry[1] for entry in tool.PRODUCTION_COPY_WRITES.values()}
        self.assertEqual(prefixes, {("bt742/",), ("breakages/", "malformed/")})

        def covered(node, wanted):
            return any(a.first <= node.lineno and node.end_lineno <= a.last and a.id.startswith(wanted) for a in acts)
        sources = {"BREAKAGES": None, "MALFORMED": None, "bt742": None}
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict):
                names = {t.id for t in n.targets if isinstance(t, ast.Name)}
                for name in names & {"BREAKAGES", "MALFORMED"}:
                    sources[name] = n.value
            if isinstance(n, ast.FunctionDef) and n.name.startswith("test_h2_"):  # each row's own broken text
                sources["bt742"] = [a.value for a in ast.walk(n) if isinstance(a, ast.Assign)  # (GPT on eeed58f, F9)
                                    and [ast.unparse(x) for x in a.targets] == ["text"]]
        for label, wanted in (("BREAKAGES", ("breakages/",)), ("MALFORMED", ("malformed/",)), ("bt742", ("bt742/",))):
            with self.subTest(label):
                values = sources[label].values if isinstance(sources[label], ast.Dict) else sources[label]
                self.assertTrue(values, label)
                for value in values:
                    self.assertTrue(covered(value, wanted), (label, value.lineno))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "tree" and isinstance(n.func.value, ast.Name) and n.func.value.id == "self"]
        self.assertEqual(len(calls), 4)
        for call in calls:
            with self.subTest(line=call.lineno):
                edit = call.args[2]
                self.assertIsInstance(edit, ast.Name)
                fn = next(f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                          and any(x is call for x in ast.walk(f)))
                bindings = [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == edit.id
                            and isinstance(n.ctx, ast.Store)]
                self.assertEqual(len(bindings), 1)
                holder = next(n for n in ast.walk(fn) if isinstance(n, (ast.For, ast.Assign))
                              and any(x is bindings[0] for x in ast.walk(n.target if isinstance(n, ast.For)
                                                                         else n.targets[0])))
                source = ast.unparse(holder.iter if isinstance(holder, ast.For) else holder.value)
                self.assertRegex(source, r"^self\.(BREAKAGES\.items\(\)|MALFORMED\.items\(\)|MALFORMED\[\w+\])$")

    def test_an_unpacked_argument_is_refused_but_in_the_host_suites_exact_calls(self):
        for name, text in (("fx_unpacking.py", UNPACKING),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_make_exactly_the_pinned_unpacking_calls(self):
        """STARRED_CALLS is exactly the calls with a * or ** argument the host suites and their scripts make, with
        their counts; a count that drifts, or a pin the file no longer makes, is an error; no pin is a call that opens,
        writes, copies, renames, links or runs (GPT on 660c1df, F1)."""
        import ast
        import collections
        tool = load_tool()
        made = collections.Counter()
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            sources = [(rel, tree)] + [(f"{rel} script", s) for _, _, _, s in tool.scripts(text, tree)]
            for where, t in sources:
                calls, errors = tool.unpacking_calls(t, tool._parents(t), tool.Names(t), where)
                self.assertEqual(errors, [], where)
                made.update(key for key, _ in calls)
        self.assertEqual(made, collections.Counter({k: v[0] for k, v in tool.STARRED_CALLS.items()}))
        key = next(iter(tool.STARRED_CALLS))
        self.assertEqual(len(tool.unpacking_problems([(key, 3)] * (tool.STARRED_CALLS[key][0] + 1), key[0])), 1 + sum(
            1 for k in tool.STARRED_CALLS if k[0] in (key[0], key[0] + " script") and k != key))
        self.assertEqual(tool.unpacking_problems([], None), [])  # a file with no pins: nothing stale

    def test_r37_f5_a_standard_modules_absent_fallback_is_its_own_import(self):
        """STDLIB_ABSENT_IMPORTS: each pinned name is one no CPython here can import, and one a standard module of
        this Python tries where it says (on 3.12 and later the pin is unused); it and its packages are the standard
        library's own import, as standard names are; nothing else is (GPT on eeed58f, F5)."""
        import copy
        import importlib.util
        import inspect
        import pickle
        tool = load_tool()
        for name, why in tool.STDLIB_ABSENT_IMPORTS.items():
            self.assertIsNone(importlib.util.find_spec(name.split(".")[0]), name)
            if sys.version_info < (3, 12):
                self.assertTrue(any(f"from {name} import" in inspect.getsource(m) for m in (pickle, copy)), why)
        for name in ("org", "org.python", "org.python.core", "os", "json.decoder"):
            self.assertTrue(tool._stdlib_own(name), name)
        for name in ("org.python.core.x", "orgx", "org2.python", "tools", "tools.fault_mutants", "requests"):
            self.assertFalse(tool._stdlib_own(name), name)

    def test_r37_f12_a_script_that_runs_its_dashes_has_that_command_judged_at_its_launch(self):
        """A launch of a SCRIPT_RUNNERS script judges the command after its "--" at that launch: what the script
        forwards, by itself or through a keeper, is one its launch line judges (the coordinator on F2/F3, F12)."""
        text = '''
            import subprocess
            import sys
            import unittest
            from pathlib import Path
            TOOL = Path(__file__).resolve().parent / "host_watchdog.py"


            class T(unittest.TestCase):
                def test_c(self):
                    command = [sys.executable, "-c", "print(1)"]
                    subprocess.run([sys.executable, str(TOOL), "--", *command], timeout=5)  # LAUNCH

                def test_other(self):
                    subprocess.run([sys.executable, str(TOOL), "--", "/bin/true"], timeout=5)  # EXPECT
        '''
        tree = Tree({"test_host_watchdog.py": text, "host_watchdog.py": "import sys\n"})
        self.addCleanup(tree.close)
        tool = load_tool()
        got = tool.predictions("tools/test_host_watchdog.py", tree.dir)
        line = at(text, "# LAUNCH")
        self.assertIn(("launch", line, line, ("py", frozenset({"host_watchdog.py"}))), got["lines"])
        self.assertTrue(any(k == "launch" and lo == line and d[0] == "c" for k, lo, _, d in got["lines"]), got)
        p = tree.run("--inventory")
        problems = {int(x.split(":")[1]) for x in p.stdout.splitlines() if x.startswith("PROBLEM ")}
        self.assertIn(at(text, "# EXPECT"), problems, p.stdout)
        self.assertNotIn(line, problems, p.stdout)

    def test_a_launch_runs_through_a_known_runner_a_command_never_changed(self):
        for name, text in (("fx_launches.py", LAUNCHES), ("fx_launch_contexts.py", LAUNCH_CONTEXTS)):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_launch_by_exactly_the_launch_forms_and_pins(self):
        """LAUNCH_FORMS is exactly the forms the host suites' launches are built by; every LAUNCH_HELPERS,
        MAIN_RUNNERS, SUBSTITUTED_RUNNERS and UNSTARTABLE entry is one they use (GPT on 660c1df, F2)."""
        import ast
        tool = load_tool()
        seen = {}
        texts = {}
        for rel in tool.FILES:
            texts[rel] = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tool.control_sites(texts[rel], ast.parse(texts[rel]), rel, written=seen)
        self.assertEqual(sorted(seen["launch"]), sorted(tool.LAUNCH_FORMS))
        for file, fn, param in tool.LAUNCH_HELPERS:
            self.assertIn(f"def {fn}(", texts[file])
            self.assertIn(f"*{param}]", texts[file])
        for file, module in tool.MAIN_RUNNERS:
            self.assertIn(f"{module}.main([", texts[file])
        for file, script in tool.SCRIPT_RUNNERS:
            self.assertIn(f'"{script}"', texts[file])
        for file, obj, attr in tool.SUBSTITUTED_RUNNERS:
            self.assertIn(f'patch.object({obj}, "{attr}"', texts[file])
        for name in tool.UNSTARTABLE:
            self.assertTrue(any(f'"{name}"' in text for text in texts.values()), name)

    def test_every_call_that_creates_or_replaces_a_file_is_a_named_write(self):
        self.assertNotIn(".fixture-unwritten", load_tool().WRITTEN_SUFFIXES)  # the fixture's unwritten suffix (#187
        for name, text in (("fx_creating.py", CREATING),):  # writes .csv)
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_method_parameter_resolves_only_when_every_reference_is_a_self_call(self):
        for name, text in (("fx_method_calls.py", METHOD_CALLS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_class_attribute_script_is_read_only_through_its_own_class(self):
        for name, text in (("fx_receivers.py", RECEIVERS),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_r39_f7_a_name_is_owned_by_the_scope_cpythons_analysis_gives(self):
        """GPT on c53d5cc, F7: a chained nonlocal (outer binds handler; middle and inner each declare it nonlocal;
        inner reads it): Python uses outer's binding, and inner's own assignment rebinds it too. An intervening
        local (middle binds its own handler; inner's nonlocal reaches middle's, never outer's): outer's read sees
        only outer's binding. Bindings are taken only from the owner CPython's symtable gives, never a
        declaration taken for one."""
        import ast
        tool = load_tool()
        chained = (
            "import helper\n"
            "def outer():\n"
            "    handler = helper\n"
            "    def middle():\n"
            "        nonlocal handler\n"
            "        def inner():\n"
            "            nonlocal handler\n"
            "            return handler()\n"
            "        return inner\n"
            "    return middle\n")
        tree = ast.parse(chained)
        names = tool.Names(tree)
        read = next(n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "handler" and n.lineno == 8)
        got = names.py_bindings(read, "handler")
        self.assertEqual([(type(b).__name__, b.lineno) for b in got], [("Name", 3)], got)  # outer's binding
        self.assertEqual(names.scope_disagreements(), [])
        intervening = (
            "import helper, other, third\n"
            "def outer():\n"
            "    handler = helper\n"
            "    def middle():\n"
            "        handler = other\n"
            "        def inner():\n"
            "            nonlocal handler\n"
            "            handler = third\n"
            "            return handler()\n"
            "        return inner\n"
            "    return handler()\n")
        tree = ast.parse(intervening)
        names = tool.Names(tree)
        reads = {n.lineno: n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "handler"
                 and isinstance(n.ctx, ast.Load)}
        self.assertEqual(sorted(b.lineno for b in names.py_bindings(reads[11], "handler")), [3])  # outer's own
        self.assertEqual(sorted(b.lineno for b in names.py_bindings(reads[9], "handler")), [5, 8])  # middle's
        self.assertEqual(names.scope_disagreements(), [])

    def test_r40_f4_a_lambda_inside_a_comprehension_is_refused(self):
        """GPT on dd618a0, F4: on Python 3.10 and 3.11 a lambda in a comprehension's body has the comprehension's
        target as a free name the comprehension owns, which the owner walk over function scopes misses (3.12 and
        later inline the comprehension). No host suite, and none of #187's files, has a closure inside a
        comprehension: the form is refused, on every version, with or without an enclosing local of the same name.
        A lambda in the first iterable (evaluated in the enclosing scope) and a plain comprehension are controls."""
        import ast
        tool = load_tool()
        refused = ("def f():\n    return [(lambda: item) for item in (1,)]\n",
                   "def f():\n    item = 0\n    return [(lambda: item) for item in (1,)]\n",
                   "def f(xs):\n    return {k: (lambda: k) for k in xs}\n",
                   "def f(xs):\n    return [[(lambda: y) for y in x] for x in xs]\n")
        for src in refused:
            names = tool.Names(ast.parse(src))
            self.assertTrue([e for e in names.errors if "GPT on dd618a0, F4" in e[1]], (src, names.errors))
        controls = ("def f(xs):\n    return [x for x in map(lambda y: y, xs)]\n",
                    "def f(xs):\n    item = 0\n    return [item for item in xs]\n")
        for src in controls:
            names = tool.Names(ast.parse(src))
            self.assertEqual(names.errors, [], src)
        for rel in tool.FILES:  # the host suites hold none
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            for first, _, names, _, _ in tool._analysis(text):
                self.assertFalse([e for e in names.errors if "GPT on dd618a0, F4" in e[1]], (rel, first))

    def test_r39_f7_cpythons_scope_analysis_agrees_with_the_ast_on_the_host_suites(self):
        """GPT on c53d5cc, F7 (the coordinator's cross-check): on both host suites and every script they hold,
        CPython's symtable and the inventory's AST index agree on what each scope binds and who owns it, and every
        binding has an owner; a disagreement would be an inventory error."""
        tool = load_tool()
        for rel in tool.FILES:
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            for first, _, names, _, _ in tool._analysis(text):  # the file, and each script it holds
                self.assertEqual(names.scope_disagreements(), [], (rel, first))
                self.assertFalse([e for e in names.errors if "GPT on c53d5cc, F7" in e[1]], (rel, first))

    def test_r38_a_name_resolves_to_the_binding_python_uses(self):
        """Names.py_bindings and resolve() follow Python's scopes: a comprehension's target is its own, a function's
        binding hides the module's, a class body is not seen from a comprehension in it, a global declaration stands
        for the assignments it makes; an import a nearer binding hides is no meaning (the coordinator on #187's
        trial merge of f8771df)."""
        import ast
        tool = load_tool()
        src = textwrap.dedent('''
            from pathlib import Path
            XS = [n for n in range(3)]


            def shadowed(numbers):
                for n in numbers:
                    return n


            def unbound():
                return n


            def param(Path):
                return Path("a")


            def plain():
                return Path("a")


            class C:
                k = 1
                v = [k for _ in range(2)]
                w = k


            def setter():
                global G
                G = 1


            def getter():
                return G
        ''').lstrip()
        tree = ast.parse(src)
        names = tool.Names(tree)
        loads = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                loads.setdefault((node.id, node.lineno), node)

        def bound(name, line):
            return [(type(b).__name__, b.lineno) for b in names.py_bindings(loads[name, line], name)]
        self.assertEqual(bound("n", 7), [("Name", 6)])  # the loop's, never the module comprehension's
        self.assertEqual(bound("n", 2), [("Name", 2)])  # inside the comprehension: its own target
        self.assertEqual(bound("n", 11), [])  # Python: a NameError, not XS's comprehension target
        self.assertEqual(bound("k", 24), [])  # a comprehension in a class body does not see the class's k
        self.assertEqual(bound("k", 25), [("Name", 23)])  # code directly in the class body does
        self.assertEqual(bound("G", 34), [("Name", 30)])  # the assignment the global declaration makes
        calls = {n.lineno: n.func for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                 and n.func.id == "Path"}
        self.assertEqual(names.resolve(calls[15]), "Path")  # the parameter, unresolved: never pathlib.Path
        self.assertEqual(names.resolve(calls[19]), "pathlib.Path")

    def test_a_written_carrier_is_launched_only_where_no_unnamed_write_is_reached(self):
        """An unnamed write, pinned or refused, in the test, in a function it calls or in a script it runs, means the
        test may launch no written carrier; a host pin's text in any other file is no pin (GPT on 660c1df, F6)."""
        for label, name, text in (("fx_propagated.py", "fx_propagated.py", PROPAGATED),
                                  ("fx_borrowed_pin.py", "fx_borrowed_pin.py", BORROWED_PIN),
                                  ("test_grok_host.py", "test_grok_host.py", PINNED_PROPAGATED),
                                  ("test_grok_host.py, annotations postponed", "test_grok_host.py",
                                   "from __future__ import annotations\n" + PINNED_PROPAGATED)):
            with self.subTest(label):  # annotations postponed: the same reach (_inert_annotation)
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line or "# EAGER-EXPECT" in line
                            and "postponed" not in label}  # evaluated where they stand, unless postponed (F8)
                if name == "test_grok_host.py":  # named as the host suite, so its pins apply; their calls are absent
                    expected.add(1)
                self.assertEqual(sorted(set(problem_lines(p))), sorted(expected), p.stdout)

    def test_r39_f8_no_reader_of_postponed_annotations_is_accepted(self):
        """GPT on c53d5cc, F8 (the coordinator's direction): with from __future__ import annotations an annotation
        is inert only because nothing in test code evaluates it: every reader (typing.get_type_hints,
        inspect.get_annotations, annotationlib, __annotations__ read, fetched or looked up, an import by call) is
        refused by the import allowlist, the module-name rule or the dunder rule. Already so on c53d5cc: a pin."""
        tree = Tree({"fx_annotation_readers.py": ANNOTATION_READERS})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        lines = ANNOTATION_READERS.split("\n")
        expected = sorted(n for n, line in enumerate(lines, 1) if "# EXPECT" in line)
        self.assertEqual(sorted(set(problem_lines(p))), expected, p.stdout)

    def test_gpt_r36_f9_a_loop_running_acts_needs_subtest_rows(self):
        tree = Tree({"fx_loops.py": UNROWED_LOOP})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        self.assertEqual(problem_lines(p), [at(UNROWED_LOOP, "fx/loop write")], p.stdout)

    def test_an_import_replacement_is_exempt_only_where_installed_and_forwarding_unchanged(self):
        for name, text in (("fx_forwarding.py", FORWARDING),):
            with self.subTest(name):
                tree = Tree({name: text})
                self.addCleanup(tree.close)
                p = tree.run("--inventory")
                lines = (tree.dir / "tools" / name).read_text(encoding="utf-8").split("\n")
                expected = {n for n, line in enumerate(lines, 1) if "# EXPECT" in line}
                got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
                self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_each_fault_table_row_executes_its_own_declared_acts(self):
        """B_ROWS (GPT on 660c1df, F8): a row passes only by executing the acts declared for it, never by a shared
        setup act; every row of a fault table is a B row or a control; a test whose rows execute different acts is a
        fault table and must be declared; a stale pin is an error, an untraced test's pins are not judged."""
        FM = load_tool()

        def case(label):
            return "m.T.t" + FM.case_level([("tools/x.py", 3)], label, {})
        r1, r2, r3 = case("one"), case("two"), case("control")
        results = {"m.T.t": {"outcome": "pass"}, r1: {"outcome": "pass"}, r2: {"outcome": "pass"},
                   r3: {"outcome": "pass"}}
        rows = {("m.T.t", FM.case_label(r1)): ("fx/fault-one",), ("m.T.t", FM.case_label(r2)): ("fx/fault-two",)}
        controls = {("m.T.t", FM.case_label(r3)): "an input"}
        setup = {"m.T.t": ("fx/setup",)}  # declared shared (GPT on f8771df, F8)
        shared = {r1: ["fx/setup"], r2: ["fx/setup"], r3: ["fx/setup"]}  # GPT's case: only the shared act fired
        self.assertEqual(len(FM.b_row_problems(results, shared, rows, controls, None, setup)), 2)
        own = {r1: ["fx/setup", "fx/fault-one"], r2: ["fx/setup", "fx/fault-two"], r3: ["fx/setup"]}
        self.assertEqual(FM.b_row_problems(results, own, rows, controls, None, setup), [])
        self.assertEqual(len(FM.b_row_problems(results, own, rows, {}, None, setup)), 1)  # the control unaccounted
        self.assertEqual(len(FM.b_row_problems(results, own, {}, {})), 1)  # rows differ: an undeclared table
        same = {r1: ["fx/setup"], r2: ["fx/setup"], r3: ["fx/setup"]}  # GPT on 5a84be7, F7: rows sharing their acts
        self.assertEqual(FM.b_row_problems(results, same, {}, {}), [  # (a bound per row): still a table to declare
            "B_ROW\tm.T.t\tits rows execute acts: a fault table with no B_ROWS (its rows must be declared, whether or "
            "not they differ in acts: GPT on 5a84be7, F7)"])
        self.assertEqual(FM.b_row_problems(results, {}, {}, {}), [])  # rows running no act: no table
        stale = {**rows, ("m.T.t", "gone"): ("fx/x",)}
        self.assertEqual(len(FM.b_row_problems(results, own, stale, controls, None, setup)), 1)
        self.assertEqual(FM.b_row_problems(results, own, {("n.T.u", "x"): ("fx/x",)}, controls, {"m.T.t"}, setup),
                         ["B_ROW\tm.T.t\tits rows execute acts: a fault table with no B_ROWS (its rows must be "
                          "declared, whether or not they differ in acts: GPT on 5a84be7, F7)"])
        whole = {"w.T.t": {"outcome": "pass"}}  # a fault table iterated without subtests: refused (GPT on eeed58f,
        self.assertEqual(FM.b_row_problems(whole, {"w.T.t": ["fx/a"]}, {("w.T.t", ""): ("fx/a",)}, {}), [  # F9)
            "B_ROW\tw.T.t\ta fault table iterated without subTest rows: no row told from another (GPT on eeed58f, "
            "F9)"])
        self.assertEqual(len(FM.b_row_problems(whole, {"w.T.t": []}, {("w.T.t", ""): ("fx/a",)}, {})), 2)

    def test_gpt_r36_f9_a_rows_fault_runs_in_that_row_and_a_control_runs_none(self):
        """h2's faults ran before its rows, so the parent's verdict stood for every row (GPT on eeed58f, F9): a row's
        own act outside its row, or in a sibling, is an error; a control may run only acts every row runs, and must
        pass."""
        FM = load_tool()

        def case(label):
            return "m.T.t" + FM.case_level([("tools/x.py", 3)], label, {})
        r1, r2, r3 = case("one"), case("two"), case("control")
        results = {c: {"outcome": "pass"} for c in ("m.T.t", r1, r2, r3)}
        rows = {("m.T.t", FM.case_label(r1)): ("fx/setup", "fx/fault-one"),
                ("m.T.t", FM.case_label(r2)): ("fx/setup", "fx/fault-two")}
        controls = {("m.T.t", FM.case_label(r3)): "an input"}
        own = {r1: ["fx/setup", "fx/fault-one"], r2: ["fx/setup", "fx/fault-two"], r3: ["fx/setup"]}
        setup = {"m.T.t": ("fx/setup",)}  # what the control runs: declared shared (GPT on f8771df, F8)
        self.assertEqual(FM.b_row_problems(results, own, rows, controls, None, setup), [])  # control
        before = {**own, "m.T.t": ["fx/fault-one", "fx/fault-two"]}  # h2's shape: the faults applied before the rows
        self.assertEqual(len(FM.b_row_problems(results, before, rows, controls, None, setup)), 1)
        sibling = {**own, r2: ["fx/setup", "fx/fault-two", "fx/fault-one"]}
        self.assertTrue(any("another row's own acts" in p
                            for p in FM.b_row_problems(results, sibling, rows, controls, None, setup)))
        faulted = {**own, r3: ["fx/setup", "fx/fault-one"]}
        self.assertTrue(any("a fault applied in a control" in p
                            for p in FM.b_row_problems(results, faulted, rows, controls, None, setup)))
        failed = {**results, r3: {"outcome": "fail"}}
        self.assertTrue(any("did not pass its own checks"
                            in p for p in FM.b_row_problems(failed, own, rows, controls, None, setup)))

    def test_r38_f8_every_act_a_tables_row_runs_is_declared(self):
        """GPT on f8771df, F8: two B rows each run their declared act and an undeclared one, and the control runs
        it too: an error for each (the extra act was outside the declared union, and in the rows' observed
        intersection). Declared shared, it passes; a declared shared act a row does not run is an error."""
        FM = load_tool()

        def case(label):
            return "m.T.t" + FM.case_level([("tools/x.py", 3)], label, {})
        r1, r2, r3 = case("one"), case("two"), case("control")
        results = {c: {"outcome": "pass"} for c in ("m.T.t", r1, r2, r3)}
        rows = {("m.T.t", FM.case_label(r1)): ("fx/fault-one",), ("m.T.t", FM.case_label(r2)): ("fx/fault-two",)}
        controls = {("m.T.t", FM.case_label(r3)): "an input"}
        hits = {r1: ["fx/fault-one", "fx/extra"], r2: ["fx/fault-two", "fx/extra"], r3: ["fx/extra"]}
        got = FM.b_row_problems(results, hits, rows, controls)
        self.assertEqual(sum("fx/extra" in p for p in got), 3, got)
        self.assertEqual(FM.b_row_problems(results, hits, rows, controls, None, {"m.T.t": ("fx/extra",)}), [])
        partial = {**hits, r2: ["fx/fault-two"]}
        got = FM.b_row_problems(results, partial, rows, controls, None, {"m.T.t": ("fx/extra",)})
        self.assertTrue(any("its table's declared shared acts" in p and r2 in p for p in got), got)

    def test_r39_f9_a_control_runs_exactly_the_shared_acts_and_every_row_is_classified(self):
        """GPT on c53d5cc, F9: a fault row declares fault, its table declares setup shared, the row runs both; a
        passing control runs neither: an error (a control runs exactly the declared shared acts). A declared row
        nested above a leaf (its own B row) runs an act no row declares: an error, as for a leaf. Controls: the
        control running setup; the nested row running only its own act."""
        FM = load_tool()
        level = FM.case_level

        def case(label, parent="m.T.t"):
            return parent + level([("tools/x.py", 3)], label, {})
        row, control = case("fault"), case("control")
        results = {c: {"outcome": "pass"} for c in ("m.T.t", row, control)}
        rows = {("m.T.t", FM.case_label(row)): ("fx/fault",)}
        controls = {("m.T.t", FM.case_label(control)): "an input"}
        shared = {"m.T.t": ("fx/setup",)}
        hits = {row: ["fx/fault", "fx/setup"], control: []}
        got = FM.b_row_problems(results, hits, rows, controls, None, shared)
        self.assertTrue(any(control in p and "did not run ['fx/setup']" in p for p in got), got)
        self.assertEqual(FM.b_row_problems(results, {**hits, control: ["fx/setup"]}, rows, controls, None, shared),
                         [])  # control: exactly the declared shared act
        outer = case("outer")
        inner = case("inner", outer)
        results = {c: {"outcome": "pass"} for c in ("m.T.t", outer, inner, control)}
        rows = {("m.T.t", FM.case_label(outer)): ("fx/outer",), ("m.T.t", FM.case_label(inner)): ("fx/inner",)}
        hits = {outer: ["fx/outer", "fx/undeclared"], inner: ["fx/inner"], control: []}
        got = FM.b_row_problems(results, hits, rows, controls)
        self.assertTrue(any(outer + "\t" in p and "fx/undeclared" in p and "no row of its table declares" in p
                            for p in got), got)
        self.assertFalse([p for p in FM.b_row_problems(results, {**hits, outer: ["fx/outer"]}, rows, controls)
                          if "no row of its table declares" in p])  # control: its own act only

    def test_gpt_r36_f11_a_worker_keeps_the_row_that_started_it(self):
        """GPT's two-row barrier (on eeed58f, F11): a worker started in row A, released after row B opened, acts for
        A, after A ended: recorded as late; a thread the test started acts for the test, never for the row open."""
        FM = load_tool()
        undo = FM._thread_cases()
        self.addCleanup(undo)
        self.addCleanup(FM._ENDED.clear)
        self.addCleanup(FM._LATE.clear)
        go, got = threading.Event(), {}

        def worker(name):
            go.wait(10)
            got[name] = FM._case()
            if name == "a":  # GPT on f8771df, F5: A's worker starts a worker while B is open: it is A's too
                nested = threading.Thread(target=lambda: got.__setitem__("nested", FM._case()))
                got["nested name"] = nested.name
                nested.start()
                nested.join(10)
        FM._CASE[0] = "m.T.t"
        server = threading.Thread(target=worker, args=("server",))
        server.start()  # started by the test, before its rows
        FM._CASE[0] = "m.T.t @A"
        row_a = threading.Thread(target=worker, args=("a",))
        row_a.start()
        FM._ENDED.add("m.T.t @A")  # row A ends; row B opens
        FM._CASE[0] = "m.T.t @B"
        go.set()
        row_a.join(10)
        server.join(10)
        self.assertEqual(got, {"a": "m.T.t @A", "server": "m.T.t", "nested": "m.T.t @A",
                               "nested name": got["nested name"]})
        self.assertEqual({k: set(v) for k, v in FM._LATE.items()},  # the server's test is still open: not late
                         {"m.T.t @A": {row_a.name, got["nested name"]}})

    def test_r38_f5_a_child_carries_its_launchs_case_and_acts_within_it(self):
        """GPT on f8771df, F5: a hooked child is given the case of the thread that launches it (not the row open
        when it runs); a child process's record or act after that case ended is late. Controls: before the end; the
        traced run's own process (judged by thread); a parent's record of the child's exit."""
        FM = load_tool()
        traced = {"HOLDSHORT_ACT_TRACE": "/t", "PATH": "/bin"}
        given = FM._child_env(dict(traced), "m.T.t @A")
        self.assertEqual(given["HOLDSHORT_ACT_CASE"], "m.T.t @A")
        self.assertNotIn("HOLDSHORT_ACT_CASE", traced)  # a copy
        self.assertEqual(FM._child_env({"PATH": "/bin"}, "m.T.t @A"), {"PATH": "/bin"})  # no trace: as given
        ends = {"m.T.t @A": 100}
        late = {"event": "open", "kind": "write", "pid": 7, "case": "m.T.t @A", "t": 150}
        got = FM.late_descendants([late], [], ends, 1)
        self.assertTrue(got and "a child process of this case acted after it ended" in got[0], got)
        self.assertEqual(FM.late_descendants([dict(late, t=50)], [], ends, 1), [])  # within its case
        self.assertEqual(FM.late_descendants([dict(late, pid=1)], [], ends, 1), [])  # the run's own: by thread
        self.assertEqual(FM.late_descendants([dict(late, event="exit")], [], ends, 1), [])  # its parent's record
        got = FM.late_descendants([], [("m.T.t @A", "fx/act", 150, "7")], ends, 1)
        self.assertTrue(got and "pid 7 act fx/act" in got[0], got)

    def test_r39_f5_a_childs_act_repeated_after_its_case_ended_is_late(self):
        """GPT on c53d5cc, F5: a hooked child runs one marked line while its case is open and again after it ended.
        Every occurrence is in its trace with its time (coverage stays once per case), so the second is late.
        Control: the first occurrence alone, within its case."""
        import time
        import types
        FM = load_tool()
        case = "m.T.t @A"
        with tempfile.TemporaryDirectory() as td:
            name, out = os.path.join(td, "fx.py"), os.path.join(td, "child-7.tsv")
            FM._MARKS[name] = {5: ["fx/act"]}
            FM._CASE[0] = case
            try:
                frame = types.SimpleNamespace(f_code=types.SimpleNamespace(co_filename=name, co_argcount=0,
                                                                            co_kwonlyargcount=0, co_varnames=(),
                                                                            co_flags=0),
                                              f_lineno=5, f_locals={})
                local = FM._tracer(out)(frame, "call", None)
                local(frame, "line", None)  # within its case
                first = time.monotonic_ns()
                time.sleep(0.01)
                local(frame, "line", None)  # the same act, again, after its case ended
            finally:
                FM._CASE[0] = "-"
                FM._MARKS.pop(name, None)
                FM._HITS.pop(case, None)
                for fd in getattr(FM, "_OUT", {}).values():
                    os.close(fd)
            lines = Path(out).read_text(encoding="utf-8").splitlines()
            acts = [(c, i, int(when), "7") for c, i, when in (x.split("\t") for x in lines)]
            ends = {case: first}
            got = FM.late_descendants([], acts, ends, 1)
            self.assertTrue(got and "pid 7 act fx/act" in got[0], (lines, got))
            self.assertEqual(FM.late_descendants([], acts[:1], ends, 1), [])  # control: within its case
            hits: dict = {}
            merged = FM._child_acts(Path(td), hits)  # coverage once; the latest time for the lifetime check
            self.assertEqual((hits, [(c, i, p) for c, i, _, p in merged]),
                             ({case: ["fx/act"]}, [(case, "fx/act", "7")]))
            self.assertTrue(FM.late_descendants([], merged, ends, 1))

    def test_a_pin_names_exactly_one_full_case(self):
        """A B_ROWS or CONTROL_CASES pin names exactly one case: a label two cases share (one message at two call
        sites) is an error, a full pin (the levels with their call chains) names its own case, every row is checked
        by its own case, and a case pinned both as a fault row and a control is an error (GPT on 5a84be7, F8)."""
        FM = load_tool()
        # GPT's two rows of one message at two call sites; the second never ran its fault
        a = "m.T.t" + FM.case_level([("tools/x.py", 3)], "one", {})
        b = "m.T.t" + FM.case_level([("tools/x.py", 4)], "one", {})
        two = {"m.T.t": {"outcome": "pass"}, a: {"outcome": "pass"}, b: {"outcome": "pass"}}
        both = {a: ["fx/setup", "fx/fault-one"], b: ["fx/setup"]}
        label = {("m.T.t", FM.case_label(a)): ("fx/fault-one",)}
        self.assertTrue(any("pin naming 2 cases" in p for p in FM.b_row_problems(two, both, label, {})))
        full = {("m.T.t", a[len("m.T.t"):]): ("fx/fault-one",), ("m.T.t", b[len("m.T.t"):]): ("fx/fault-one",)}
        setup = {"m.T.t": ("fx/setup",)}  # declared shared (GPT on f8771df, F8)
        self.assertEqual(FM.b_row_problems(two, both, full, {}, None, setup),
                         [f"B_ROW\t{b}\tthis row did not execute its own declared acts ['fx/fault-one']"])
        fixed = {a: ["fx/setup", "fx/fault-one"], b: ["fx/setup", "fx/fault-one"]}
        self.assertEqual(FM.b_row_problems(two, fixed, full, {}, None, setup), [])
        control = {("m.T.t", b[len("m.T.t"):]): "an input"}
        self.assertTrue(any("both as a fault row" in p for p in FM.b_row_problems(two, fixed, full, control)))
        self.assertTrue(any("pin naming 2 cases" in p for p in FM.uncovered_cases(
            two, {a: ["fx/fault-one"], b: []}, {("m.T.t", FM.case_label(a)): "an input"})))
        self.assertEqual(FM.uncovered_cases(two, {a: ["fx/fault-one"], b: []}, {("m.T.t", b[len("m.T.t"):]): "x"}), [])

    def test_every_line_of_an_act_block_records_its_act(self):
        """A row's own act on an act block's inner or last line is recorded for the case that runs it (GPT on
        660c1df, F8: the old-brief_route rows never showed theirs)."""
        tool = load_tool()
        marks = tool._marks_for(str(TOOLS / "test_grok_host.py"))
        text = (TOOLS / "test_grok_host.py").read_text(encoding="utf-8").split("\n")
        first = next(n for n, line in enumerate(text, 1) if "act-block breakages/old-brief-route" in line)
        last = next(n for n, line in enumerate(text, 1) if "act-end breakages/old-brief-route" in line)
        for n in range(first, last + 1):
            self.assertIn("breakages/old-brief-route", marks.get(n, []), n)

    def test_a_parameter_resolves_only_when_every_argument_of_every_call_does(self):
        tree = Tree({"fx_param_sibling.py": PARAM_SIBLING})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_param_sibling.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_a_parameter_is_resolved_only_when_its_binding_is_plain(self):
        tree = Tree({"fx_binding.py": BINDING})
        self.addCleanup(tree.close)
        p = tree.run("--inventory")
        text = (tree.dir / "tools" / "fx_binding.py").read_text(encoding="utf-8").split("\n")
        expected = {n for n, line in enumerate(text, 1) if "# EXPECT" in line}
        got = {int(line.split(":")[1]) for line in p.stdout.splitlines() if line.startswith("PROBLEM ")}
        self.assertEqual(sorted(got), sorted(expected), p.stdout)

    def test_the_host_suites_and_the_matrix_use_exactly_the_accepted_forms(self):
        """The resolver is an allowlist (GPT on 0383ee1, F1): the host suites resolve every value they give a judge
        (their inventory is complete) through accepted forms only, and the accepted forms are exactly the ones the
        host suites use: the matrix alone justifies none (the coordinator on 3da4cd2)."""
        import ast
        tool = load_tool()
        host = set()
        for rel in ("tools/test_grok_host.py", "tools/test_host_watchdog.py"):
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            _, errors = tool.control_sites(text, ast.parse(text), rel, host)
            self.assertEqual(errors, [], rel)
        matrix = set()
        source = judge_matrix(tool.WATCHED_CALLABLES)
        tool.control_sites(source, ast.parse(source), "tools/fx_judges.py", matrix)
        self.assertLessEqual(matrix, set(tool.ACCEPTED_FORMS))
        self.assertEqual(host, set(tool.ACCEPTED_FORMS), "every accepted form is one a host suite uses, and only")

    def test_the_binding_index_gives_each_name_what_a_walk_for_that_name_gives(self):
        """_bindings and Resolver._bound read one index per scope (the coordinator, on #187's 3.10 timeout): for every
        scope of the host suites and their scripts, every name the scope binds and names it does not, the index gives
        exactly the nodes, in the same order, that the per-name walk it replaced gives."""
        import ast
        tool = load_tool()

        def walk_for(scope, name, whole):  # the per-name walk of 660c1df's _bindings
            out, todo = [], list(ast.iter_child_nodes(scope))
            while todo:
                node = todo.pop()
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if node.name == name:
                        out.append(node)
                    if not whole:
                        todo += node.decorator_list + (node.bases + [k.value for k in node.keywords]
                                                       if isinstance(node, ast.ClassDef) else
                                                       [d for d in node.args.defaults + node.args.kw_defaults if d])
                        continue
                if isinstance(node, ast.Lambda) and not whole:
                    continue
                if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, (ast.Store, ast.Del)):
                    out.append(node)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    out += [node for x in node.names if (x.asname or x.name.split(".")[0]) == name]
                elif isinstance(node, ast.ExceptHandler) and node.name == name:
                    out.append(node)
                elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == name:
                    out.append(node)
                elif isinstance(node, ast.MatchMapping) and node.rest == name:
                    out.append(node)
                elif type(node).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple") and node.name == name:
                    out.append(node)
                elif whole and isinstance(node, ast.arg) and node.arg == name:
                    out.append(node)
                todo += list(ast.iter_child_nodes(node))
            return out
        trees = []
        for rel in ("tools/test_grok_host.py", "tools/test_host_watchdog.py"):
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            trees += [tree] + [s for _, _, _, s in tool.scripts(text, tree)]
        checked = 0
        for tree in trees:
            scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                            ast.ClassDef, ast.Lambda))]
            resolver = tool.Resolver(tree, tool._parents(tree), tool.Names(tree))
            for scope in scopes:
                for whole in (False, True):
                    index = tool._binding_index(scope, whole)
                    # names the index holds for the scope (all, or for the largest scopes every seventh in sorted
                    # order: time), and names it binds nowhere (the walk finds none)
                    held = sorted(index)
                    for name in (held if len(held) <= 40 else held[::7]) + ["Path", "str", "holdshort_unbound_name"]:
                        want = walk_for(scope, name, whole)
                        got = tool._bindings(scope, name, whole)
                        self.assertTrue(len(got) == len(want) and all(a is b for a, b in zip(got, want)), name)
                        cached = resolver._bound(scope, name, whole)
                        self.assertTrue(len(cached) == len(want) and all(a is b for a, b in zip(cached, want)))
                        checked += 1
        self.assertGreater(checked, 5000)

    def test_statement_spans_from_the_index_are_those_of_a_walk_per_line(self):
        """_statement_span reads one index per text: for every line of the host suites it gives what a walk of the
        file and its scripts for that line gives."""
        import ast
        tool = load_tool()

        def walk_for(text, line):  # 660c1df's _statement_span (its parses made once per file: time)
            tree, found = parsed[text]
            for first, _, code, stree in found:
                for node in ast.walk(stree) if not stree.fm_coarse else ():
                    if isinstance(node, ast.stmt) and node.lineno + first - 1 == line and not hasattr(node, "body"):
                        return line, node.end_lineno + first - 1
            for node in ast.walk(tree):
                if isinstance(node, ast.stmt) and node.lineno == line and not hasattr(node, "body"):
                    return line, node.end_lineno
            return line, line
        parsed = {}
        for rel in ("tools/test_grok_host.py", "tools/test_host_watchdog.py"):
            text = (TOOLS.parent / rel).read_text(encoding="utf-8")
            tree = ast.parse(text)
            parsed[text] = (tree, tool.scripts(text, tree))
            in_scripts, in_file = tool._statement_ends(text)
            lines = sorted(set(in_scripts) | set(in_file) | {1, text.count("\n") + 1})
            # every line a statement starts on, in the file or a script, and every eleventh other line (time)
            for line in sorted(set(lines) | set(range(1, text.count("\n") + 2, 11))):
                self.assertEqual(tool._statement_span(text, line), walk_for(text, line), (rel, line))

    def test_the_host_suites_inventory_is_complete(self):
        p = subprocess.run([sys.executable, str(TOOL), "--inventory"], cwd=TOOLS.parent, capture_output=True,
                           text=True, timeout=HOST_INVENTORY_TIMEOUT,
                           env={k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"})
        self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr)
        self.assertRegex(p.stdout, r"\n\d+ acts; 0 inventory problems\n")


class Runtime(unittest.TestCase):
    """Layer B (the coordinator's direction on 5a84be7): the traced run carries an audit hook, and every effect a
    test's own frame (or a script it runs) has must be one the inventory accepted at that line: a write of a name it
    gives, a launch of a command it judged, an import of a module it resolves, no exec or compile; every child runs a
    repository file or a script the inventory judges at the launch that started it. GPT's reproducers on 660c1df
    (F1-F7) run for real here, and each is flagged from what ran: with the static rules as they are, and with the
    acceptances the static rules made before each fix added back (--dev-extra-predictions), so the runtime check
    needs none of the static rules; each control passes both ways."""

    def proof(self, extra=None):
        tree = Tree({"fx_runtime.py": RUNTIME, "fx_receiver.py": RUNTIME_RECEIVER, "fx_helpers/mod.py": "X = 1\n",
                     "fx_helpers/lazy.py": "X = 1\n"})
        self.addCleanup(tree.close)
        args = ["--dev", "--jobs", "1", "--timeout", "120"]
        if extra is not None:
            path = tree.dir / "extra.json"
            path.write_text(json.dumps(extra), encoding="utf-8")
            args += ["--dev-extra-predictions", str(path)]
        p = tree.run(*args)
        flagged: dict[str, set] = {}
        for line in p.stdout.splitlines():
            if line.startswith("AUDIT\t"):
                _, case, what = line.split("\t", 2)
                test = case.split(" ")[0].rsplit(".", 2)
                m = re.match(r"tools/fx_\w+\.py:(\d+): ", what)
                flagged.setdefault(f"{test[1]}.{test[2]}", set()).add(
                    int(m.group(1)) if m else "child" if what.startswith("a child ran") else what)
        for lines in flagged.values():  # R36F5's own import of pickle: an event only if no earlier import cached it
            lines.discard(at(RUNTIME, "import pickle  #"))  # (the limit F5 states), so it is no fixed expectation
        return p, flagged

    def expected(self, with_extra: bool) -> dict[str, set]:
        r, v = RUNTIME, RUNTIME_RECEIVER
        child = {"child"}
        return {
            "F1.test_starred_open": {at(r, "open(*[")},
            "F1.test_keyword_unpacked_open": {at(r, '**{"mode": "w"}')},
            "F2.test_another_executable": {at(r, '"python3", "-V"')},
            "F2.test_a_replaced_element": {at(r, "subprocess.run(cmd, capture_output=True)")} | child,
            "F3.test_a_replaced_carrier": {at(r, "os.replace(")} | child,
            "F4.test_a_direct_class_call": {at(r, 'path.write_text("fixture")')},
            "F5.test_a_shadowed_receiver": (set() if with_extra else {at(v, "write_text(C.SCRIPT)")}) | child,
            "F6.test_a_marker_truncating_a_carrier": (set() if with_extra else {at(r, "# RUNTIME F6")}) | child,
            "F7.test_a_forwarded_dynamic_import": {at(r, "return real_import(name")},
            "R36F1.test_a_positional_executable": {at(r, "# RUNTIME R36F1")},
            "R36F10.test_a_truncation": {at(r, "# RUNTIME TRUNCATION")},
            "R36F5.test_a_standard_call_importing_a_repository_module": {at(r, "# RUNTIME R36F5")},
        }

    def test_each_reproducer_is_flagged_from_what_ran_and_each_control_passes(self):
        p, flagged = self.proof()
        self.assertEqual(flagged, self.expected(False), p.stdout[-4000:] + p.stderr[-2000:])
        self.assertEqual(p.returncode, 1)

    def test_the_runtime_check_needs_no_static_rule(self):
        r, v = RUNTIME, RUNTIME_RECEIVER
        rel, rel_v = "tools/fx_runtime.py", "tools/fx_receiver.py"
        f2, f4 = at(r, "subprocess.run(cmd, capture_output=True)"), at(r, 'path.write_text("fixture")')
        f5, f6, f7 = at(v, "write_text(C.SCRIPT)"), at(r, "# RUNTIME F6"), at(r, "return real_import(name")
        r36f1 = at(r, "# RUNTIME R36F1")
        old = [[rel, "launch", f2, f2, ["c-text", "pass"]],  # F2: the list's literal script was judged
               [rel, "write", f4, f4, ["known.txt"]],  # F4: the self call's name was the parameter's only
               [rel_v, "write", f5, f5, ["child.py"]],  # F5: C's own literal was judged the content
               [rel, "write", f6, f6, "*"],  # F6: the marker's write was pinned unnamed
               [rel, "import", f7, f7, "stdlib"],  # F7: the same-named function was exempt, resolving nothing
               [rel, "launch", r36f1, r36f1, ["c-text", "pass"]]]  # r36 F1: the positional program went unread
        p, flagged = self.proof(old)  # F1 and F3: the old rules saw no write at all, so added nothing
        self.assertEqual(flagged, self.expected(True), p.stdout[-4000:] + p.stderr[-2000:])
        self.assertEqual(p.returncode, 1)

    def test_deletes_and_chmods_are_counted_per_test_never_judged(self):
        p, _ = self.proof()
        self.assertRegex(p.stdout, r"RECORDED\ttools\.fx_runtime\.F1\.test_control_named_open\t.*os\.remove \d+")
        tool = load_tool()
        for table in (tool.AUDIT_RECORDED, tool.AUDIT_IGNORED):  # each pinned with its reason
            self.assertTrue(table and all(isinstance(why, str) and len(why) > 10 for why in table.values()), table)
        self.assertFalse(set(tool.AUDIT_RECORDED) & set(tool.AUDIT_JUDGED))
        self.assertFalse(set(tool.AUDIT_IGNORED) & (set(tool.AUDIT_JUDGED) | set(tool.AUDIT_RECORDED)))

    def test_an_event_the_hook_does_not_know_fails_closed_and_a_child_without_the_hook_is_flagged(self):
        tree = Tree({"fx_unknown.py": UNKNOWN_EVENTS})
        self.addCleanup(tree.close)
        p = tree.run("--dev", "--jobs", "1", "--timeout", "120")
        audit = [line for line in p.stdout.splitlines() if line.startswith("AUDIT\t")]
        self.assertTrue(any(f"fx_unknown.py:{at(UNKNOWN_EVENTS, 'os.chdir(')}: os.chdir, an event the hook does not "
                            "judge" in line for line in audit), audit)
        self.assertTrue(any(f"fx_unknown.py:{at(UNKNOWN_EVENTS, 'env={}')}: a Python child started with an "
                            "environment that drops the hook" in line for line in audit), audit)
        self.assertTrue(any(f"fx_unknown.py:{at(UNKNOWN_EVENTS, 'HOLDSHORT_ACT_TRACE=')}: a launch of " in line
                            and "that recorded 0 startup handshakes" in line for line in audit), audit)  # r36 F2
        self.assertFalse([line for line in audit if ".test_control" in line], audit)
        self.assertEqual(p.returncode, 1)


PY = "/usr/bin/python3-fixture"
NAMED = os.path.realpath(PY)  # argv[0]'s identity as the hook takes it at the launch (GPT on c53d5cc, F2)
PYID = [1, 4242]  # the fixture interpreter's identity (st_dev, st_ino), as the hook records it (GPT on dd618a0, F2)
IDS = {"program_id": PYID, "named_id": PYID, "python_id": PYID}
KEEPER_ARGS = ["6", "7", '"C.UTF-8"']  # production's REPORT, CONTROL, LC_CTYPE (GPT on ea76fca, F1)


def with_opens(*records: dict) -> list:
    """The records, each open write followed by the "opened" record the hook now writes once the open returns: the
    identity of the file its descriptor names (its recorded one, or a new file's for none). An open record marked
    "unestablished" stands for one whose file is not established (GPT on 7cc1cbf, F4): left as it is."""
    out = []
    for r in records:
        if r.get("event") == "open" and r.get("kind") == "write" and "open" not in r and not r.get("unestablished"):
            token = "op-" + str(id(r))
            out += [dict(r, open=token), {"event": "opened", "open": token, "file_id": r.get("file_id") or [7, id(r)],
                                          "pid": r.get("pid"), "proc": r.get("proc"), "t": r.get("t")}]
        else:
            out.append({k: v for k, v in r.items() if k != "unestablished"})
    return out


def completed(wr: dict, at: float = 6) -> list:
    """A write record and its completion at `at` (GPT on 7cc1cbf, F1): a synchronous write's verified completion for
    an open, else the wrapped namespace call's return (done)."""
    if wr.get("event") == "open":
        token = "c-" + str(id(wr))
        return [dict(wr, write=token, sync="Path.write_text"),
                {"event": "written", "resolved": wr.get("resolved"), "write": token, "sync": "Path.write_text",
                 "sha": "-", "file_id": [9, 99], "nlink": 1, "pid": wr.get("pid"), "proc": wr.get("proc"), "t": at}]
    token = "o-" + str(id(wr))
    return [dict(wr, op=token), {"event": "done", "op": token, "file_id": [9, 98], "pid": wr.get("pid"),
                                 "proc": wr.get("proc"), "t": at}]


def keeper_reports(w: dict, *lines: dict | None, spawn: str = "s1", closed: bool = True) -> list:
    """The hooked supervisor's reads of the verified keeper's reports, in order, under the keeper launch's own token
    (GPT on ea76fca, F1): each a report, or a timeout (None); then the reader's closing record, every read recorded
    (GPT on 7cc1cbf, F2)."""
    case = w["launch"]["case"]
    out = [{"event": "keeper_read", "spawn": spawn, "seq": k, "pid": 100, "proc": "p", "case": case,
            **({"outcome": "timeout"} if line is None else {"outcome": "report", "report": line})}
           for k, line in enumerate(lines, 1)]
    if closed:
        out.append({"event": "keeper_observed", "spawn": spawn, "reads": len(lines), "recorded": len(lines),
                    "pid": 100, "proc": "p", "case": case})
    return out


def keeper_killed(w: dict, status: int = -15, child: int = 102, spawn: str = "s1") -> list:
    """The keeper's reports of a run its supervisor ended at the timeout, as host_execution reads them: hello (the
    keeper is the launch's child, pid 101), the command's pid, the timeout, and the cleanup report with the command's
    reaped status."""
    return keeper_reports(w, {"keeper": 101}, {"pid": child}, None,
                          {"cleanup": "verified", "detail": "", "exit": status}, spawn=spawn)


def world(case="tools.fx.T.test_a"):
    """A matcher fixture (GPT on eeed58f): a test launch at tools/fx.py:10 of a -c script judged there, its child
    started (pid 101), its handshake, and the child's main code; and the predictions of tools/fx.py."""
    preds = {"tools/fx.py": {"lines": [("launch", 10, 10, ("c", 0))],
                             "templates": [{"first": 20, "code": "pass", "coarse": True, "sentinels": [], "held": []}]}}
    launch = {"event": "subprocess.Popen", "kind": "launch", "class": "test", "file": "tools/fx.py", "line": 10,
              "argv": [PY, "-c", "pass"], "executable": None, "python": PY, "named": NAMED, "unhooked": False,
              "spawn": "s1", "pid": 100, "proc": "p", "case": case, "inside": [], "caller": None, **IDS}
    spawn = {"event": "spawn", "spawn": "s1", "ok": True, "child": 101, "pid": 100, "proc": "p", "case": case}
    shake = {"event": "handshake", "parent": "p", "spawn": "s1", "ppid": 100, "hooked": True, "pid": 101, "proc": "c",
             "case": case, "argv": [PY, "-c", "pass"], "exe_id": PYID}
    main = {"event": "cpython.run_command", "main": "pass\n", "argv": [PY, "-c", "pass"], "text": "pass\n",
            "pid": 101, "proc": "c", "case": case}
    return preds, {"launch": launch, "spawn": spawn, "shake": shake, "main": main}


def tool_operand(command: list) -> str | None:
    """The script a Python command names (as the hook resolves it, the paths here being absolute)."""
    k = 1
    while k < len(command) and command[k].startswith("-") and command[k] != "-c":
        k += 1
    return None if k >= len(command) or command[k] in ("-c", "-m") else command[k]


class Matcher(unittest.TestCase):
    """audit_problems() on records written here: GPT's matcher reproducers on eeed58f, each with its control."""

    def problems(self, preds, records, non_python=None):
        tool = load_tool()
        pinned = {} if non_python is None else {"non_python": non_python}  # the pinned set, a fixture's own if given
        return tool.audit_problems(list(records), preds, "/nonexistent-root", **pinned)[0]

    def test_gpt_r36_f2_a_started_python_child_needs_one_handshake(self):
        preds, w = world()
        self.assertEqual(self.problems(preds, w.values()), [])  # control: started, handshake, judged main
        no_shake = [r for k, r in w.items() if k != "shake"]
        self.assertTrue(any("0 startup handshakes" in p for p in self.problems(preds, no_shake)))
        twice = [*w.values(), dict(w["shake"])]
        self.assertTrue(any("2 startup handshakes" in p for p in self.problems(preds, twice)))
        no_start = [r for k, r in w.items() if k != "spawn"]
        self.assertTrue(any("whose start the hook did not record" in p for p in self.problems(preds, no_start)))
        failed = dict(w["spawn"], ok=False, raised="FileNotFoundError")  # the real wrapper's shape (GPT on f8771df,
        failed.pop("child")  # F6): what it raised, no child, no error
        got = self.problems(preds, [w["launch"], failed])  # a judged Python command that did not start: unexpected
        self.assertTrue(any("that did not start (FileNotFoundError)" in p for p in got), got)
        preds["tools/fx.py"]["lines"].append(("launch", 11, 11, ("unstartable", "holdshort-no-such-command-xyz")))
        missing = dict(w["launch"], line=11, argv=["holdshort-no-such-command-xyz"],
                       executable="holdshort-no-such-command-xyz")
        self.assertEqual(self.problems(preds, [missing, failed]), [])  # control: judged UNSTARTABLE, it raised so
        got = self.problems(preds, [missing, dict(failed, raised="RuntimeError")])
        self.assertTrue(any("that did not start (RuntimeError)" in p for p in got), got)
        broken = {"event": "open", "error": "OSError: no space", "pid": 100, "proc": "p", "case": "tools.fx.T.test_a"}
        got = self.problems(preds, [missing, failed, broken])  # a record the hook could not make: still flagged
        self.assertEqual(["could not make or read" in p for p in got], [True], got)

    def test_gpt_r36_f2_the_code_under_tests_python_children_need_a_handshake_too(self):
        preds, w = world()
        forwarded = dict(w["launch"], kind="elsewhere", **{"class": "repo"})
        for k in ("file", "line", "inside", "caller"):
            forwarded.pop(k)
        got = self.problems(preds, [forwarded, w["spawn"]])
        self.assertTrue(any("by the code under test" in p and "0 startup handshakes" in p for p in got), got)
        preds["tools/fx.py"]["lines"].append(("launch", 10, 10, ("unstartable", "/bin/true")))
        other = dict(forwarded, argv=["/bin/true"], tests=[["test", "tools/fx.py", 10]], program_id=[1, 7],
                     named_id=[1, 7], program="/bin/true")  # another file than the interpreter: pinned here only
        self.assertEqual(self.problems(preds, [other, w["spawn"]], {"/bin/true": "fixture"}), [])  # control: no
        # Python, no handshake, judged; unpinned, refused (GPT on ebcdba2, F2):
        self.assertTrue(any("only the tracing interpreter is supported" in p
                            for p in self.problems(preds, [other, w["spawn"]])))

    def test_r36_f2_a_repository_program_started_without_the_hook_is_counted(self):
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "tools").mkdir()
            (Path(td) / "tools" / "host_keeper.py").write_text("pass\n", encoding="utf-8")
            base = dict(w["launch"], kind="elsewhere", script_sha=hashlib.sha256(b"pass\n").hexdigest(),
                        **{"class": "repo"})
            keeper = str(Path(td) / "tools" / "host_keeper.py")
            for path, sha, flagged in ((keeper, base["script_sha"], False), ("/elsewhere/keeper.py", None, True),
                                       (keeper, hashlib.sha256(b"edited").hexdigest(), True)):  # other bytes
                r = dict(base, argv=[PY, "-E", "-s", path, *KEEPER_ARGS, "--", PY, "-c", "pass"], script_sha=sha,
                         script=path, forward_program_id=PYID, tests=[["test", "tools/fx.py", 10]])
                kid = [dict(w["shake"], ppid=101, pid=102), dict(w["main"], pid=102)]  # the keeper's child, hooked
                tool = load_tool()
                got = tool.audit_problems([r, w["spawn"], *kid], preds, td)[0]
                self.assertEqual(bool(got), flagged, got)

    def test_r36_f2_a_child_stopped_while_installing_the_hook_ran_none_of_its_code(self):
        preds, w = world()
        starting = {"event": "starting", "pid": 101, "ppid": 100, "proc": "c", "parent": "p", "spawn": "s1"}
        ended = {"event": "exit", "child": 101, "status": -9, "spawn": "s1", "pid": 100, "proc": "p",
                 "case": w["launch"]["case"]}
        self.assertEqual(self.problems(preds, [w["launch"], w["spawn"], starting, ended]), [])  # killed, reaped
        got = self.problems(preds, [w["launch"], w["spawn"], starting])  # GPT on f8771df, F1: no end recorded
        self.assertTrue(any("no evidence it ran none of its code" in p for p in got), got)
        got = self.problems(preds, [w["launch"], w["spawn"], dict(starting, ppid=99), ended])  # another's child
        self.assertTrue(any("0 startup handshakes" in p for p in got), got)

    def test_r36_f2_a_repository_program_given_a_python_command_shows_its_child(self):
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "tools").mkdir()
            keeper = str(Path(td) / "tools" / "host_keeper.py")
            Path(keeper).write_text("pass\n", encoding="utf-8")
            launch = dict(w["launch"], kind="elsewhere",
                          argv=[PY, "-E", "-s", keeper, *KEEPER_ARGS, "--", PY, "-c", "pass"],
                          script_sha=hashlib.sha256(b"pass\n").hexdigest(), script=keeper, forward_program_id=PYID,
                          tests=[["test", "tools/fx.py", 10]], **{"class": "repo"})  # reached from the judging line
            child = dict(w["shake"], ppid=101, pid=102)  # the keeper (pid 101) ran the command: pid 102
            tool = load_tool()
            got = tool.audit_problems([launch, w["spawn"]], preds, td)[0]
            self.assertTrue(any("whose child shows 0 hooked starts" in p for p in got), got)
            main = dict(w["main"], pid=102)  # its code (a handshake alone is not a child that ran: GPT on c53d5cc, F1)
            self.assertEqual(tool.audit_problems([launch, w["spawn"], child, main], preds, td)[0], [])  # control

    def test_gpt_r36_f3_a_copy_is_its_original_bytes_not_its_name(self):
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            (Path(td) / "hosts" / "grok" / "brief_route.py").write_text("ORIGINAL = 1\n", encoding="utf-8")
            copy = "/elsewhere/copy/hosts/grok/brief_route.py"
            preds["tools/fx.py"]["lines"].append(("launch", 10, 10, ("py", frozenset({"brief_route.py"}))))
            launch = dict(w["launch"], argv=[PY, copy], script=copy)
            for text, flagged in (("print('harmless')\n", True), ("ORIGINAL = 1\n", False)):  # the copy, control
                main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text=text)
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], main], preds, td)[0]
                self.assertEqual(any(copy in p for p in got), flagged, got)

    def test_r38_f3_an_edited_copy_is_the_last_write_of_its_own_case_and_its_bytes(self):
        """GPT on f8771df, F3: an edited production copy is accepted only on carrier evidence: the last write of
        that path before the child ran, in the child's own case, at a pinned copy-edit line, and the bytes the child
        ran are those that write left. Flagged: an edit in another row, an edit after the child ran, a later edit of
        other content. An untouched copy is compared with the pre-run digest, not the file at match time."""
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("launch", 10, 10, ("py", frozenset({"brief_route.py"}))),
                                          ("write", 12, 12, "*"), ("copy-edit", 12, 12, None)]
        copy = "/elsewhere/copy/hosts/grok/brief_route.py"
        edited, other = "EDITED = 1\n", "OTHER = 1\n"
        sha = {t: hashlib.sha256(t.encode()).hexdigest() for t in (edited, other, "ORIGINAL = 1\n")}
        case = w["launch"]["case"]
        launch = dict(w["launch"], argv=[PY, copy], script=copy)
        main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text=edited, t=3)
        write = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": copy,
                 "resolved": copy, "pid": 100, "proc": "p", "case": case, "inside": [], "caller": None, "t": 1,
                 "write": "w1", "sync": "Path.write_text"}  # a synchronous write (GPT on dd618a0, F3)
        left = {"event": "written", "resolved": copy, "sha": sha[edited], "pid": 100, "proc": "p", "case": case,
                "t": 1.5, "write": "w1", "sync": "Path.write_text", "file_id": [5, 55], "nlink": 1}
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            (Path(td) / "hosts" / "grok" / "brief_route.py").write_text("CHANGED = 2\n", encoding="utf-8")
            head = {os.path.join("hosts", "grok", "brief_route.py"): sha["ORIGINAL = 1\n"]}  # before the run

            def flagged(*records, ran=main):
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], ran, *with_opens(*records)], preds,
                                                 td, head)[0]
                return any(copy in p for p in got)
            self.assertFalse(flagged(write, left))  # control: its case's last write, at the line, what it left
            row = "tools.fx.T.test_a @{\"params\":[\"dict\",[[[\"str\",\"k\"],[\"int\",\"2\"]]]]}"
            self.assertTrue(flagged(dict(write, case=row), dict(left, case=row)))  # another row's edit
            self.assertTrue(flagged(dict(write, t=4), dict(left, t=4.5)))  # an edit after the child ran
            self.assertTrue(flagged(write, left, dict(write, t=2, write="w2"),
                                    dict(left, sha=sha[other], t=2.5, write="w2")))  # then other content
            self.assertFalse(flagged(ran=dict(main, text="ORIGINAL = 1\n")))  # untouched: its pre-run bytes
            self.assertTrue(flagged(ran=dict(main, text="CHANGED = 2\n")))  # the file as it stands now: no copy

    def test_r39_f3_a_copys_bytes_are_its_own_writes_completion(self):
        """GPT on c53d5cc, F3: overlapping writers of one copy. Row B opens it (t=10); row A opens it at its pinned
        copy-edit line (t=20); B's write completes with X (t=21); A's child runs X (t=22), before A's own write
        completed (t=23). The digest is B's, not A's write's: flagged. Also flagged: A's token from another
        process. Control: A's own write completed with X before its child ran."""
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("launch", 10, 10, ("py", frozenset({"brief_route.py"}))),
                                          ("write", 12, 12, "*"), ("copy-edit", 12, 12, None)]
        copy = "/elsewhere/copy/hosts/grok/brief_route.py"
        x = "EDITED_BY_B = 1\n"
        sha = hashlib.sha256(x.encode()).hexdigest()
        a = w["launch"]["case"]
        b = "tools.fx.T.test_a @{\"params\":[\"dict\",[[[\"str\",\"k\"],[\"int\",\"2\"]]]]}"
        launch = dict(w["launch"], argv=[PY, copy], script=copy)
        main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text=x, t=22)
        opened = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": copy,
                  "resolved": copy, "pid": 100, "proc": "p", "inside": [], "caller": None, "sync": "Path.write_text"}
        b_open = dict(opened, case=b, t=10, write="wb")
        a_open = dict(opened, case=a, t=20, write="wa")
        done = {"event": "written", "resolved": copy, "sha": sha, "pid": 100, "proc": "p", "sync": "Path.write_text",
                "file_id": [5, 55], "nlink": 1}
        b_done = dict(done, case=b, t=21, write="wb")
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            head = {os.path.join("hosts", "grok", "brief_route.py"): hashlib.sha256(b"ORIGINAL = 1\n").hexdigest()}

            def flagged(*records):
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], main, *with_opens(*records)], preds,
                                                 td, head)[0]
                return any(copy in p for p in got)
            self.assertTrue(flagged(b_open, a_open, b_done, dict(done, case=a, t=23, write="wa")))  # B's digest
            self.assertTrue(flagged(b_open, a_open, b_done, dict(done, case=a, t=21.5, write="wa", proc="q")))
            self.assertTrue(flagged(b_open, a_open, b_done, dict(done, case=a, t=21.5, write="wa")))  # B overlaps A
            # (GPT on dd618a0, F3: refused since); control: A's own write alone, completed before its child ran
            self.assertFalse(flagged(a_open, dict(done, case=a, t=21.5, write="wa")))

    def test_r40_f3_a_copy_edit_is_a_synchronous_write_no_other_write_overlaps(self):
        """GPT on dd618a0, F3: a copy-edit's bytes are proved only by a synchronous write (Path.write_text or
        write_bytes: its open inside one call, its digest at the call's return), with no other write of that path
        overlapping it. Flagged: a buffered write (no synchronous completion); a writer opened before A and never
        completed; one completed after A opened. Controls: A alone; an earlier writer completed before A opened.
        The real hook marks a Path.write_text's open and completion with one token, and a buffered open not."""
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("launch", 10, 10, ("py", frozenset({"brief_route.py"}))),
                                          ("write", 12, 12, "*"), ("copy-edit", 12, 12, None)]
        copy = "/elsewhere/copy/hosts/grok/brief_route.py"
        x = "EDITED = 1\n"
        sha = hashlib.sha256(x.encode()).hexdigest()
        case = w["launch"]["case"]
        launch = dict(w["launch"], argv=[PY, copy], script=copy)
        main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text=x, t=22)
        a_open = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": copy,
                  "resolved": copy, "pid": 100, "proc": "p", "inside": [], "caller": None, "case": case, "t": 20,
                  "write": "wa", "sync": "Path.write_text"}
        a_done = {"event": "written", "resolved": copy, "sha": sha, "pid": 100, "proc": "p", "case": case, "t": 21,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55], "nlink": 1}
        b_open = dict(a_open, t=5, write="wb")
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            head = {os.path.join("hosts", "grok", "brief_route.py"): hashlib.sha256(b"ORIGINAL = 1\n").hexdigest()}

            def flagged(*records):
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], main, *with_opens(*records)], preds,
                                                 td, head)[0]
                return any(copy in p for p in got)
            buffered = {k: v for k, v in a_open.items() if k != "sync"}
            self.assertTrue(flagged(buffered, {k: v for k, v in a_done.items() if k != "sync"}))  # buffered
            self.assertTrue(flagged(b_open, a_open, a_done))  # B opened before A, never completed
            self.assertTrue(flagged(b_open, dict(a_done, t=20.5, write="wb", sha="b"), a_open, a_done))  # B ends late
            self.assertFalse(flagged(a_open, a_done))  # control: A alone
            self.assertFalse(flagged(b_open, dict(a_done, t=6, write="wb", sha="b"), a_open, a_done))  # B done before
        with tempfile.TemporaryDirectory() as td:  # the real hook, in a child process
            out = Path(td) / "trace"
            out.mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("from pathlib import Path\\n"
                             "Path({td!r}, 'a.py').write_text('A = 1\\\\n')\\n"
                             "f = open({td!r} + '/b.py', 'w')\\n"
                             "f.write('B = 1\\\\n')\\n"
                             "f.close()\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            a_py, b_py = os.path.realpath(Path(td, "a.py")), os.path.realpath(Path(td, "b.py"))
            opens = {r["resolved"]: r for r in records if r.get("event") == "open" and r.get("kind") == "write"}
            done = [r for r in records if r.get("event") == "written" and r.get("resolved") == a_py]
            self.assertEqual(opens[a_py].get("sync"), "Path.write_text", opens[a_py])
            self.assertEqual([(r["write"], r["sync"], r["sha"]) for r in done],
                             [(opens[a_py]["write"], "Path.write_text", hashlib.sha256(b"A = 1\n").hexdigest())])
            self.assertNotIn("sync", opens[b_py])  # a buffered write: no synchronous completion

    def test_r39_f4_every_launch_runs_the_program_its_command_names(self):
        """GPT on c53d5cc, F4: a launch by a byte-verified production copy (class "code", attributed to nothing: a
        copy of the code under test) whose program is not the one its command names. Checked for every launch
        record before any attribution or exemption: flagged. Control: the same launch, one program."""
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            (Path(td) / "hosts" / "grok" / "brief_route.py").write_text("ORIGINAL = 1\n", encoding="utf-8")
            copy = "/elsewhere/copy/hosts/grok/brief_route.py"
            preds["tools/fx.py"]["lines"].append(("launch", 10, 10, ("py", frozenset({"brief_route.py"}))))
            launch = dict(w["launch"], argv=[PY, copy], script=copy)
            main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text="ORIGINAL = 1\n")
            inner = {"event": "subprocess.Popen", "kind": "launch", "class": "code", "file": copy, "line": 1,
                     "argv": ["/bin/echo", "x"], "executable": "/bin/sh", "program": "/bin/sh", "named": "/bin/echo",
                     "python": PY, "unhooked": False, "spawn": "s9", "pid": 101, "proc": "c",
                     "case": w["launch"]["case"], "inside": [], "caller": None, "program_id": [1, 7],
                     "named_id": [1, 8], "python_id": PYID}
            started = dict(w["spawn"], spawn="s9", child=103, pid=101, proc="c")
            pin = {"/bin/sh": "fixture", "/bin/echo": "fixture"}  # pinned here only (GPT on ebcdba2, F2)
            base = [launch, w["spawn"], w["shake"], main, started]
            got = load_tool().audit_problems([*base, inner], preds, td, non_python=pin)[0]
            self.assertTrue(any("is not the one its command names" in p for p in got), got)
            same = dict(inner, executable=None, program="/bin/echo")  # control: the program its command names
            self.assertEqual(load_tool().audit_problems([*base, same], preds, td, non_python=pin)[0], [])

    def test_gpt_r36_f3_a_carrier_is_the_file_its_test_wrote(self):
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("write", 12, 12, ("child.py",)), ("carrier", 12, 12, "pass"),
                                          ("launch", 14, 14, ("py", frozenset({"child.py"})))]
        preds["tools/fy.py"] = {"lines": [], "templates": [
            {"first": 30, "code": "print(2)", "coarse": True, "sentinels": [], "held": []}]}
        preds["tools/fx.py"]["lines"] += [("write", 13, 13, ("child.py",)), ("write", 15, 15, ("child.py",)),
                                          ("carrier", 15, 15, "print(2)")]
        preds["tools/fx.py"]["templates"].append(
            {"first": 40, "code": "print(2)", "coarse": True, "sentinels": [], "held": []})
        a, b = "/t/a/child.py", "/t/b/child.py"
        write = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": a,
                 "resolved": a, "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None,
                 "t": 1}
        for path, text, flagged in ((b, "print(2)", True), (a, "pass", False)):  # another same-named file; control
            launch = dict(w["launch"], line=14, argv=[PY, path], script=path)
            main = dict(w["main"], event="cpython.run_file", main=path, argv=[PY, path], text=text, t=3)
            got = self.problems(preds, [write, launch, w["spawn"], w["shake"], main])
            self.assertEqual(any("a child ran" in p for p in got), flagged, got)
        launch = dict(w["launch"], line=14, argv=[PY, a], script=a)
        main = dict(w["main"], event="cpython.run_file", main=a, argv=[PY, a], text="pass", t=3)
        rewritten = dict(write, line=13, t=2)  # the same path written again, at a line judging no script
        later = dict(write, line=15, t=2)  # a later judged write of other content: the child ran the first's
        after = dict(write, line=13, t=4)  # a write after the child started: not before it
        for extra, flagged in ((rewritten, True), (later, True), (after, False)):
            got = self.problems(preds, [write, extra, launch, w["spawn"], w["shake"], main])
            self.assertEqual(any("a child ran" in p for p in got), flagged, (extra, got))

    def test_gpt_r36_f3_a_child_is_tied_to_its_own_cases_launch(self):
        preds, w = world()
        other = dict(w["main"], pid=103, case="tools.fx.T.test_b")  # no launch of test_b started it
        got = self.problems(preds, [*w.values(), other])
        self.assertTrue(any("tools.fx.T.test_b" in p and "no launch of its own case" in p for p in got), got)
        self.assertFalse([p for p in got if "test_a" in p], got)

    def test_r36_f3_a_child_of_an_unhooked_repository_program_is_tied_to_that_programs_launch(self):
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "tools").mkdir()
            keeper = str(Path(td) / "tools" / "host_keeper.py")
            Path(keeper).write_text("pass\n", encoding="utf-8")
            launch = dict(w["launch"], kind="elsewhere",
                          argv=[PY, "-E", "-s", keeper, *KEEPER_ARGS, "--", PY, "-c", "pass"],
                          script_sha=hashlib.sha256(b"pass\n").hexdigest(), tests=[["test", "tools/fx.py", 10]],
                          script=keeper, forward_program_id=PYID, **{"class": "repo"})
            shake = dict(w["shake"], ppid=101, pid=102)  # the keeper (pid 101) kept the parent's token, not its own
            main = dict(w["main"], pid=102)
            got = load_tool().audit_problems([launch, w["spawn"], shake, main], preds, td)[0]
            self.assertEqual(got, [])
            other = dict(main, text="print(3)\n", main="print(3)\n")  # a script no launch judges
            got = load_tool().audit_problems([launch, w["spawn"], shake, other], preds, td)[0]
            self.assertTrue(any("a child ran" in p for p in got), got)

    def keeper(self, td: str, w: dict, given: list, line: int = 10) -> dict:
        """The keeper (a repository program the code under test started without the hook, its bytes the head's),
        reached from tools/fx.py:line, given a command after "--"."""
        (Path(td) / "tools").mkdir(exist_ok=True)
        path = str(Path(td) / "tools" / "host_keeper.py")
        Path(path).write_text("pass\n", encoding="utf-8")
        operand = tool_operand(given)
        return dict(w["launch"], kind="elsewhere", argv=[PY, "-E", "-s", path, *KEEPER_ARGS, "--", *given],
                    script_sha=hashlib.sha256(b"pass\n").hexdigest(), tests=[["test", "tools/fx.py", line]],
                    script=path, forward_script=operand, forward_program_id=PYID if given[:1] == [PY] else None,
                    forward_missing=given[:1] != [PY], **{"class": "repo"})  # no other program found (F2)

    def test_r37_f12_a_forwarded_command_of_no_python_program_is_one_its_origin_judged(self):
        preds, w = world()
        preds["tools/fx.py"]["lines"].append(("launch", 11, 11, ("unstartable", "holdshort-x")))
        with tempfile.TemporaryDirectory() as td:
            for given, line, flagged in ((["holdshort-x"], 11, False), (["holdshort-y"], 11, True),
                                         (["holdshort-x", "-v"], 11, True), (["holdshort-x"], 10, True)):
                k = self.keeper(td, w, given, line)
                got = load_tool().audit_problems([k, w["spawn"]], preds, td)[0]
                self.assertEqual(any("a command of no Python program" in p for p in got), flagged, (given, line, got))

    def test_r37_f12_a_forwarded_hooked_child_runs_what_its_origin_judged(self):
        preds, w = world()
        preds["tools/fx.py"]["lines"].append(("launch", 30, 30, ("c", 1)))  # judged at another line of the suite
        preds["tools/fx.py"]["templates"].append(
            {"first": 31, "code": "print(3)", "coarse": True, "sentinels": [], "held": []})
        with tempfile.TemporaryDirectory() as td:
            for text, line, flagged in (("pass", 10, False), ("print(3)", 10, True), ("print(3)", 30, False),
                                        ("pass", 12, True)):  # a line judging no command
                k = self.keeper(td, w, [PY, "-c", text], line)
                shake = dict(w["shake"], ppid=101, pid=102)
                main = dict(w["main"], pid=102, main=text + "\n", text=text + "\n", argv=[PY, "-c", text])
                got = load_tool().audit_problems([k, w["spawn"], shake, main], preds, td)[0]
                self.assertEqual(any("no script the inventory judges" in p for p in got), flagged, (text, line, got))

    def test_r37_f12_a_child_running_a_repository_file_runs_the_heads_bytes(self):
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            k = self.keeper(td, w, [PY, str(Path(td) / "tools" / "host_keeper.py")])
            shake = dict(w["shake"], ppid=101, pid=102)
            for text, flagged in (("pass\n", False), ("print('edited')\n", True)):
                main = dict(w["main"], pid=102, event="cpython.run_file",
                            main=str(Path(td) / "tools" / "host_keeper.py"),
                            text=text, argv=[PY, str(Path(td) / "tools" / "host_keeper.py")])
                got = load_tool().audit_problems([k, w["spawn"], shake, main], preds, td)[0]
                self.assertEqual(any("whose bytes are not that file's at the head" in p for p in got), flagged, got)

    def test_r38_f1_one_chain_per_child_through_the_keeper(self):
        """GPT on f8771df, F1: a keeper's child with two handshakes; a child running another head script than its
        launch gave; a repository-file child whose launch is another case's; a direct child whose argv is not its
        launch's; the keeper's start-only child with no recorded end. Controls: each as its launch gave it."""
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "tools").mkdir()
            a, b = str(Path(td) / "tools" / "a.py"), str(Path(td) / "tools" / "b.py")
            Path(a).write_text("A = 1\n", encoding="utf-8")
            Path(b).write_text("B = 1\n", encoding="utf-8")
            k = self.keeper(td, w, [PY, a])
            shake = dict(w["shake"], ppid=101, pid=102)
            main = dict(w["main"], pid=102, event="cpython.run_file", main=a, text="A = 1\n", argv=[PY, a])
            tool = load_tool()

            def got(*records):
                return tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
            self.assertEqual(got(shake, main), [])  # control: the head script its launch gave
            self.assertTrue(any("2 startup handshakes" in p for p in got(shake, dict(shake), main)))
            other = dict(main, main=b, text="B = 1\n", argv=[PY, b])  # another head file than the one given
            self.assertTrue(any("where its launch gave" in p for p in got(shake, other)), got(shake, other))
            late = [dict(k, case="tools.fx.T.test_b"), w["spawn"], shake, main]  # its launch: another case's
            found = tool.audit_problems(late, preds, td)[0]
            self.assertTrue(any("the launch that started it is another case's" in p for p in found), found)
            k2 = self.keeper(td, w, [PY, "-c", "pass"])
            start = {"event": "starting", "pid": 102, "ppid": 101, "proc": "g", "parent": "p", "spawn": "s1"}
            ended = {"event": "exit", "child": 101, "status": -9, "spawn": "s1", "pid": 100, "proc": "p",
                     "case": k2["case"]}
            stopped = tool.audit_problems([k2, w["spawn"], start], preds, td)[0]
            self.assertTrue(any("no report of the keeper's shows it killed" in p for p in stopped), stopped)
            self.assertTrue(any("no report of the keeper's shows it killed" in p for p in
                                tool.audit_problems([k2, w["spawn"], start, ended], preds, td)[0]))  # the keeper's
            # own exit is no evidence of its child's end (GPT on ea76fca, F1); control: its report of its child killed
            self.assertEqual(tool.audit_problems([k2, w["spawn"], start, *keeper_killed(w, -15)], preds,
                                                 td)[0], [])
        bad = dict(w["main"], argv=[PY, "-c", "pass", "extra"])  # a direct child: not the command its launch gave
        found = self.problems(preds, [w["launch"], w["spawn"], w["shake"], bad])
        self.assertTrue(any("where its launch gave" in p for p in found), found)

    def test_r39_f1_a_handshake_completes_to_its_main_or_its_launchs_end(self):
        """GPT on c53d5cc, F1: a child whose handshake is recorded but neither its main code nor its launch's end
        (direct, and through the keeper); an end recorded under another launch's token for the same pid; two main
        codes in one process. Controls: the main code, or the end under its own launch's token."""
        preds, w = world()
        case = w["launch"]["case"]
        ended = {"event": "exit", "child": 101, "status": -9, "spawn": "s1", "pid": 100, "proc": "p", "case": case}
        silent = [w["launch"], w["spawn"], w["shake"]]  # hooked, then nothing: no main code, no end
        got = self.problems(preds, silent)
        self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
        self.assertEqual(self.problems(preds, [*silent, ended]), [])  # control: its launch's end
        reused = dict(ended, spawn="s0")  # the same pid, another launch's end (a pid the system reused)
        got = self.problems(preds, [*silent, reused])
        self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
        self.assertEqual(self.problems(preds, w.values()), [])  # control: its main code
        got = self.problems(preds, [*w.values(), dict(w["main"])])  # two main codes in one process
        self.assertTrue(any("recorded a second main code" in p for p in got), got)
        with tempfile.TemporaryDirectory() as td:
            k = self.keeper(td, w, [PY, "-c", "pass"])
            shake = dict(w["shake"], ppid=101, pid=102)
            main = dict(w["main"], pid=102)
            tool = load_tool()
            self.assertEqual(tool.audit_problems([k, w["spawn"], shake, main], preds, td)[0], [])  # control
            got = tool.audit_problems([k, w["spawn"], shake], preds, td)[0]  # through the keeper: hooked, nothing
            self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
            self.assertEqual(tool.audit_problems([k, w["spawn"], shake, *keeper_killed(w, -9)], preds, td)[0],
                             [])  # control: the keeper's end, its launch's token

    def test_r42_f1_only_the_verified_keeper_and_its_report_close_a_forwarded_child(self):
        """GPT on ea76fca, F1: another repository script at the head's bytes, launched with "--" and the same
        forwarded Python command, whose child completes its handshake, runs no main code, and is closed only by that
        script's exit: flagged (only tools/host_keeper.py, in production's form, is the keeper). The keeper itself,
        killed before its cleanup (its exit recorded, no report of its child's end): flagged; host_keeper.py in
        another argv form: no keeper. Control: the keeper's own report of its child killed."""
        preds, w = world()
        grand = dict(w["shake"], ppid=101, pid=102, proc="g")  # the forwarded command's child, hooked, no main code
        end = {"event": "exit", "child": 101, "status": -9, "spawn": "s1", "pid": 100, "proc": "p",
               "case": w["launch"]["case"]}  # the intermediate's own end
        with tempfile.TemporaryDirectory() as td:
            tool = load_tool()
            k = self.keeper(td, w, [PY, "-c", "pass"])
            other = str(Path(td) / "tools" / "launcher.py")
            Path(other).write_text("pass\n", encoding="utf-8")  # a head file too, but not the keeper
            imposter = dict(k, argv=[PY, "-E", "-s", other, *KEEPER_ARGS, "--", PY, "-c", "pass"], script=other)
            got = tool.audit_problems([imposter, w["spawn"], grand, end], preds, td)[0]
            self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
            got = tool.audit_problems([k, w["spawn"], grand, end], preds, td)[0]  # killed before its cleanup
            self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
            short = dict(k, argv=[PY, "-E", "-s", k["script"], "--", PY, "-c", "pass"])  # not production's form
            got = tool.audit_problems([short, w["spawn"], grand, *keeper_killed(w, -9)], preds, td)[0]
            self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
            self.assertEqual(tool.audit_problems([k, w["spawn"], grand, *keeper_killed(w, -9)], preds,
                                                 td)[0], [])  # control: the keeper's report of its child killed

    def test_r42_f1_the_keepers_reports_are_observed_without_change_and_read_in_order(self):
        """The coordinator's option R (GPT on ea76fca, F1): the hook observes host_execution's _KeeperRun and
        _Reports for the keeper's launch only. The wrappers return what the originals return (a report, None, {} at
        EOF or for a malformed line) and raise what they raise, and record a run's reports only once its reader is
        bound to a recorded keeper launch. Only production's keeper form is observed. The matcher reads a launch's
        reports as one coherent sequence: a keeper killed before its exit report, reports out of order or duplicated,
        a start-only child reported exiting 0, an exit report and a cleanup report that disagree, two exit reports,
        two cleanup reports, and a cleanup before an exit are each flagged. Controls: the coherent sequence; an exit
        report then a cleanup report that agree (production sends both: host_keeper.py:189, :211, :214)."""
        import types
        tool = load_tool()

        class Reports:
            def __init__(self, script):
                self.script = list(script)

            def next(self, until):
                item = self.script.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item

            def close(self):
                self.closed = True

        class KeeperRun:
            def __init__(self, keeper, control, reports, out, err, grace_s):
                if control == "bad":
                    raise ValueError("bad control")
                self.keeper, self.reports = keeper, reports

        script = [{"keeper": 101}, None, {}, {}, {"pid": 102}, OSError(5, "io")]

        def outcomes(reader):
            got = []
            for _ in script:
                try:
                    got.append(("ok", reader.next(1.0)))
                except BaseException as e:
                    got.append(("raised", type(e), e.args))
            return got
        plain = outcomes(Reports(script))
        with tempfile.TemporaryDirectory() as td:
            fd = os.open(os.path.join(td, "audit.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            saved = dict(tool._AUDIT)
            try:
                tool._AUDIT.update(fd=fd, proc="p", keepers={"k1"})
                names = {"_KeeperRun": KeeperRun, "_Reports": Reports}
                tool._keeper_observe(names)
                keeper = types.SimpleNamespace(_holdshort_spawn="k1")
                reader = Reports(script)
                KeeperRun(keeper, 7, reader, None, None, 1.0)
                self.assertEqual(outcomes(reader), plain)  # the same returns and exceptions
                reader.close()
                with self.assertRaises(ValueError):
                    KeeperRun(keeper, "bad", Reports([]), None, None, 1.0)  # the same exception
                unbound = Reports(script)
                self.assertEqual(outcomes(unbound), plain)  # not a keeper's: nothing recorded
            finally:
                tool._AUDIT.clear()
                tool._AUDIT.update(saved)
                os.close(fd)
            recorded = [json.loads(x) for x in Path(td, "audit.jsonl").read_text().splitlines()]
        self.assertEqual([(r["spawn"], r.get("seq"), r.get("outcome"), r.get("report")) for r in recorded],
                         [("k1", 1, "report", {"keeper": 101}), ("k1", 2, "timeout", None), ("k1", 3, "empty", None),
                          ("k1", 4, "empty", None), ("k1", 5, "report", {"pid": 102}), ("k1", 6, "raised", None),
                          ("k1", None, None, None)])  # every read (GPT on 7cc1cbf, F2), then the closing record
        self.assertEqual((recorded[-1]["reads"], recorded[-1]["recorded"]), (6, 6))
        keeper_argv = [PY, "-E", "-s", "/t/tools/host_keeper.py", *KEEPER_ARGS, "--", PY, "-c", "pass"]
        self.assertTrue(tool._keeper_form(keeper_argv))
        for other in ([PY, "-E", "-s", "/t/tools/launcher.py", *KEEPER_ARGS, "--", PY],
                      [PY, "-E", "-s", "/t/tools/host_keeper.py", "--", PY, "-c", "pass"], [PY, "-c", "pass"]):
            self.assertFalse(tool._keeper_form(other), other)  # no observer for any other launch
        preds, w = world()
        start = {"event": "starting", "pid": 102, "ppid": 101, "proc": "g", "parent": "p", "spawn": "s1"}
        with tempfile.TemporaryDirectory() as td:
            k = self.keeper(td, w, [PY, "-c", "pass"])

            def flagged(*reports):
                got = load_tool().audit_problems([k, w["spawn"], start, *reports], preds, td)[0]
                return any("no report of the keeper's shows it killed" in p for p in got)
            ends = ({"keeper": 101}, {"pid": 102})
            self.assertTrue(flagged(*keeper_reports(w, *ends)))  # killed before its exit report
            done = keeper_killed(w)
            self.assertTrue(flagged(dict(done[1], seq=1), dict(done[0], seq=2), *done[2:]))  # the pid before the hello
            self.assertTrue(flagged(dict(done[1], seq=1), *done[1:]))  # duplicated
            self.assertTrue(flagged(*keeper_killed(w, 0)))  # a start-only child reported exiting 0
            gone, clean = {"exit": -15}, {"cleanup": "verified", "detail": "", "exit": -15}
            self.assertFalse(flagged(*keeper_reports(w, *ends, gone, clean)))  # control: both, agreeing
            for tail in ([gone, dict(clean, exit=-9)], [gone, gone], [clean, clean], [gone, gone, clean],
                         [gone, clean, clean], [clean, gone]):
                self.assertTrue(flagged(*keeper_reports(w, *ends, *tail)), tail)  # disagreeing, doubled, reordered
            self.assertFalse(flagged(*done))  # control: the coherent sequence, its child killed

    def test_r48_f3_a_path_candidate_skipped_part_way_is_a_modeled_skip_or_unproved(self):
        """GPT on 48447fa, F3: the PATH loop collected every candidate's dependencies but checked the proof of the one
        found only: a candidate before it whose walk failed part way (an absent first PATH directory: ENOENT before the
        last component) was dropped without a word. Now a candidate skipped part way is supported only as the kernel
        skips it: a missing or non-directory component (ENOENT, ENOTDIR) the raw lookup of the exact string confirms,
        its names walked to that component and the directories before it kept as dependencies; any other failure (a
        link loop, ELOOP) leaves the launch unproved. The absent first directory: no refusal, and a directory made at
        its name during the launch is refused; a PATH entry that is a file: no refusal; a link loop before the program
        found: unproved. Control: the program found, proved."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            os.mkdir(os.path.join(td, "late"))
            Path(td, "late", "prog").write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(Path(td, "late", "prog"), 0o755)
            Path(td, "afile").write_text("", encoding="utf-8")
            os.symlink("loop", Path(td, "loop"))
            late, absent = os.path.join(td, "late"), os.path.join(td, "absent")

            def lookup(*entries):
                return tool._launch_identity(None, ["prog"], td, {"PATH": os.pathsep.join(entries)})
            skipped = lookup(absent, late)
            self.assertEqual(skipped["program"], os.path.join(late, "prog"))  # the control: the program found
            self.assertNotIn("program", skipped.get("unproved", []))  # a missing directory: a modeled skip
            self.assertIn(absent, skipped["routes"])  # its first failed component, a dependency
            made = {"event": "os.mkdir", "kind": "recorded", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11,
                    "change": True, "target": absent, "names": [absent], "ids": []}
            r = dict(k, routes=skipped["routes"], route_ids=skipped.get("route_ids", []))
            got = tool.audit_problems([r, w["spawn"], *completed(made, at=12)], preds, td)[0]
            self.assertTrue(any("a program it relies on" in p for p in got))  # made during the launch: refused
            self.assertNotIn("program", lookup(os.path.join(td, "afile"), late).get("unproved", []))  # ENOTDIR
            self.assertIn("program", lookup(os.path.join(td, "loop"), late).get("unproved", []))  # GPT's class: an
            # unmodeled failure (ELOOP) of a candidate before the one found

    def test_r48_f2_a_link_to_the_root_ends_the_walk_at_the_root(self):
        """GPT on 48447fa, F2: the walk's restart at an absolute link target discarded the root's identity, so a link
        to "/" with nothing after it ended on the previous directory's identity, the raw lookup (the root's) disagreed,
        and a valid working directory was unproved. Now the restart records the root (its identity, among the
        directories walked) as where the walk is. A terminal link to "/" as the working directory, by its absolute and
        its relative spelling: proved; an absolute target with components after it: proved, its object the raw
        lookup's."""
        tool = load_tool()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            os.symlink("/", Path(td, "root"))
            root = os.stat("/")
            for spelling in (os.path.join(td, "root"), os.path.relpath(os.path.join(td, "root"))):
                names, dirs, files, proved = tool._walk(spelling, search=True)
                self.assertTrue(proved, spelling)  # GPT's: a valid working directory
                self.assertIn([root.st_dev, root.st_ino], dirs)
                got = tool._launch_identity(sys.executable, [sys.executable, "-c", "pass"], spelling, None)
                self.assertNotIn("cwd", got.get("unproved", []), spelling)
            real = os.path.realpath(sys.executable)
            through = os.path.join(td, "root") + real  # the absolute target, then the interpreter's components
            names, dirs, files, proved = tool._walk(through)
            st = os.stat(real)
            self.assertTrue(proved)
            self.assertIn([st.st_dev, st.st_ino], files)

    def test_r49_f3_a_forwarded_command_killed_before_its_hook_ran_none_of_its_code(self):
        """#187's trial of 6208d75: the watchdog's "timeout" row (--timeout 0.1) ended the keeper's command 0.09 ms
        after the keeper reported its start (the keeper's own startup had used the rest of the 0.1 s under load), so
        the child left no record at all, and "0 hooked starts" was flagged. Reproduced: 2 of 3 traced runs of that
        test under eight busy loops. Now a command with no record is accepted only on positive evidence that it would
        have written the hook's starting record before any code of its own: the keeper launch's environment
        hook-ready as the launch was made, the tracing interpreter given -c first, and the keeper's coherent report
        of the command's reaped status, a signal's. The trial's evidence, exactly: accepted, counted. Controls, each
        flagged: an environment not hook-ready or not recorded; an option before -c; a status not a signal's; no
        coherent report."""
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            given = [PY, "-c", "import time; time.sleep(10)"]
            k = dict(self.keeper(td, w, given), hook_ready=True)
            trial = [k, w["spawn"], *keeper_killed(w)]  # hello, the command's pid, the timeout, cleanup (exit -15)
            got, counts = load_tool().audit_problems(trial, preds, td)[:2]
            self.assertEqual(got, [])  # the trial's: no start, no handshake, killed
            self.assertEqual(counts[w["launch"]["case"].split(" ")[0]]["Python command stopped before its hook"], 1)
            for label, records in (
                    ("not hook-ready", [dict(k, hook_ready=False), w["spawn"], *keeper_killed(w)]),
                    ("not recorded", [dict(k, hook_ready=None), w["spawn"], *keeper_killed(w)]),
                    ("an option first", [dict(self.keeper(td, w, [PY, "-E", *given[1:]]), hook_ready=True),
                                         w["spawn"], *keeper_killed(w)]),
                    ("-S", [dict(self.keeper(td, w, [PY, "-S", *given[1:]]), hook_ready=True), w["spawn"],
                            *keeper_killed(w)]),
                    ("an exit", [k, w["spawn"], *keeper_killed(w, status=0)]),
                    ("hook failed", [k, w["spawn"], *keeper_killed(w, status=97)]),
                    ("no report", [k, w["spawn"]]),
                    ("an open report", [k, w["spawn"], *keeper_killed(w)[:-1]])):
                with self.subTest(label=label):
                    got = load_tool().audit_problems(records, preds, td)[0]
                    self.assertTrue(any("whose child shows 0 hooked starts" in p for p in got), got)

    def test_r49_f3_a_hook_ready_environment_runs_nothing_before_the_hook(self):
        """The evidence behind #187's trial fix: a hook-ready environment is exactly the trace's site directory on
        PYTHONPATH, this trace directory, and no PYTHON* variable but HOOK_ENV. The harness gave children PYTHONPATH
        "<site>:", whose empty entry CPython makes the working directory, searched before the standard library: an
        encodings package there runs before site, and so before the hook (shown on a real process); _hook_path now
        gives no empty entry."""
        tool = load_tool()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            site = os.path.join(td, "trace", "site")
            self.assertEqual(tool._hook_path(site, None), site)
            self.assertEqual(tool._hook_path(site, ""), site)
            self.assertEqual(tool._hook_path(site, "/a::/b:"), os.pathsep.join([site, "/a", "/b"]))
            os.makedirs(site)
            os.makedirs(os.path.join(td, "cwd", "encodings"))
            marker = os.path.join(td, "ran")
            Path(td, "cwd", "encodings", "__init__.py").write_text(
                f"import os\nos.close(os.open({marker!r}, os.O_CREAT | os.O_WRONLY, 0o600))\nraise SystemExit(5)\n",
                encoding="utf-8")  # before site, no builtins.open yet: os alone
            base = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON") and k != "OPENROUTER_API_KEY"}
            for path, ran in ((site + os.pathsep, True), (tool._hook_path(site, ""), False)):  # the old, the new
                with self.subTest(path=path):
                    subprocess.run([sys.executable, "-c", "pass"], cwd=os.path.join(td, "cwd"), timeout=60,
                                   env=dict(base, PYTHONPATH=path), capture_output=True)
                    self.assertEqual(os.path.exists(marker), ran)
                    if ran:
                        os.remove(marker)
            saved = tool._AUDIT.get("site")
            tool._AUDIT["site"] = site
            try:
                ready = dict(base, PYTHONPATH=site, HOLDSHORT_ACT_TRACE=os.path.dirname(site), PYTHONUNBUFFERED="1")
                self.assertTrue(tool._audit_hook_ready(ready))
                for change in ({"PYTHONPATH": site + os.pathsep}, {"PYTHONPATH": "/a" + os.pathsep + site},
                               {"HOLDSHORT_ACT_TRACE": td}, {"PYTHONWARNINGS": "error"}, {"PYTHONSTARTUP": "/x.py"},
                               {"PYTHONHOME": td}):
                    with self.subTest(change=change):
                        self.assertFalse(tool._audit_hook_ready(dict(ready, **change)))
                self.assertFalse(tool._audit_hook_ready({k: v for k, v in ready.items() if k != "PYTHONPATH"}))
                self.assertTrue(tool._audit_hook_ready({os.fsencode(k): os.fsencode(v) for k, v in ready.items()}))
            finally:
                tool._AUDIT["site"] = saved

    def test_r49_f2_a_forwarded_missing_relative_program_is_looked_up_as_the_child_spells_it(self):
        """GPT on 6208d75, F2: the forwarded command's absence check joined the working directory's spelling to a
        relative operand and looked that longer string up: near the whole-path limit, with a missing last component,
        the child's lookup and the walk agree on ENOENT while the joined lookup fails with ENAMETOOLONG, so the lookup
        was unknown and the proved absence not recorded. Now a relative operand is looked up from the directory the
        child enters (its descriptor), as given. Launch-level: the boundary operand is a positive absence, its walk
        proved. Controls: the short spelling; the program made there (found: an identity, no absence)."""
        import errno
        tool = load_tool()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            name = "./" * ((4093 - len("holdshort-x")) // 2) + "holdshort-x"
            self.assertTrue(len(name) < 4096 < len(td) + 1 + len(name))
            fd = os.open(td, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(FileNotFoundError):  # the child's own lookup: ENOENT
                    os.stat(name, dir_fd=fd)
            finally:
                os.close(fd)
            with self.assertRaises(OSError) as caught:  # the joined spelling: too long for one lookup
                os.stat(os.path.join(td, name))
            self.assertEqual(caught.exception.errno, errno.ENAMETOOLONG)
            env = {"PATH": os.path.join(td, "bin")}
            for operand in (name, "./holdshort-x"):
                with self.subTest(operand=len(operand)):
                    got = tool._launch_identity(None, [PY, "k.py", "--", operand], td, env)
                    self.assertNotIn("forward_program", got.get("unproved", []))
                    self.assertEqual((got.get("forward_lookup"), got["forward_missing"]), ("absent", True))  # GPT's
            Path(td, "holdshort-x").write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(Path(td, "holdshort-x"), 0o755)
            got = tool._launch_identity(None, [PY, "k.py", "--", name], td, env)
            st = os.stat(Path(td, "holdshort-x"))
            self.assertEqual((got["forward_program_id"], got["forward_missing"]), ([st.st_dev, st.st_ino], False))

    def test_r49_f1_a_relative_script_link_has_the_absolute_spellings_identity_and_digest(self):
        """GPT on 6208d75, F1: the relative script's digest was read by a completion's open (O_NOFOLLOW), so a
        relative script whose last component is a link had a proved walk and its identity but no digest, while its
        absolute spelling hashed the file it names: a relative link to the unchanged keeper, with a working directory
        given, was no repository program. Now a launch's operand is read as the child's own lookup reads it (a last
        link followed, from the directory entered), bounded to a regular file, and only when the descriptor opened is
        the object the proved walk identified. Paired: the relative and the absolute spelling, the same identity and
        digest, both a repository program. Controls: an identity other than the walk's gives no digest; a line's
        written digest (a completion's) still never reads through a last link."""
        tool = load_tool()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            Path(td, "s.py").write_text("pass\n", encoding="utf-8")
            os.symlink("s.py", os.path.join(td, "l.py"))
            st = os.stat(Path(td, "s.py"))
            sha = hashlib.sha256(b"pass\n").hexdigest()
            head = {"s.py": sha}
            for operand in ("l.py", os.path.join(td, "l.py")):
                with self.subTest(operand=operand):
                    got = tool._launch_identity(PY, [PY, operand], td, None)
                    self.assertEqual(got.get("unproved", []), [])
                    self.assertEqual((got["script"], got["script_id"], got["script_sha"]),
                                     (os.path.join(td, "s.py"), [st.st_dev, st.st_ino], sha))  # GPT's pair
                    self.assertTrue(tool._repo_program(dict(got, **{"class": "repo"}), td, head))
            self.assertIsNone(tool._file_sha("l.py", None, expect=[st.st_dev, st.st_ino + 1]))  # not the walk's
            self.assertEqual(tool._file_sha(os.path.join(td, "l.py"), expect=[st.st_dev, st.st_ino]), sha)
            self.assertIsNone(tool._file_sha(os.path.join(td, "l.py")))  # a completion: never through a last link

    def test_r48_f1_the_childs_own_spellings_are_proved_not_rewritten_ones(self):
        """GPT on 48447fa, F1: the launch proved rewritten operands: its working directory with a "/" appended, and
        each relative operand joined to that directory's spelling; at the whole-path limit these are other lookups
        than the child's (a 4,095-byte working directory of "/." components: chdir to it succeeds, stat of it with
        "/" appended fails with ENAMETOOLONG; a relative script there: stat of "s.py" from inside succeeds, the joined
        spelling fails). Now the working directory is walked as given, its type and search permission checked
        apart, and every relative operand walked and looked up from the directory the child enters (a descriptor of
        it, os.stat with dir_fd), its identity and digest read the same way. Launch-level: the boundary launch is
        proved, its script's identity and bytes recorded."""
        tool = load_tool()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            Path(td, "s.py").write_text("pass\n", encoding="utf-8")
            Path(td, "prog").write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(Path(td, "prog"), 0o755)
            cwd = td + "/." * ((4095 - len(td)) // 2)
            cwd = cwd if len(cwd) == 4095 else td + "/" + "/." * ((4094 - len(td)) // 2)
            self.assertEqual(len(cwd), 4095)
            import errno
            import stat as stat_
            self.assertTrue(stat_.S_ISDIR(os.stat(cwd).st_mode))  # the child's chdir spelling: fine
            for spelling in (cwd + "/", cwd + "/s.py"):  # the rewritten ones: too long for one lookup
                with self.assertRaises(OSError) as caught:
                    os.stat(spelling)
                self.assertEqual(caught.exception.errno, errno.ENAMETOOLONG)
            got = tool._launch_identity(PY, [PY, "s.py"], cwd, None)
            self.assertEqual(got.get("unproved", []), [])  # GPT's: the boundary launch is proved
            st = os.stat(Path(td, "s.py"))
            self.assertEqual(got["script_id"], [st.st_dev, st.st_ino])
            self.assertEqual(got["script_sha"], hashlib.sha256(b"pass\n").hexdigest())
            prog = tool._launch_identity(None, ["./prog"], cwd, None)  # a relative program, from the same directory
            self.assertEqual(prog.get("unproved", []), [])
            st = os.stat(Path(td, "prog"))
            self.assertEqual(prog["program_id"], [st.st_dev, st.st_ino])
            self.assertIn("cwd", tool._launch_identity(PY, [PY, "s.py"], td + "/gone", None).get("unproved", []))

    def test_r47_f1_a_working_directory_is_proved_only_where_it_can_be_entered(self):
        """GPT on 56a5a29, F1: an O_PATH open of the working directory needs no search permission on it, so an
        unsearchable directory walked as proved, while chdir and Popen(cwd=...) fail with EACCES. Now the working
        directory's walk must also open "." inside it (resolving any name in it needs search permission): an
        unsearchable one, given with all absolute operands, is unproved and the launch refused (run unprivileged).
        An empty working directory given (cwd="") is invalid, unproved; an omitted one is the inherited one, walked
        from this process's. Controls: a searchable working directory, and the omitted one."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            os.chmod(td, 0o755)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            for name, mode in (("closed", 0o666), ("open", 0o755)):
                os.mkdir(os.path.join(td, name))
                os.chmod(os.path.join(td, name), mode)
            argv = [PY, "-E", "-s", k["script"], *KEEPER_ARGS, "--", PY, "-c", "pass"]
            probe = textwrap.dedent(f"""
                import importlib.util, json, os
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                os.chdir({td!r})
                if os.geteuid() == 0:  # the kernel's search permission binds only an unprivileged process
                    os.setgid(65534)
                    os.setuid(65534)
                out = {{}}
                for name, cwd in (("closed", {td!r} + "/closed"), ("open", {td!r} + "/open"), ("empty", ""),
                                  ("omitted", None)):
                    out[name] = fm._launch_identity({PY!r}, {argv!r}, cwd, None).get("unproved", [])
                try:
                    os.chdir({td!r} + "/closed")
                    out["chdir"] = 0
                except OSError as e:
                    out["chdir"] = e.errno
                print(json.dumps(out))
                """)
            got = json.loads(subprocess.run([sys.executable, "-I", "-c", probe], check=True, timeout=60,
                                            capture_output=True, text=True).stdout)
            import errno
            self.assertEqual(got["chdir"], errno.EACCES)  # the kernel refuses to enter it
            self.assertIn("cwd", got["closed"])  # GPT's: unsearchable, all operands absolute: unproved
            self.assertIn("cwd", got["empty"])  # cwd="": invalid
            self.assertNotIn("cwd", got["open"])  # control: searchable
            self.assertNotIn("cwd", got["omitted"])  # control: the inherited one

            def refused(unproved):
                got_ = tool.audit_problems([dict(k, unproved=unproved), w["spawn"]], preds, td)[0]
                return any("a program it relies on" in p for p in got_)
            self.assertTrue(refused(got["closed"]))
            self.assertTrue(refused(got["empty"]))
            self.assertFalse(refused(got["open"]))

    def test_r47_f2_a_walk_is_proved_only_with_the_raw_lookup_on_the_exact_string(self):
        """GPT on 56a5a29, F2: a component-at-a-time walk has other limits than one lookup: an operand longer than
        PATH_MAX (made of valid components) fails the raw lookup with ENAMETOOLONG yet walked as proved; and a short
        valid operand of 80 "." components walked unproved under RLIMIT_NOFILE=64 (every descriptor held: EMFILE).
        Now proved is the conjunction of the walk and the raw lookup the child makes: os.stat of the exact string must
        succeed with the identity the walk ended on (or both fail with ENOENT at the last component, for an absence),
        and the walk holds only the directory reached and the step being opened. The overlong operands (long names
        and "..", and repeated "/./"): unproved, as the raw lookup fails; the 80 "." components under a 64-descriptor
        limit: proved, the identity the raw lookup's."""
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            (Path(td) / "tools").mkdir()
            Path(td, "tools", "host_keeper.py").write_text("pass\n", encoding="utf-8")
            long_name = "a" * 250
            (Path(td) / long_name).mkdir()
            cases = {"names": td + ("/" + long_name + "/..") * 17 + "/tools/host_keeper.py",
                     "dots": td + "/." * 2250 + "/tools/host_keeper.py",
                     "short": td + "/." * 80 + "/tools/host_keeper.py"}
            probe = textwrap.dedent(f"""
                import importlib.util, json, os, resource
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                out = {{}}
                for name, path in {cases!r}.items():
                    if name == "short":  # a 64-descriptor limit, as GPT ran it
                        resource.setrlimit(resource.RLIMIT_NOFILE, (64, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
                    try:
                        st = os.stat(path)
                        raw = [st.st_dev, st.st_ino]
                    except OSError as e:
                        raw = e.errno
                    walked = fm._walk(path)
                    out[name] = [raw, walked[-1], walked[2] if len(walked) == 4 else []]
                print(json.dumps(out))
                """)
            got = json.loads(subprocess.run([sys.executable, "-I", "-c", probe], check=True, timeout=120,
                                            capture_output=True, text=True).stdout)
            import errno
            self.assertGreater(len(cases["names"]), 4096)
            self.assertEqual(got["names"][0], errno.ENAMETOOLONG)
            self.assertFalse(got["names"][1])  # GPT's: valid components, an overlong whole: unproved
            self.assertEqual(got["dots"][0], errno.ENAMETOOLONG)
            self.assertFalse(got["dots"][1])  # repeated "/./": the same
            raw_id, proved, files = got["short"]
            self.assertTrue(proved)  # GPT's: 80 "." components under 64 descriptors: proved
            self.assertIn(raw_id, files)  # its object, the raw lookup's

    def test_r46_f4_a_pathname_unix_socket_bind_is_a_name_change(self):
        """GPT on 313010f, F4: socket.bind was ignored unconditionally, though a pathname AF_UNIX bind creates a
        filesystem name; an absent lookup candidate turning into a socket is a change to that recorded absence. Now
        an Internet (AF_INET, AF_INET6) bind, and an abstract (leading NUL) or unnamed AF_UNIX one, create no name and
        are not recorded; a pathname AF_UNIX bind is a change (NAME_CHANGES), named in the process that makes it and
        completed by its wrapped call; any other family or address form is refused. The real hook (Linux) records the
        pathname bind alone; at an absent candidate of a forwarded command during the keeper's launch it is refused;
        at a disjoint path, it is not (the control)."""
        import socket
        from types import SimpleNamespace
        tool = load_tool()
        with tempfile.TemporaryDirectory() as raw:  # the real hook, in a child process
            td = os.path.realpath(raw)
            out = Path(td) / "trace"
            out.mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import socket\\n"
                             "for family, address in ((socket.AF_UNIX, {td!r} + '/sock'),\\n"
                             "                        (socket.AF_UNIX, b'\\\\0a'),\\n"
                             "                        (socket.AF_INET, ('127.0.0.1', 0))):\\n"
                             "    s = socket.socket(family)\\n"
                             "    s.bind(address)\\n"
                             "    s.close()\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            binds = [r for r in records if r.get("event") == "socket.bind"]
            self.assertEqual([(r.get("kind"), r.get("names")) for r in binds],
                             [("recorded", [os.path.join(td, "sock")])], records)
            ends = {r.get("op") for r in records if r.get("event") == "done"}
            self.assertIn(binds[0].get("op"), ends)
        unix = SimpleNamespace(family=socket.AF_UNIX)
        self.assertEqual([tool._bind_form((unix, a)) for a in ("/x/s", b"/x/s", "\0abs", b"\0abs", "")],
                         ["name", "name", "none", "none", "none"])
        self.assertEqual(tool._bind_form((SimpleNamespace(family=socket.AF_INET), ("127.0.0.1", 0))), "none")
        netlink = SimpleNamespace(family=getattr(socket, "AF_NETLINK", 16))
        self.assertEqual(tool._bind_form((netlink, (0, 0))), "other")
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            bindir = os.path.join(td, "bin")
            os.mkdir(bindir)
            absent = tool._launch_identity(None, ["holdshort-x"], td, {"PATH": bindir})
            r = dict(k, routes=absent["routes"], route_ids=absent.get("route_ids", []))
            candidate = os.path.join(bindir, "holdshort-x")
            base = {"event": "socket.bind", "kind": "recorded", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11,
                    "change": True, "target": candidate, "names": [candidate], "ids": []}

            def refused(*records):
                got = tool.audit_problems([r, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            self.assertTrue(refused(*completed(base, at=12)))  # at the absent candidate, during the launch
            elsewhere = os.path.join(td, "sock")
            self.assertFalse(refused(*completed(dict(base, target=elsewhere, names=[elsewhere]), at=12)))  # control

    def test_r46_f3_the_working_directory_is_a_dependency_whatever_the_operands_spelling(self):
        """GPT on 313010f, F3: with an absolute interpreter, keeper script and forwarded command, joining discarded the
        given working directory, so it was never walked; a bare name searched only through absolute PATH entries never
        walked it either; an overlapping removal or descriptor mode change of that directory was not matched. Now the
        working directory, given or inherited, is walked to a directory for every launch: its names and its
        directories' identities are the launch's dependencies, and an invalid one leaves the launch unproved. A real
        separate working directory and all absolute operands: its removal, and an fchmod of it by descriptor, during
        the launch are refused; a disjoint directory, and a change completed before the launch began, are not; an
        invalid explicit working directory is refused; the inherited one is walked too."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            wd, other = os.path.join(td, "wd"), os.path.join(td, "other")
            os.mkdir(wd)
            os.mkdir(other)
            argv = [PY, "-E", "-s", k["script"], *KEEPER_ARGS, "--", PY, "-c", "pass"]
            ident = tool._launch_identity(PY, argv, wd, None)
            self.assertNotIn("unproved", ident)
            r = dict(k, routes=ident["routes"], route_ids=ident.get("route_ids", []),
                     route_files=ident.get("route_files", []), script_routes=ident["script_routes"])
            base = {"event": "os.rmdir", "kind": "recorded", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11}

            def refused(launch, *records):
                got = tool.audit_problems([launch, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)

            def change(event, target):
                return dict(base, event=event, **tool._name_change(event, (target, -1) if event == "os.rmdir" else
                                                                    (target, 0o700, -1)))
            self.assertTrue(refused(r, *completed(change("os.rmdir", wd), at=12)))  # GPT's: its working directory
            fd = os.open(wd, os.O_RDONLY | os.O_DIRECTORY)
            try:
                by_fd = change("os.chmod", fd)
            finally:
                os.close(fd)
            self.assertTrue(refused(r, *completed(by_fd, at=12)))  # by descriptor: its identity
            self.assertFalse(refused(r, *completed(change("os.rmdir", other), at=12)))  # control: a disjoint one
            self.assertFalse(refused(r, *completed(dict(by_fd, t=5), at=6)))  # control: before the launch began
            invalid = tool._launch_identity(PY, argv, os.path.join(td, "gone"), None)
            self.assertIn("cwd", invalid.get("unproved", []))
            self.assertTrue(refused(dict(r, unproved=invalid.get("unproved", []))))  # an invalid working directory
            inherited = tool._launch_identity(PY, argv, None, None)
            self.assertIn(os.getcwd(), inherited["routes"])  # the inherited one, walked as well

    def test_r45_f3_a_walk_through_a_missing_component_proves_nothing_and_a_new_directory_is_a_change(self):
        """GPT on 9449a74, F3: with tools/host_keeper.py present and tools/missing absent, the operand
        tools/missing/../host_keeper.py cannot be reached, yet realpath resolves it to the keeper, whose digest the
        launch then trusted; creating tools/missing after the snapshot makes the raw operand usable, and os.mkdir was
        only counted. Now a walk records whether every component it passes through to reach another exists and is a
        directory (proved); a launch whose program, command's program, forwarded program or keeper's script is not
        proved is refused. And os.mkdir (os.makedirs' steps, Path.mkdir, tempfile's own, a directory descriptor's)
        is a change: a new directory at a name a launch's walk passes through, during the launch, is refused. The
        PATH candidate through a missing component and "..": its creation, refused; a disjoint directory, or one made
        before the launch began, is not (the controls); the same operand through existing directories is proved. GPT
        on 313010f, F2: the walk is now the kernel's own (openat with O_PATH, step by step), checked against the raw
        lookup (os.stat of the raw path, unprivileged): a trailing "/" or a component after a file (ENOTDIR), a
        missing component before the last (ENOENT), a link loop (ELOOP), a directory that cannot be searched followed
        by ".." (EACCES): each unproved; a last component absent is a recorded absence; every path the kernel reaches
        is proved, its object the walk's last step. A keeper launch given its script with a trailing "/": refused."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)

            def refused(r, *records):
                got = tool.audit_problems([r, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            ident = tool._launch_identity(None, [PY, "-E", "-s", "tools/missing/../host_keeper.py", *KEEPER_ARGS, "--",
                                                 PY, "-c", "pass"], td, None)
            self.assertEqual(ident["script"], k["script"])  # realpath walks past the missing component
            self.assertTrue(refused(dict(k, unproved=ident.get("unproved", []),
                                         script_routes=ident["script_routes"])))  # GPT's: no proof it can be reached
            plain = tool._launch_identity(None, [PY, "-E", "-s", "tools/host_keeper.py", *KEEPER_ARGS, "--", PY, "-c",
                                                 "pass"], td, None)
            self.assertNotIn("unproved", plain)
            self.assertFalse(refused(dict(k, script_routes=plain["script_routes"])))  # control: proved
            for d in ("early", "late", "else"):
                os.mkdir(os.path.join(td, d))
            Path(td, "late", "prog").write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(Path(td, "late", "prog"), 0o755)
            path = os.pathsep.join([os.path.join(td, "early", "missing", "..", "bin"), os.path.join(td, "late")])
            found = tool._launch_identity(None, ["prog"], td, {"PATH": path})
            self.assertNotIn("unproved", found)  # the program found is reached; the earlier candidate is not, yet
            missing = os.path.join(td, "early", "missing")
            made = {"event": "os.mkdir", "kind": "recorded", "change": True, "class": "test", "file": "tools/fx.py",
                    "line": 12, "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None,
                    "t": 11, "target": missing, "names": [missing], "ids": []}
            r = dict(k, routes=found["routes"], route_ids=found.get("route_ids", []))
            self.assertTrue(refused(r, *completed(made, at=12)))  # a walked missing component, made during it
            new = os.path.join(td, "else", "new")
            self.assertFalse(refused(r, *completed(dict(made, target=new, names=[new]), at=12)))  # control
            self.assertFalse(refused(r, *completed(dict(made, t=5), at=6)))  # control: before the launch began
        with tempfile.TemporaryDirectory() as raw:  # the real hook, in a child process
            td = os.path.realpath(raw)
            out = Path(td) / "trace"
            for sub in ("trace", "x"):
                (Path(td) / sub).mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                os.chdir({td!r})
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import os, pathlib, tempfile\\n"
                             "os.mkdir('a')\\n"
                             "os.makedirs('b/c')\\n"
                             "pathlib.Path('d').mkdir()\\n"
                             "t = tempfile.mkdtemp(dir='.')\\n"
                             "fd = os.open('x', os.O_RDONLY | os.O_DIRECTORY)\\n"
                             "os.mkdir('e', dir_fd=fd)\\n"
                             "os.close(fd)\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            made = [r for r in records if r.get("change") and r.get("event") == "os.mkdir"]
            temp = [p for p in os.listdir(td) if p.startswith("tmp")]
            self.assertEqual([r.get("names") for r in made],
                             [[os.path.join(td, n)] for n in ("a", "b", "b/c", "d", temp[0], "x/e")], records)
            ends = {r.get("op") for r in records if r.get("event") == "done"}
            self.assertTrue(all(r.get("op") in ends for r in made), records)  # each completed

        with tempfile.TemporaryDirectory() as raw:  # GPT on 313010f, F2: the walk is the kernel's, checked against it
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            os.chmod(td, 0o755)
            (Path(td) / "tools" / "sub").mkdir()
            (Path(td) / "shut").mkdir()
            os.chmod(Path(td, "shut"), 0o600)  # no search permission for anyone, its owner included (unprivileged)
            os.symlink("sub", Path(td, "tools", "link"))
            os.symlink("loop", Path(td, "loop"))
            cases = ["tools/host_keeper.py", "tools/host_keeper.py/", "tools/host_keeper.py/.", "tools/link/..",
                     "tools/host_keeper.py/../host_keeper.py", "tools/missing/../host_keeper.py", "tools/absent.py",
                     "tools/link/../host_keeper.py", "loop/x", "loop", "shut/../tools/host_keeper.py"]
            probe = textwrap.dedent(f"""
                import importlib.util, json, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                if os.geteuid() == 0:  # the kernel's search permission binds only an unprivileged walk
                    os.setgid(65534)
                    os.setuid(65534)
                out = {{}}
                for case in {cases!r}:
                    path = os.path.join({td!r}, case)
                    try:
                        st = os.stat(path)
                        raw = [st.st_dev, st.st_ino]
                    except OSError as e:
                        raw = e.errno
                    walked = fm._walk(path)
                    out[case] = [raw, walked[-1], walked[0], walked[1], walked[2] if len(walked) == 4 else []]
                print(json.dumps(out))
                """)
            got = json.loads(subprocess.run([sys.executable, "-I", "-c", probe], check=True, timeout=60,
                                            capture_output=True, text=True).stdout)
            import errno
            for case, (raw, proved, names, dirs, files) in got.items():
                with self.subTest(case=case):
                    if isinstance(raw, list):  # the kernel reaches it: proved, its object the walk's last step
                        self.assertTrue(proved)
                        self.assertIn(raw, dirs + files)
                    elif raw == errno.ENOENT and case == "tools/absent.py":  # a last component absent: an absence
                        self.assertTrue(proved)
                        self.assertEqual(names[-1], os.path.join(td, "tools", "absent.py"))
                    else:  # ENOTDIR, ENOENT before the last, ELOOP, EACCES: no proof
                        self.assertFalse(proved, (case, raw))
            self.assertEqual(got["shut/../tools/host_keeper.py"][0], errno.EACCES)  # unprivileged, as GPT asked
            self.assertEqual(got["tools/host_keeper.py/"][0], errno.ENOTDIR)
            self.assertEqual(got["loop/x"][0], errno.ELOOP)
            ident = tool._launch_identity(None, [PY, "-E", "-s", "tools/host_keeper.py/", *KEEPER_ARGS, "--", PY,
                                                 "-c", "pass"], td, None)
            self.assertIn("script", ident.get("unproved", []))  # the launch's reachability, not its realpath's digest
            self.assertTrue(refused(dict(k, unproved=ident.get("unproved", []),
                                         script_routes=ident["script_routes"])))  # GPT's trailing slash: refused

    def test_r45_f2_every_path_candidate_the_lookup_tries_is_a_dependency_of_its_launch(self):
        """GPT on 9449a74, F2: with PATH=early:late and only late/prog, a launch recorded late/prog's route alone; a
        link to another program created at early/prog after the snapshot, before the child's own lookup, makes the
        child run early/prog, and no check saw it; a wholly absent lookup (an UNSTARTABLE forwarded name) recorded no
        route at all. Now every candidate the lookup tries, in order, up to the one found (all of them when none is),
        is walked and recorded: creating (a link, a file), replacing, or chmod'ing an earlier candidate during the
        launch is refused, and so is creating a candidate of an absent name (a script whose interpreter is missing
        still makes the keeper's start fail with ENOENT). Controls: a later candidate than the one found, an
        unrelated directory, and an earlier candidate changed before the launch began. GPT on 313010f, F1: an earlier
        candidate that exists (a file that is not executable) is a dependency by its identity too: a change through a
        descriptor of it (fchmod, fchown: no name), or through another hard link's name, during the launch is
        refused; another file, a candidate after the one found, and a change before the launch: the controls."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            dirs = {name: os.path.join(td, name) for name in ("early", "late", "later", "else")}
            for d in dirs.values():
                os.mkdir(d)
            Path(dirs["late"], "prog").write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(Path(dirs["late"], "prog"), 0o755)
            path = os.pathsep.join(dirs[n] for n in ("early", "late", "later"))
            found = tool._launch_identity(None, ["prog"], td, {"PATH": path})
            absent = tool._launch_identity(None, ["holdshort-x"], td, {"PATH": path})
            early, later = os.path.join(dirs["early"], "prog"), os.path.join(dirs["later"], "prog")
            base = {"event": "os.symlink", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11,
                    "path": early, "resolved": early, "absolute": early, "source": PY}

            def refused(ident, *records):
                r = dict(k, routes=ident["routes"], route_ids=ident.get("route_ids", []))
                got = tool.audit_problems([r, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            self.assertTrue(refused(found, *completed(base, at=12)))  # GPT's: a link created at the earlier candidate
            opened = dict(base, event="open", source=None)
            self.assertTrue(refused(found, *completed(opened, at=12)))  # a file created there
            self.assertTrue(refused(found, *completed(dict(base, event="os.rename", source="/x",
                                                           source_names=["/x", "/x"]), at=12)))  # a replacement
            mode = {k_: v for k_, v in dict(base, event="os.chmod", kind="recorded", change=True, target=early,
                                            names=[early], ids=[[4, 44]]).items() if k_ not in ("path", "resolved",
                                                                                                 "absolute", "source")}
            self.assertTrue(refused(found, *completed(mode, at=12)))  # chmod +x of an earlier candidate
            self.assertFalse(refused(found, *completed(dict(base, path=later, resolved=later, absolute=later),
                                                       at=12)))  # control: a later candidate than the one found
            elsewhere = os.path.join(dirs["else"], "prog")
            self.assertFalse(refused(found, *completed(dict(base, path=elsewhere, resolved=elsewhere,
                                                            absolute=elsewhere), at=12)))  # control: unrelated
            self.assertFalse(refused(found, *completed(dict(base, t=5), at=6)))  # control: before the launch
            shebang = os.path.join(dirs["later"], "holdshort-x")
            self.assertTrue(refused(absent, *completed(dict(opened, path=shebang, resolved=shebang,
                                                            absolute=shebang), at=12)))  # an absence's candidate
        with tempfile.TemporaryDirectory() as raw:  # GPT on 313010f, F1: an earlier candidate that exists, by identity
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            dirs = {name: os.path.join(td, name) for name in ("early", "late", "later", "else")}
            for d in dirs.values():
                os.mkdir(d)
            for d, mode in (("early", 0o644), ("late", 0o755), ("later", 0o644), ("else", 0o644)):
                Path(dirs[d], "prog").write_text("#!/bin/sh\n", encoding="utf-8")
                os.chmod(Path(dirs[d], "prog"), mode)
            os.link(Path(dirs["early"], "prog"), Path(td, "alias"))
            path = os.pathsep.join(dirs[n] for n in ("early", "late", "later"))
            found = tool._launch_identity(None, ["prog"], td, {"PATH": path})
            self.assertEqual(found["program"], os.path.join(dirs["late"], "prog"))
            base = {"event": "os.chmod", "kind": "recorded", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11}

            def by_descriptor(name, event="os.chmod"):
                fd = os.open(name, os.O_RDONLY)
                try:
                    return dict(base, event=event, **tool._name_change(event, (fd, 0o755, -1) if event == "os.chmod"
                                                                       else (fd, -1, -1, -1)))
                finally:
                    os.close(fd)

            def refused_(*records):
                r = dict(k, routes=found["routes"], route_ids=found.get("route_ids", []),
                         route_files=found.get("route_files", []))
                got = tool.audit_problems([r, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            earlier = by_descriptor(os.path.join(dirs["early"], "prog"))
            self.assertEqual(earlier["names"], [])
            self.assertTrue(refused_(*completed(earlier, at=12)))  # GPT's: fchmod of the earlier candidate's file
            self.assertTrue(refused_(*completed(by_descriptor(os.path.join(dirs["early"], "prog"), "os.chown"), at=12)))
            alias = dict(base, **tool._name_change("os.chmod", (os.path.join(td, "alias"), 0o755, -1)))
            self.assertTrue(refused_(*completed(alias, at=12)))  # through a distinct hard link's name, by identity
            self.assertFalse(refused_(*completed(by_descriptor(os.path.join(dirs["else"], "prog")), at=12)))  # control
            later = by_descriptor(os.path.join(dirs["later"], "prog"))
            self.assertFalse(refused_(*completed(later, at=12)))  # control: a candidate after the one found
            self.assertFalse(refused_(*completed(dict(earlier, t=5), at=6)))  # control: before the launch began


    def test_r45_f1_a_change_through_a_descriptor_of_a_walked_directory_is_matched_by_its_identity(self):
        """GPT on 9449a74, F1: os.fchmod of a descriptor of the directory holding the keeper's script, during its
        launch, records no name and the directory's identity, which the check compared only with the programs' and the
        script's own: accepted. Now a launch records the identities of every directory and link its routes walk (the
        start directory and every directory above it included: route_ids, script_route_ids), and a change's identity
        is matched against them: an fchmod or an fchown of an ancestor directory during the launch is refused; of a
        disjoint directory, or before the launch began, it is not (the controls); a rename of the directory, by its
        identity, is refused. A file written is never compared with them (a directory's identity equal to a file's is
        that number reused): the control. A name relative to a directory descriptor is named from that descriptor's
        path (/proc/self/fd), no longer unknown."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            (Path(td) / "other").mkdir()
            script, tools = k["script"], os.path.join(td, "tools")
            st, other = os.stat(tools), os.stat(os.path.join(td, "other"))
            k.update(script_route_ids=[[st.st_dev, st.st_ino]])  # the directory its route walks, as recorded
            base = {"event": "os.chmod", "kind": "recorded", "change": True, "class": "test", "file": "tools/fx.py",
                    "line": 12, "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None,
                    "t": 11, "names": [], "ids": [[st.st_dev, st.st_ino]]}

            def refused(*records):
                got = tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            self.assertTrue(refused(*completed(base, at=12)))  # GPT's: fchmod of the script's directory, during
            self.assertTrue(refused(*completed(dict(base, event="os.chown"), at=12)))  # fchown: the same class
            self.assertFalse(refused(*completed(dict(base, ids=[[other.st_dev, other.st_ino]]), at=12)))  # control
            self.assertFalse(refused(*completed(dict(base, t=5), at=6)))  # control: before the launch began
            held = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "pid": 100,
                    "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 5, "open": "oh",
                    "path": "/gone/log.txt", "resolved": "/gone/log.txt", "absolute": "/gone/log.txt", "file_id": None}
            self.assertFalse(refused(held, {"event": "opened", "open": "oh", "file_id": [st.st_dev, st.st_ino],
                                            "pid": 100, "proc": "p", "t": 5.1}))  # control: a file written (still
            # live, no close tracked) is never a directory: the directory's identity equal to its is that number reused
            moved = {k_: v for k_, v in dict(held, event="os.rename", path="/x/y", resolved="/x/y", absolute="/x/y",
                                             source="/a/b", source_names=["/a/b"] * 2, source_id=[st.st_dev, st.st_ino],
                                             t=11).items() if k_ != "open"}
            self.assertTrue(refused(*completed(moved, at=12)))  # a rename of the walked directory, by its identity
            ident = tool._launch_identity(None, [PY, "-E", "-s", script, *KEEPER_ARGS, "--", PY, "-c", "pass"], td,
                                          None)
            walked = {tuple(i) for i in ident.get("script_route_ids", [])}
            self.assertIn((st.st_dev, st.st_ino), walked)  # the launch records its script's directory
            self.assertIn(tuple(tool._file_id("/")), walked)  # and every directory above, the root included
        with tempfile.TemporaryDirectory() as raw:  # the real hook, in a child process
            td = os.path.realpath(raw)
            out = Path(td) / "trace"
            for sub in ("trace", "tools"):
                (Path(td) / sub).mkdir()
            Path(td, "tools", "host_keeper.py").write_text("pass\n", encoding="utf-8")
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import os\\n"
                             "fd = os.open({td!r} + '/tools', os.O_RDONLY | os.O_DIRECTORY)\\n"
                             "os.fchmod(fd, 0o755)\\n"
                             "os.fchown(fd, os.getuid(), os.getgid())\\n"
                             "os.chmod('host_keeper.py', 0o644, dir_fd=fd)\\n"
                             "os.close(fd)\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            changes = [r for r in records if r.get("change")]
            st, script = os.stat(Path(td, "tools")), os.path.join(td, "tools", "host_keeper.py")
            self.assertEqual([(r["event"], r.get("ids")) for r in changes[:2]],
                             [("os.chmod", [[st.st_dev, st.st_ino]]), ("os.chown", [[st.st_dev, st.st_ino]])], records)
            self.assertEqual(changes[2].get("names"), [script], records)  # its directory descriptor's path, named
            self.assertNotIn("unknown", changes[2])

    def test_r44_f4_a_removal_or_mode_change_of_a_relied_on_name_is_a_namespace_change(self):
        """GPT on 7f43e1a, F4: a removal (os.remove, os.unlink, os.rmdir, shutil.rmtree) was recorded only, so an
        os.remove of a link the keeper's route passes through (/w/link/host_keeper.py) during its launch never reached
        the check; a mode change can change a program's lookup. Now a removal and a mode or owner change (os.chmod,
        fchmod, chown, shutil.chown, copymode, copystat: NAME_CHANGES) carry their target's names and identities,
        taken in the process that makes them, and their wrapped call's return: inside a launch's interval, by a name
        walked to a relied-on program, a directory above one, or its identity, they are refused; a target not
        established (a directory descriptor), or a tree's removal that raised part way, too. Controls: each completed
        before the launch began; another file; a removal that raised (one system call: nothing removed). The real
        hook records each with its names, identities and completion, tempfile's own removal of its directory too, and
        none for a step of another shutil call (copytree's copystat: that call's own event covers it)."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9, script_id=[3, 33],
                     script_routes=["/w", "/w/link", "/w/real", "/w/real/host_keeper.py"])
            script = k["script"]
            base = {"event": "os.remove", "kind": "recorded", "change": True, "class": "test", "file": "tools/fx.py",
                    "line": 12, "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None,
                    "t": 11, "target": "/w/link", "names": ["/w/link", "/w/real"], "ids": [[4, 44]]}

            def refused(*records):
                got = tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            removed = completed(base, at=12)
            self.assertTrue(refused(*removed))  # GPT's: the link the route passes through, removed during it
            self.assertFalse(refused(*completed(dict(base, t=5), at=6)))  # control: removed before it began
            self.assertTrue(refused(base))  # never known to have returned: live to the run's end
            self.assertFalse(refused(removed[0], dict(removed[1], failed="PermissionError")))  # control: it raised
            other = dict(base, target="/w/other", names=["/w/other"], ids=[[4, 45]])
            self.assertFalse(refused(*completed(other, at=12)))  # control: another file
            tree = dict(base, event="shutil.rmtree", target=td, names=[td], ids=[[4, 46]])
            self.assertTrue(refused(*completed(tree, at=12)))  # a directory above the keeper's script
            partial = completed(dict(tree, names=["/x"]), at=12)
            self.assertTrue(refused(partial[0], dict(partial[1], failed="OSError")))  # raised part way: unknown
            mode = dict(base, event="os.chmod", target=script, names=[script], ids=[[3, 33]])
            self.assertTrue(refused(*completed(mode, at=12)))  # the keeper's script's mode, during the launch
            self.assertFalse(refused(*completed(dict(mode, t=5), at=6)))  # control: before it began
            self.assertTrue(refused(*completed(dict(mode, names=[], target=None, ids=[[3, 33]]), at=12)))  # fchmod
            self.assertTrue(refused(*completed(dict(mode, names=[], ids=[], unknown="dir_fd"), at=12)))
        with tempfile.TemporaryDirectory() as raw:  # the real hook, in a child process
            td = os.path.realpath(raw)
            out = Path(td) / "trace"
            for sub in ("trace", "d", "t/u", "e"):
                (Path(td) / sub).mkdir(parents=True)
            for name in ("a", "b", "c"):
                Path(td, name).write_text("", encoding="utf-8")
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                os.chdir({td!r})
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import os, pathlib, shutil, tempfile\\n"
                             "os.remove('a')\\n"
                             "pathlib.Path('b').unlink()\\n"
                             "os.rmdir('d')\\n"
                             "shutil.rmtree('t')\\n"
                             "os.chmod('c', 0o600)\\n"
                             "fd = os.open('c', os.O_RDONLY)\\n"
                             "os.fchmod(fd, 0o600)\\n"
                             "os.close(fd)\\n"
                             "with tempfile.TemporaryDirectory(dir='.') as x:\\n"
                             "    pass\\n"
                             "shutil.copytree('e', 'f')\\n", "<string>", "exec"))
                """)
            st = os.stat(Path(td, "c"))
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            changes = [r for r in records if r.get("change")]
            self.assertEqual([r["event"] for r in changes], ["os.remove", "os.remove", "os.rmdir", "shutil.rmtree",
                                                             "os.chmod", "os.chmod", "os.mkdir", "shutil.rmtree"],
                             records)  # (tempfile's own os.mkdir of its directory: checked since GPT on 9449a74, F3)
            # (copytree's own copystat of 'f' is a step of the copy, which its own event covers: no change record)
            self.assertEqual([r.get("names") for r in changes[:5]],
                             [[os.path.join(td, n)] for n in ("a", "b", "d", "t", "c")], records)
            self.assertEqual(changes[5].get("ids"), [[st.st_dev, st.st_ino]])  # fchmod: its descriptor's file
            self.assertEqual(changes[7].get("kind"), "within")  # tempfile's own removal of its directory
            ends = {r.get("op") for r in records if r.get("event") == "done"}
            self.assertTrue(all(r.get("op") in ends for r in changes), records)  # each completed

    def test_a_named_temporary_files_own_unlink_is_completed(self):
        """tempfile binds os.unlink as a default argument when it is imported (_TemporaryFileCloser.cleanup's or
        close's unlink=_os.unlink, on every build), so closing a NamedTemporaryFile called the unwrapped os.unlink: its
        removal was recorded within tempfile with no op, never had a "done" record, and stayed live to the run's end (a
        later launch reusing its inode could be refused). The hook now rebinds such a default to the wrapped call when
        it is that very function; the removal then completes like TemporaryDirectory's."""
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            out = Path(td) / "trace"
            out.mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, os, tempfile
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                os.chdir({td!r})
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("with tempfile.NamedTemporaryFile(dir='.') as f:\\n    pass\\n", "<string>", "exec"))
                """)
            r = subprocess.run([sys.executable, "-I", "-c", run], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            removals = [x for x in records if x.get("change") and x.get("event") == "os.remove"]
            self.assertEqual(len(removals), 1, records)  # the file's own removal, by tempfile
            ends = {x.get("op") for x in records if x.get("event") == "done"}
            self.assertIsNotNone(removals[0].get("op"), records)
            self.assertIn(removals[0]["op"], ends, records)  # it completed

    def test_a_tempfile_alias_of_rmtree_is_wrapped_too(self):
        """Ubuntu's and Debian's system Pythons (3.11, 3.12) patch tempfile to bind _rmtree = shutil.rmtree at import,
        so TemporaryDirectory's cleanup called the unwrapped rmtree: its removal had no op, never a "done" record, and
        stayed live to the run's end (r44_f4 failed on them; upstream builds, CI's among them, look _shutil.rmtree up
        at each call). The hook now rebinds tempfile._rmtree when it is shutil's own rmtree, and nothing else: a
        module-level _rmtree that is some other function stays as it is."""
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            out = Path(td) / "trace"
            out.mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, json, os, shutil, sys, tempfile
                original = shutil.rmtree
                tempfile._rmtree = original  # as the distribution's patch binds it
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                print(json.dumps([tempfile._rmtree is shutil.rmtree, shutil.rmtree is not original]))
                """)
            r = subprocess.run([sys.executable, "-I", "-c", run], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1]), [True, True], r.stdout)
            other = textwrap.dedent(f"""
                import importlib.util, json, shutil, tempfile
                def mine(path, **kw):
                    pass
                tempfile._rmtree = mine  # a module-level _rmtree that is not shutil's: left alone
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                print(json.dumps(tempfile._rmtree is mine))
                """)
            r = subprocess.run([sys.executable, "-I", "-c", other], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIs(json.loads(r.stdout.strip().splitlines()[-1]), True, r.stdout)

    def test_r44_f3_a_moves_source_is_named_by_the_process_that_moved_it(self):
        """GPT on 7f43e1a, F3: a process whose working directory is the tree renames "tools" to an unrelated name while
        a keeper launch relies on <tree>/tools/host_keeper.py; the matcher, in another directory, expanded "tools" in
        its own, and the move of a relied-on name was accepted. Now the hook records a rename's, a move's and a link's
        source names (its directory entry and its real path) in the process that made the call, before it; the matcher
        compares those, and a move whose source names are not recorded is unknown: refused. Control: the same move
        completed before the launch began. A name relative to a directory descriptor (src_dir_fd, dst_dir_fd, dir_fd)
        is unknown too."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            base = {"event": "os.rename", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11,
                    "path": "/unrelated/dest", "resolved": "/unrelated/dest", "absolute": "/unrelated/dest",
                    "source": "tools", "source_id": [8, 88], "source_names": [os.path.join(td, "tools")] * 2}

            def refused(*records):
                got = tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            self.assertNotEqual(os.path.realpath("tools"), os.path.join(td, "tools"))  # the matcher is elsewhere
            self.assertTrue(refused(*completed(base, at=12)))  # GPT's: a relative source, moved during the launch
            self.assertFalse(refused(*completed(dict(base, t=5), at=6)))  # control: before the launch began
            self.assertTrue(refused(*completed({x: v for x, v in base.items() if x != "source_names"}, at=12)))
            self.assertTrue(refused(*completed(dict(base, source_names=["/a"] * 2, path="/b", resolved="/b",
                                                    absolute="/b", source_id=[8, 89], dir_fd=True), at=12)))
        with tempfile.TemporaryDirectory() as raw:  # the real hook, in a child process
            td = os.path.realpath(raw)
            out = Path(td) / "trace"
            for sub in ("trace", "work/tools", "elsewhere"):
                (Path(td) / sub).mkdir(parents=True)
            Path(td, "y").write_text("", encoding="utf-8")
            os.symlink(os.path.join(td, "elsewhere"), Path(td, "work", "ln"))
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                os.chdir({td!r} + '/work')
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import os\\n"
                             "os.rename('tools', {td!r} + '/dest')\\n"
                             "os.rename('ln/../y', {td!r} + '/z')\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            moves = [r for r in records if r.get("event") == "os.rename"]
            self.assertEqual([r.get("source_names") for r in moves],
                             [[os.path.join(td, "work", "tools")] * 2, [os.path.join(td, "y")] * 2], records)

    def test_r44_f2_a_route_is_walked_as_the_kernel_walks_it(self):
        """GPT on 7f43e1a, F2: with outer/link -> ../tools/sub, the operand outer/link/../host_keeper.py reaches
        tools/host_keeper.py (the ".." applies to the directory the link led to), but the walk normalized ".." first
        and recorded only outer/host_keeper.py: replacing outer/link during the keeper's launch redirected the operand
        and no check saw it. Now each component is walked as the kernel walks it, and every name walked is listed:
        outer/link among them; a working directory given as a link is walked as given, its link listed; a call's
        directory entry (_entry) is named the same way. The matcher: a rename onto outer/link inside the launch's
        interval is refused; completed before the launch began, it is not (the control)."""
        tool = load_tool()
        preds, w = world()
        with tempfile.TemporaryDirectory() as raw:
            td = os.path.realpath(raw)
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)  # its script: tools/host_keeper.py
            (Path(td) / "tools" / "sub").mkdir()
            (Path(td) / "outer").mkdir()
            os.symlink("../tools/sub", Path(td, "outer", "link"))
            os.symlink("tools", Path(td, "lnk"))
            script, link = os.path.join(td, "tools", "host_keeper.py"), os.path.join(td, "outer", "link")
            got = tool._route(os.path.join(td, "outer", "link", "..", "host_keeper.py"))
            self.assertIn(link, got)  # GPT's: the link the operand passes through
            self.assertEqual(got[-1], script)  # where the kernel arrives
            self.assertNotIn(os.path.join(td, "outer", "host_keeper.py"), got)  # never the lexical name
            self.assertEqual(tool._entry(os.path.join(link, "..", "x")), os.path.join(td, "tools", "x"))
            ident = tool._launch_identity(None, [PY, "-E", "-s", "outer/link/../host_keeper.py", *KEEPER_ARGS, "--",
                                                 PY, "-c", "pass"], td, None)
            self.assertEqual(ident["script"], script)
            self.assertIn(link, ident["script_routes"])
            given = tool._launch_identity(None, [PY, "host_keeper.py"], os.path.join(td, "lnk"), None)
            self.assertIn(os.path.join(td, "lnk"), given["routes"])  # the working directory, as given (its own
            # dependency, kept apart from the script's since GPT on 48447fa, F1)
            k["script_routes"] = ident["script_routes"]
            base = {"event": "os.rename", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11,
                    "path": link, "resolved": os.path.realpath(link), "absolute": link,
                    "source": os.path.join(td, "new"), "source_names": [os.path.join(td, "new")] * 2}

            def refused(*records):
                got = tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            self.assertTrue(refused(*completed(base, at=12)))  # GPT's: the link replaced during the launch
            self.assertFalse(refused(*completed(dict(base, t=5), at=6)))  # control: replaced before it began

    def test_r44_f1_a_writable_open_that_raised_may_have_changed_its_file(self):
        """GPT on 7f43e1a, F1: open(p, "w", buffering=0) truncates p, then refuses unbuffered text (ValueError): the
        open raised having changed the file, and the matcher took "failed" for nothing changed. Now an open that
        raised is known to have changed nothing only when its flags neither truncate nor create (its event's
        "destroys", false); any other is unknown: it reaches every program of a launch whose interval it meets. Its
        raising is its end (no descriptor is left). The real hook, on an existing hard link of a script: the bytes
        changed, the open's record destroys, its "opened" record failed; that write during the keeper's launch is
        refused, before it is not. Control: an "r+" open of a missing name (it neither truncates nor creates)."""
        with tempfile.TemporaryDirectory() as td:  # the real hook, in a child process
            out = Path(td) / "trace"
            out.mkdir()
            p, q = Path(td, "p.py"), Path(td, "q.py")
            p.write_bytes(b"print(1)\n")
            os.link(p, q)
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("try:\\n    open({str(q)!r}, 'w', buffering=0)\\nexcept ValueError:\\n    pass\\n"
                             "try:\\n    open({td!r} + '/missing.py', 'r+')\\nexcept FileNotFoundError:\\n"
                             "    pass\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            self.assertEqual(p.read_bytes(), b"")  # GPT's: the open truncated the file, then raised
            opens = [r for r in records if r.get("event") == "open" and r.get("kind") == "write"]
            self.assertEqual([r.get("destroys") for r in opens], [True, False], records)
            failed = {r.get("open"): r for r in records if r.get("event") == "opened"}
            self.assertEqual([failed[r["open"]].get("failed") for r in opens], ["ValueError", "FileNotFoundError"])
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            tool = load_tool()
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)

            def refused(x, at):
                o = failed[x["open"]]
                got = tool.audit_problems([k, w["spawn"], dict(x, t=at, proc="p", pid=100, case=w["launch"]["case"]),
                                           dict(o, t=at + 0.1, proc="p", pid=100)], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            self.assertTrue(refused(opens[0], 11))  # GPT's, during the keeper's launch: its file not established
            self.assertFalse(refused(opens[0], 5))  # control: it raised, and so ended, before the launch began
            self.assertFalse(refused(opens[1], 11))  # control: its flags neither truncate nor create

    def test_r43_f2_the_keepers_observation_is_complete_or_its_launch_is_flagged(self):
        """GPT on 7cc1cbf, F2: next() returns the hello, the pid, an exit report (-15), then a cleanup report whose exit
        is -9; the record of that last report fails to be written. The supervisor saw the disagreement; the old
        observer's records (1, 2, 3) read as a coherent killed child. Now every read is recorded, its seq taken only
        once written, and the reader's close records how many reads there were: 4 reads, 3 recorded: flagged. A
        record written short, or not at all (a zero-byte write), raises. Each report is checked against production's
        exact shapes and host_execution's cleanup vocabulary, and the reads against production's order: an unknown
        cleanup, a detail that is no string, an exit that is a bool, an extra key, an empty read, an exception, a
        timeout before the hello, no closing record, a count that does not match, the pid's read lost: each flagged.
        Controls: the timeout row's own reads; an exit and nothing more; an exit then an agreeing cleanup."""
        import importlib.util
        import types
        from unittest import mock
        tool = load_tool()

        class Reports:
            def __init__(self, script):
                self.script = list(script)

            def next(self, until):
                return self.script.pop(0)

            def close(self):
                pass

        class KeeperRun:
            def __init__(self, keeper, control, reports, out, err, grace_s):
                self.keeper, self.reports = keeper, reports

        script = [{"keeper": 101}, {"pid": 102}, {"exit": -15}, {"cleanup": "verified", "detail": "", "exit": -9}]
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "audit.jsonl")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            saved, real = dict(tool._AUDIT), tool._audit_record
            calls = []

            def failing(rec):  # the record of the last report is not written
                calls.append(rec)
                if rec.get("report", {}).get("cleanup"):
                    raise OSError("no space left")
                return real(rec)
            try:
                tool._AUDIT.update(fd=fd, proc="p", keepers={"s1"})
                tool._keeper_observe({"_KeeperRun": KeeperRun, "_Reports": Reports})
                reader = Reports(script)
                KeeperRun(types.SimpleNamespace(_holdshort_spawn="s1"), 7, reader, None, None, 1.0)
                with mock.patch.object(tool, "_audit_record", failing):
                    got = [reader.next(1.0) for _ in script]
                    if hasattr(reader, "close"):
                        reader.close()
                self.assertEqual(got, script)  # the supervisor's reads, unchanged
            finally:
                tool._AUDIT.clear()
                tool._AUDIT.update(saved)
                os.close(fd)
            recorded = [dict(json.loads(x), case=world()[1]["launch"]["case"])
                        for x in Path(path).read_text().splitlines()]
        preds, w = world()
        start = {"event": "starting", "pid": 102, "ppid": 101, "proc": "g", "parent": "p", "spawn": "s1"}
        with tempfile.TemporaryDirectory() as td:
            k = self.keeper(td, w, [PY, "-c", "pass"])

            def flagged(*reads):
                got = load_tool().audit_problems([k, w["spawn"], start, *reads], preds, td)[0]
                return any("no report of the keeper's shows it killed" in p for p in got)
            self.assertTrue(flagged(*recorded))  # GPT's: the last report's record lost
            hello, pid, clean = {"keeper": 101}, {"pid": 102}, {"cleanup": "verified", "detail": "", "exit": -15}
            self.assertFalse(flagged(*keeper_reports(w, hello, pid, None, clean)))  # control: the timeout row's
            self.assertFalse(flagged(*keeper_reports(w, hello, pid, {"exit": -9})))  # control: an exit, no cleanup
            self.assertFalse(flagged(*keeper_reports(w, hello, pid, {"exit": -9}, dict(clean, exit=-9))))  # control
            for bad in (dict(clean, cleanup="done"), dict(clean, detail=None), dict(clean, exit=True),
                        dict(clean, extra=1), {"cleanup": "verified", "exit": -15}):
                self.assertTrue(flagged(*keeper_reports(w, hello, pid, None, bad)), bad)
            reads = keeper_reports(w, hello, pid, None, clean)
            empty = dict(reads[2], outcome="empty", eof=True)
            raised = dict(reads[2], outcome="raised", error="OSError")
            self.assertTrue(flagged(*reads[:2], empty, *reads[3:]))  # an empty read where the timeout was
            self.assertTrue(flagged(*reads[:2], raised, *reads[3:]))
            self.assertTrue(flagged(*keeper_reports(w, None, hello, pid, None, clean)))  # a timeout before the hello
            self.assertTrue(flagged(*reads[:-1]))  # no closing record
            self.assertTrue(flagged(*reads[:-1], dict(reads[-1], reads=5)))  # a read whose record was lost
            self.assertTrue(flagged(reads[0], *[dict(r, seq=r["seq"] - 1) for r in reads[2:4]], reads[-1]))
            fail = keeper_reports(w, hello, {"error": "FileNotFoundError", "errno": "2", "strerror": "x",
                                             "filename": "y"})
            self.assertEqual(tool._keeper_line(fail[1]["report"]), None)  # an errno that is no int
        with tempfile.TemporaryDirectory() as td:
            fd = os.open(os.path.join(td, "audit.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            saved = dict(tool._AUDIT)
            try:
                tool._AUDIT.update(fd=fd, proc="p")
                with mock.patch.object(tool.os, "write", lambda fd, data: 0), self.assertRaises(OSError):
                    tool._audit_record({"event": "x"})  # a zero-byte write: no record
            finally:
                tool._AUDIT.clear()
                tool._AUDIT.update(saved)
                os.close(fd)
        spec = importlib.util.spec_from_file_location("he_vocabulary", TOOLS / "host_execution.py")
        he = importlib.util.module_from_spec(spec)
        sys.modules["he_vocabulary"] = he  # its dataclasses look their module up
        try:
            spec.loader.exec_module(he)
        finally:
            sys.modules.pop("he_vocabulary", None)
        self.assertEqual(tool.KEEPER_CLEANUPS, (he.VERIFIED, he.NOT_VERIFIED, he.FAILED, he.NONE_LEFT))

    def test_r43_f3_a_hook_not_put_in_place_fails_the_childs_startup(self):
        """GPT on 7cc1cbf, F3: an audit hook already in place that raises RuntimeError on sys.addaudithook makes
        CPython's sys.addaudithook return normally without adding the hook. The old startup then recorded its
        handshake (hooked) and the child's code ran unobserved: it wrote a marker and was killed by a signal, and a
        handshake with no main code and a signal's end closed as no code run. Now the installed hook must answer a
        challenge (a nonce, raised as an audit event) before the handshake is written or startup returns: unanswered,
        the child exits HOOK_FAILED and none of its code runs. Control: with no such hook, the child runs."""
        import signal
        tool = load_tool()
        with tempfile.TemporaryDirectory() as td:
            site = Path(td) / "site"
            site.mkdir()
            inject = textwrap.dedent("""
                import sys as _s
                def _refuse(event, args):
                    if event == "sys.addaudithook":
                        raise RuntimeError("no more hooks")
                _s.addaudithook(_refuse)
                """)
            marker = Path(td) / "ran.txt"
            code = (f"open({str(marker)!r}, 'w').write('ran'); import os, signal; "
                    "os.kill(os.getpid(), signal.SIGKILL)")
            env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
            env.update(HOLDSHORT_ACT_TRACE=td, PYTHONPATH=str(site), HOLDSHORT_ACT_ROOT=str(TOOLS.parent),
                       HOLDSHORT_ACT_FILES="")
            for prelude, expected in ((inject, (97, False)), ("", (-signal.SIGKILL, True))):
                marker.unlink(missing_ok=True)
                (site / "sitecustomize.py").write_text(prelude + tool.SITECUSTOMIZE, encoding="utf-8")
                child = subprocess.run([sys.executable, "-c", code], env=env, timeout=120, capture_output=True)
                self.assertEqual((child.returncode, marker.exists()), expected, child.stderr[-400:])
            shakes = [line for f in Path(td).glob("audit-*.jsonl") for line in f.read_text().splitlines()
                      if '"handshake"' in line]
            self.assertEqual(len(shakes), 1, shakes)  # the control's alone: no handshake without an answer

    def test_r42_f2_a_childs_whole_startup_is_guarded_and_its_end_must_show_no_code_ran(self):
        """GPT on ea76fca, F2: os.close after the starting record raises (a real child, its descriptor closed
        first): site would swallow it and run the child's code unhooked; the whole startup is guarded, so it exits
        HOOK_FAILED and its code never runs. At the matcher, a child that began its hook (or completed its
        handshake) with no main code ended with status 0: flagged. Controls: killed by a signal; HOOK_FAILED."""
        import ast
        tool = load_tool()
        guard = ast.parse(tool.SITECUSTOMIZE).body[1]
        self.assertEqual(len(guard.body), 1)
        self.assertIsInstance(guard.body[0], ast.Try)  # everything after the environment check, guarded
        handler = guard.body[0].handlers[0]
        self.assertEqual((ast.unparse(handler.type), ast.unparse(handler.body[0])), ("BaseException", "os._exit(97)"))
        self.assertEqual(tool.HOOK_FAILED, 97)
        with tempfile.TemporaryDirectory() as td:
            site = Path(td) / "site"
            site.mkdir()
            inject = textwrap.dedent("""
                import os as _o
                _real = _o.close
                def _close(fd, _real=_real):
                    _real(fd)
                    raise OSError(5, "injected")
                _o.close = _close
                """)
            (site / "sitecustomize.py").write_text(inject + tool.SITECUSTOMIZE, encoding="utf-8")
            marker = Path(td) / "ran.txt"
            env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
            env.update(HOLDSHORT_ACT_TRACE=td, PYTHONPATH=str(site), HOLDSHORT_ACT_ROOT=str(Path(td) / "nowhere"))
            child = subprocess.run([sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"], env=env,
                                   timeout=60, capture_output=True)
            self.assertEqual((child.returncode, marker.exists()), (97, False), child.stderr[-400:])
            self.assertTrue(any('"starting"' in f.read_text() for f in Path(td).glob("audit-*.jsonl")))
        preds, w = world()
        starting = {"event": "starting", "pid": 101, "ppid": 100, "proc": "c", "parent": "p", "spawn": "s1"}
        end = {"event": "exit", "child": 101, "spawn": "s1", "pid": 100, "proc": "p", "case": w["launch"]["case"]}
        for status, flagged in ((0, True), (-9, False), (97, False), (1, True)):
            got = self.problems(preds, [w["launch"], w["spawn"], starting, dict(end, status=status)])
            self.assertEqual(any("no evidence it ran none of its code" in p for p in got), flagged, (status, got))
        for status, flagged in ((0, True), (-15, False)):  # a handshake, no main code
            got = self.problems(preds, [w["launch"], w["spawn"], w["shake"], dict(end, status=status)])
            self.assertEqual(any("recorded no main code" in p for p in got), flagged, (status, got))

    def test_r42_f3_an_unstartable_command_needs_a_positive_absence_and_the_keepers_failure_report(self):
        """GPT on ea76fca, F3: the judged UNSTARTABLE name on the child's absolute PATH as a file that is not
        executable (it could be made executable before the keeper's start): the lookup's verdict is unknown, not
        absent; any error but ENOENT or ENOTDIR is unknown too. At the matcher, a forwarded UNSTARTABLE command found
        absent is accepted only on the keeper's own report that it could not start that command (FileNotFoundError,
        errno 2): none, another errno, another error, another command, or another launch's report: refused."""
        tool = load_tool()
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "bin").mkdir()
            present = Path(td) / "bin" / "holdshort-x"
            present.write_text("#!/bin/sh\n", encoding="utf-8")
            present.chmod(0o644)  # not executable: which() skips it, yet it is there
            got = tool._launch_identity(None, [sys.executable, "k.py", "--", "holdshort-x"], td,
                                        {"PATH": str(Path(td) / "bin")})
            self.assertEqual((got.get("forward_lookup"), got["forward_missing"]), ("unknown", False))
            present.unlink()
            got = tool._launch_identity(None, [sys.executable, "k.py", "--", "holdshort-x"], td,
                                        {"PATH": str(Path(td) / "bin")})
            self.assertEqual((got.get("forward_lookup"), got["forward_missing"]), ("absent", True))  # control
        self.assertEqual(tool._ident("/" + "a" * 300), (None, "OSError"))  # ENAMETOOLONG: unknown, not absent
        preds, w = world()
        preds["tools/fx.py"]["lines"].append(("launch", 11, 11, ("unstartable", "holdshort-x")))
        right = {"error": "FileNotFoundError", "errno": 2, "strerror": "No such file", "filename": "holdshort-x"}
        with tempfile.TemporaryDirectory() as td:
            k = dict(self.keeper(td, w, ["holdshort-x"], 11), forward_missing=True, forward_lookup="absent")

            def refused(*reports):
                got = load_tool().audit_problems([k, w["spawn"], *reports], preds, td)[0]
                return any("with no report of the keeper's that it failed to start" in p for p in got)
            self.assertTrue(refused())  # no report
            for wrong in (dict(right, errno=13), dict(right, error="PermissionError"), dict(right, filename="other")):
                self.assertTrue(refused(*keeper_reports(w, {"keeper": 101}, wrong)), wrong)
            self.assertTrue(refused(*keeper_reports(w, {"keeper": 101}, right, spawn="s9")))  # another launch's
            self.assertFalse(refused(*keeper_reports(w, {"keeper": 101}, right)))  # control

    def test_r42_f4_a_program_a_launch_relies_on_stays_unwritten_through_the_launch(self):
        """GPT on ea76fca, F4: the verified keeper launched at t=10 (its interpreter, its script, the forwarded
        interpreter by a hard link /w/python); a write onto the keeper's script after its digest, a rename onto it, a
        write through another name of it (its identity), a write onto the forwarded program's path or its identity:
        each refused (its launch-time snapshot is no proof of what ran). Control: the same writes before the launch,
        each with its completion (GPT on 7cc1cbf, F1: a write with none stays live). The hook records every write's
        file identity, whatever its suffix, and the script's identity at launch."""
        import inspect
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            tool = load_tool()
            k = dict(self.keeper(td, w, ["/w/python", "-c", "pass"]), t=10, script_id=[3, 33],
                     forward_program="/w/python", forward_program_id=PYID)
            script = k["script"]
            base = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 11}
            writes = [dict(base, path=script, resolved=script),
                      dict(base, event="os.rename", path=script, resolved=script, source="/tmp/evil.py"),
                      dict(base, path="/tmp/alias.py", resolved="/tmp/alias.py", file_id=[3, 33]),
                      dict(base, path="/w/python", resolved="/w/python"),
                      dict(base, path="/w/other", resolved="/w/other", file_id=PYID)]

            def refused(*records):
                got = tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            for wr in writes:
                self.assertTrue(refused(wr), wr)
                self.assertFalse(refused(*completed(dict(wr, t=5))), wr)  # control: before the launch, and ended
            got = tool._launch_identity(None, [sys.executable, script, "--", "x"], td, None)
            self.assertEqual(got["script_id"], tool._file_id(script))
        self.assertIn('rec["file_id"], err = _ident(rec["resolved"])', inspect.getsource(tool._audit_event))

    def test_r43_f1_a_write_reaching_a_relied_on_program_is_live_until_it_is_known_to_have_ended(self):
        """GPT on 7cc1cbf, F1: a descriptor opened on the keeper's script for writing before the launch (an O_RDWR
        open at t=5, no completion) can be written through after the launch's snapshot, with no other event: it is
        live to the run's end, and refused. A synchronous write before the launch with its verified completion is
        the control; an unverified completion, or one after the launch began, is no end. The launch's interval
        begins before its identity and digest reads (begins=9, its record at t=10): a write between them is inside.
        A rename of a directory above the script, of a name a link on the way passes through, a link whose source is
        the script, a rename whose destination has the script's identity after it, or a move of the script or of a
        directory above it: refused; each completed before the launch, of another file, or a copy (it only reads its
        source): the controls. The hook records the launch's start before its reads,
        the names it is reached by, and a wrapped rename's return with its destination's identity."""
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            tool = load_tool()
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9, script_id=[3, 33],
                     script_routes=["/w/link/host_keeper.py"])
            script = k["script"]
            base = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": w["launch"]["case"], "inside": [], "caller": None, "t": 5}

            def refused(*records):
                got = tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            held = dict(base, path=script, resolved=script, absolute=script, file_id=[3, 33])
            self.assertTrue(refused(held))  # GPT's: opened before, written through after, no completion
            ended = completed(dict(held), at=6)
            self.assertFalse(refused(*ended))  # control: its verified completion before the launch
            self.assertTrue(refused(ended[0], dict(ended[1], file_id=None)))  # an unverified completion: live
            self.assertTrue(refused(ended[0], dict(ended[1], t=9.5)))  # ended after the launch began
            self.assertTrue(refused(*completed(dict(held, t=9.2), at=9.5)))  # during the launch's own reads
            raised = dict(held, t=11, open="or", destroys=True)
            failed = {"event": "opened", "open": "or", "failed": "ValueError", "pid": 100, "proc": "p", "t": 11.1}
            self.assertTrue(refused(raised, failed))  # GPT on 7f43e1a, F1: an open that raised having truncated
            self.assertFalse(refused(dict(raised, destroys=False), dict(failed, failed="FileNotFoundError")))  # control
            moved = dict(base, event="os.rename", path=td, resolved=os.path.realpath(td), absolute=td,
                         source="/tmp/elsewhere", source_names=["/tmp/elsewhere"] * 2)
            self.assertTrue(refused(moved))  # a directory above the script, never known to have ended
            self.assertFalse(refused(*completed(moved)))  # control: its return before the launch
            via = dict(base, event="os.rename", path="/w/link", resolved="/w/real", absolute="/w/link",
                       source="/tmp/other", source_names=["/tmp/other"] * 2, t=11)
            self.assertTrue(refused(*completed(via, at=12)))  # a name a link on the way leads through
            self.assertTrue(refused(*completed(dict(via, path="/w/q", resolved="/w/q", absolute="/w/q",
                                                    event="os.link", source="/w/s", source_id=[3, 33]), at=12)))
            other = dict(via, path="/w/q", resolved="/w/q", absolute="/w/q")
            renamed = completed(other, at=12)
            self.assertTrue(refused(renamed[0], dict(renamed[1], file_id=[3, 33])))  # its destination: the script
            self.assertFalse(refused(*renamed))  # control: another file, after
            copied = dict(other, event="shutil.copyfile", source=script, source_id=[3, 33])
            self.assertFalse(refused(*completed(copied, at=12)))  # control: a copy only reads its source
            self.assertFalse(refused(*completed(dict(copied, event="shutil.copytree", source=td), at=12)))  # control
            self.assertTrue(refused(*completed(dict(copied, event="shutil.move", source_names=[script] * 2),
                                               at=12)))  # a move takes it away
            self.assertTrue(refused(*completed(dict(copied, event="shutil.move", source=td, source_id=None,
                                                    source_names=[td] * 2), at=12)))
        with tempfile.TemporaryDirectory() as td:  # the real hook, in a child process
            out = Path(td) / "trace"
            out.mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                open({td!r} + '/a.txt', 'w').close()
                os.symlink(sys.executable, {td!r} + '/py')
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import os, subprocess\\n"
                             "os.rename({td!r} + '/a.txt', {td!r} + '/b.txt')\\n"
                             "subprocess.run([{td!r} + '/py', '-c', 'pass'], check=True)\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            st = os.stat(Path(td, "b.txt"))
            moved = [r for r in records if r.get("event") == "os.rename"]
            self.assertEqual(len(moved), 1, records)
            ends = [r for r in records if r.get("event") == "done" and r.get("op") == moved[0].get("op")]
            self.assertEqual([r.get("file_id") for r in ends], [[st.st_dev, st.st_ino]], records)
            self.assertLess(moved[0]["t"], ends[0]["t"])
            launch = [r for r in records if r.get("event") == "subprocess.Popen" and r.get("kind") == "launch"]
            self.assertEqual(len(launch), 1, records)
            self.assertLess(launch[0]["begins"], launch[0]["t"])
            self.assertIn(td + "/py", launch[0]["routes"])
            self.assertIn(os.path.realpath(sys.executable), launch[0]["routes"])

    def test_r43_f4_a_write_is_known_by_the_file_its_descriptor_names_else_unknown(self):
        """GPT on 7cc1cbf, F4: os.open('alias.txt', os.O_WRONLY, dir_fd=d) reaches a hard link of the edited copy in
        d's directory, while the hook's pathname lookup (no dir_fd in CPython's open event) finds an unrelated
        alias.txt in this process's directory: its record carried that file's identity, and the copy-edit stood.
        Now: the inventory refuses an open whose file is not the one its name gives in this process's directory
        (os.open's dir_fd, open()'s opener or closefd, positional or by keyword); the hook records, once an open
        returns, the identity of the file its descriptor names (opened), and the matcher takes a write's identity
        from it, or from a namespace call's return; a write with neither is unknown (its snapshot of an absent name
        included), never a known other file: it overlaps a copy-edit, and reaches a launch's programs. Controls: the
        forms the host suites use; the descriptor naming another file; an open that raised (nothing opened)."""
        import ast
        tool = load_tool()
        for src, refused in (("os.open(p, os.O_WRONLY, dir_fd=d)", True), ("os.open(p, os.O_RDONLY, dir_fd=d)", True),
                             ("open(p, 'w', opener=o)", True), ("open(p, 'r', opener=o)", True),
                             ("open(p, 'w', closefd=False)", True),
                             ("open(p, 'w', -1, None, None, None, True, o)", True),
                             ("open(p, 'w', encoding='utf-8', newline='')", False),
                             ("os.open(p, os.O_WRONLY, 0o600)", False)):
            tree = ast.parse("import os\n" + src)
            got = tool._write_target(tree.body[1].value, tool.Names(tree))
            self.assertEqual(got is not None and got[1] is None, refused, (src, got))
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("launch", 10, 10, ("py", frozenset({"brief_route.py"}))),
                                          ("write", 12, 12, "*"), ("copy-edit", 12, 12, None)]
        copy, alias = "/elsewhere/copy/hosts/grok/brief_route.py", "/elsewhere/cwd/alias.txt"
        x = "EDITED = 1\n"
        sha = hashlib.sha256(x.encode()).hexdigest()
        case = w["launch"]["case"]
        launch = dict(w["launch"], argv=[PY, copy], script=copy)
        main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text=x, t=22)
        a_open = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": copy,
                  "resolved": copy, "pid": 100, "proc": "p", "inside": [], "caller": None, "case": case, "t": 20,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55], "open": "oa"}
        a_opened = {"event": "opened", "open": "oa", "file_id": [5, 55], "pid": 100, "proc": "p", "t": 20.1}
        a_done = {"event": "written", "resolved": copy, "sha": sha, "pid": 100, "proc": "p", "case": case, "t": 21,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55], "nlink": 1}
        b_open = {k: v for k, v in dict(a_open, path="alias.txt", resolved=alias, t=20.5, file_id=[9, 99],
                                        open="ob").items() if k not in ("write", "sync")}
        b_opened = {"event": "opened", "open": "ob", "pid": 100, "proc": "p", "t": 20.6}
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            head = {os.path.join("hosts", "grok", "brief_route.py"): hashlib.sha256(b"ORIGINAL = 1\n").hexdigest()}

            def flagged(*records):
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], main, a_open, a_opened, *records,
                                                  a_done], preds, td, head)[0]
                return any(copy in p for p in got)
            self.assertTrue(flagged(b_open, dict(b_opened, file_id=[5, 55])))  # GPT's: its descriptor names the copy
            self.assertTrue(flagged(b_open))  # no identity established: unknown
            self.assertTrue(flagged(dict(b_open, file_id=None)))  # an absent name's snapshot, nothing after: unknown
            self.assertFalse(flagged(b_open, dict(b_opened, file_id=[9, 99])))  # control: it names another file
            self.assertTrue(flagged(dict(b_open, destroys=True), dict(b_opened, failed="ValueError")))  # it may have
            # truncated its file before it raised (GPT on 7f43e1a, F1)
            self.assertFalse(flagged(dict(b_open, destroys=False), dict(b_opened, failed="FileNotFoundError")))
            # control: its flags neither truncate nor create, and it raised: nothing changed
        with tempfile.TemporaryDirectory() as td:
            k = dict(self.keeper(td, w, [PY, "-c", "pass"]), t=10, begins=9)
            base = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12,
                    "pid": 100, "proc": "p", "case": case, "inside": [], "caller": None, "t": 11, "path": alias,
                    "resolved": alias, "absolute": alias, "file_id": None, "open": "oc"}

            def refused(*records):
                got = tool.audit_problems([k, w["spawn"], *records], preds, td)[0]
                return any("a program it relies on" in p for p in got)
            self.assertTrue(refused(base))  # unknown, during the keeper's launch
            self.assertFalse(refused(base, {"event": "opened", "open": "oc", "file_id": [9, 99], "pid": 100,
                                            "proc": "p", "t": 11.1}))  # control: another file
            raised = {"event": "opened", "open": "oc", "failed": "ValueError", "pid": 100, "proc": "p", "t": 11.1}
            self.assertTrue(refused(dict(base, destroys=True), raised))  # raised, may have truncated (7f43e1a, F1)
            self.assertFalse(refused(dict(base, destroys=False), raised))  # control: neither truncates nor creates
        with tempfile.TemporaryDirectory() as td:  # the real hook, in a child process
            out = Path(td) / "trace"
            for sub in ("trace", "cwd", "other"):
                (Path(td) / sub).mkdir()
            Path(td, "copy.py").write_text("ORIGINAL = 1\n", encoding="utf-8")
            Path(td, "cwd", "alias.txt").write_text("unrelated\n", encoding="utf-8")
            os.link(Path(td, "copy.py"), Path(td, "other", "alias.txt"))
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                os.chdir({td!r} + '/cwd')
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import os\\n"
                             "d = os.open({td!r} + '/other', os.O_RDONLY)\\n"
                             "fd = os.open('alias.txt', os.O_WRONLY, dir_fd=d)\\n"
                             "os.close(fd)\\n"
                             "open('new.txt', 'w').close()\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            copy_st, other_st = os.stat(Path(td, "copy.py")), os.stat(Path(td, "cwd", "alias.txt"))
            opens = [r for r in records if r.get("event") == "open" and r.get("kind") == "write"]
            self.assertEqual([r.get("file_id") for r in opens], [[other_st.st_dev, other_st.st_ino], None])
            got = {r["open"]: r.get("file_id") for r in records if r.get("event") == "opened"}
            new_st = os.stat(Path(td, "cwd", "new.txt"))
            self.assertEqual([got.get(r.get("open")) for r in opens],
                             [[copy_st.st_dev, copy_st.st_ino], [new_st.st_dev, new_st.st_ino]], records)

    def test_r43_f5_a_completion_never_blocks_or_reads_beyond_its_bound(self):
        """GPT on 7cc1cbf, F5: after the real Path.write_text has returned and closed the file, the path is replaced
        with a FIFO (no writer), a link to a device (/dev/zero), or the same file grown to 64 GiB (sparse), before
        the completion opens it. The old observer blocked on the FIFO's open, and read the device or the huge file
        without end. Now it opens without blocking, without following a link and without taking a terminal, checks
        a regular file of the write's own identity within COMPLETION_LIMIT before reading, reads exactly the size
        its fstat gave, and leaves anything else unverified (refused): each child returns within its time bound.
        Control: an untouched write, verified with its bytes. The class: a launch's script digest and a main script's
        text read a FIFO put at the script's path at once, as none (control: a regular script)."""
        def run(td: str, case: str):
            script = textwrap.dedent(f"""
                import importlib.util, os, pathlib, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                path = pathlib.Path({td!r}) / "copy.py"
                audit = os.open({td!r} + "/audit.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                fm._AUDIT.update(fd=audit, proc="p", busy=set())
                real = pathlib.Path.write_text

                def substituting(self, *args, **kwargs):
                    out = real(self, *args, **kwargs)
                    if {case!r} == "fifo":
                        os.unlink(self)
                        os.mkfifo(self)
                    elif {case!r} == "device":
                        os.unlink(self)
                        os.symlink("/dev/zero", self)
                    elif {case!r} == "huge":
                        os.truncate(self, 64 << 30)
                    return out
                pathlib.Path.open = fm._audit_sync_open(pathlib.Path.open)
                fm._audit_sync(substituting, "Path.write_text")(path, "EDITED = 1\\n")
                print("returned")
                """)
            try:
                child = subprocess.run([sys.executable, "-I", "-c", script], timeout=60, capture_output=True,
                                       text=True)
            except subprocess.TimeoutExpired:
                self.fail(f"{case}: the completion did not return within its bound")
            self.assertEqual((child.returncode, child.stdout.strip()), (0, "returned"), child.stderr[-400:])
            return [json.loads(x) for x in Path(td, "audit.jsonl").read_text().splitlines()]
        for case in ("fifo", "device", "huge"):
            with tempfile.TemporaryDirectory() as td:
                done = run(td, case)
                self.assertTrue(all(r.get("file_id") is None for r in done), (case, done))  # unverified, or none
        with tempfile.TemporaryDirectory() as td:
            done = run(td, "none")
            st = os.stat(Path(td, "copy.py"))
            self.assertEqual([(r["file_id"], r["sha"]) for r in done],
                             [([st.st_dev, st.st_ino], hashlib.sha256(b"EDITED = 1\n").hexdigest())])  # control
        with tempfile.TemporaryDirectory() as td:  # the class: a launch's script digest, a main script's text
            os.mkfifo(Path(td, "fifo.py"))
            Path(td, "real.py").write_text("pass\n", encoding="utf-8")
            script = textwrap.dedent(f"""
                import importlib.util, json, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                got = fm._launch_identity(None, [sys.executable, "fifo.py"], {td!r}, None)
                ok = fm._launch_identity(None, [sys.executable, "real.py"], {td!r}, None)
                print(json.dumps([got["script_sha"], fm._audit_text({td!r} + "/fifo.py"), ok["script_sha"],
                                  fm._audit_text({td!r} + "/real.py")]))
                """)
            try:
                child = subprocess.run([sys.executable, "-I", "-c", script], timeout=60, capture_output=True,
                                       text=True)
            except subprocess.TimeoutExpired:
                self.fail("a FIFO script blocked the launch's digest or the main script's read")
            self.assertEqual(json.loads(child.stdout), [None, None, hashlib.sha256(b"pass\n").hexdigest(), "pass\n"],
                             child.stderr[-400:])  # the FIFO: none, at once; control: a regular script

    def test_r42_f5_a_write_of_any_name_or_an_unknown_file_overlapping_a_copy_edit_refuses_it(self):
        """GPT on ea76fca, F5: a second writer opens a hard link alias.txt of the edited copy, unlinks it (the copy has
        one link at completion) and writes through its descriptor during the edit. Its record, as the old hook made
        it, carries no file identity: refused (an unknown file could be the copy); the alias recorded with the copy's
        identity: refused. Control: a write of another, known file. The real hook records the alias's open with the
        copy's identity, whatever its suffix, the descriptor held across the unlink."""
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("launch", 10, 10, ("py", frozenset({"brief_route.py"}))),
                                          ("write", 12, 12, "*"), ("copy-edit", 12, 12, None)]
        copy, alias = "/elsewhere/copy/hosts/grok/brief_route.py", "/elsewhere/alias.txt"
        x = "EDITED = 1\n"
        sha = hashlib.sha256(x.encode()).hexdigest()
        case = w["launch"]["case"]
        launch = dict(w["launch"], argv=[PY, copy], script=copy)
        main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text=x, t=22)
        a_open = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": copy,
                  "resolved": copy, "pid": 100, "proc": "p", "inside": [], "caller": None, "case": case, "t": 20,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55]}
        a_done = {"event": "written", "resolved": copy, "sha": sha, "pid": 100, "proc": "p", "case": case, "t": 21,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55], "nlink": 1}
        b_open = {k: v for k, v in dict(a_open, path=alias, resolved=alias, t=20.5, unestablished=True).items()
                  if k not in ("file_id", "write", "sync")}  # as the old hook recorded a non-.py write
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            head = {os.path.join("hosts", "grok", "brief_route.py"): hashlib.sha256(b"ORIGINAL = 1\n").hexdigest()}

            def flagged(*records):
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], main, *with_opens(*records)], preds,
                                                 td, head)[0]
                return any(copy in p for p in got)
            self.assertTrue(flagged(a_open, b_open, a_done))  # an unknown file, overlapping
            self.assertTrue(flagged(a_open, dict(b_open, file_id=[5, 55], unestablished=False), a_done))  # the copy
            self.assertFalse(flagged(a_open, dict(b_open, file_id=[9, 99], unestablished=False), a_done))  # control
        with tempfile.TemporaryDirectory() as td:  # the real hook, in a child process
            out = Path(td) / "trace"
            out.mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                open({td!r} + '/copy.py', 'w').close()
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("import os\\n"
                             "os.link({td!r} + '/copy.py', {td!r} + '/alias.txt')\\n"
                             "f = open({td!r} + '/alias.txt', 'w')\\n"
                             "os.unlink({td!r} + '/alias.txt')\\n"
                             "f.write('B = 2\\\\n')\\n"
                             "f.close()\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            st = os.stat(Path(td, "copy.py"))
            opened = [r for r in records
                      if r.get("event") == "open" and str(r.get("resolved", "")).endswith("alias.txt")]
            self.assertEqual([r.get("file_id") for r in opened], [[st.st_dev, st.st_ino]], opened)
            linked = [r for r in records if r.get("event") == "os.link"]
            self.assertEqual([r.get("source_id") for r in linked], [[st.st_dev, st.st_ino]], linked)

    def test_r42_f6_a_completion_is_one_objects_identity_and_bytes(self):
        """GPT on ea76fca, F6: between the completion's identity check and its digest, another file is renamed over
        the written path (a deterministic interposition at the digest step). The completion must never pair the
        written file's identity with the replacement's bytes: it is unverified (no identity), and so refused. A
        rename onto the path whose event comes before the edit's open stays unresolved: refused (a pin)."""
        import pathlib
        from unittest import mock
        tool = load_tool()
        with tempfile.TemporaryDirectory() as td:
            path, other = Path(td) / "copy.py", Path(td) / "other.py"
            other.write_text("REPLACED = 1\n", encoding="utf-8")
            audit = os.open(os.path.join(td, "audit.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            step = "_fd_sha" if hasattr(tool, "_fd_sha") else "_file_sha"  # the digest step, at either version
            real = getattr(tool, step)

            def interposed(*args):
                os.rename(other, path)  # another file over the path, after the identity was taken
                return real(*args)
            saved = dict(tool._AUDIT)
            try:
                tool._AUDIT.update(fd=audit, proc="p", busy=set())
                write = tool._audit_sync(pathlib.Path.write_text, "Path.write_text")
                with mock.patch.object(pathlib.Path, "open", tool._audit_sync_open(pathlib.Path.open)), \
                        mock.patch.object(tool, step, interposed):
                    write(path, "EDITED = 1\n")
            finally:
                tool._AUDIT.clear()
                tool._AUDIT.update(saved)
                os.close(audit)
            done = [json.loads(x) for x in Path(td, "audit.jsonl").read_text().splitlines()]
        self.assertEqual(len(done), 1, done)
        edited, replaced = (hashlib.sha256(t.encode()).hexdigest() for t in ("EDITED = 1\n", "REPLACED = 1\n"))
        self.assertFalse(done[0]["file_id"] is not None and done[0]["sha"] == replaced, done)  # never mismatched
        self.assertIsNone(done[0]["file_id"], done)  # unverified
        self.assertEqual(done[0]["sha"], edited)  # the bytes of the file it wrote, read through its descriptor
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("launch", 10, 10, ("py", frozenset({"brief_route.py"}))),
                                          ("write", 12, 12, "*"), ("copy-edit", 12, 12, None)]
        copy = "/elsewhere/copy/hosts/grok/brief_route.py"
        case = w["launch"]["case"]
        launch = dict(w["launch"], argv=[PY, copy], script=copy)
        main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text="EDITED = 1\n", t=22)
        a_open = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": copy,
                  "resolved": copy, "pid": 100, "proc": "p", "inside": [], "caller": None, "case": case, "t": 20,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55]}
        a_done = {"event": "written", "resolved": copy, "sha": edited, "pid": 100, "proc": "p", "case": case, "t": 21,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55], "nlink": 1}
        moved = dict(a_open, event="os.rename", t=19, source="/elsewhere/new.py", source_id=[7, 77], file_id=None)
        for k in ("write", "sync"):
            moved.pop(k)
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            head = {os.path.join("hosts", "grok", "brief_route.py"): hashlib.sha256(b"ORIGINAL = 1\n").hexdigest()}

            def flagged(*records):
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], main, *with_opens(*records)], preds,
                                                 td, head)[0]
                return any(copy in p for p in got)
            self.assertTrue(flagged(moved, a_open, a_done))  # an unresolved rename onto it: refused
            self.assertTrue(flagged(a_open, dict(a_done, file_id=None)))  # an unverified completion: refused
            self.assertFalse(flagged(a_open, a_done))  # control

    def test_r41_f1_an_indirect_end_closes_only_the_verified_keepers_forwarded_command(self):
        """GPT on ebcdba2, F1: an ordinary judged launch (not the keeper; its own child hooked, with its main code), a
        handshake in a distinct descendant naming that launch's token, no main code for the descendant, and an end
        recorded for the intermediate process only: that end is no
        evidence the descendant ended: flagged. Through the verified keeper, an end closes only its judged forwarded
        command: a descendant running another command is flagged. Controls: the keeper's forwarded command, ended;
        a direct child ended (its own launch's end)."""
        preds, w = world()
        case = w["launch"]["case"]
        end = {"event": "exit", "child": 101, "status": -9, "spawn": "s1", "pid": 100, "proc": "p", "case": case}
        grand = dict(w["shake"], ppid=101, pid=102, proc="g")  # its descendant, naming its launch's token
        got = self.problems(preds, [*w.values(), grand, end])
        self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
        self.assertEqual(self.problems(preds, [w["launch"], w["spawn"], w["shake"], end]), [])  # control: direct
        with tempfile.TemporaryDirectory() as td:
            k = self.keeper(td, w, [PY, "-c", "pass"])
            tool = load_tool()
            self.assertEqual(tool.audit_problems([k, w["spawn"], grand, *keeper_killed(w, -9)], preds, td)[0],
                             [])  # control: the keeper's report of its child killed (GPT on ea76fca, F1)
            other = dict(grand, argv=[PY, "-c", "print(9)"])  # not the command the keeper was handed
            got = tool.audit_problems([k, w["spawn"], other, end], preds, td)[0]
            self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)

    def test_r41_f2_a_program_is_classified_by_its_recorded_identity_alone(self):
        """GPT on ebcdba2, F2: (a) a python-shaped name whose recorded identity is another, non-Python file; (b) an
        interpreter of another identity whose name is not python-shaped; (c) a judged forwarded command whose
        program's identity was not recorded. Each is refused: only the tracing interpreter is supported, and no
        name decides. Controls: the tracing interpreter by identity; a forwarded UNSTARTABLE name the lookup
        recorded as missing; the hook records that finding."""
        preds, w = world()
        named = dict(w["launch"], argv=["/usr/bin/python3.99", "-c", "pass"], program="/usr/bin/python3.99",
                     program_id=[1, 7], named_id=[1, 7])  # (a): python-shaped, another file
        got = self.problems(preds, [named, w["spawn"], w["shake"], dict(w["main"], argv=named["argv"])])
        self.assertTrue(any("only the tracing interpreter is supported" in p for p in got), got)
        other = dict(w["launch"], kind="elsewhere", argv=["/opt/interp", "-c", "pass"], program="/opt/interp",
                     program_id=[1, 99], named_id=[1, 99], tests=[["test", "tools/fx.py", 10]], **{"class": "repo"})
        for k in ("file", "line", "inside", "caller"):
            other.pop(k)
        got = self.problems(preds, [other, w["spawn"]])  # (b): another interpreter's identity, no python name
        self.assertTrue(any("only the tracing interpreter is supported" in p for p in got), got)
        self.assertEqual(self.problems(preds, w.values()), [])  # control: the tracing interpreter, by identity
        preds["tools/fx.py"]["lines"].append(("launch", 11, 11, ("unstartable", "holdshort-x")))
        with tempfile.TemporaryDirectory() as td:  # (d): the lookup found no such program, but no line judges the
            k = self.keeper(td, w, ["holdshort-unjudged"], 11)  # name UNSTARTABLE: refused (the coordinator)
            self.assertTrue(k["forward_missing"] and k["forward_program_id"] is None)
            got = load_tool().audit_problems([k, w["spawn"]], preds, td)[0]
            self.assertTrue(any("a command of no Python program" in p for p in got), got)
        with tempfile.TemporaryDirectory() as td:
            k = dict(self.keeper(td, w, ["holdshort-x"], 11), forward_program_id=None)
            k.pop("forward_missing")  # (c): no identity, and no lookup's finding recorded
            got = load_tool().audit_problems([k, w["spawn"]], preds, td)[0]
            self.assertTrue(any("whose program's identity was not recorded" in p for p in got), got)
            failed = keeper_reports(w, {"keeper": 101}, {"error": "FileNotFoundError", "errno": 2,
                                                         "strerror": "No such file", "filename": "holdshort-x"})
            self.assertEqual(load_tool().audit_problems([dict(k, forward_missing=True), w["spawn"], *failed], preds,
                                                        td)[0], [])  # control: the lookup found no such program, the
            # name is judged UNSTARTABLE, and the keeper reported it could not start it (GPT on ea76fca, F3)
            got = load_tool()._launch_identity(None, [sys.executable, "k.py", "--", "holdshort-no-such-xyz"], td,
                                               {"PATH": td})
            self.assertEqual((got["forward_program_id"], got["forward_missing"]), (None, True))

    def test_r41_f3_a_launch_is_checked_by_recorded_ids_and_its_childs_running_image(self):
        """GPT on ebcdba2, F3: two recorded names of one executable (a hard link: equal file ids, distinct real
        paths) are one program; distinct ids are not, whatever the paths. A hooked child's image (the kernel's
        /proc/self/exe, recorded by its own hook) must be the program its launch recorded, else flagged. A program
        in a directory the run writes is refused: its launch-time identity is a snapshot the run could change."""
        import inspect
        tool = load_tool()
        with tempfile.TemporaryDirectory() as td:
            one, two = Path(td) / "a" / "tool", Path(td) / "b" / "tool"
            one.parent.mkdir()
            two.parent.mkdir()
            one.write_text("#!/bin/sh\n", encoding="utf-8")
            one.chmod(0o755)
            os.link(one, two)
            got = tool._launch_identity(str(one), [str(two)], td, None)
            self.assertNotEqual(got["program"], got["named"])
            self.assertEqual(got["program_id"], got["named_id"])  # one file under two names
        self.assertEqual(tool._file_id("/proc/self/exe"), tool._file_id(os.path.realpath(sys.executable)))
        self.assertIn('"/proc/self/exe"', inspect.getsource(tool.audit_install))
        preds, w = world()
        pin = {"/a/tool": "fixture"}
        linked = dict(w["launch"], kind="elsewhere", argv=["/b/tool"], executable="/a/tool", program="/a/tool",
                      named="/b/tool", program_id=[1, 7], named_id=[1, 7], tests=[["test", "tools/fx.py", 10]],
                      **{"class": "repo"})
        for k in ("file", "line", "inside", "caller"):
            linked.pop(k)
        got = self.problems(preds, [linked, dict(w["spawn"], ok=False, raised="OSError")], pin)
        self.assertFalse(any("is not the one its command names" in p for p in got), got)  # one file: no refusal
        apart = dict(linked, named_id=[1, 8])
        got = self.problems(preds, [apart, dict(w["spawn"], ok=False, raised="OSError")], pin)
        self.assertTrue(any("is not the one its command names" in p for p in got), got)  # control: two files
        got = self.problems(preds, [*w.values()][:2] + [dict(w["shake"], exe_id=[1, 9]), w["main"]])
        self.assertTrue(any("running an image other than the program its launch recorded" in p for p in got), got)
        self.assertEqual(self.problems(preds, w.values()), [])  # control: the image its launch recorded
        wrote = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12,
                 "path": PY, "resolved": PY, "pid": 100, "proc": "p", "case": w["launch"]["case"],
                 "inside": [], "caller": None, "t": 0}
        got = self.problems(preds, [wrote, dict(w["launch"], program="/usr/bin/python3-fixture"),
                                    *[r for k, r in w.items() if k != "launch"]])
        self.assertTrue(any("a program it relies on" in p for p in got), got)  # its own file, written (F4 since)

    def test_r41_f4_overlapping_writes_are_grouped_by_the_files_identity(self):
        """GPT on ebcdba2, F4: two judged synchronous writes reaching one file by two names (a hard link), their
        intervals overlapping, then the child runs the edited copy: the attribution is refused. Refused too: the
        file with a second name at completion (st_nlink 2), and a completion whose file identity is unverified.
        Control: the other name's write completed before the edit opened, one name at completion. The real hook
        records the identity of the file the call opened and its link count at completion."""
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("launch", 10, 10, ("py", frozenset({"brief_route.py"}))),
                                          ("write", 12, 12, "*"), ("copy-edit", 12, 12, None)]
        copy, alias = "/elsewhere/copy/hosts/grok/brief_route.py", "/elsewhere/alias.py"
        x = "EDITED = 1\n"
        sha = hashlib.sha256(x.encode()).hexdigest()
        case = w["launch"]["case"]
        launch = dict(w["launch"], argv=[PY, copy], script=copy)
        main = dict(w["main"], event="cpython.run_file", main=copy, argv=[PY, copy], text=x, t=22)
        a_open = {"event": "open", "kind": "write", "class": "test", "file": "tools/fx.py", "line": 12, "path": copy,
                  "resolved": copy, "pid": 100, "proc": "p", "inside": [], "caller": None, "case": case, "t": 20,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55]}
        a_done = {"event": "written", "resolved": copy, "sha": sha, "pid": 100, "proc": "p", "case": case, "t": 21,
                  "write": "wa", "sync": "Path.write_text", "file_id": [5, 55], "nlink": 1}
        b_open = dict(a_open, path=alias, resolved=alias, t=19.5, write="wb")
        b_done = dict(a_done, resolved=alias, t=20.5, write="wb", sha="b")
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "hosts" / "grok").mkdir(parents=True)
            head = {os.path.join("hosts", "grok", "brief_route.py"): hashlib.sha256(b"ORIGINAL = 1\n").hexdigest()}

            def flagged(*records):
                got = load_tool().audit_problems([launch, w["spawn"], w["shake"], main, *with_opens(*records)], preds,
                                                 td, head)[0]
                return any(copy in p for p in got)
            self.assertTrue(flagged(b_open, a_open, b_done, a_done))  # one file by two names, overlapping
            self.assertFalse(flagged(b_open, a_open, dict(b_done, t=19.8), a_done))  # control: B done before A
            self.assertTrue(flagged(a_open, dict(a_done, nlink=2)))  # a second name at completion
            self.assertTrue(flagged(a_open, dict(a_done, file_id=None)))  # its file unverified
        with tempfile.TemporaryDirectory() as td:  # the real hook, in a child process
            out = Path(td) / "trace"
            out.mkdir()
            run = textwrap.dedent(f"""
                import importlib.util, os, sys
                spec = importlib.util.spec_from_file_location("fm", {str(TOOLS / "fault_mutants.py")!r})
                fm = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fm)
                fm.audit_install({str(out)!r}, {td!r}, [], False)
                exec(compile("from pathlib import Path\\n"
                             "Path({td!r}, 'one.py').write_text('A = 1\\\\n')\\n"
                             "import os\\n"
                             "os.link({td!r} + '/one.py', {td!r} + '/two.py')\\n"
                             "Path({td!r}, 'one.py').write_text('B = 1\\\\n')\\n", "<string>", "exec"))
                """)
            subprocess.run([sys.executable, "-I", "-c", run], check=True, timeout=60)
            records = [json.loads(line) for f in out.glob("audit-*.jsonl") for line in f.read_text().splitlines()]
            done = [r for r in records if r.get("event") == "written"]
            st = os.stat(Path(td, "one.py"))
            self.assertEqual([(r["file_id"], r["nlink"]) for r in done],
                             [([st.st_dev, st.st_ino], 1), ([st.st_dev, st.st_ino], 2)], done)

    def test_r41_a_child_writes_its_starting_record_before_any_import(self):
        """#187's trial merge of ebcdba2 (the coordinator): a keeper's child killed 0.1 s after its start showed no
        start, since round 40's sitecustomize imported json and drew a token before writing its starting record.
        The record is again the first thing the child writes: the trace file's open and the record's write come
        before any import but the first line's os and sys; the record is valid JSON naming the child's own token and,
        from its environment, the launching process's and the launch's tokens (hex only, else null). A child stopped
        before Python reaches sitecustomize still leaves no record: it is flagged, never accepted (fails closed)."""
        import ast
        tool = load_tool()
        tree = ast.parse(tool.SITECUSTOMIZE)
        self.assertIsInstance(tree.body[0], ast.Import)
        self.assertEqual(sorted(a.name for a in tree.body[0].names), ["os", "sys"])
        guard = tree.body[1]
        self.assertIsInstance(guard, ast.If)

        def calls(node):
            return {ast.unparse(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}
        body = guard.body[0].body if isinstance(guard.body[0], ast.Try) else guard.body  # (inside F2's guard)
        written = next(k for k, s in enumerate(body) if "os.write" in calls(s))
        before = body[:written + 1]
        self.assertIn("os.open", calls(body[0]))
        self.assertFalse([s for s in before if any(isinstance(n, (ast.Import, ast.ImportFrom))
                                                   for n in ast.walk(s))], ast.unparse(guard)[:400])
        with tempfile.TemporaryDirectory() as td:
            site = Path(td) / "site"
            site.mkdir()
            (site / "sitecustomize.py").write_text(tool.SITECUSTOMIZE, encoding="utf-8")
            for proc, spawn, want in (("ab12", "cd34", ("ab12", "cd34")), ("ab12", 'x", "y', ("ab12", None))):
                env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
                env.update(HOLDSHORT_ACT_TRACE=td, PYTHONPATH=str(site), HOLDSHORT_ACT_PROC=proc,
                           HOLDSHORT_ACT_SPAWN=spawn, HOLDSHORT_ACT_ROOT=str(Path(td) / "nowhere"))
                child = subprocess.run([sys.executable, "-c", "pass"], env=env, timeout=60)
                self.assertEqual(child.returncode, 97)  # the hook could not be installed: none of its code ran
                found = [json.loads(line) for f in Path(td).glob("audit-*.jsonl")
                         for line in f.read_text().splitlines()]
                start = [r for r in found if r.get("event") == "starting" and r["pid"] != os.getpid()][-1]
                self.assertEqual((start["parent"], start["spawn"]), want, start)
                self.assertRegex(start["proc"], r"^[0-9a-f]{16}$")
                for f in Path(td).glob("audit-*.jsonl"):
                    f.unlink()

    def test_r40_f1_two_launches_reusing_one_pid_are_two_children(self):
        """GPT on dd618a0, F1: one long-lived parent launches two children in turn; the system gives both pid 101.
        Each launch has its own token, each child its own process token, its own startup and its own end: both
        pass, with their main code or without it. A child with no main code whose launch's end is missing is
        flagged even though the other launch's end (same pid) is recorded; and one whose launch is another case's
        is flagged, as for a main code. The hook hands each child its launch's token and takes it out of the
        child's environment."""
        import inspect
        preds, w = world()
        case = w["launch"]["case"]
        second = {"launch": dict(w["launch"], spawn="s2"), "spawn": dict(w["spawn"], spawn="s2"),
                  "shake": dict(w["shake"], spawn="s2", proc="d"), "main": dict(w["main"], proc="d")}
        end1 = {"event": "exit", "child": 101, "status": -9, "spawn": "s1", "pid": 100, "proc": "p", "case": case}
        end2 = dict(end1, spawn="s2")
        self.assertEqual(self.problems(preds, [*w.values(), end1, *second.values(), end2]), [])  # both ran
        quiet = [w["launch"], w["spawn"], w["shake"], second["launch"], second["spawn"], second["shake"]]
        self.assertEqual(self.problems(preds, [*quiet, end1, end2]), [])  # both stopped before their code, ended
        got = self.problems(preds, [*quiet, end1])  # the second's end missing; the first's (same pid) is no evidence
        self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
        other = dict(second["shake"], case="tools.fx.T.test_b")  # its launch is another case's
        got = self.problems(preds, [w["launch"], w["spawn"], w["shake"], second["launch"], second["spawn"], other,
                                    end1, end2])
        self.assertTrue(any("completed its startup handshake but recorded no main code" in p for p in got), got)
        tool = load_tool()
        traced = {"HOLDSHORT_ACT_TRACE": "/t", "PATH": "/bin"}
        self.assertEqual(tool._child_env(dict(traced), "m.T.t @A", "tok")["HOLDSHORT_ACT_SPAWN"], "tok")
        self.assertIn('os.environ.pop("HOLDSHORT_ACT_SPAWN", None)', inspect.getsource(tool.audit_install))
        self.assertIn('"spawn": launch if child else None', inspect.getsource(tool.audit_install))

    def test_r38_f2_a_launch_is_resolved_in_the_childs_directory(self):
        """GPT on f8771df, F2: two directories, each with its own child.py; a relative operand and an explicit cwd.
        The hook's identity is the file the child selects (by its directory, never the launching process's), and
        the matcher reads only that identity: a keeper started by a relative path is verified by its recorded
        file, and a child running another file than its launch named is flagged."""
        tool = load_tool()
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            Path(one, "child.py").write_text("ONE = 1\n", encoding="utf-8")
            Path(two, "child.py").write_text("TWO = 2\n", encoding="utf-8")
            for where, text in ((one, b"ONE = 1\n"), (two, b"TWO = 2\n")):
                got = tool._launch_identity(None, [sys.executable, "child.py"], where, None)
                self.assertEqual(got["cwd"], os.path.realpath(where))
                self.assertEqual(got["script"], os.path.realpath(os.path.join(where, "child.py")))
                self.assertEqual(got["script_sha"], hashlib.sha256(text).hexdigest())
                self.assertEqual(got["program"], os.path.realpath(sys.executable))
            rel = os.path.relpath(sys.executable, one)  # a relative program: resolved in the child's directory
            self.assertEqual(tool._launch_identity(None, [rel, "child.py"], one, None)["program"],
                             os.path.realpath(sys.executable))
        preds, w = world()
        with tempfile.TemporaryDirectory() as td:
            k = self.keeper(td, w, [PY, "-c", "pass"])
            k["argv"][3] = "tools/host_keeper.py"  # relative: resolved in its recorded directory, not the matcher's
            kid = [dict(w["shake"], ppid=101, pid=102), dict(w["main"], pid=102)]  # the command's child
            self.assertEqual(load_tool().audit_problems([k, w["spawn"], *kid], preds, td)[0], [])
            other = str(Path(td) / "tools" / "other.py")
            Path(other).write_text("pass\n", encoding="utf-8")
            k = self.keeper(td, w, [PY, other])
            shake = dict(w["shake"], ppid=101, pid=102)
            ran = str(Path(td) / "tools" / "host_keeper.py")  # a head file, its argv as given: not the file named
            main = dict(w["main"], pid=102, event="cpython.run_file", main=ran, text="pass\n", argv=[PY, other])
            got = load_tool().audit_problems([k, w["spawn"], shake, main], preds, td)[0]
            self.assertTrue(any("not the file its launch named" in p for p in got), got)

    def test_r39_f2_a_path_search_the_hook_does_not_model_is_refused(self):
        """GPT on c53d5cc, F2: the parent in one directory, the child in another, PATH=bin, each directory with its
        own bin/tool: the parent's file is not the child's. A relative or empty PATH entry, or an environment with
        no PATH, is recorded as a search the hook does not model and refused, before anything else. The matcher's
        own directory never decides whether argv[0] is this Python: the identity recorded at the launch does.
        Controls: an absolute PATH entry; argv[0] recorded as this Python."""
        tool = load_tool()
        here = os.getcwd()
        with tempfile.TemporaryDirectory() as parent, tempfile.TemporaryDirectory() as child:
            for d in (parent, child):
                (Path(d) / "bin").mkdir()
                exe = Path(d) / "bin" / "tool"
                exe.write_text("#!/bin/sh\n", encoding="utf-8")
                exe.chmod(0o755)
            try:
                os.chdir(parent)
                for path, why in (("bin", "'bin'"), (os.pathsep + str(Path(child) / "bin"), "''")):
                    got = tool._launch_identity(None, ["tool"], child, {"PATH": path})
                    self.assertIsNone(got["program"], got)  # never the parent's bin/tool
                    self.assertIn(f"a PATH entry that is not absolute ({why})", got.get("search", ""), got)
                got = tool._launch_identity(None, ["tool"], child, {"HOME": child})  # no PATH given at all
                self.assertIn("has no PATH", got.get("search", ""), got)
                got = tool._launch_identity(None, ["tool"], child, {"PATH": str(Path(child) / "bin")})  # control
                self.assertEqual((got["program"], got.get("search")),
                                 (os.path.realpath(Path(child) / "bin" / "tool"), None))
            finally:
                os.chdir(here)
        preds, w = world()
        got = self.problems(preds, [dict(w["launch"], search="a PATH entry that is not absolute ('bin')"),
                                    *[r for k, r in w.items() if k != "launch"]])
        self.assertTrue(any("a program found by a PATH search with a PATH entry that is not absolute" in p
                            for p in got), got)
        with tempfile.TemporaryDirectory() as td:  # the matcher's directory holds a link to this Python
            (Path(td) / "bin").mkdir()
            os.symlink(sys.executable, Path(td) / "bin" / "python")
            records = [dict(w["launch"], argv=["bin/python", "-c", "pass"], python=sys.executable,
                            named="/elsewhere/bin/python", named_id=[1, 9]),  # the child's bin/python: another
                       # program, by the identity recorded at the launch
                       w["spawn"], w["shake"], dict(w["main"], argv=["bin/python", "-c", "pass"])]
            try:
                os.chdir(td)
                got = self.problems(preds, records)
                self.assertTrue(any("no command the inventory judged at that line" in p for p in got), got)
                records[0] = dict(records[0], named_id=PYID)  # control: recorded as the interpreter
                self.assertEqual(self.problems(preds, records), [])
            finally:
                os.chdir(here)

    def test_r40_f2_a_program_is_python_by_the_identity_recorded_at_its_launch(self):
        """GPT on dd618a0, F2: this interpreter launched through a relative alias (./interpreter, in an explicit
        cwd). The hook records, as the launch is made, the identity (st_dev, st_ino) of the file that runs and of
        the tracing interpreter; the matcher decides "is it Python" from those alone, with the alias removed and
        another directory current, and the same for a command the keeper is handed. A started program whose
        identity was not recorded is refused. Controls: the identities recorded; another file's identity."""
        tool = load_tool()
        here, real = os.getcwd(), os.path.realpath(sys.executable)
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as elsewhere:
            os.symlink(sys.executable, Path(td) / "interpreter")
            got = tool._launch_identity(None, ["./interpreter", "-c", "pass"], td, None)
            fwd = tool._launch_identity(None, [real, "-E", "-s", "k.py", "--", "./interpreter", "-c", "pass"], td,
                                        None)
            os.remove(Path(td) / "interpreter")  # gone before matching; the matcher in another directory
            try:
                os.chdir(elsewhere)
                rec = {"argv": ["./interpreter", "-c", "pass"], "executable": None, "python": sys.executable,
                       **got, "python_id": [os.stat(real).st_dev, os.stat(real).st_ino]}
                self.assertTrue(tool._python_program(rec), rec)
                self.assertEqual(tool._python(rec), 1)
                self.assertEqual(fwd["forward_program_id"], rec["python_id"])
                other = dict(rec, program_id=[rec["program_id"][0], rec["program_id"][1] + 1])
                self.assertFalse(tool._python_program(other))  # control: another file
            finally:
                os.chdir(here)
        preds, w = world()
        alias = dict(w["launch"], kind="elsewhere", argv=["./interpreter", "-c", "pass"],
                     tests=[["test", "tools/fx.py", 10]], **{"class": "repo"})  # reached from the judging line
        for k in ("file", "line", "inside", "caller"):
            alias.pop(k)
        got = self.problems(preds, [alias, w["spawn"]])  # Python by identity: its child must show a handshake
        self.assertTrue(any("0 startup handshakes" in p for p in got), got)
        self.assertEqual(self.problems(preds, [alias, w["spawn"], w["shake"], dict(w["main"], argv=alias["argv"])]),
                         [])  # control: its child, hooked
        unknown = dict(alias, program_id=None)
        got = self.problems(preds, [unknown, w["spawn"], w["shake"], dict(w["main"], argv=alias["argv"])])
        self.assertTrue(any("whose identity the hook did not record at the launch" in p for p in got), got)

    def test_r37_f12_a_grandchild_is_judged_by_the_same_rules(self):
        preds, w = world()
        preds["tools/fx.py"]["lines"].append(("launch", 20, 20, ("c", 1)))  # the child's script launches print(4)
        preds["tools/fx.py"]["templates"].append(
            {"first": 32, "code": "print(4)", "coarse": True, "sentinels": [], "held": []})
        launch = {"event": "subprocess.Popen", "kind": "launch", "class": "code", "file": "<string>", "line": 1,
                  "argv": [PY, "-c", "print(4)"], "executable": None, "python": PY, "named": NAMED, "unhooked": False,
                  "spawn": "s2", "pid": 101, "proc": "c", "case": w["launch"]["case"], "inside": [], "caller": None,
                  **IDS}
        spawn = dict(w["spawn"], spawn="s2", child=103, pid=101, proc="c")
        shake = dict(w["shake"], parent="c", spawn="s2", ppid=101, pid=103, proc="g")
        main = dict(w["main"], pid=103, proc="g", main="print(4)\n", text="print(4)\n", argv=[PY, "-c", "print(4)"])
        base = [*w.values(), launch, spawn]
        self.assertEqual(self.problems(preds, [*base, shake, main]), [])  # control: hooked, judged at its line
        self.assertTrue(any("0 startup handshakes" in p for p in self.problems(preds, [*base, main])))
        other = dict(main, main="print(5)\n", text="print(5)\n")
        self.assertTrue(any("no script the inventory judges" in p for p in self.problems(preds, [*base, shake, other])))

    def test_gpt_r36_f4_a_replacement_passes_only_by_forwarding(self):
        preds, w = world()
        preds["tools/fx.py"]["lines"] += [("replacement", 40, 45, None)]
        base = {"class": "test", "file": "tools/fx.py", "pid": 100, "proc": "p", "case": w["launch"]["case"],
                "inside": [], "caller": ["repo", "/tree/hosts/grok/route.py", 5]}
        write = dict(base, event="open", kind="write", line=42, path="/t/unexpected.csv", resolved="/t/unexpected.csv")
        launch = dict(base, event="subprocess.Popen", kind="launch", line=43, argv=["/bin/echo", "hi"],
                      executable=None, python=PY, unhooked=False, spawn="s9", program_id=[1, 7], named_id=[1, 7],
                      python_id=PYID, program="/bin/echo")  # another file than the interpreter, by identity (GPT
        # on dd618a0, F2), pinned here only (GPT on ebcdba2, F2)
        pinned = {"/bin/echo": "fixture", "/bin/true": "fixture", "/usr/bin/echo": "fixture"}
        start = dict(w["spawn"], spawn="s9", child=200)
        for r in (write, launch):
            got = self.problems(preds, [r, start], pinned)
            self.assertTrue(got and all(f"tools/fx.py:{r['line']}" in p for p in got), got)  # no evidence
            self.assertEqual(self.problems(preds, [dict(r, forwarded=True), start], pinned), [])  # control: forwarded
        other = dict(launch, forwarded=True, executable="/bin/true", program="/bin/true", named="/bin/echo",
                     program_id=[1, 8])  # another file than the one its command names, by identity (F3)
        got = self.problems(preds, [other, start], pinned)  # GPT on f8771df, F4: the arguments forwarded, another
        # program
        self.assertTrue(any("is not the one its command names" in p for p in got), got)
        same = dict(other, executable="/usr/bin/echo", program="/usr/bin/echo", named="/usr/bin/echo",
                    program_id=[1, 7])
        self.assertEqual(self.problems(preds, [same, start], pinned), [])  # control: one program under two spellings
        keeper = dict(other, kind="elsewhere", **{"class": "repo"})  # the code under test's own launch: checked too
        for k in ("file", "line", "inside", "caller"):
            keeper.pop(k)
        got = self.problems(preds, [keeper, start], pinned)
        self.assertTrue(any("is not the one its command names" in p for p in got), got)

    def test_gpt_r36_f4_forwarding_evidence_is_what_the_caller_passed_at_entry(self):
        tool = load_tool()

        def replacement(path, *args, **kwargs):
            return sys._getframe()
        frame = replacement(Path("/t/a.csv"), ["p", "q"], cmd=("r", "s"))
        tool._ENTRY[id(frame)] = tool._entry_values(frame)
        self.addCleanup(tool._ENTRY.pop, id(frame), None)
        self.assertTrue(tool._audit_forwarded(frame, {"kind": "write", "path": "/t/a.csv"}))
        self.assertFalse(tool._audit_forwarded(frame, {"kind": "write", "path": "/t/b.csv"}))
        self.assertTrue(tool._audit_forwarded(frame, {"kind": "launch", "argv": ["r", "s"]}))
        self.assertFalse(tool._audit_forwarded(frame, {"kind": "launch", "argv": ["p"]}))

    def test_r38_f7_an_installed_package_a_standard_helper_loads_is_the_tests(self):
        """GPT on f8771df, F7: an isolated site directory holding a harmless package; a standard helper (pkgutil,
        through the import machinery) loading it is not the standard library's own lazy import, while the same
        helper loading a real standard module is (the control). At the matcher, the package's load is judged at the
        test's line, by the names that line imports."""
        tool = load_tool()
        saved = dict(tool._AUDIT)
        self.addCleanup(lambda: (tool._AUDIT.clear(), tool._AUDIT.update(saved)))
        with tempfile.TemporaryDirectory() as site:
            pkg = Path(site, "harmless_pkg")
            pkg.mkdir()
            Path(pkg, "__init__.py").write_text("X = 1\n", encoding="utf-8")
            import json.decoder
            import sysconfig
            paths = sysconfig.get_paths()
            tool._AUDIT.clear()
            tool._AUDIT.update(classes={}, tools=frozenset(), root="/nonexistent-root", files=frozenset(),
                               stdlib=tuple({os.path.realpath(paths[k]) + os.sep for k in ("stdlib", "platstdlib")}),
                               third=(os.path.realpath(site) + os.sep,))
            installed = compile("X = 1\n", os.path.join(os.path.realpath(site), "harmless_pkg", "__init__.py"), "exec")
            standard = compile("X = 1\n", json.decoder.__file__, "exec")
            helper = [("importlib._bootstrap", "_call_with_frames_removed"), ("importlib._bootstrap", "_load"),
                      ("pkgutil", "resolve_name")]
            self.assertEqual(tool._audit_class(installed.co_filename), ("site", "harmless_pkg.__init__"))
            self.assertFalse(tool._lazy_own("exec", (installed,), helper))  # judged at the test's line
            self.assertTrue(tool._lazy_own("exec", (standard,), helper))  # control: the standard library's own
        preds = {"tools/fx.py": {"lines": [("import", 5, 5, frozenset({"json"})),
                                           ("import", 6, 6, frozenset({"harmless_pkg"}))], "templates": []}}
        rec = {"event": "exec", "kind": "import", "class": "test", "file": "tools/fx.py", "line": 5,
               "loaded": "/site/harmless_pkg/__init__.py", "loaded_class": "site",
               "loaded_module": "harmless_pkg.__init__", "pid": 1, "proc": "p", "case": "tools.fx.T.test_a"}
        got = tool.audit_problems([rec], preds, "/nonexistent-root")[0]
        self.assertTrue(any("the installed module harmless_pkg" in p for p in got), got)
        self.assertEqual(tool.audit_problems([dict(rec, line=6)], preds, "/nonexistent-root")[0], [])  # its name

    def test_r39_f6_a_native_load_is_judged_by_its_file_not_its_name(self):
        """GPT on c53d5cc, F6: an import event carrying a file (an extension module's load) is a load. The same
        standard name loaded through a standard helper from the standard library (the control: its own) and from an
        installed directory (judged at the test's line, by the names that line imports); from anywhere else, refused."""
        tool = load_tool()
        saved = dict(tool._AUDIT)
        self.addCleanup(lambda: (tool._AUDIT.clear(), tool._AUDIT.update(saved)))
        import sysconfig
        paths = sysconfig.get_paths()
        with tempfile.TemporaryDirectory() as site:
            tool._AUDIT.clear()
            tool._AUDIT.update(classes={}, tools=frozenset(), root="/nonexistent-root", files=frozenset(),
                               stdlib=tuple({os.path.realpath(paths[k]) + os.sep for k in ("stdlib", "platstdlib")}),
                               third=(os.path.realpath(site) + os.sep,))
            helper = [("importlib._bootstrap", "_call_with_frames_removed"), ("importlib._bootstrap", "_load"),
                      ("pkgutil", "resolve_name")]
            own = os.path.join(os.path.realpath(paths["platstdlib"]), "lib-dynload", "_json.so")
            installed = os.path.join(os.path.realpath(site), "_json.so")
            self.assertTrue(tool._lazy_own("import", ("_json", own, None, None, None), helper))  # control
            self.assertFalse(tool._lazy_own("import", ("_json", installed, None, None, None), helper))
            self.assertTrue(tool._lazy_own("import", ("_json", None, [], [], []), helper))  # a statement's event
            got = tool._import_fields(("_json", installed, None, None, None))
            self.assertEqual((got["loaded_class"], got["loaded_module"]), ("site", "_json"))
        preds = {"tools/fx.py": {"lines": [("import", 5, 5, frozenset({"json"})),
                                           ("import", 6, 6, frozenset({"harmless_ext"})),
                                           ("import", 7, 7, frozenset({"_json"}))], "templates": []}}
        rec = {"event": "import", "kind": "import", "class": "test", "file": "tools/fx.py", "line": 6,
               "module": "harmless_ext", "loaded": "/site/harmless_ext.so", "loaded_class": "site",
               "loaded_module": "harmless_ext", "pid": 1, "proc": "p", "case": "tools.fx.T.test_a"}
        self.assertEqual(tool.audit_problems([rec], preds, "/nonexistent-root")[0], [])  # control: its line's name
        got = tool.audit_problems([dict(rec, line=5)], preds, "/nonexistent-root")[0]
        self.assertTrue(any("harmless_ext" in p and "resolves to others" in p for p in got), got)  # by its name
        for name, line in (("json", 5), ("_json", 7)):  # a standard name from an installed directory, at a line
            got = tool.audit_problems([dict(rec, line=line, module=name, loaded_module=name)], preds,  # naming it
                                      "/nonexistent-root")[0]
            self.assertTrue(any(f"the installed module {name} loaded under a standard module's name" in p
                                for p in got), got)
        got = tool.audit_problems([dict(rec, loaded="/elsewhere/harmless_ext.so", loaded_class="code")], preds,
                                  "/nonexistent-root")[0]
        self.assertTrue(any("a native module harmless_ext loaded from /elsewhere/" in p for p in got), got)

    def test_gpt_r36_f5_an_import_event_is_the_module_its_line_names(self):
        preds = {"tools/fx.py": {"lines": [("import", 5, 5, frozenset({"json"})),
                                           ("import", 6, 6, frozenset({"hosts.grok", "hosts.grok.route"}))],
                                 "templates": []}}
        base = {"class": "test", "file": "tools/fx.py", "pid": 100, "proc": "p", "case": "tools.fx.T.test_a"}
        for line, module, flagged in ((5, "math", True), (5, "json", False), (6, "hosts", False),
                                      (6, "hosts.evil", True)):
            got = self.problems(preds, [dict(base, event="import", kind="import", line=line, module=module)])
            self.assertEqual(bool(got), flagged, (module, got))
        for module, flagged in (("math", True), ("json.__init__", False)):  # a standard module's own code
            r = dict(base, event="exec", kind="import", line=5, loaded=f"/usr/lib/python3/{module}.py",
                     loaded_class="stdlib", loaded_module=module)
            self.assertEqual(bool(self.problems(preds, [r])), flagged, module)

    def test_gpt_r36_f2_a_module_entry_is_refused(self):
        preds, w = world()
        module = dict(w["main"], event="cpython.run_module", main="json.tool", text=None)
        got = self.problems(preds, [w["launch"], w["spawn"], w["shake"], module])
        self.assertTrue(any("a child ran -m json.tool" in p for p in got), got)


def setUpModule():
    # tools/fault_mutants.py reads the text of the two host suites, and accepts only what it knows of Python's grammar,
    # scope analysis and module names. It is pinned to those of 3.10 to 3.13; what it says of the suites on one of them
    # holds on every other, and 3.14 (t-strings) and 3.15 (lazy imports) have forms that it does not judge
    if sys.version_info >= (3, 14):
        raise unittest.SkipTest("the fault inventory is pinned to the grammar of Python 3.10 to 3.13")


if __name__ == "__main__":
    unittest.main()
