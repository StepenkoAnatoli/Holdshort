#!/usr/bin/env python3
"""Fault-injection inventory and its per-case mutants (GPT on 680fb49 and 8f6150e: close the class by design).

An injected fault is any test-controlled change to what the code under test observes or experiences while it runs:
an exception raised, a process killed, a file written, copied, renamed, replaced or deleted, a pause, an interleaved
operation, a substituted value or behaviour that models a failure or a changed observation, or a server's shaping of
its response. The inventory is built from the places a test takes control, not from a list of spellings:

- control sites, found by what names resolve to through each module's own imports, never by spelling (GPT on
  62999b9, F2), in the test files and in the scripted children and parents they run: every call of the patch API
  (unittest.mock.patch, .object, .dict, .multiple, under any alias), of a rebinding builtin (setattr, delattr,
  object.__setattr__ ...) or of anything named like patching; every attribute bound or deleted (by any statement, loop
  or with target, at any level), except the self or cls of a method a test class defines; every item of a namespace
  (__dict__, vars(), globals(), sys.modules) set, deleted or updated; and every HTTP handler class a test defines. The
  patch API or a rebinding builtin used as a value, a wildcard import of the mock module, or one name bound to it and
  to something else, is an inventory error: nothing it cannot follow is accepted. Each site carries a marker on its
  statement: "# site <id> act" (its removal: the real target, derived mechanically, or "-> code"; the inventory fails
  on a site act whose removal can be neither), or one of the exemptions below;
- acts inside a replacement or a handler: every statement there (a replacement is any argument a site passes but
  its target, side_effect and return_value included) that raises, or calls anything but a pure read, a record or the
  real target it replaces, is a candidate; each lies in a marked act ("# act <id> <kind> [-> removal]",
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

The runtime cross-check (layer B): the traced run, and every Python it starts that keeps the trace's sitecustomize,
carries an audit hook. An event belongs to the first frame outward from it that is not the standard library's: a host
suite's (a test effect, at its line), a script's (a child's main code, or a file no repository holds, at the line of
the script the inventory judges), or any other repository file's (the code under test: a production function writing
a path a test chose is production's, and its own acts cover what tests make it do). Every test effect must be one the
inventory accepted at that line (a write of a name it gives, a launch of a command it judged, an import of a module it
resolves; no exec or compile), and every child must run a repository file or a script the inventory judges at the
launch that started it; anything else, an event the hook neither judges nor pins included, is a proof failure
(audit_problems()). Deletes, chmods and the like are counted per test, never judged against the inventory
(AUDIT_RECORDED); a removal and a mode or owner change are also checked against every launch's relied-on programs and
the names walked to them (NAME_CHANGES).
"""
from __future__ import annotations

import argparse
import ast
import builtins
import concurrent.futures
import contextlib
import errno
import functools
import hashlib
import inspect
import io
import json
import os
import posixpath
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import weakref
import tokenize
import traceback
import types
from pathlib import Path, PurePosixPath, PureWindowsPath

ROOT = Path(__file__).resolve().parent.parent
FILES = ("tools/test_grok_host.py", "tools/test_host_watchdog.py")
HOST_SUITES = FILES  # the files UNNAMED_WRITES and PRODUCTION_COPY_WRITES pin lines of (a script's: "<file> script")
KINDS = ("raise", "kill", "write", "copy", "replace", "delete", "rename", "pause", "interleave", "substitute",
         "shape", "composite")
SITE_CLASSES = ("act", "instrument", "tripwire", "owned")
ACT = re.compile(r"#\s*act (\S+) (" + "|".join(KINDS) + r")(?:\s*->\s*(.*?))?\s*$")
BLOCK = re.compile(r"#\s*act-block (\S+) (" + "|".join(KINDS) + r")(?:\s*->\s*(.*?))?\s*$")
END = re.compile(r"#\s*act-end (\S+)\s*$")
SITE = re.compile(r"site (\S+) (" + "|".join(SITE_CLASSES) + r")(?: -> (.*?))?(?=; site |\s*$)")
NOACT = re.compile(r"#\s*no-act: \S")
MARK_IDS = re.compile(r"#\s*(?:act|act-block) (\S+)|site (\S+) act")
# The patch API, by what a name resolves to through the file's own imports (import ... as, from ... import ... as),
# whatever it is called there (GPT on 62999b9, F2). The third-party "mock" package is the same API.
MOCK_MODULES = {"unittest.mock": "unittest.mock", "mock": "unittest.mock"}
PATCH_API = {"unittest.mock.patch", "unittest.mock.patch.object", "unittest.mock.patch.dict",
             "unittest.mock.patch.multiple"}
REBIND_CALLS = {"setattr", "delattr", "builtins.setattr", "builtins.delattr", "object.__setattr__",
                "object.__delattr__", "type.__setattr__", "type.__delattr__"}
NOT_A_REBINDING = {"unittest.mock.patch.stopall"}  # unittest.mock.patch.* that replaces nothing
# a call whose name looks like patching but resolves to no API above: a site all the same (marked, its removal given)
PATCH_LIKE = re.compile(r"(?i)(?:^|_)(?:monkey)?patch(?:es|er|ers|ed|ing)?(?:_|$)")
NAMESPACE_MUTATORS = {"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__"}
# the builtins whose result is a namespace, and what may consume one without the inventory losing it
# (GPT on eb84b1a, F2)
NAMESPACE_FUNCS = {"vars", "globals", "locals", "builtins.vars", "builtins.globals", "builtins.locals"}
GETATTR = {"getattr", "builtins.getattr"}
NAMESPACE_READERS = {"len", "sorted", "list", "dict", "set", "tuple", "frozenset", "iter", "repr", "str", "bool", "any",
                     "all", "sum"}
# modules that hold the patch API, the rebinding builtins or the namespaces: never a value either
CONTAINERS = {"unittest", "unittest.mock", "builtins", "sys"}
# the other modules that hold a watched callable: never a value either, so a name bound to one cannot hide a call
# (GPT on 3da4cd2, F2)
WATCHED_MODULES = {"importlib", "importlib.util", "importlib.machinery", "pkgutil"}
# One set for every judge: a value, an import call's module, a namespace key, a loader's location (GPT on 5fdb3ed, F3:
# an import of importlib itself returned an unwatched value). Any submodule of one counts.
WATCHED = CONTAINERS | WATCHED_MODULES
# The only members of a watched module the inventory accepts, by import or attribute, called or as a value: exactly
# those the host suites use (tools/test_fault_mutants.py checks both ways). A watched callable is judged on its own;
# any other member (a submodule, a re-export such as importlib.util.sys, anything else) is an error, whatever it is
# at run time (GPT on 76088b5, F4: no module identity is inferred from a spelling).
WATCHED_MEMBERS = frozenset({
    "importlib.util.module_from_spec", "sys.argv", "sys.argv.index", "sys.argv.pop", "sys.executable", "sys.exit",
    "sys.get_int_max_str_digits", "sys.modules", "sys.platform", "sys.set_int_max_str_digits", "unittest.TestCase",
    "unittest.main", "unittest.skipIf"})
# the import functions: a call names the module it returns (GPT on ccac7d5, F1)
IMPORTERS = {"__import__", "builtins.__import__", "importlib.import_module", "importlib.__import__",
             "importlib.util.find_spec", "pkgutil.resolve_name"}
# loaders that take a file's location: a constant one inside a watched package loads that module's code afresh
FILE_LOADERS = {"importlib.util.spec_from_file_location": ("location", 1),
                "importlib.machinery.SourceFileLoader": ("path", 1)}
# the keywords each judged call may be given; any other keyword (loader=, whose own filename importlib would use for
# an omitted location) is an error (GPT on 0383ee1, F3)
JUDGED_KEYWORDS = {"__import__": {"name", "globals", "locals", "fromlist", "level"},
                   "builtins.__import__": {"name", "globals", "locals", "fromlist", "level"},
                   "importlib.__import__": {"name", "globals", "locals", "fromlist", "level"},
                   "importlib.import_module": {"name", "package"}, "importlib.util.find_spec": {"name", "package"},
                   "pkgutil.resolve_name": {"name"},
                   "importlib.util.spec_from_file_location": {"name", "location", "submodule_search_locations"},
                   "importlib.machinery.SourceFileLoader": {"fullname", "path"},
                   "getattr": set(), "builtins.getattr": set()}
# Every watched callable, by kind: one table that the alias, value-escape, mapping-key and call rules all read, so a
# kind cannot get one rule without the others (GPT on b484f44, F1). alias "refuse": bound to another name it is an
# inventory error; alias "follow": a plain name bound to it by one assignment is it, and its calls are judged as its
# own. Every member is judged when called (a site, or its arguments resolved), and is never a value otherwise.
# tools/test_fault_mutants.py generates a direct call, an import under another name, an alias, an escaped value and a
# mapping read for every member of every kind, and requires each to be a site or an error.
WATCHED_CALLABLES = {
    "patch": {"members": frozenset(PATCH_API), "alias": "refuse"},
    "rebind": {"members": frozenset(REBIND_CALLS), "alias": "refuse"},
    "namespace": {"members": frozenset(NAMESPACE_FUNCS), "alias": "refuse"},
    "getattr": {"members": frozenset(GETATTR), "alias": "refuse"},
    "import": {"members": frozenset(IMPORTERS), "alias": "follow"},
    "file-loader": {"members": frozenset(FILE_LOADERS), "alias": "follow"},
}


# The only syntax an inventoried file or a script it runs may hold: exactly the node types the host suites use
# (tools/test_fault_mutants.py checks both ways). Any other node is an inventory error at its line: the judges are
# proved for these forms alone (the coordinator's direction on 76088b5: accept only what is recognized).
ALLOWED_SYNTAX = frozenset({
    "Add", "And", "AnnAssign", "Assign", "AsyncFunctionDef", "Attribute", "AugAssign", "BinOp", "BitOr", "BoolOp",
    "Break", "Call", "ClassDef", "Compare", "Constant", "Continue", "Del", "Delete", "Dict", "DictComp", "Div", "Eq",
    "ExceptHandler", "Expr", "FloorDiv", "For", "FormattedValue", "FunctionDef", "GeneratorExp", "Gt", "GtE", "If",
    "IfExp", "Import", "ImportFrom", "In", "Is", "IsNot", "JoinedStr", "Lambda", "List", "ListComp", "Load", "Lt",
    "LtE", "Mod", "Module", "Mult", "Name", "Not", "NotEq", "NotIn", "Or", "Pass", "Pow", "Raise", "Return", "Set",
    "SetComp", "Slice", "Starred", "Store", "Sub", "Subscript", "Try", "Tuple", "USub", "UnaryOp", "While", "With",
    "Yield", "alias", "arg", "arguments", "comprehension", "keyword", "withitem"})
# an annotation (a parameter's, a return's, an annotated assignment's) holds only these: names, attributes,
# subscripts, constants, tuples and "|"; the host suites use exactly these.
ANNOTATION_SYNTAX = frozenset({"Name", "Attribute", "Subscript", "Constant", "Tuple", "BinOp", "BitOr", "Load"})
# A node's fields beyond its type (GPT on de1295d, F1): every field that holds neither a node, a list nor None is a
# flag, with exactly the values the host suites use (an async comprehension is a comprehension with is_async 1, a
# relative import an ImportFrom with level 1 or more, an import under another name an alias with an asname; a
# type_comment is set only by a parse the inventory never makes), or text the name and constant rules judge; any
# other value, of any other field, is an error (tools/test_fault_mutants.py checks both ways).
FLAG_FIELDS = {("comprehension", "is_async"): frozenset({0}), ("ImportFrom", "level"): frozenset({0}),
               ("AnnAssign", "simple"): frozenset({1}), ("FormattedValue", "conversion"): frozenset({-1, 114}),
               ("Constant", "kind"): frozenset({None}), ("alias", "asname"): frozenset({None}),
               **{(name, "type_comment"): frozenset({None})
                  for name in ("Assign", "AsyncFunctionDef", "For", "FunctionDef", "With", "arg")}}
TEXT_FIELDS = frozenset({("Name", "id"), ("Attribute", "attr"), ("alias", "name"), ("arg", "arg"),
                         ("keyword", "arg"), ("FunctionDef", "name"), ("AsyncFunctionDef", "name"),
                         ("ClassDef", "name"), ("ExceptHandler", "name"), ("ImportFrom", "module"),
                         ("Constant", "value")})
# the script runners: only exec, eval and compile by their own unbound builtin names, given a literal source (and,
# for compile, a literal mode); runpy under any name, and a runner under any other binding, is an error
RUNNERS = {"exec", "eval", "compile"}
# what reaches a module's or a function's globals without naming them: a function's globals, a frame's (from any
# frame source), and the modules that reach every object; never used by the host suites (GPT on 76088b5, F2)
FRAME_ATTRS = {"__globals__", "f_globals", "f_locals", "f_builtins", "f_back", "gi_frame", "cr_frame", "ag_frame",
               "tb_frame"}
OBJECT_REACHERS = {"gc", "ctypes"}
# Every import the host suites and their scripts make, exactly (GPT on de1295d, F5, F6): ("import", module) for
# `import module`, ("from", module, name) for `from module import name`, none under another name (alias.asname) or
# relative (ImportFrom.level; both flags). Any other import statement is an error, used or not; an import call
# (__import__, import_module, find_spec, resolve_name) may name only a module the host suites import by statement,
# and a fromlist only names they import from it (tools/test_fault_mutants.py checks the set both ways).
IMPORT_ALLOWLIST = frozenset({
    ("from", "__future__", "annotations"), ("from", "contextlib", "redirect_stderr"),
    ("from", "contextlib", "redirect_stdout"), ("from", "datetime", "datetime"), ("from", "datetime", "timedelta"),
    ("from", "datetime", "timezone"), ("from", "pathlib", "Path"), ("from", "types", "SimpleNamespace"),
    ("from", "unittest", "mock"), ("from", "unittest.mock", "patch"),
    *(("import", m) for m in (
        "builtins", "contextlib", "copy", "errno", "fcntl", "functools", "hashlib", "holdshort_bt742_no_such_module",
        "http.server", "importlib.util", "io", "itertools", "json", "locale", "math", "os", "re", "select", "shutil",
        "signal", "socket", "stat", "subprocess", "sys", "tempfile", "threading", "time", "tracemalloc", "unittest",
        "urllib.error", "urllib.request"))})
IMPORTED_MODULES = frozenset(form[1] for form in IMPORT_ALLOWLIST if form[0] == "import")


def import_forms(node: ast.AST) -> list[tuple[str, ...]]:
    """The import forms an import statement makes, as IMPORT_ALLOWLIST spells them (a relative one with its dots)."""
    if isinstance(node, ast.Import):
        return [("import", a.name) for a in node.names]
    if isinstance(node, ast.ImportFrom):
        return [("from", "." * node.level + (node.module or ""), a.name) for a in node.names]
    return []


def syntax_problems(tree: ast.AST, parents: dict[int, ast.AST]) -> list[tuple[int, str]]:
    """Every node outside ALLOWED_SYNTAX, every flag field outside FLAG_FIELDS' values, every other field that is
    no node, list, None or judged text, and every annotation outside ANNOTATION_SYNTAX, as (line, problem)."""
    out = []

    def line(node):
        while node is not None and not hasattr(node, "lineno"):
            node = parents.get(id(node))
        return getattr(node, "lineno", 1)
    for node in ast.walk(tree):
        name = type(node).__name__
        if name not in ALLOWED_SYNTAX:
            out.append((line(node), f"a {name} (syntax no host suite uses): the inventory does not judge it"))
        for field, value in ast.iter_fields(node):
            if (name, field) in FLAG_FIELDS:
                if value not in FLAG_FIELDS[name, field]:
                    out.append((line(node), f"a {name} with {field} {value!r} (a form no host suite uses): the "
                                            "inventory does not judge it (GPT on de1295d, F1)"))
            elif (name, field) not in TEXT_FIELDS and not (value is None or isinstance(value, (ast.AST, list))):
                out.append((line(node), f"a {name} with {field} {value!r} (a field no host suite sets): the inventory "
                                        "does not judge it (GPT on de1295d, F1)"))
        notes = [node.annotation] if isinstance(node, (ast.arg, ast.AnnAssign)) and node.annotation else []
        notes += [node.returns] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns else []
        for note in notes:
            for n in ast.walk(note):
                if (type(n).__name__ not in ANNOTATION_SYNTAX
                        or isinstance(n, ast.BinOp) and not isinstance(n.op, ast.BitOr)):
                    out.append((line(n), f"an annotation holding a {type(n).__name__}: the inventory accepts only "
                                         "names, attributes, subscripts, constants, tuples and |"))
    return out


# The token rules (the coordinator's direction on de1295d; GPT on de1295d, F4, F5): a dunder identifier or string
# only at a position the host suites use one (token_position: the parent's type and field, a call argument's callee);
# an identifier or string naming a standard module only as the host suites name one, unless they import a module of
# that top-level name. tools/test_fault_mutants.py checks both sets are exactly the host suites'.
# The standard library's module names, pinned: the union of sys.stdlib_module_names on Python 3.10, 3.11 and 3.13
# (each fixed per version, on every platform), so a token means the same on each (imp, say, left the standard library
# in 3.12); tools/test_fault_mutants.py checks the running Python's own are all here.
STANDARD_MODULES = frozenset({
    '__future__', '_abc', '_aix_support', '_android_support', '_apple_support', '_ast', '_asyncio', '_bisect',
    '_blake2', '_bootsubprocess', '_bz2', '_codecs', '_codecs_cn', '_codecs_hk', '_codecs_iso2022', '_codecs_jp',
    '_codecs_kr', '_codecs_tw', '_collections', '_collections_abc', '_colorize', '_compat_pickle', '_compression',
    '_contextvars', '_crypt', '_csv', '_ctypes', '_curses', '_curses_panel', '_datetime', '_dbm', '_decimal',
    '_elementtree', '_frozen_importlib', '_frozen_importlib_external', '_functools', '_gdbm', '_hashlib', '_heapq',
    '_imp', '_interpchannels', '_interpqueues', '_interpreters', '_io', '_ios_support', '_json', '_locale', '_lsprof',
    '_lzma', '_markupbase', '_md5', '_msi', '_multibytecodec', '_multiprocessing', '_opcode', '_opcode_metadata',
    '_operator', '_osx_support', '_overlapped', '_pickle', '_posixshmem', '_posixsubprocess', '_py_abc', '_pydatetime',
    '_pydecimal', '_pyio', '_pylong', '_pyrepl', '_queue', '_random', '_scproxy', '_sha1', '_sha2', '_sha256', '_sha3',
    '_sha512', '_signal', '_sitebuiltins', '_socket', '_sqlite3', '_sre', '_ssl', '_stat', '_statistics', '_string',
    '_strptime', '_struct', '_suggestions', '_symtable', '_sysconfig', '_thread', '_threading_local', '_tkinter',
    '_tokenize', '_tracemalloc', '_typing', '_uuid', '_warnings', '_weakref', '_weakrefset', '_winapi', '_wmi',
    '_zoneinfo', 'abc', 'aifc', 'antigravity', 'argparse', 'array', 'ast', 'asynchat', 'asyncio', 'asyncore', 'atexit',
    'audioop', 'base64', 'bdb', 'binascii', 'binhex', 'bisect', 'builtins', 'bz2', 'cProfile', 'calendar', 'cgi',
    'cgitb', 'chunk', 'cmath', 'cmd', 'code', 'codecs', 'codeop', 'collections', 'colorsys', 'compileall',
    'concurrent', 'configparser', 'contextlib', 'contextvars', 'copy', 'copyreg', 'crypt', 'csv', 'ctypes', 'curses',
    'dataclasses', 'datetime', 'dbm', 'decimal', 'difflib', 'dis', 'distutils', 'doctest', 'email', 'encodings',
    'ensurepip', 'enum', 'errno', 'faulthandler', 'fcntl', 'filecmp', 'fileinput', 'fnmatch', 'fractions', 'ftplib',
    'functools', 'gc', 'genericpath', 'getopt', 'getpass', 'gettext', 'glob', 'graphlib', 'grp', 'gzip', 'hashlib',
    'heapq', 'hmac', 'html', 'http', 'idlelib', 'imaplib', 'imghdr', 'imp', 'importlib', 'inspect', 'io', 'ipaddress',
    'itertools', 'json', 'keyword', 'lib2to3', 'linecache', 'locale', 'logging', 'lzma', 'mailbox', 'mailcap',
    'marshal', 'math', 'mimetypes', 'mmap', 'modulefinder', 'msilib', 'msvcrt', 'multiprocessing', 'netrc', 'nis',
    'nntplib', 'nt', 'ntpath', 'nturl2path', 'numbers', 'opcode', 'operator', 'optparse', 'os', 'ossaudiodev',
    'pathlib', 'pdb', 'pickle', 'pickletools', 'pipes', 'pkgutil', 'platform', 'plistlib', 'poplib', 'posix',
    'posixpath', 'pprint', 'profile', 'pstats', 'pty', 'pwd', 'py_compile', 'pyclbr', 'pydoc', 'pydoc_data', 'pyexpat',
    'queue', 'quopri', 'random', 're', 'readline', 'reprlib', 'resource', 'rlcompleter', 'runpy', 'sched', 'secrets',
    'select', 'selectors', 'shelve', 'shlex', 'shutil', 'signal', 'site', 'smtpd', 'smtplib', 'sndhdr', 'socket',
    'socketserver', 'spwd', 'sqlite3', 'sre_compile', 'sre_constants', 'sre_parse', 'ssl', 'stat', 'statistics',
    'string', 'stringprep', 'struct', 'subprocess', 'sunau', 'symtable', 'sys', 'sysconfig', 'syslog', 'tabnanny',
    'tarfile', 'telnetlib', 'tempfile', 'termios', 'textwrap', 'this', 'threading', 'time', 'timeit', 'tkinter',
    'token', 'tokenize', 'tomllib', 'trace', 'traceback', 'tracemalloc', 'tty', 'turtle', 'turtledemo', 'types',
    'typing', 'unicodedata', 'unittest', 'urllib', 'uu', 'uuid', 'venv', 'warnings', 'wave', 'weakref', 'webbrowser',
    'winreg', 'winsound', 'wsgiref', 'xdrlib', 'xml', 'xmlrpc', 'zipapp', 'zipfile', 'zipimport', 'zlib', 'zoneinfo'})
_IMPORTED_TOPS = frozenset(m.split(".")[0] for m in IMPORTED_MODULES) | frozenset(
    form[1].split(".")[0] for form in IMPORT_ALLOWLIST if form[0] == "from")
DUNDER_POSITIONS = frozenset({
    ('AsyncFunctionDef', '__call__', 'ClassDef.body'), ('Attribute', '__call__', 'Call.args of self.assertNotIn'),
    ('Attribute', '__call__', 'Call.func'), ('Attribute', '__import__', 'Assign.value'),
    ('Attribute', '__init__', 'Call.func'), ('Attribute', '__name__', 'Assign.value'),
    ('Attribute', '__name__', 'BoolOp.values'), ('Attribute', '__name__', 'Compare.comparators'),
    ('Attribute', '__name__', 'GeneratorExp.elt'), ('Attribute', '__name__', 'keyword.value'),
    ('Attribute', '__setitem__', 'Call.func'), ('Attribute', '__wrapped__', 'Assign.targets'),
    ('FunctionDef', '__call__', 'ClassDef.body'), ('FunctionDef', '__getattr__', 'ClassDef.body'),
    ('FunctionDef', '__init__', 'ClassDef.body'), ('Name', '__call__', 'Assign.targets'),
    ('Name', '__file__', 'Call.args of Path'), ('Name', '__file__', 'Call.args of os.path.abspath'),
    ('Name', '__import__', 'Call.func'), ('Name', '__name__', 'Compare.left'),
    ('str', '__import__', 'Call.args of mock.patch.object'), ('str', '__main__', 'Compare.comparators'),
    ('str', '__name__', 'Call.args of (globals_ or {}).get')})
MODULE_NAME_TOKENS = frozenset({
    ('Attribute', 'code'), ('Attribute', 'glob'), ('Attribute', 'platform'), ('Name', 'cmd'), ('Name', 'code'),
    ('Name', 'numbers'), ('Name', 'queue'), ('Name', 'token'), ('arg', 'cmd'), ('arg', 'code'), ('keyword', 'cmd'),
    ('keyword', 'code'), ('keyword', 'profile'), ('str', 'abc'), ('str', 'array'), ('str', 'cmd'), ('str', 'code'),
    ('str', 'nt'), ('str', 'profile'), ('str', 'secrets')})
def _tokens(node: ast.AST):
    """(kind, text) of every identifier and string a node holds itself: a name, an attribute, an import's name, a
    keyword, a parameter, a definition's or a handler's name, a str constant."""
    if isinstance(node, ast.Name):
        yield "Name", node.id
    elif isinstance(node, ast.Attribute):
        yield "Attribute", node.attr
    elif isinstance(node, ast.alias):
        yield "alias", node.name
    elif isinstance(node, ast.keyword) and node.arg:
        yield "keyword", node.arg
    elif isinstance(node, ast.arg):
        yield "arg", node.arg
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        yield type(node).__name__, node.name
    elif isinstance(node, ast.ExceptHandler) and node.name:
        yield "ExceptHandler", node.name
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield "str", node.value


def token_position(node: ast.AST, parents: dict[int, ast.AST]) -> str:
    """Where a token's node stands: its parent's type and field, and for a call's argument the callee's text."""
    parent = parents.get(id(node))
    if parent is None:
        return "Module"
    field = next((f for f, v in ast.iter_fields(parent)
                  if v is node or isinstance(v, list) and any(x is node for x in v)), "?")
    where = f"{type(parent).__name__}.{field}"
    if isinstance(parent, ast.Call) and field == "args":
        where += f" of {ast.unparse(parent.func)}"
    return where


def _dunder(text: str) -> bool:
    return len(text) > 4 and text.startswith("__") and text.endswith("__")


def _module_named(text: str) -> str | None:
    """The standard module a token names (itself, or the head of a dotted name), when the host suites import no
    module of that top-level name; else None."""
    head = text.split(".")[0]
    if not text or not all(part.isidentifier() for part in text.split(".")) or head in _IMPORTED_TOPS:
        return None
    return head if head in STANDARD_MODULES else None


def token_problems(tree: ast.AST, parents: dict[int, ast.AST]) -> list[tuple[int, str]]:
    """Every dunder identifier or string outside DUNDER_POSITIONS, and every identifier or string naming a standard
    module the host suites never import outside MODULE_NAME_TOKENS, as (line, problem) (the coordinator's direction
    on de1295d; GPT on de1295d, F4, F5). An import's own names are judged by IMPORT_ALLOWLIST."""
    out = []
    for node in ast.walk(tree):
        for kind, text in _tokens(node):
            line = getattr(node, "lineno", None) or getattr(parents.get(id(node)), "lineno", 1)
            if _dunder(text) and (kind, text, token_position(node, parents)) not in DUNDER_POSITIONS:
                out.append((line, f"a dunder {kind} {text!r} at {token_position(node, parents)}, no position a host "
                                  "suite uses one: the inventory does not judge it (GPT on de1295d, F4)"))
            elif kind != "alias" and _module_named(text) and (kind, text) not in MODULE_NAME_TOKENS:
                out.append((line, f"a {kind} {text!r} naming the module {_module_named(text)}, which no host suite "
                                  "imports: the inventory does not judge it (GPT on de1295d, F5)"))
    return out


# the kinds site_nodes judges when called: a site (patch, rebind), a namespace's use (namespace, getattr), the module
# or file a call loads (import, file-loader). A kind in the table without its judge is refused at import.
JUDGED_KINDS = ("patch", "rebind", "namespace", "getattr", "import", "file-loader")
if set(WATCHED_CALLABLES) != set(JUDGED_KINDS):
    raise SystemExit(f"watched kinds without a call judge: {sorted(set(WATCHED_CALLABLES) ^ set(JUDGED_KINDS))}")


def watched_kind(meaning: str | None) -> str | None:
    """The kind of a watched callable in WATCHED_CALLABLES, or None."""
    return next((k for k, v in WATCHED_CALLABLES.items() if meaning in v["members"]), None)


def followed_alias(meaning: str | None) -> bool:
    """A watched callable whose plain-name alias is followed rather than refused."""
    kind = watched_kind(meaning)
    return kind is not None and WATCHED_CALLABLES[kind]["alias"] == "follow"


# a namespace item that is one of these by its key is a watched object read out of a mapping: the last part of
# every watched callable (a member of the patch API is read out of patch, itself refused as a value), and builtins'
WATCHED_KEYS = {m.rpartition(".")[2] for v in WATCHED_CALLABLES.values() for m in v["members"]
                if not m.startswith("unittest.mock.patch.")} | {"__builtins__"}
NAMESPACE_ITEM_READS = {"get", "pop", "setdefault", "popitem", "__getitem__"}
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

RUNNERS = {"exec", "eval", "compile", "builtins.exec", "builtins.eval", "builtins.compile"}
_TRIPLE = re.compile(r"""^[rRbBuUfF]{0,2}(\"\"\"|\'\'\')""")


def _sentinel(salt: int, k: int) -> str:
    """The k-th f-string field's stand-in in a file's scripts: no identifier, no dunder, no module's name, and (by
    the file's salt) no text the file holds, written or decoded (GPT on de1295d, F7)."""
    return f"fault-mutants-field:{salt}:{k}"


def _salt(text: str, tree: ast.AST) -> int:
    """The least salt whose sentinels' prefix occurs neither in the file's text nor in any string it decodes."""
    held = [text] + [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    salt = 0
    while any(_sentinel(salt, "") in h for h in held):
        salt += 1
    return salt


def _literal(expr: ast.AST | None, tree: ast.AST, salt: int = 0):
    """(code, placeholder nodes) of a str literal: a constant, an f-string (the k-th field anywhere in it replaced
    by the string _sentinel(salt, k)), a "+" of them, or a module-level name bound once, by a plain assignment, to
    one; else None."""
    held = []

    def walk(e, depth):
        if depth > 32:
            return None
        if isinstance(e, ast.Constant) and isinstance(e.value, str):
            return e.value
        if isinstance(e, ast.JoinedStr):
            parts = []
            for v in e.values:
                if isinstance(v, ast.Constant):
                    parts.append(v.value)
                else:
                    parts.append(repr(_sentinel(salt, len(held))))
                    held.append(v)
            return "".join(parts)
        if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
            left = walk(e.left, depth + 1)
            right = None if left is None else walk(e.right, depth + 1)
            return None if right is None else left + right
        if isinstance(e, ast.Attribute):  # a class attribute bound once to a str literal (form (g))
            return _class_attribute(tree, e)
        if isinstance(e, ast.Name):
            bound = _bindings(tree, e.id)
            if (len(bound) == 1 and isinstance(bound[0], ast.Name) and not _bindings(tree, e.id, whole=True)[1:]
                    and isinstance(getattr(bound[0], "fm_parent", None), ast.Assign)):
                return walk(bound[0].fm_parent.value, depth + 1)
        return None
    code = walk(expr, 0)
    return None if code is None else (code, held)


def _carriers(tree: ast.AST):
    """[(node naming the script, its expression or None, what carries it, must it be read, the mode it is compiled
    in)]: every argument after "-c" in a list or tuple (a script the inventory must read), and the content written to
    a .py file (a script when it is a literal; any other value is a file's own text). exec, eval and compile carry
    none: no host suite uses them, and each is refused in any form (GPT on de1295d, F2, F8)."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            for i, e in enumerate(node.elts):
                if isinstance(e, ast.Constant) and e.value == "-c":
                    nxt = node.elts[i + 1] if i + 1 < len(node.elts) else None
                    if nxt is not None:  # its launch: the list, and the script's place in it
                        nxt.fm_launch = (node, i + 1)
                    out.append((nxt or node, nxt, "a -c argument", True, "exec"))
        elif isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "write_bytes" and node.args
                  and any(isinstance(c, ast.Constant) and isinstance(c.value, str) and c.value.endswith(".py")
                          for c in ast.walk(node.func.value))):
                out.append((node.args[0], None, "bytes written to a .py file (no bytes script is accepted)", True,
                            "exec"))
            elif (isinstance(node.func, ast.Attribute) and node.func.attr in ("write_text", "write_bytes")
                  and node.args and any(isinstance(c, ast.Constant) and isinstance(c.value, str)
                                        and c.value.endswith(".py") for c in ast.walk(node.func.value))):
                out.append((node.args[0], node.args[0], "a .py file's content", False, "exec"))
            elif (len(node.args) >= 2 and isinstance(node.args[0], ast.Constant)
                  and isinstance(node.args[0].value, str) and node.args[0].value.endswith(".py")):
                out.append((node.args[1], node.args[1], "a .py file's content", False, "exec"))
    return out


def _mapped(text: str, node: ast.AST, code: str, stree: ast.AST) -> bool:
    """The script's lines are the file's lines from node's first: one triple-quoted token whose line breaks are the
    code's own, or code all on its first line (any literal)."""
    seg = ast.get_source_segment(text, node) or ""
    m = _TRIPLE.match(seg)
    if (m and isinstance(node, (ast.Constant, ast.JoinedStr)) and seg.count(m.group(1)) == 2
            and seg.endswith(m.group(1)) and seg.count("\n") == code.count("\n")):
        return True
    return max((getattr(n, "end_lineno", None) or 1 for n in ast.walk(stree)), default=1) <= 1


def _scripts(text: str, tree: ast.AST):
    """(scripts, problems): every script the file runs (see scripts()), and every carrier the inventory cannot read,
    parse or map to the file's lines, an error (GPT on b0804b5, F8)."""
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child.fm_parent = node
    out, problems, seen = [], [], set()
    salt = _salt(text, tree)

    def take(node, code, held, must, mode="exec"):
        try:
            stree = ast.parse(code)
        except SyntaxError as e:
            if must:
                problems.append((node.lineno, f"a script that does not parse ({e.msg}): the inventory cannot judge it"))
            return
        try:  # compiled, never run, in the mode it runs in (GPT on 76088b5, F8)
            compile(code, f"<script at line {node.lineno}>", mode, dont_inherit=True)
        except (SyntaxError, ValueError) as e:
            problems.append((node.lineno, f"a script that does not compile as {mode} ({getattr(e, 'msg', e)}): the "
                                          "inventory cannot judge it"))
            return
        stree.fm_coarse = not _mapped(text, node, code, stree)
        if stree.fm_coarse:  # every line is the literal's first: each problem points at it, and a control site,
            for n in ast.walk(stree):  # whose marker has no line, is an error (control_sites)
                if hasattr(n, "lineno"):
                    n.lineno = n.end_lineno = 1
        sentinels = [_sentinel(salt, k) for k in range(len(held))]
        try:  # each field stands as a string literal of its own: its sentinel once, a whole STRING token (GPT on
            strings = [tok.string for tok in tokenize.generate_tokens(io.StringIO(code).readline)  # de1295d, F7)
                       if tok.type == tokenize.STRING]
        except (tokenize.TokenError, SyntaxError):
            strings = None
        for k, s in enumerate(sentinels):
            if strings is None or code.count(s) != 1 or strings.count(repr(s)) != 1:
                problems.append((node.lineno, f"an f-string field {{{ast.unparse(held[k].value)[:40]}}} that is no "
                                              "string literal of its own in its script (in a comment, inside another "
                                              "string): the inventory cannot read it (GPT on de1295d, F7)"))
        stree.fm_placeholders, stree.fm_sentinels = held, sentinels
        stree.fm_node = node  # the literal the script is read from
        out.append((node.lineno, node.end_lineno, code, stree))

    for node, expr, what, must, mode in _carriers(tree):
        lit = _literal(expr, tree, salt)
        if lit is None:
            if must:
                problems.append((node.lineno, f"{what} that is no literal the inventory can read: a script it cannot "
                                              "judge"))
            continue
        seen.update(id(n) for n in ast.walk(expr))
        target = expr
        if isinstance(expr, ast.Name):  # judged where it is written
            target = _bindings(tree, expr.id)[0].fm_parent.value
            seen.update(id(n) for n in ast.walk(target))
        before = len(out)
        take(target, lit[0], lit[1], True, mode)
        if len(out) > before:
            out[-1][3].fm_launch = getattr(expr, "fm_launch", None)
            out[-1][3].fm_carrier = expr  # the -c argument, or the content written to a .py file
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("runpy."):
            problems.append((node.lineno, f"{ast.unparse(node.func)}: a script the inventory cannot read"))
        if id(node) in seen or isinstance(getattr(node, "fm_parent", None), ast.JoinedStr):
            continue
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and (not isinstance(node, ast.Constant)
                                                                or isinstance(node.value, str)):
            code, held = _literal(node, tree, salt)
            if "import " not in code:
                continue
            try:
                stree = ast.parse(code)
            except SyntaxError:
                continue
            if any(isinstance(s, (ast.Import, ast.ImportFrom)) for s in stree.body):
                take(node, code, held, True)
    unique, at = [], set()
    for s in sorted(out, key=lambda s: (s[0], s[1], s[2])):
        if (s[0], s[1], s[2]) not in at:
            at.add((s[0], s[1], s[2]))
            unique.append(s)
    return unique, sorted(set(problems))


def scripts(text: str, tree: ast.AST):
    """[(first line, last line, code, tree)]: every piece of Python a test runs, whatever its line count: every -c
    argument, a literal written to a .py file, and any other string literal holding a top-level import (a scripted
    child or parent). Its f-string placeholders are replaced by a
    constant so it parses: the k-th by the string _sentinel(salt, k), a text the file holds nowhere, which only
    Resolver reads (as the outer file's value of that placeholder, or as unresolvable); the script's tree keeps the
    placeholders' own nodes (fm_placeholders) and sentinels (fm_sentinels). A carrier the inventory cannot read, parse
    or map is a problem, and so is a field that is no string literal of its own (script_problems)."""
    return _scripts(text, tree)[0]


def script_problems(text: str, tree: ast.AST) -> list[tuple[int, str]]:
    return _scripts(text, tree)[1]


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


COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


class Names:
    """What the names of one module (a test file, or a script it runs) are bound to by its imports: resolve() gives
    an expression's dotted meaning, so an alias of the patch API is the patch API. Each binding belongs to the scope
    that holds its import (the module, a function's body, a class body), and a name is resolved in the scope of its
    use: the innermost enclosing scope that binds it, as Python looks it up (a class body is seen only by code directly
    in it; a function's defaults, annotations and decorators are in the enclosing scope). An import local to one
    function is never seen elsewhere (GPT on 5fdb3ed, F2). Errors: any wildcard import (its bindings are unknown);
    any relative import (its module is a file the inventory does not read: what it binds is unknown); a name bound
    to two different meanings in one scope (resolve() could not say which); an import bound through a global or
    nonlocal declaration (it binds a name of another scope); a followed alias whose right-hand side is not itself a
    verified binding: an import of the scope chain or an unbound builtin (GPT on 3da4cd2, F2; on 5fdb3ed, F2)."""

    def __init__(self, tree: ast.AST):
        self.tree = tree
        self.parents = _parents(tree)
        self.bound: dict[tuple[int, str], set[str]] = {}  # (id of the scope, name) -> meanings
        self.lines: dict[tuple[int, str], list[int]] = {}
        self.errors: list[tuple[int, str]] = []
        self.declared: dict[int, set[str]] = {}  # names a scope declares global or nonlocal
        self.aliases: dict[int, str] = {}  # id of a followed alias's target Name -> the meaning bound to it
        self._maps: dict[int, dict[str, list[ast.AST]]] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                self.declared.setdefault(id(self.scope_of(node)), set()).update(node.names)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.asname:
                        self._bind(node, a.asname, self._module(a.name))
                    else:
                        top = a.name.split(".")[0]
                        self._bind(node, top, self._module(top))
            elif isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                self.errors.append((node.lineno, f"a wildcard import (from {'.' * node.level}{node.module or ''} "
                                                 "import *): the inventory cannot tell what any name means"))
            elif isinstance(node, ast.ImportFrom) and node.level:
                self.errors.append((node.lineno, f"a relative import (from {'.' * node.level}{node.module or ''} "
                                                 "import ...): the inventory cannot tell what it binds"))
            elif isinstance(node, ast.ImportFrom) and node.module:
                for a in node.names:
                    self._bind(node, a.asname or a.name, f"{self._module(node.module)}.{a.name}")
        for node in ast.walk(tree):  # a followed kind bound to a plain name: followed, so its calls are judged
            if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and followed_alias(self.resolve(node.value))):
                if self._verified(node.value):
                    self._bind(node, node.targets[0].id, self.resolve(node.value))
                    self.aliases[id(node.targets[0])] = self.resolve(node.value)
                else:
                    self.errors.append((node.lineno, f"{node.targets[0].id} = {ast.unparse(node.value)[:80]}: an "
                                                     "alias whose right-hand side is not an import binding: the "
                                                     "inventory cannot follow it"))
        for node in ast.walk(tree):  # a generic scope (PEP 695): its own type-parameter scope, never needed
            if getattr(node, "type_params", None) or type(node).__name__ == "TypeAlias":
                self.errors.append((node.lineno, "a generic def, class or type alias (PEP 695): the inventory "
                                                 "does not model its type-parameter scope"))
        for (scope, name), meanings in self.bound.items():
            if len(meanings) > 1:
                self.errors.append((max(self.lines[scope, name]), f"the name {name} is bound to {sorted(meanings)}"))
        self.errors += self.scope_disagreements()  # the AST's scopes and CPython's must agree (GPT on c53d5cc, F7)
        for node in ast.walk(tree):  # a closure inside a comprehension: its free names' owner is not modelled
            if isinstance(node, ast.Lambda) and any(isinstance(s, COMPREHENSIONS) for s in self.py_scopes(node)):
                self.errors.append((node.lineno, "a lambda inside a comprehension: its free names may belong to the "
                                                 "comprehension (its own scope on Python 3.10 and 3.11, inlined on "
                                                 "3.12 and later), which the inventory does not model: refused "
                                                 "(GPT on dd618a0, F4)"))
        self.owned()  # every binding has an owner by symtable, or an error
        self.wildcard = any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
                            for n in ast.walk(tree))

    def scopes(self, node: ast.AST) -> list[ast.AST]:
        """The scopes node's names are looked up in, innermost first, ending with the module."""
        out, child, p = [], node, self.parents.get(id(node))
        while p is not None:
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and any(child is b for b in p.body):
                if not isinstance(p, ast.ClassDef) or not out:  # a class body: seen only by code directly in it
                    out.append(p)
            elif isinstance(p, ast.Lambda) and child is p.body:
                out.append(p)
            child, p = p, self.parents.get(id(p))
        return out + [self.tree]

    def scope_of(self, node: ast.AST) -> ast.AST:
        return self.scopes(node)[0]

    def py_scopes(self, node: ast.AST) -> list[ast.AST]:
        """The scopes Python looks node's names up in, innermost first, ending with the module: scopes(), and a
        comprehension too (its first iterable is evaluated outside it; a class body is never seen from inside one).
        A comprehension's target is local to it (the coordinator on #187's trial merge of f8771df)."""
        out, prev, child, p = [], None, node, self.parents.get(id(node))
        while p is not None:
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and any(child is b for b in p.body):
                if not isinstance(p, ast.ClassDef) or not out:  # a class body: seen only by code directly in it
                    out.append(p)
            elif isinstance(p, ast.Lambda) and child is p.body:
                out.append(p)
            elif isinstance(p, COMPREHENSIONS) and not (child is p.generators[0] and prev is p.generators[0].iter):
                out.append(p)
            prev, child, p = child, p, self.parents.get(id(p))
        return out + [self.tree]

    def py_bindings(self, node: ast.AST, name: str) -> list[ast.AST]:
        """The bindings Python would use for name where node is: those of the scope that owns it there, as CPython's
        own analysis (symtable) decides, every one of them (which runs last is not known), including those a nested
        scope makes through a nonlocal or global declaration resolving to that owner. A comprehension's target is
        its own (the AST's: symtable inlines list, set and dict comprehensions on Python 3.12+). Never a binding of
        another scope that Python would not reach, never a declaration taken for a binding (GPT on c53d5cc, F7)."""
        for scope in self.py_scopes(node):
            if isinstance(scope, COMPREHENSIONS):
                if self.own_bindings(scope, name):
                    return self.owned().get((id(scope), name), [])
                continue
            owner = self.owner(scope, name)
            return [] if owner is None else self.owned().get((id(owner), name), [])
        return []

    def scope_disagreements(self) -> list[tuple[int, str]]:
        """Where the AST's binding index and CPython's symtable disagree (GPT on c53d5cc, F7): a function, class,
        lambda or the module whose own code binds a name by one and not by the other (a list, set or dict
        comprehension's target, which symtable files under the enclosing scope on Python 3.12+, excepted), or binds
        it with no declaration while symtable gives the name another owner. The inventory resolves names by the
        AST only where the two agree: anything else is refused."""
        out = []
        inlined = sys.version_info >= (3, 12)
        kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        for scope in [self.tree] + [x for x in ast.walk(self.tree) if isinstance(x, kinds)]:
            table = self.tables().get(id(scope))
            if table is None:
                continue
            line = getattr(scope, "lineno", 1)
            comp = set()
            if inlined:
                for x in ast.walk(scope):
                    if isinstance(x, (ast.ListComp, ast.SetComp, ast.DictComp)) and next(
                            s for s in self.py_scopes(x) if not isinstance(s, COMPREHENSIONS)) is scope:
                        comp |= set(self.exact_map(x))  # inlined into scope (nested ones too) on 3.12+
            for sym in table.get_symbols():
                n = sym.get_name()
                if n.startswith(".") or n == "__class__":
                    continue  # the compiler's own (a comprehension's iterator, a method's class cell)
                ast_binds = bool(self.own_bindings(scope, n))
                st_binds = sym.is_assigned() or sym.is_parameter() or sym.is_imported()
                if ast_binds != st_binds and not (st_binds and n in comp):
                    out.append((line, f"the name {n} in {getattr(scope, 'name', 'the module')}: the AST says its code "
                                      f"{'binds' if ast_binds else 'does not bind'} it, CPython's scope analysis the "
                                      "opposite (GPT on c53d5cc, F7)"))
                    continue
                declared = any(isinstance(b, (ast.Global, ast.Nonlocal)) and self.py_scopes(b)[0] is scope
                               for b in self.exact_map(scope).get(n, []))
                if ast_binds and not declared and n not in comp and self.owner(scope, n) is not scope:
                    out.append((line, f"the name {n} in {getattr(scope, 'name', 'the module')}: bound there with no "
                                      "declaration, but CPython's scope analysis gives it another owner (GPT on "
                                      "c53d5cc, F7)"))
        return out

    def own_bindings(self, scope: ast.AST, name: str) -> list[ast.AST]:
        """What scope's own code binds to name: never a global or nonlocal declaration (its own or a nested
        scope's), which binds nothing."""
        return [b for b in self.exact_map(scope).get(name, []) if not isinstance(b, (ast.Global, ast.Nonlocal))]

    def tables(self) -> dict[int, object]:
        """id of each function, class and lambda scope (and the module) -> its symtable table, CPython's own scope
        analysis of the tree's code (its text as ast.unparse gives it, matched to the tree by scope order; a scope
        it cannot match is an error). Comprehension tables are not used (they are inlined on Python 3.12+)."""
        if hasattr(self, "_tables"):
            return self._tables
        import symtable
        self._tables = {}
        kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

        def order(tree):  # scope nodes in the order CPython's symtable visits them
            out, todo = [], [tree]
            while todo:
                x = todo.pop()
                if isinstance(x, kinds):
                    out.append(x)
                todo += reversed(list(ast.iter_child_nodes(x)))
            return out
        try:
            text = ast.unparse(self.tree)
            table = symtable.symtable(text, "<inventory>", "exec")
        except (SyntaxError, ValueError) as e:
            self.errors.append((1, f"CPython's scope analysis failed on this code ({e}): the inventory cannot tell "
                                   "which scope owns a name (GPT on c53d5cc, F7)"))
            return self._tables
        mine, again = order(self.tree), order(ast.parse(text))
        if [(type(a).__name__, getattr(a, "name", "")) for a in mine] != \
                [(type(b).__name__, getattr(b, "name", "")) for b in again]:
            self.errors.append((1, "the tree's scopes do not survive its own text: the inventory cannot match "
                                   "CPython's scope analysis to them (GPT on c53d5cc, F7)"))
            return self._tables
        by_key: dict[tuple, list] = {}
        for a, b in zip(mine, again):
            key = ("class" if isinstance(a, ast.ClassDef) else "function",
                   "lambda" if isinstance(a, ast.Lambda) else a.name, b.lineno)
            by_key.setdefault(key, []).append(a)
        found: dict[tuple, list] = {}
        todo = list(table.get_children())
        while todo:
            x = todo.pop(0)
            todo[:0] = list(x.get_children())
            if x.get_type() in ("function", "class") and x.get_name() not in ("listcomp", "setcomp", "dictcomp",
                                                                                "genexpr"):
                found.setdefault((x.get_type(), x.get_name(), x.get_lineno()), []).append(x)
        for key, nodes in by_key.items():
            if len(found.get(key, [])) != len(nodes):
                self.errors.append((nodes[0].lineno, f"the scope {key[1]} at line {nodes[0].lineno}: CPython's scope "
                                                     "analysis does not show it once: the inventory cannot tell "
                                                     "which scope owns its names (GPT on c53d5cc, F7)"))
                continue
            for a, x in zip(nodes, found[key]):
                self._tables[id(a)] = x
        self._tables[id(self.tree)] = table
        return self._tables

    def owner(self, scope: ast.AST, name: str) -> ast.AST | None:
        """The scope whose binding of name Python uses for code in scope (a function, class, lambda or the module),
        by CPython's symtable: a local of scope; a global (declared, or implicit: the module, else a builtin); a
        free or nonlocal name, the nearest enclosing function that holds it as its own local (class bodies are not
        enclosing scopes for it). None when the analysis gives no owner (an error: GPT on c53d5cc, F7)."""
        table = self.tables().get(id(scope))
        if table is None:
            return None
        try:
            sym = table.lookup(name)
        except KeyError:
            return self.tree  # not named in that scope at all: a global or a builtin
        if sym.is_nonlocal() or sym.is_free():
            outer = self.parents.get(id(scope))
            while outer is not None:
                if isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    t = self.tables().get(id(outer))
                    try:
                        s = t.lookup(name) if t is not None else None
                    except KeyError:
                        s = None
                    if s is not None and s.is_local() and not s.is_nonlocal():
                        return outer
                outer = self.parents.get(id(outer))
            return None
        if sym.is_declared_global() or sym.is_global():
            return self.tree
        return scope if sym.is_local() else self.tree

    def owned(self) -> dict[tuple[int, str], list[ast.AST]]:
        """(id of the owning scope, name) -> every binding of that variable: each scope's own bindings, filed under
        the scope that owns them by symtable (its own, or the scope a nonlocal or global declaration resolves to);
        a comprehension's targets under the comprehension. A scope that binds a name it does not own by the AST but
        does by symtable, or the reverse, is an error (the two analyses must agree: GPT on c53d5cc, F7)."""
        if hasattr(self, "_owned"):
            return self._owned
        self._owned: dict[tuple[int, str], list[ast.AST]] = {}
        scopes = [self.tree] + [x for x in ast.walk(self.tree) if isinstance(
            x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, *COMPREHENSIONS))]
        for scope in scopes:
            for name in self.exact_map(scope):
                found = self.own_bindings(scope, name)
                if not found:
                    continue
                if isinstance(scope, COMPREHENSIONS):
                    self._owned.setdefault((id(scope), name), []).extend(found)
                    continue
                owner = self.owner(scope, name)
                if owner is None:
                    self.errors.append((found[0].lineno if hasattr(found[0], "lineno") else 1,
                                        f"the name {name}: CPython's scope analysis gives no scope that owns it "
                                        "(GPT on c53d5cc, F7)"))
                    continue
                self._owned.setdefault((id(owner), name), []).extend(found)
        return self._owned

    def exact_map(self, scope: ast.AST) -> dict[str, list[ast.AST]]:
        """binding_map() as Python scopes it: a comprehension is its own scope (its targets bind there; a walrus in
        it binds in the enclosing function or module), so a comprehension's target is no binding of the scope
        around it. binding_map() counts it there too, which only makes the rules that count bindings stricter."""
        key = -id(scope) - 1
        if key in self._maps:
            return self._maps[key]
        out: dict[str, list[ast.AST]] = {}
        if isinstance(scope, COMPREHENSIONS):
            todo = []
            for k, g in enumerate(scope.generators):
                todo += [g.target, *g.ifs] + ([g.iter] if k else [])
            todo += [x for x in (getattr(scope, "elt", None), getattr(scope, "key", None),
                                 getattr(scope, "value", None)) if x is not None]
        else:
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                a = scope.args
                for x in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]:
                    if x:
                        out.setdefault(x.arg, []).append(x)
            todo = list(scope.body) if isinstance(scope.body, list) else [scope.body]
        while todo:
            node = todo.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                for inner in ast.walk(node):  # as binding_map: a nested declaration binds here
                    if (isinstance(inner, ast.Global) and scope is self.tree
                            or isinstance(inner, ast.Nonlocal)
                            and isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))):
                        for n in inner.names:
                            out.setdefault(n, []).append(inner)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.setdefault(node.name, []).append(node)
                todo += node.decorator_list
                todo += (node.bases + [k.value for k in node.keywords] if isinstance(node, ast.ClassDef) else
                         [d for d in node.args.defaults + node.args.kw_defaults if d])
                continue
            if isinstance(node, ast.Lambda):
                todo += [d for d in node.args.defaults + node.args.kw_defaults if d]
                continue
            if isinstance(node, COMPREHENSIONS):  # its own scope: only its first iterable is evaluated here, and a
                todo.append(node.generators[0].iter)  # walrus in it binds here (unless this is a comprehension)
                if not isinstance(scope, COMPREHENSIONS):
                    stack = [node]
                    while stack:
                        x = stack.pop()
                        if isinstance(x, ast.NamedExpr) and isinstance(x.target, ast.Name):
                            out.setdefault(x.target.id, []).append(x.target)
                        if not isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                            stack += list(ast.iter_child_nodes(x))
                continue
            if isinstance(node, ast.NamedExpr) and isinstance(scope, COMPREHENSIONS):
                todo.append(node.value)  # its target binds in the enclosing function or module
                continue
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                out.setdefault(node.id, []).append(node)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    if a.name != "*":
                        out.setdefault(a.asname or a.name.split(".")[0], []).append(node)
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
                out.setdefault(node.name, []).append(node)
            elif isinstance(node, ast.MatchMapping) and node.rest:
                out.setdefault(node.rest, []).append(node)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                for n in node.names:
                    out.setdefault(n, []).append(node)
            todo += list(ast.iter_child_nodes(node))
        self._maps[key] = out
        return out

    @staticmethod
    def _module(name: str) -> str:
        for m, canon in MOCK_MODULES.items():
            if name == m or name.startswith(m + "."):
                return canon + name[len(m):]
        return name

    @staticmethod
    def _watched(meaning: str) -> bool:
        return (meaning == "unittest.mock" or meaning.startswith("unittest.mock.patch")
                or watched_kind(meaning) is not None)

    def _bind(self, node: ast.AST, name: str, meaning: str):
        scope = self.scope_of(node)
        if name in self.declared.get(id(scope), ()):
            self.errors.append((node.lineno, f"{name} is bound by an import through a global or nonlocal "
                                             "declaration: the inventory cannot tell which scope it binds"))
        self.bound.setdefault((id(scope), name), set()).add(meaning)
        self.lines.setdefault((id(scope), name), []).append(node.lineno)

    def binding_map(self, scope: ast.AST) -> dict[str, list[ast.AST]]:
        """Every binding made directly in scope, by name, in every binding form: a parameter of any kind (of the
        function or lambda that is the scope), a type parameter, an assignment, augmented or annotated assignment,
        for, with, walrus or comprehension target, a deletion, an import, a def or class, an except or match name, a
        global or nonlocal declaration (a nested function's global declaration binds at module level, its nonlocal
        one in the enclosing function). A nested def's, class's or lambda's own body is its own scope; their
        decorators, defaults, bases and keywords are evaluated here."""
        if id(scope) in self._maps:
            return self._maps[id(scope)]
        out: dict[str, list[ast.AST]] = {}
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = scope.args
            for x in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]:
                if x:
                    out.setdefault(x.arg, []).append(x)
        for x in getattr(scope, "type_params", None) or []:
            out.setdefault(x.name, []).append(x)
        todo = list(scope.body) if isinstance(scope.body, list) else [scope.body]
        while todo:
            node = todo.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                for inner in ast.walk(node):  # a nested scope's declaration binds here: global names at module
                    if (isinstance(inner, ast.Global) and scope is self.tree  # level, nonlocal ones in a function
                            or isinstance(inner, ast.Nonlocal) and not isinstance(scope, (ast.Module, ast.ClassDef))):
                        for n in inner.names:
                            out.setdefault(n, []).append(inner)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.setdefault(node.name, []).append(node)
                todo += node.decorator_list
                todo += (node.bases + [k.value for k in node.keywords] if isinstance(node, ast.ClassDef) else
                         [d for d in node.args.defaults + node.args.kw_defaults if d])
                continue
            if isinstance(node, ast.Lambda):
                todo += [d for d in node.args.defaults + node.args.kw_defaults if d]
                continue
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                out.setdefault(node.id, []).append(node)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    if a.name != "*":
                        out.setdefault(a.asname or a.name.split(".")[0], []).append(node)
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
                out.setdefault(node.name, []).append(node)
            elif isinstance(node, ast.MatchMapping) and node.rest:
                out.setdefault(node.rest, []).append(node)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                for n in node.names:
                    out.setdefault(n, []).append(node)
            todo += list(ast.iter_child_nodes(node))
        self._maps[id(scope)] = out
        return out

    def chain_bindings(self, node: ast.AST, name: str) -> list[ast.AST]:
        """Every binding of name in every scope node's names are looked up in, innermost first."""
        return [b for scope in self.scopes(node) for b in self.binding_map(scope).get(name, [])]

    def import_meaning(self, node: ast.AST, name: str) -> str | None:
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname == name or not a.asname and a.name.split(".")[0] == name:
                    return self._module(a.name if a.asname else name)
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                if (a.asname or a.name) == name:
                    return f"{self._module(node.module)}.{a.name}"
        return None

    def binding_problem(self, node: ast.Name) -> str | None:
        """Why the inventory cannot rely on what node names: a name whose meaning is watched (by any of its imports
        or followed aliases in the scope chain, or as a builtin) must be bound in its whole visible scope chain only
        by imports of that one meaning, by exactly one followed alias, or (a builtin) not at all. Any other binding
        of the name, by any form, anywhere in the chain is an error, whichever binding Python would use (GPT on
        b0804b5, F1)."""
        found = self.chain_bindings(node, node.id)
        imports = [b for b in found if isinstance(b, (ast.Import, ast.ImportFrom))]
        aliases = [b for b in found if id(b) in self.aliases]
        meanings = {self.import_meaning(b, node.id) for b in imports} | {self.aliases[id(b)] for b in aliases}
        if not (any(_relied(m) for m in meanings) or not meanings and _relied(node.id)):
            return None
        if (not found or len(imports) == len(found) and len(meanings) == 1
                or len(aliases) == 1 and len(found) == 1):
            return None
        forms = ", ".join(sorted({type(b).__name__ for b in found}))
        named = ", ".join(sorted(m for m in meanings if m)) or "a builtin"
        return (f"the name {node.id} ({named}) has {len(found)} bindings in its scope chain ({forms}): the inventory "
                "relies on exactly one")

    def resolve_at(self, name: str, node: ast.AST) -> str:
        """What name means where node is: the import or followed alias Python would use there (_meanings), or
        itself."""
        meanings = self._meanings(name, node)
        return next(iter(meanings)) if meanings and len(meanings) == 1 else name

    def _lookup(self, node: ast.Name) -> set[str] | None:
        return self._meanings(node.id, node)

    def _meanings(self, name: str, node: ast.AST) -> set[str] | None:
        """The meanings of name where node is, when every binding Python would use there (py_bindings) is an import
        or a followed alias; None when one is anything else (a parameter, an assignment, a loop target ...): the name
        is then unresolved, never an outer import that binding hides (the coordinator on #187's trial merge of
        f8771df: Part 30's wrong-scope question). A shadowed relied-on name is an error anyway (binding_problem)."""
        found = self.py_bindings(node, name)
        if not found or not all(isinstance(b, (ast.Import, ast.ImportFrom)) or id(b) in self.aliases
                                for b in found):
            return None
        out = {self.import_meaning(b, name) if isinstance(b, (ast.Import, ast.ImportFrom)) else self.aliases[id(b)]
               for b in found}
        return out if None not in out else None

    def _verified(self, expr: ast.AST) -> bool:
        """expr is a dotted name whose base is bound in its whole visible scope chain only by imports of one meaning,
        or is a builtin the chain does not bind at all: a closer parameter or any other binding is never trusted
        (GPT on b0804b5, F2)."""
        while isinstance(expr, ast.Attribute):
            expr = expr.value
        if not isinstance(expr, ast.Name):
            return False
        found = self.chain_bindings(expr, expr.id)
        if not found:
            return expr.id in dir(builtins)
        return (all(isinstance(b, (ast.Import, ast.ImportFrom)) for b in found)
                and len({self.import_meaning(b, expr.id) for b in found}) == 1)

    def resolve(self, expr: ast.AST) -> str | None:
        if isinstance(expr, ast.Name):
            meanings = self._lookup(expr)
            return next(iter(meanings)) if meanings and len(meanings) == 1 else expr.id
        if isinstance(expr, ast.Attribute):
            base = self.resolve(expr.value)
            return f"{base}.{expr.attr}" if base else None
        return None


FAKE_ROOT = "/__repo__"  # a test file's __file__, as the resolver sees it: its path under a root no checkout shares
PATH_TYPES = {"pathlib.Path", "pathlib.PurePath", "pathlib.PurePosixPath", "pathlib.PosixPath"}
# The only forms the resolver accepts (GPT on 0383ee1, F1-F3: modelling Python's binding rules case by case left
# gaps, so the resolver is an allowlist of what the host suites need, and everything else is unresolvable: an error).
ACCEPTED_FORMS = ("constant", "/", "str()", "pathlib path", ".resolve()", ".parent", ".parents[k]", "__file__",
                  "module name", "plain parameter", "placeholder")  # exactly the host suites' (coordinator on 3da4cd2)
# Each accepted form's whole precondition, checked by Resolver before it accepts the form (GPT on 56f2d59, F1-F2: an
# accepted form whose own preconditions were only partly checked). "Unbound" means: no binding of the name in any
# enclosing scope (a local, a parameter, a global or nonlocal declaration, an import, a for, with or except target, a
# comprehension or walrus target, a def or class) nor at module level.
PRECONDITIONS = {
    "constant": "a str constant holding no placeholder text, no backslash and no NUL",
    "/": "a path on the left (a str's / raises), a str or path on the right, both accepted forms; computed by "
         "pathlib, the same path under the POSIX and the Windows flavor",
    "str()": "the name str bound nowhere in the module; exactly one positional argument, an accepted str or path "
             "(a path's text stays marked: a str-only judge takes it only without a separator); "
             "no keyword",
    "pathlib path": "Path(x): the name Path bound exactly once in the module, by a top-level `from pathlib import "
                    "Path`; exactly one positional argument, an accepted str or path; its value pathlib's own "
                    "(Path('sys/') is 'sys'), the same path under the POSIX and the Windows flavor",
    ".resolve()": "Path(__file__).resolve() only: the test file's own path, absolute under FAKE_ROOT",
    ".parent": "its base an accepted path (a str has no .parent); the same path under both flavors",
    ".parents[k]": "a non-negative int constant index within range; its base an accepted path; the same path "
                   "under both flavors",
    "__file__": "the name __file__ unbound (only then is it the module's own file); in a test file only",
    "module name": "bound exactly once, at module level, by a top-level plain assignment of an accepted form, or "
                   "an equal-length tuple unpacking into a flat tuple of plain names whose every value element is "
                   "an accepted form; bound in no enclosing scope; never declared global or nonlocal",
    "plain parameter": "of a module-level, undecorated function whose parameters are all plain positional ones (no "
                       "default, /, *, keyword-only or **), not rebound in its body, whose name is only ever called; "
                       "every call passes exactly one positional argument per parameter, none starred, no keyword, "
                       "and every argument of every call is an accepted form in the caller's scope",
    "placeholder": "an f-string field with !r and no format spec, an accepted str or path's text in the outer file "
                   "(a path's repr is no str literal)",
}
MAX_VALUES = 64


def _flavors(op, *texts) -> str | None:
    """op's path computed by pathlib under the POSIX flavor, as its text, or None when the Windows flavor computes a
    different path (a drive, a UNC root, a rooted right-hand side): a test runs on either, so a value whose path
    differs between them has no one classification (GPT on 5fdb3ed, F6). Path text holding no backslash, the Windows
    text differs from the POSIX text only by its separator, which no judge classifies by."""
    posix = op(PurePosixPath, *texts)
    try:
        windows = op(PureWindowsPath, *texts)
    except (ValueError, IndexError):
        return None
    return str(posix) if windows.as_posix() == posix.as_posix() else None


def _all_paths(texts) -> frozenset | None:
    """The values ("path", text) of a path operation, or None when any of them has no one path (_flavors)."""
    texts = list(texts)
    return None if any(t is None for t in texts) else frozenset(("path", t) for t in texts)


def _context_problem(node: ast.AST, parents: dict[int, ast.AST]) -> str | None:
    """Where node sits, if not in module-level or plain function-body code: an annotation, a default, a decorator, a
    class's base or keyword, a class body, a type alias or type parameter, a lambda or a comprehension. Those are
    evaluated in a scope other than the one lexically around them, at another time, or not at all; the inventory
    resolves no value there and judges no call there, whatever a parameter of that name would shadow (GPT on 3da4cd2,
    F1; on 5fdb3ed, F1)."""
    child, p = node, parents.get(id(node))
    while p is not None:
        if hasattr(ast, "TypeAlias") and isinstance(p, ast.TypeAlias):
            return "a type alias"
        if any(child is t for t in getattr(p, "type_params", None) or []):
            return "a type parameter"
        if isinstance(p, ast.Lambda):
            return "a lambda"
        if isinstance(p, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension)):
            return "a comprehension"
        if isinstance(p, ast.arg) and child is p.annotation or isinstance(p, ast.AnnAssign) and child is p.annotation:
            return "an annotation"
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(child is x for x in p.body):
                return None  # the innermost scope holding node in its body is a function's: a plain body
            if child is p.returns:
                return "an annotation"
            if any(child is d for d in p.decorator_list):
                return "a decorator"
            if child is p.args:
                return "a signature (an annotation or a default)"
        if isinstance(p, ast.ClassDef) and any(child is x for x in p.decorator_list + p.bases + p.keywords):
            return "a class's decorator, base or keyword"
        if isinstance(p, ast.ClassDef) and any(child is x for x in p.body):
            return "a class body"
        child, p = p, parents.get(id(p))
    return None


class Resolver:
    """The values a judge reads (an import's name and package, a loader's location, a namespace key, a getattr name),
    resolved statically to the set of strings each can be, or None when the inventory cannot tell: then the judge
    reports a problem. No judge returns on a value it did not classify (GPT on cc3d645, F1).

    An allowlist (ACCEPTED_FORMS; GPT on 0383ee1, F1), exactly the forms the host suites use (the coordinator on
    3da4cd2): a string constant; "/" of accepted parts; str() and Path() of one accepted argument; .resolve() (on
    Path(__file__) only), .parent and .parents[k] of an accepted path; __file__ (in a test file: its path
    under FAKE_ROOT; unknown in a script); a module-level name bound exactly once, by a top-level plain assignment (or
    an equal-length tuple unpacking) of an accepted form, and bound nowhere between the use and the module (no local,
    class or parameter of that name; never declared global or nonlocal); a plain parameter: of a module-level function
    with no decorator, whose parameters are all plain positional ones (no default, /, *, keyword-only or ** of any
    kind), whose name is only ever called, every call passing exactly one positional argument per parameter, none
    starred, no keyword, each of an accepted form in the caller's scope; and, in a script a test writes out, an f-string
    field with !r the outer file resolves. Anything else is unresolvable: a local variable, a default expression, a
    keyword argument, an unpacked argument, a method, any other call or operation. self.used records each form
    accepted."""

    def __init__(self, tree: ast.AST, parents: dict[int, ast.AST], names: Names, file: str | None = None,
                 placeholders: dict[int, frozenset | None] | None = None, sentinels: dict[str, int] | None = None):
        self.tree, self.parents, self.names, self.file = tree, parents, names, file
        self.placeholders, self.sentinels = placeholders or {}, sentinels or {}
        self.used: set[str] = set()
        # what one walk of the (never modified) tree gives, kept for the many lookups of a file (the coordinator, on
        # #187's 3.10 timeout): each scope's binding index, the names any scope declares global or nonlocal, and
        # each name's loads
        self._indexes: dict[tuple[int, bool], tuple[ast.AST, dict[str, list[ast.AST]]]] = {}
        self._declared_names: frozenset[str] | None = None
        self._loads: dict[str, list[ast.Name]] | None = None

    def _bound(self, scope: ast.AST, name: str, whole: bool = False) -> list[ast.AST]:
        """_bindings(scope, name, whole), from scope's index, built once (it holds scope, so its id stays its own)."""
        key = (id(scope), whole)
        if key not in self._indexes:
            self._indexes[key] = (scope, _binding_index(scope, whole))
        return list(self._indexes[key][1].get(name, ()))

    def value(self, expr: ast.AST | None, depth: int = 0) -> frozenset | None:
        """The texts expr can be, a str or a path (a loader's location takes either), or None."""
        typed = self.typed(expr, depth)
        return None if typed is None else frozenset(text for _, text in typed)

    def strings(self, expr: ast.AST | None, depth: int = 0) -> frozenset | None:
        """The strings expr can be when every value of it is a str, else None: an import's name and package, a getattr
        name and a namespace key are str only (import_module(Path("json")) raises; GPT on 5fdb3ed, F5). A path's
        text (str() of a path) counts only when POSIX and Windows give the same text: one without a separator
        (GPT on b0804b5, F6)."""
        typed = self.typed(expr, depth)
        return None if typed is None or any(kind == "path" or kind == "pathstr" and "/" in t for kind, t in typed) \
            else frozenset(t for _, t in typed)

    def texts(self, expr: ast.AST | None, depth: int = 0) -> frozenset | None:
        """The typed values expr can be when none is a path: a str, or a path's text (a script's !r placeholder
        carries either into the script; a path's repr is no str literal)."""
        typed = self.typed(expr, depth)
        return None if typed is None or any(kind == "path" for kind, _ in typed) else typed

    def typed(self, expr: ast.AST | None, depth: int = 0) -> frozenset | None:
        """The values expr can be as (kind, text): kind "str", "path" (a pathlib path, text its str()) or
        "pathstr" (str() of a path: a str whose Windows text differs by its separators); every text
        computed by the real pathlib and posixpath on the resolved inputs (GPT on 3da4cd2, F4). None when any part is
        no accepted form, or of a type the form does not take (a str's "/" or .parent raises; no value)."""
        if expr is None or depth > 40 or _context_problem(expr, self.parents):
            return None
        if self.names.wildcard and any(isinstance(n, ast.Name) for n in ast.walk(expr)):
            return None  # a wildcard import may bind any name (GPT on 3da4cd2, F2)
        out = self._typed(expr, depth + 1)
        return out if out is None or len(out) <= MAX_VALUES else None

    def _accept(self, form, values):
        if values is not None:
            self.used.add(form)
        return values

    def _paths(self, expr, depth):
        """The texts of expr if every value of it is a path, else None."""
        typed = self.typed(expr, depth)
        return None if typed is None or any(kind != "path" for kind, _ in typed) else [t for _, t in typed]

    def _typed(self, expr, depth):
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            if expr.value in self.sentinels:  # this script's own field, exactly (GPT on de1295d, F7)
                return self._accept("placeholder", self.placeholders.get(self.sentinels[expr.value]))
            if any(s in expr.value for s in self.sentinels) or "\\" in expr.value or "\x00" in expr.value:
                return None  # a backslash is a separator on Windows only; a NUL is no path (GPT on 5fdb3ed, F6)
            return self._accept("constant", frozenset({("str", expr.value)}))
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
            left, right = self._paths(expr.left, depth), self.typed(expr.right, depth)
            if left is None or right is None:
                return None
            return self._accept("/", _all_paths(_flavors(lambda f, x, y: f(x) / y, a, b)
                                                for a in left for _, b in right))
        if isinstance(expr, ast.Name):
            if expr.id == "__file__":  # the module's own file only when nothing binds the name (GPT on 56f2d59, F1)
                unbound = self._lookup(expr) == ("module", [])
                return self._accept("__file__", frozenset({("str", self.file)}) if self.file and unbound else None)
            return self._name(expr, depth)
        if isinstance(expr, ast.Attribute) and expr.attr == "parent":
            base = self._paths(expr.value, depth)
            return self._accept(".parent", None if base is None else
                                _all_paths(_flavors(lambda f, x: f(x).parent, v) for v in base))
        if (isinstance(expr, ast.Subscript) and isinstance(expr.value, ast.Attribute) and expr.value.attr == "parents"
                and isinstance(expr.slice, ast.Constant) and type(expr.slice.value) is int and expr.slice.value >= 0):
            base = self._paths(expr.value.value, depth)
            try:
                return self._accept(".parents[k]", None if base is None else _all_paths(
                    _flavors(lambda f, x: f(x).parents[expr.slice.value], v) for v in base))
            except IndexError:
                return None
        if isinstance(expr, ast.Call):
            return self._call(expr, depth)
        return None

    def _call(self, call, depth):
        if call.keywords or any(isinstance(a, ast.Starred) for a in call.args):
            return None
        meaning = self.names.resolve(call.func)
        if (meaning == "str" and isinstance(call.func, ast.Name) and len(call.args) == 1
                and not self._bound(self.tree, "str", whole=True)):
            inner = self.typed(call.args[0], depth)  # str() of a str or of a path: its text either way
            return self._accept("str()", None if inner is None else  # a path's text stays marked as one (F6)
                                frozenset(("pathstr" if k in ("path", "pathstr") else "str", t) for k, t in inner))
        if (meaning == "pathlib.Path" and isinstance(call.func, ast.Name) and len(call.args) == 1
                and self._import_bound(call.func)):
            inner = self.typed(call.args[0], depth)  # Path("sys/") is "sys": pathlib's own normalisation
            return self._accept("pathlib path", None if inner is None else
                                _all_paths(_flavors(lambda f, x: f(x), t) for _, t in inner))
        if (isinstance(call.func, ast.Attribute) and call.func.attr == "resolve" and not call.args
                and isinstance(call.func.value, ast.Call) and isinstance(call.func.value.func, ast.Name)
                and call.func.value.func.id == "Path" and len(call.func.value.args) == 1
                and isinstance(call.func.value.args[0], ast.Name) and call.func.value.args[0].id == "__file__"):
            base = self._paths(call.func.value, depth)  # Path(__file__).resolve() only: the test file's own path,
            return self._accept(".resolve()", None if base is None else  # absolute under FAKE_ROOT
                                _all_paths(_flavors(lambda f, x: f(posixpath.normpath(x)), v) for v in base))
        return None

    def _lookup(self, node: ast.Name):
        """Where the name at node is bound, lexically: ("declared",) when any scope declares it global or nonlocal;
        ("parameter", fn) or ("local",) for the innermost enclosing function or class body that binds it; else
        ("module", the module-level bindings, possibly none)."""
        name = node.id
        if self._declared_names is None:
            self._declared_names = frozenset(x for n in ast.walk(self.tree) if isinstance(n, (ast.Global, ast.Nonlocal))
                                             for x in n.names)
        if name in self._declared_names:
            return ("declared",)
        p = self.parents.get(id(node))
        while p is not None:
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                a = p.args
                if name in {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg] if x}:
                    return ("parameter", p)
                if self._bound(p, name):
                    return ("local",)
            elif isinstance(p, ast.ClassDef) and self._bound(p, name):
                return ("local",)
            p = self.parents.get(id(p))
        return ("module", self._bound(self.tree, name))

    def _import_bound(self, func) -> bool:
        """Path is bound exactly once in the whole module, by a top-level `from pathlib import Path`, and nowhere
        else: no second import, alias, assignment or parameter of that name (GPT on 3da4cd2, F2)."""
        if not (isinstance(func, ast.Name) and func.id == "Path"):
            return False
        found = self._bound(self.tree, "Path", whole=True)
        return (len(found) == 1 and isinstance(found[0], ast.ImportFrom) and found[0].module == "pathlib"
                and not found[0].level and self.parents.get(id(found[0])) is self.tree
                and [(a.name, a.asname) for a in found[0].names if (a.asname or a.name) == "Path"] == [("Path", None)])

    def _name(self, node: ast.Name, depth):
        where = self._lookup(node)
        if where[0] == "parameter":
            return self._accept("plain parameter", self._param(where[1], node.id, depth))
        if where[0] != "module" or len(where[1]) != 1:
            return None  # declared global or nonlocal, a local, unbound, or bound more than once
        target = where[1][0]
        stmt = self.parents.get(id(target))
        if isinstance(stmt, ast.Assign) and stmt.targets == [target] and self.parents.get(id(stmt)) is self.tree:
            return self._accept("module name", self.typed(stmt.value, depth))
        whole = self.parents.get(id(stmt))
        if (isinstance(stmt, ast.Tuple) and isinstance(whole, ast.Assign) and whole.targets == [stmt]
                and self.parents.get(id(whole)) is self.tree and isinstance(whole.value, ast.Tuple)
                and len(whole.value.elts) == len(stmt.elts)
                and all(isinstance(e, ast.Name) for e in stmt.elts)  # a flat tuple of plain names only (GPT on
                and not any(isinstance(e, ast.Starred) for e in whole.value.elts)):  # 5fdb3ed, F4)
            values = [self.typed(e, depth) for e in whole.value.elts]  # every element, not only this name's
            if any(v is None for v in values):  # (GPT on 3da4cd2, F3)
                return None
            return self._accept("module name", values[stmt.elts.index(target)])
        return None

    def _param(self, fn, name, depth):
        a = fn.args
        if (not isinstance(fn, ast.FunctionDef) or fn.decorator_list or self.parents.get(id(fn)) is not self.tree
                or a.posonlyargs or a.vararg or a.kwonlyargs or a.kwarg or a.defaults or a.kw_defaults
                or self._bound(fn, name)):
            return None
        index = [x.arg for x in a.args].index(name)
        if self._bound(self.tree, fn.name) != [fn]:
            return None
        calls = []
        if self._loads is None:
            self._loads = {}
            for n in ast.walk(self.tree):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    self._loads.setdefault(n.id, []).append(n)
        for n in self._loads.get(fn.name, ()):
            call = self.parents.get(id(n))
            if not (isinstance(call, ast.Call) and call.func is n):
                return None  # the function used as a value: its callers are unknown
            calls.append(call)
        if not calls:
            return None
        out = set()
        for call in calls:
            if (call.keywords or len(call.args) != len(a.args)
                    or any(isinstance(x, ast.Starred) for x in call.args)):
                return None
            given = [self.typed(x, depth) for x in call.args]  # every argument, not only this parameter's
            if any(v is None for v in given):  # (GPT on 56f2d59, F2)
                return None
            out |= given[index]
        return frozenset(out)


def _bindings(scope: ast.AST, name: str, whole: bool = False) -> list[ast.AST]:
    """Every node binding name directly in scope (not inside a nested function, lambda or class, whose own name is a
    binding; anywhere, with whole): an assignment, deletion, loop, with or walrus target, an import, a def or class,
    an except or match name. A comprehension's target counts too."""
    return list(_binding_index(scope, whole).get(name, ()))


def _binding_index(scope: ast.AST, whole: bool = False) -> dict[str, list[ast.AST]]:
    """_bindings for every name at once: name -> its binding nodes, each list in the order _bindings gives. One walk
    of scope, the same for every name (what it enters never depends on the name), so a caller asking for many names
    of one scope walks it once (Resolver._bound)."""
    out: dict[str, list[ast.AST]] = {}
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.setdefault(node.name, []).append(node)
            if not whole:  # what the enclosing scope evaluates: decorators, defaults, bases
                todo += node.decorator_list + (node.bases + [k.value for k in node.keywords]
                                               if isinstance(node, ast.ClassDef) else
                                               [d for d in node.args.defaults + node.args.kw_defaults if d])
                continue
        if isinstance(node, ast.Lambda) and not whole:
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            out.setdefault(node.id, []).append(node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for x in node.names:
                out.setdefault(x.asname or x.name.split(".")[0], []).append(node)
        elif isinstance(node, ast.ExceptHandler) and isinstance(node.name, str):
            out.setdefault(node.name, []).append(node)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and isinstance(node.name, str):
            out.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.MatchMapping) and isinstance(node.rest, str):
            out.setdefault(node.rest, []).append(node)
        elif type(node).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple") and isinstance(node.name, str):
            out.setdefault(node.name, []).append(node)  # a type parameter (PEP 695): refused too, but never read
        elif whole and isinstance(node, ast.arg):  # as the outer name
            out.setdefault(node.arg, []).append(node)
        todo += list(ast.iter_child_nodes(node))
    return out


def _methods(tree: ast.AST) -> set[int]:
    """ids of the functions defined directly in a class body: there self and cls are objects of a test's own class."""
    return {id(f) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) for f in c.body
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    out = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            out[id(child)] = node
    return out


def _is_namespace(expr: ast.AST, names: Names, resolver: Resolver | None = None) -> bool:
    """An object whose items are attributes or modules: x.__dict__, vars(...), globals(), locals(), getattr(x,
    "__dict__"), sys.modules, builtins' (the builtins resolved through the module's imports, under any alias)."""
    if isinstance(expr, ast.Attribute) and expr.attr in ("__dict__", "__builtins__"):
        return True
    if isinstance(expr, ast.Call):
        meaning = names.resolve(expr.func)
        if watched_kind(meaning) == "namespace":
            return True
        if (watched_kind(meaning) == "getattr" and 2 <= len(expr.args) <= 3 and not expr.keywords
                and not any(isinstance(a, ast.Starred) for a in expr.args)):  # else the getattr judge refuses it
            attr = (resolver.strings(expr.args[1]) if resolver else
                    frozenset({expr.args[1].value}) if isinstance(expr.args[1], ast.Constant) else None)
            if attr and attr & {"__dict__", "__builtins__"}:
                return True
    return names.resolve(expr) in ("sys.modules", "builtins.__dict__")


def _watched(meaning: str | None) -> bool:
    """A name that must never be a value: the patch API (any member), every watched callable in WATCHED_CALLABLES
    (one of a followed kind, bound to a plain name, is followed instead), and the modules that hold them."""
    return bool(meaning) and (meaning in WATCHED
                              or meaning.startswith("unittest.mock.patch") or watched_kind(meaning) is not None)


def _watched_member(meaning: str | None) -> bool:
    """meaning is a member of a watched module that is neither a watched module itself nor a watched callable (each
    judged on its own): accepted only if it is in WATCHED_MEMBERS."""
    return (bool(meaning) and meaning not in WATCHED and _watched_module(meaning) and watched_kind(meaning) is None
            and not meaning.startswith("unittest.mock.patch"))


def _relied(meaning: str | None) -> bool:
    """A meaning the inventory relies on a name for: a watched callable, the patch API, or a watched module or any of
    its members."""
    return bool(meaning) and (watched_kind(meaning) is not None or meaning.startswith("unittest.mock")
                              or _watched_module(meaning))


def _watched_module(name: str) -> bool:
    """A module name whose module holds the patch API, the rebinding builtins, the namespaces or another watched
    callable (the mock package is unittest.mock; any submodule of one counts): WATCHED, for every judge."""
    canon = Names._module(name)
    return any(canon == c or canon.startswith(c + ".") for c in WATCHED)


def _sig_import(name, globals=None, locals=None, fromlist=(), level=0): ...
def _sig_import_module(name, package=None): ...
def _sig_resolve_name(name): ...
def _sig_spec_from_file_location(name, location=None, *, loader=None, submodule_search_locations=None): ...
def _sig_source_file_loader(fullname, path): ...
def _sig_getattr(object, name, default=None, /): ...
def _sig_vars(object=None, /): ...
def _sig_none(): ...


# The pinned signature of every judged call that reads a value: its arguments are bound to it before any is read, so
# a duplicate, an extra positional, an unknown keyword or a missing argument is an error, never read as another
# argument (GPT on b0804b5, F5). The patch and rebinding sites read no argument by name: every one is a replacement.
SIGNATURES = {m: inspect.signature(stub) for stub, members in (
    (_sig_import, ("__import__", "builtins.__import__", "importlib.__import__")),
    (_sig_import_module, ("importlib.import_module", "importlib.util.find_spec")),
    (_sig_resolve_name, ("pkgutil.resolve_name",)),
    (_sig_spec_from_file_location, ("importlib.util.spec_from_file_location",)),
    (_sig_source_file_loader, ("importlib.machinery.SourceFileLoader",)),
    (_sig_getattr, tuple(GETATTR)),
    (_sig_vars, ("vars", "builtins.vars")),
    (_sig_none, ("globals", "locals", "builtins.globals", "builtins.locals"))) for m in members}


def _bound(call: ast.Call, meaning: str) -> tuple[dict | None, str | None]:
    """({parameter: argument expression}, None) for a judged call whose arguments bind to its callee's pinned
    signature, or (None, why not): unpacked arguments, or a binding Python would refuse."""
    if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
        return None, "its arguments are unpacked"
    try:
        bound = SIGNATURES[meaning].bind(*call.args, **{k.arg: k.value for k in call.keywords})
    except TypeError as e:
        return None, f"its arguments do not bind to {meaning}'s signature ({e})"
    if len({k.arg for k in call.keywords}) != len(call.keywords):
        return None, "a keyword is given twice"
    return dict(bound.arguments), None


def _watched_file(location: str) -> bool:
    """A file location inside a watched package: some tail of its path, without the suffix, names a watched module,
    under the POSIX or the Windows flavor, case-folded under Windows (GPT on 5fdb3ed, F6; on b0804b5, F6). A path
    with no name ("", ".", "/") has no suffix to
    drop (GPT on 5fdb3ed, F7: with_suffix raised on it)."""
    for flavor in (PurePosixPath, PureWindowsPath):
        path = flavor(location)
        parts = (path.with_suffix("") if path.name else path).parts
        if flavor is PureWindowsPath:  # Windows names files case-insensitively: IMPORTLIB/util.py is importlib's
            parts = tuple(x.casefold() for x in parts)  # (GPT on b0804b5, F6); POSIX stays case-sensitive
        if any(_watched_module(".".join(parts[k:])) for k in range(len(parts))):
            return True
    return False


def _import_target(call: ast.Call, meaning: str, resolver: Resolver) -> tuple[frozenset | None, str | None]:
    """(every module name an import call can import, None), resolved as importlib resolves it: the name (and a
    relative name's package, given as a keyword or positionally) by resolver, a relative name against each package,
    __import__ only at level 0; or (None, "dynamic") when the name cannot be resolved; or (None, why the inventory
    cannot resolve it). GPT on 4298e71, F1; on cc3d645, F1."""
    args, problem = _bound(call, meaning)
    if problem:
        return None, problem
    unexpected = sorted(k.arg for k in call.keywords if k.arg not in JUDGED_KEYWORDS[meaning])
    if unexpected:
        return None, f"it is given {unexpected}"
    names = resolver.strings(args.get("name"))
    if names is None:
        return None, "dynamic"
    if meaning == "pkgutil.resolve_name":  # "pkg.mod:obj", or a dotted path whose prefix is the module
        return frozenset(n.partition(":")[0] for n in names), None
    if meaning in ("importlib.import_module", "importlib.util.find_spec"):
        if not any(n.startswith(".") for n in names):
            return names, None
        packages = resolver.strings(args.get("package"))
        if packages is None:
            return None, f"a relative name in {sorted(names)} with no package the inventory can resolve"
        import importlib.util
        out = set()
        for n in names:
            for package in (packages if n.startswith(".") else [None]):
                try:
                    out.add(importlib.util.resolve_name(n, package) if package is not None else n)
                except (ImportError, ValueError) as e:
                    return None, f"the relative name {n!r} in {package!r}: {e}"
        return frozenset(out), None
    level = args.get("level")  # exactly the int 0: not 0.0, not False (GPT on b0804b5, F5)
    if level is not None and not (isinstance(level, ast.Constant) and type(level.value) is int and level.value == 0):
        return None, f"__import__ at level {ast.unparse(level)}: relative to the caller's own package"
    return names, None


def _class_keys(node: ast.AST, parent: ast.AST, names: Names) -> bool:
    """node is vars(N), given one plain name and nothing else, iterated for its keys by a for or a comprehension, where
    N is a class defined once at module level, or the target of module-level fors over tuples of such classes (bound
    by nothing else but a module-level del of it): the host suites' test collection."""
    if not (isinstance(node, ast.Call) and names.resolve(node.func) == "vars" and isinstance(node.func, ast.Name)
            and not names.chain_bindings(node.func, "vars") and len(node.args) == 1 and not node.keywords
            and isinstance(node.args[0], ast.Name)
            and isinstance(parent, (ast.For, ast.comprehension)) and parent.iter is node):
        return False
    tree = names.tree
    found = names.binding_map(tree).get(node.args[0].id, [])
    if names.chain_bindings(node.args[0], node.args[0].id) != found:
        return False  # bound in an inner scope too

    def a_class(name):
        bound = names.binding_map(tree).get(name, [])
        return len(bound) == 1 and isinstance(bound[0], ast.ClassDef) and bound[0] in tree.body
    if a_class(node.args[0].id):
        return True
    loops = [b for b in found if not (isinstance(b, ast.Name) and isinstance(b.ctx, ast.Del)
                                      and names.parents.get(id(b)) in tree.body)]  # del of the loop name: no value
    return bool(loops) and all(
        isinstance(b, ast.Name) and isinstance(names.parents.get(id(b)), ast.For)
        and names.parents[id(b)] in tree.body and names.parents[id(b)].target is b
        and isinstance(names.parents[id(b)].iter, ast.Tuple)
        and all(isinstance(e, ast.Name) and a_class(e.id) for e in names.parents[id(b)].iter.elts) for b in loops)


def _namespace_origin(namespace: ast.AST, names: Names) -> str | None:
    """Whose names a namespace's keys are: "locals" (locals() or vars() given nothing: the scope of the read),
    "globals" (globals(): the module), "modules" (sys.modules: module names), "builtins" (builtins.__dict__); None for
    any other namespace (vars(x), x.__dict__, getattr(x, "__dict__")), whose keys the inventory does not resolve."""
    if isinstance(namespace, ast.Call) and not namespace.args and not namespace.keywords:
        meaning = names.resolve(namespace.func)
        if meaning in ("globals", "builtins.globals"):
            return "globals"
        if meaning in ("locals", "builtins.locals", "vars", "builtins.vars"):
            return "locals"
    return {"sys.modules": "modules", "builtins.__dict__": "builtins"}.get(names.resolve(namespace))


def _watched_key(key: str, origin: str, read: ast.AST, names: Names) -> bool:
    """A key whose item, in a namespace of that origin, is a watched object: a watched module (sys.modules); a
    watched builtin or the last part of any watched callable; a name bound, in the scope the namespace holds (the
    read's own for locals(), the module for globals()), to a watched callable or module (GPT on b0804b5, F3)."""
    if origin == "modules":
        return _watched_module(key)
    if key in WATCHED_KEYS or _relied(key):
        return True
    if origin in ("locals", "globals"):
        return _relied(names.resolve_at(key, read if origin == "locals" else names.tree))
    return False


def site_nodes(tree: ast.AST, names: Names, methods: set[int], parents: dict[int, ast.AST],
               resolver: Resolver | None = None):
    """_site_nodes, never raising: an exception while judging a node is an inventory error at that node's line, and
    the file is not judged past it (GPT on 5fdb3ed, F7: an odd path crashed the whole inventory)."""
    at = [None]
    try:
        return _site_nodes(tree, names, methods, parents, resolver, at)
    except Exception as e:  # any failure to judge is the inventory's error, never a crash
        return [], [(getattr(at[0], "lineno", 1), f"the inventory failed judging this code ({type(e).__name__}: "
                                                   f"{e}); nothing after it in this file is judged")]


def _site_nodes(tree: ast.AST, names: Names, methods: set[int], parents: dict[int, ast.AST],
                resolver: Resolver | None, at: list):
    """(node, line, what, replacement expressions) for every place in tree where a test takes control: a call of the
    patch API (any alias), of a rebinding builtin or of anything named like patching; an attribute bound or deleted
    (outside a method's own self or cls: any statement, loop or with target, at any level); an item of a namespace
    set, deleted or updated. Everything this cannot follow is an error, so nothing can take control unseen (GPT on
    62999b9, F2; on eb84b1a, F2): the patch API, a rebinding or namespace builtin, getattr, or a module holding them
    (unittest, unittest.mock, builtins, sys) used as a value (an alias by assignment, an argument, a stored value);
    a namespace bound to a name or passed on, rather than read or changed in place. Every value a judge reads (an
    import's name and package, a loader's location, a namespace key, a getattr name) is resolved by resolver and
    classified as watched (an error), unrelated, or unresolvable (an error): no judge returns on a value it did not
    classify (GPT on cc3d645, F1)."""
    out, errors = [], []
    resolver = resolver or Resolver(tree, parents, names)
    own = set()  # the test file's own module, by every name an import could give it
    if resolver.file and resolver.file.startswith(FAKE_ROOT + "/") and resolver.file.endswith(".py"):
        rel = resolver.file[len(FAKE_ROOT) + 1:-3]
        own = {rel.replace("/", "."), rel.rpartition("/")[2]}

    def enclosing_function(node):
        p = parents.get(id(node))
        while p is not None and not isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            p = parents.get(id(p))
        return p

    def owned_self(node):
        if not (isinstance(node, ast.Name) and node.id in ("self", "cls")):
            return False
        fn = enclosing_function(node)
        return fn is not None and id(fn) in methods

    for node in ast.walk(tree):
        at[0] = node
        if isinstance(node, ast.Call):
            meaning = names.resolve(node.func)
            last = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            kind = watched_kind(meaning)
            callee = node.func
            while isinstance(callee, ast.Attribute):
                callee = callee.value
            problem = names.binding_problem(callee) if isinstance(callee, ast.Name) else None
            if problem:  # never skipped for a same-named parameter: the binding is decided here (GPT on b0804b5, F1)
                errors.append((node.lineno, f"a call of {ast.unparse(node.func)[:60]}: {problem}"))
            if kind == "patch":
                lead = {"unittest.mock.patch": 1, "unittest.mock.patch.object": 2, "unittest.mock.patch.dict": 1,
                        "unittest.mock.patch.multiple": 1}[meaning]
                out.append((node, node.lineno, "patch " + ast.unparse(node)[:80],
                            node.args[lead:] + [k.value for k in node.keywords]))
            elif kind == "rebind":
                out.append((node, node.lineno, "rebind " + ast.unparse(node)[:80], node.args[2:]))
            elif kind == "getattr" and _context_problem(node, parents):
                errors.append((node.lineno, f"a judged call in {_context_problem(node, parents)} "
                                            f"({ast.unparse(node)[:60]}): the inventory resolves only module-level "
                                            "and function-body code"))
            elif kind == "getattr":  # the attribute it reads (GPT on cc3d645, F1)
                plain = (2 <= len(node.args) <= 3 and not node.keywords  # an unpacked or keyword argument moves the
                         and not any(isinstance(a, ast.Starred) for a in node.args)  # name (GPT on 0383ee1, F2)
                         and _bound(node, meaning)[1] is None)
                attrs = resolver.strings(node.args[1]) if plain else None
                fn = enclosing_function(node)
                forwarding = (plain and attrs is None and len(node.args) == 2 and isinstance(fn, ast.FunctionDef)
                              and fn.name == "__getattr__" and len(fn.args.args) == 2
                              and isinstance(node.args[1], ast.Name) and node.args[1].id == fn.args.args[1].arg
                              and isinstance(parents.get(id(node)), ast.Return))
                if not plain:
                    errors.append((node.lineno, f"getattr with unpacked or keyword arguments "
                                                f"({ast.unparse(node)[:60]}): the inventory cannot tell which name"))
                elif attrs is None and not forwarding:
                    errors.append((node.lineno, f"getattr by a name the inventory cannot resolve "
                                                f"({ast.unparse(node)[:60]}): it could be a watched object"))
                elif attrs and attrs & WATCHED_KEYS:
                    errors.append((node.lineno, f"getattr of {sorted(attrs & WATCHED_KEYS)} returns a watched "
                                                "object: the inventory cannot follow it"))
                elif attrs and attrs & FRAME_ATTRS:  # as an attribute is (GPT on de1295d, F4)
                    errors.append((node.lineno, f"getattr of {sorted(attrs & FRAME_ATTRS)}: a function's or a frame's "
                                                "globals (GPT on de1295d, F4)"))
            elif kind == "namespace" and _bound(node, meaning)[1]:
                errors.append((node.lineno, f"a namespace call whose {_bound(node, meaning)[1]}: the inventory "
                                            "cannot tell whose names it holds"))
            elif meaning and meaning.startswith("unittest.mock.patch") and meaning not in NOT_A_REBINDING:
                errors.append((node.lineno, f"an unrecognised form of the patch API: {ast.unparse(node.func)}"))
            elif PATCH_LIKE.search(last or ""):
                out.append((node, node.lineno, "patch-like " + ast.unparse(node)[:80],
                            node.args + [k.value for k in node.keywords]))
            elif (isinstance(node.func, ast.Attribute) and node.func.attr in NAMESPACE_MUTATORS
                  and _is_namespace(node.func.value, names, resolver)):
                out.append((node, node.lineno, "namespace " + ast.unparse(node)[:80],
                            node.args + [k.value for k in node.keywords]))
        elif isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            meaning = names.resolve(node)
            parent = parents.get(id(node))
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue  # part of a longer name, judged as that name
            if isinstance(parent, ast.Call) and parent.func is node:
                continue
            if (isinstance(parent, ast.Call) and any(a is node for a in parent.args)
                    and (names.resolve(parent.func) in PATCH_API | REBIND_CALLS | {"hasattr", "builtins.hasattr"})):
                continue  # the target of a site the inventory sees, or a presence test
            if (followed_alias(meaning) and isinstance(parent, ast.Assign) and len(parent.targets) == 1
                    and isinstance(parent.targets[0], ast.Name)):
                continue  # a followed kind bound to a plain name: Names follows it, its calls are judged
            base, _, attr = (meaning or "").rpartition(".")
            if (attr.startswith("__") and attr.endswith("__") and attr not in ("__dict__", "__import__")
                    and _watched_module(base)):  # its file, spec, loader, path: a copy's source
                errors.append((node.lineno, f"{ast.unparse(node)} ({meaning}) is a watched module's own location or "
                                            "identity: the inventory cannot follow it"))
                continue
            if _watched(meaning):  # an alias, an argument, a stored value: unfollowable
                errors.append((node.lineno, f"{ast.unparse(node)} ({meaning}) used as a value, not called: the "
                                            "inventory cannot follow it"))
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if owned_self(node.value):
                continue
            stmt = parents.get(id(node))
            while stmt is not None and not isinstance(stmt, ast.stmt):
                stmt = parents.get(id(stmt))
            value = stmt.value if isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign)) else None
            out.append((node, node.lineno, ("delete " if isinstance(node.ctx, ast.Del) else "assign ")
                        + ast.unparse(node), [value] if value is not None else []))
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if _is_namespace(node.value, names, resolver):
                stmt = parents.get(id(node))
                value = stmt.value if isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign)) else None
                out.append((node, node.lineno, "namespace " + ast.unparse(node),
                            [value] if value is not None else []))
    for node in ast.walk(tree):  # every name read: an alias, its base, a value, a name the resolver reads
        at[0] = node
        if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
            continue
        chain, up = node, parents.get(id(node))
        while isinstance(up, ast.Attribute) and up.value is chain:
            chain, up = up, parents.get(id(up))
        if isinstance(up, ast.Call) and up.func is chain:
            continue  # a callee's base: judged with its call
        problem = names.binding_problem(node)
        if problem:  # (GPT on b0804b5, F2)
            errors.append((node.lineno, f"a read of {node.id}: {problem}"))
    for node in ast.walk(tree):  # a namespace: only vars(<a module-level test class>) iterated for its keys, and
        at[0] = node  # an item set or deleted, or a mutator called (sites above); anything else is an error
        if isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)) or not _is_namespace(node, names, resolver):
            continue
        parent = parents.get(id(node))
        if isinstance(node, ast.Call) and names.resolve(node.func) in ("globals", "locals", "builtins.globals",
                                                                      "builtins.locals"):
            errors.append((node.lineno, f"{ast.unparse(node)[:40]}: the inventory accepts neither globals() nor "
                                        "locals(), in any form (the coordinator's direction on 76088b5)"))
            continue
        if isinstance(parent, ast.Subscript) and parent.value is node and isinstance(parent.ctx, (ast.Store, ast.Del)):
            if isinstance(parents.get(id(parent)), ast.AugAssign):  # read, then set (GPT on de1295d, F4)
                both = ast.unparse(parents[id(parent)])[:60]
                errors.append((node.lineno, f"a namespace item read and set back ({both}): the inventory accepts an "
                                            "item only set or deleted (GPT on de1295d, F4)"))
            continue  # a site, marked and judged above
        if (isinstance(parent, ast.Attribute) and parent.value is node and parent.attr in NAMESPACE_MUTATORS
                and isinstance(parents.get(id(parent)), ast.Call) and parents[id(parent)].func is parent):
            call = parents[id(parent)]
            if not isinstance(parents.get(id(call)), ast.Expr):  # its result discarded, never a value (GPT on
                errors.append((node.lineno, f"a namespace mutator's result kept or used ({ast.unparse(call)[:60]}): "
                                            "the inventory accepts a mutator only called as a statement (GPT on "
                                            "de1295d, F4)"))  # de1295d, F4; the coordinator's direction)
            continue  # a site, marked and judged above
        if _class_keys(node, parent, names):
            continue
        errors.append((node.lineno, f"a namespace ({ast.unparse(node)[:60]}) read, copied, viewed or passed on: the "
                                    "inventory accepts only vars(<a module-level class>) iterated for its keys (the "
                                    "coordinator's direction on 76088b5; GPT on 76088b5, F3, F5)"))
    import_replacements = {}  # id of the def a patch installs in place of an import function -> what it replaces
    installs = set()  # ids of the names that install one
    for n in ast.walk(tree):  # by binding, never by its name (GPT on 660c1df, F7)
        if (isinstance(n, ast.Call) and names.resolve(n.func) in PATCH_API and len(n.args) >= 3
                and isinstance(n.args[2], ast.Name) and isinstance(n.args[1], ast.Constant)
                and n.args[1].value in ("__import__", "import_module", "find_spec", "resolve_name")):
            bound = names.chain_bindings(n.args[2], n.args[2].id)
            target = names.resolve(n.args[0])
            if len(bound) == 1 and isinstance(bound[0], ast.FunctionDef) and target:
                import_replacements[id(bound[0])] = f"{target}.{n.args[1].value}"
                installs.add(id(n.args[2]))
    for n in ast.walk(tree):  # every use of an exempt def is its installation: called directly, or passed anywhere
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in installs:  # else, it is judged
            bound = names.chain_bindings(n, n.id)  # as any other function (GPT on 5a84be7, F6)
            if len(bound) == 1 and id(bound[0]) in import_replacements:
                del import_replacements[id(bound[0])]
    for node in ast.walk(tree):  # an import names the module it returns (GPT on ccac7d5, F1; on 4298e71, F1)
        at[0] = node
        meaning = names.resolve(node.func) if isinstance(node, ast.Call) else None
        kind = watched_kind(meaning)
        where = _context_problem(node, parents) if kind in ("file-loader", "import") else None
        if where:  # before any shadowing: there no parameter shadows the callee (GPT on 5fdb3ed, F1)
            errors.append((node.lineno, f"a judged call in {where} ({ast.unparse(node)[:60]}): the inventory "
                                        "resolves only module-level and function-body code"))
            continue
        if kind == "file-loader":
            if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords):
                errors.append((node.lineno, "a load whose arguments are unpacked: the inventory cannot resolve it"))
                continue
            unexpected = sorted(k.arg for k in node.keywords if k.arg not in JUDGED_KEYWORDS[meaning])
            if unexpected:
                errors.append((node.lineno, f"a load given {unexpected}: the inventory cannot tell what it loads"))
                continue
            args, problem = _bound(node, meaning)
            if problem:
                errors.append((node.lineno, f"a load whose {problem}: the inventory cannot tell what it loads"))
                continue
            location = args.get(FILE_LOADERS[meaning][0])
            if location is None:  # importlib would take it from the loader (GPT on 0383ee1, F3)
                errors.append((node.lineno, "a load with no location: the inventory cannot tell what it loads"))
                continue
            places = resolver.value(location)
            if places and resolver.file in places:
                errors.append((node.lineno, "a load of the test file itself: its functions could be reached without "
                                            "their names (GPT on 76088b5, F2)"))
                continue
            if places is None:
                errors.append((node.lineno, f"a load from a location the inventory cannot resolve "
                                            f"({ast.unparse(location)[:60]}): it could be a watched module's file"))
            elif any(_watched_file(v) for v in places):
                watched = ", ".join(repr(v) for v in sorted(places) if _watched_file(v))
                errors.append((node.lineno, f"a load of {watched}, a watched module's file: the inventory cannot "
                                            "follow it"))
            continue
        if kind != "import":
            continue
        targets, problem = _import_target(node, meaning, resolver)
        if targets is not None and targets & own:
            errors.append((node.lineno, f"an import of the test file's own module ({sorted(targets & own)}) by call: "
                                        "its functions could be reached without their names (GPT on 76088b5, F2)"))
            continue
        if targets is not None and any(_watched_module(t) for t in targets):
            watched = ", ".join(repr(t) for t in sorted(targets) if _watched_module(t))
            errors.append((node.lineno, f"an import of {watched} by call returns a watched module: the "
                                        "inventory cannot follow it"))
            continue
        if targets is not None:  # only a module the host suites import, and only members they import from it
            listed = _bound(node, meaning)[0].get("fromlist")
            members = frozenset() if listed is None or (
                isinstance(listed, ast.Constant) and listed.value is None) else None
            if members is None and isinstance(listed, (ast.Tuple, ast.List)):
                parts = [resolver.strings(e) for e in listed.elts]
                members = None if any(p is None for p in parts) else frozenset().union(*parts)
            outside = sorted(targets - IMPORTED_MODULES) + sorted(
                f"{t}.{m}" for t in targets for m in (members or ()) if ("from", t, m) not in IMPORT_ALLOWLIST)
            if members is None or outside:
                what = f"{outside}" if members is not None else f"a fromlist the inventory cannot resolve " \
                                                                 f"({ast.unparse(listed)[:40]})"
                errors.append((node.lineno, f"an import by call of {what}: the inventory accepts only a module the "
                                            "host suites import by statement, and a fromlist of names they import "
                                            "from it (GPT on de1295d, F5)"))
                continue
        if targets is not None:
            continue
        if problem != "dynamic":
            errors.append((node.lineno, f"an import the inventory cannot resolve: {problem}"))
            continue
        fn = enclosing_function(node)
        if (isinstance(parents.get(id(node)), ast.Return) and isinstance(fn, ast.FunctionDef)
                and id(fn) in import_replacements and _forwards(node, fn, import_replacements[id(fn)], names, parents)):
            continue  # the replacement a patch installs for an import function, forwarding to the real one unchanged
        errors.append((node.lineno, f"an import by a name the inventory cannot resolve ({ast.unparse(node)[:60]}): "
                                    "it could return a watched module"))
    for node in ast.walk(tree):  # a watched module's member only if the host suites use it (GPT on 76088b5, F4)
        at[0] = node
        found = []
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            parent = parents.get(id(node))
            if not (isinstance(parent, ast.Attribute) and parent.value is node):  # else judged as the longer name
                found.append(names.resolve(node))
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found += [f"{Names._module(node.module)}.{a.name}" for a in node.names]
        bad = sorted(m for m in found if _watched_member(m) and m not in WATCHED_MEMBERS)
        if bad:
            errors.append((node.lineno, f"{bad}: a member of a watched module no host suite uses; the inventory "
                                        "accepts only WATCHED_MEMBERS (GPT on 76088b5, F4)"))
    for node in ast.walk(tree):  # no script runner in any form: no host suite runs one (GPT on de1295d, F2, F8)
        at[0] = node
        if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
            continue
        parent = parents.get(id(node))
        if isinstance(parent, ast.Attribute) and parent.value is node:
            continue  # judged as the longer name
        meaning = names.resolve(node) or ""
        if not (meaning in RUNNERS or meaning in {"builtins." + r for r in RUNNERS} or meaning == "runpy"
                or meaning.startswith("runpy.")):
            continue
        errors.append((node.lineno, f"{ast.unparse(node)} ({meaning}): a script runner, which no host suite uses; "
                                    "the inventory accepts exec, eval, compile and runpy in no form (the "
                                    "coordinator's direction on de1295d; GPT on de1295d, F2, F8)"))
    for node in ast.walk(tree):  # the file's own module or globals never reached as an object (GPT on 76088b5, F2)
        at[0] = node
        what = None
        if isinstance(node, ast.Attribute) and node.attr in FRAME_ATTRS:
            what = f"{ast.unparse(node)[:60]}: a function's or a frame's globals"
        elif isinstance(node, ast.Import) and any(a.name in own | OBJECT_REACHERS for a in node.names):
            what = f"an import of {[a.name for a in node.names if a.name in own | OBJECT_REACHERS]}"
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level and (
                node.module in own | OBJECT_REACHERS or any(f"{node.module}.{a.name}" in own for a in node.names)):
            what = f"an import from {node.module}"
        if what:
            errors.append((node.lineno, f"{what}: the test file's own module, its globals or any object could be "
                                        "reached without the name the inventory follows (GPT on 76088b5, F2)"))
    for node in ast.walk(tree):  # an import statement only as the host suites make one (GPT on de1295d, F6)
        at[0] = node
        outside = [form for form in import_forms(node) if form not in IMPORT_ALLOWLIST]
        if outside:
            errors.append((node.lineno, f"an import no host suite makes ({', '.join(' '.join(f) for f in outside)}): "
                                        "the inventory accepts only IMPORT_ALLOWLIST, used or not (GPT on de1295d, "
                                        "F6)"))
    for node in ast.walk(tree):  # an import of a watched callable or a runner only under its own name; never runpy
        at[0] = node
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name == "runpy" or a.name.startswith("runpy.")]
        elif isinstance(node, ast.ImportFrom) and node.module:
            module = Names._module(node.module)
            bad = [a.name for a in node.names if module == "runpy" or module.startswith("runpy.")
                   or (watched_kind(f"{module}.{a.name}") or module == "builtins" and a.name in RUNNERS)
                   and a.asname and a.asname != a.name]
        else:
            continue
        if bad:
            errors.append((node.lineno, f"an import of {bad} under another name, or of runpy: the inventory accepts "
                                        "a watched callable or a runner only under its own name (the coordinator's "
                                        "direction on 76088b5)"))
    return out, errors + names.errors + syntax_problems(tree, parents) + token_problems(tree, parents)


# Every file a test writes is named through a form the inventory reads, and a .py file it writes holds a script the
# inventory judges (the coordinator's direction on de1295d, item 4; GPT on de1295d, F3). A write: write_text and
# write_bytes, open() with a literal mode that writes, os.open with flags other than os.O_RDONLY. Each form, with its
# precondition (tools/test_fault_mutants.py checks the host suites use exactly these, and each precondition both
# ways). The coordinator also allowed an if-else of named files, a nested function's parameter and a setUp attribute;
# the host suites use none of them, so the inventory refuses each:
WRITE_NAME_FORMS = {
    "resolved": "a value the resolver reads (ACCEPTED_FORMS): each value's final name",
    "/": "a / whose right part's final name resolves: that name",
    "str() or Path()": "str() or Path() of one argument, no keyword, whose final name resolves",
    "suffix": "an f-string, or x + a literal, whose last part is a literal holding the whole final suffix (a dot, no "
              "separator after it, no field after it): the suffix only, never the name",
    "local": "a local name each binding of which, in its own scope, is a plain assignment or one of the forms below, "
             "every value resolving",
    "tuple unpacking": "a flat tuple of names unpacking a tuple of equal length: the element at the name's place",
    "for over a literal tuple": "a for-target (a name, or a flat tuple of names over tuples of equal length) over a "
                                "literal tuple: every element; the target bound nowhere else in its scope",
    "method parameter": "a plain parameter of a method, called only as self.<method>(...) in its class and the "
                        "subclasses that keep it, each passing a resolving value positionally",
    "with_name()": "x.with_name(a literal holding no separator), x resolving: the literal",
    "launch argument": "sys.argv[k] in a -c script: the k-th element after the script in its launch's literal list, "
                       "resolved where the launch stands",
}
# The suffixes, and the names without one, of every non-.py file the host suites write (tools/test_fault_mutants.py
# checks they write exactly these); a .py name is a script's carrier.
WRITTEN_SUFFIXES = frozenset({".auth", ".bin", ".csv", ".json", ".lock", ".log", ".paused", ".returned", ".tmp", ".txt",
                              ".1", ".bak", "a-fifo", "elsewhere", "grok", "ledger-fifo", "made-through-the-link",
                              "q1-elsewhere", "q35-release", "ran", "tools"})
# A launch: a literal list whose first element is sys.executable, then these flags only, then "-c" and a literal
# script, or a script path whose final names all end in .py.
LAUNCH_FLAGS = (("-X", "utf8"),)
# The two writes of edited production source into a copy of the host's own hosts/grok made by shutil.copytree in the
# same function (the coordinator on de1295d, item 4 (i)): pinned by their exact text, each with the acts whose edits
# make its content (its content computed from read_text() of the same relative file, in the original tree or in the
# same function's copy; tools/test_fault_mutants.py checks every edit is one of those acts); any other .py write whose
# content is no literal script is an error.
PRODUCTION_COPY_WRITES = {
    '(root / "hosts" / "grok" / "brief_route.py").write_text(text, encoding="utf-8")':
        ("bt742 h2: brief_route.py with an import, a syntax or an attribute error injected", ("bt742/",)),
    'target.write_text(edit(target.read_text(encoding="utf-8")), encoding="utf-8")':
        ("GPTReviewBfd78ba.tree: one file of the copy rewritten by its caller's edit", ("breakages/", "malformed/")),
}
# The writes whose file the code under test chooses at run time, or that come through state the test does not hold,
# pinned by their exact line (the coordinator on de1295d, item 4 (C1)): the kind of file each writes, and why it
# cannot be named. Each is also an accounted act: on a marked act line, in an act block, in a function a marked line
# installs, or on a line marked no-act with its reason. No such write stands in a test function that runs or loads a
# .py file the test writes. Any other unnamed write is an error (tools/test_fault_mutants.py checks the host suites
# have exactly these).
UNNAMED_WRITES = {
    'path.write_text(f"generation {gen}\\n" + text)':
        (1, 'ledger pair', 'write_pair writes the ledger and the auth ledger its caller passes'),
    'with open(self.log, "a", encoding="utf-8") as f:':
        (1, 'mock server request log', "the mock server's log path, bound in its own __init__"),
    '(dst / src.name).write_text(raw if obj is None else json.dumps(obj, indent=2), encoding="utf-8")':
        (1, 'fixture copy', "live_fixtures copies each file of the repo's fixture directory, named by its listing"),
    'os.close(os.open(brief, os.O_WRONLY | os.O_NONBLOCK))':
        (2, 'FIFO release', "opens the brief FIFO for writing, writing nothing, to release a blocked reader"),
    'path.write_bytes(b" " * (BR.BRIEF_MAX_BYTES + 1))':
        (1, 'brief', "a swap helper called as a value from its loop's literal tuple, on the brief dispatch reads"),
    'policy.write_bytes(b" " * (1024 * 1024 + 1))':
        (1, 'policy JSON', "a swap helper called as a value from its loop's tuple, on the policy the child reads"),
    'policy.write_bytes(saved)':
        (1, 'policy JSON', "restores the policy at the path the child's own authorization names"),
    'target.write_bytes(target.read_bytes() + b"cd" * 10)':
        (1, 'ledger', 'the ledger or the auth ledger write_pair returned'),
    'fd = os.open(self.ledger, os.O_WRONLY | os.O_CREAT, 0o600)':
        (1, 'ledger', 'self.ledger, which tests rebind (legacy_copy among others)'),
    'policy.write_text(json.dumps(doc, indent=2))':
        (1, 'policy JSON', 'a supervise replacement edits the policy edited_policy made'),
    'os.rename(f, aside / f.name)':
        (1, 'ledger pair', 'the ledger pair (self.ledger, rebound by tests) moved aside, where dispatch.py runs'),
    'f.write_text(GEN_LINE)':
        (1, 'ledger', 'self.ledger and its auth ledger, rebound by tests'),
    'f.write_text(text)':
        (1, 'ledger pair', 'self.ledger and its auth ledger, rebound by tests'),
    'fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)':
        (1, 'hand-off file', 'a replacement writes the hand-off file at the path dispatch passes it'),
    'briefs["a"].write_text(briefs["a"].read_text(encoding="utf-8") + " ", encoding="utf-8")':
        (1, 'brief', "a's brief, from the caller's two_handoffs"),
    'fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)':
        (3, 'hand-off file', 'a replacement writes the authorization at the path dispatch passes it'),
    'fx = [("fresh directory", lambda d, s: None), ("existing state", lambda d, s: s.write_text("{}")),':
        (1, 'watchdog state', "a fixture's state file, the parameter of a lambda in a fixture table"),
    'cases["a symbolic link at watchdog-state.json.tmp"] = lambda tmp: os.symlink(target, tmp)':
        (1, 'watchdog state', "a fixture's link at the temporary name the code under test passes it"),
    'os.link(self.ledger, self.ledger.with_name(self.ledger.name + ".auth"))':
        (1, 'ledger pair', 'self.ledger, rebound by tests, linked as its own auth ledger'),
    'os.link(state, ledger)':
        (1, 'ledger', 'a ledger name bound twice in its test, linked to the state'),
    'shutil.copytree(src, dst)':
        (1, 'fixture copy', "legacy_copy's destination, named by its caller's fixture"),
    'shutil.move(str(self.ledger.parent), str(self.dir / f"q29b-{n}"))':
        (1, 'fixture copy', "a legacy fixture's directory, moved under a per-case name"),
    'self.ledger.with_name(self.ledger.name + pre).touch(0o600)':
        (1, 'ledger pair', "self.ledger, rebound by tests, its pair's present file"),
    'os.mkfifo(path)':
        (1, 'brief', "a swap helper called as a value from its loop's literal tuple, on the brief dispatch reads"),
    'os.mkfifo(brief)':
        (1, 'brief', "a swap helper called as a value from its loop's tuple, on the brief the child reads"),
    'os.rename(f, f.with_name(f.name + ".old"))':
        (1, 'ledger pair', 'the files its caller passes, moved aside'),
    'f.rename(f.with_name(f.name + ".archive"))':
        (1, 'ledger pair', 'self.ledger and its auth ledger, rebound by tests, moved aside'),
    'shutil.copy2(b_dir / name, auth.parent / name)':
        (1, 'hand-off file', "a replacement copies another hand-off's files into the directory dispatch passes it"),
}


class WrittenNames:
    """The final names a written path can have, through WRITE_NAME_FORMS; a suffix-only form gives "*" + suffix.
    None when the inventory cannot tell. self.used records each form accepted."""

    def __init__(self, tree: ast.AST, parents: dict[int, ast.AST], names: Names, resolver: Resolver, argv=None):
        self.tree, self.parents, self.names, self.resolver, self.argv = tree, parents, names, resolver, argv
        self.used: set[str] = set()
        self.classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}

    def final(self, e: ast.AST | None, depth: int = 0) -> frozenset | None:
        if e is None or depth > 16:
            return None
        values = self.resolver.value(e)
        if values is not None:
            out = {PurePosixPath(v.replace("\\", "/")).name for v in values}
            return None if "" in out else self._use("resolved", frozenset(out))
        if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Div):
            return self._use("/", self.final(e.right, depth + 1))
        if (isinstance(e, ast.Call) and self.names.resolve(e.func) in ("str", "pathlib.Path") and len(e.args) == 1
                and not e.keywords):
            return self._use("str() or Path()", self.final(e.args[0], depth + 1))
        last = e.values[-1] if isinstance(e, ast.JoinedStr) and e.values else (
            e.right if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add) else None)
        if last is not None:
            if isinstance(last, ast.Constant) and isinstance(last.value, str) and "." in last.value:
                suffix = "." + last.value.rpartition(".")[2]
                if "/" not in suffix and "\\" not in suffix and len(suffix) > 1:
                    return self._use("suffix", frozenset({"*" + suffix}))
            return None
        if (isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr == "with_name"
                and len(e.args) == 1 and not e.keywords and self.final(e.func.value, depth + 1) is not None):
            name = e.args[0]  # a literal holding no separator, or a name these rules classify (x.name + ".lock")
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                ok = name.value and "/" not in name.value and "\\" not in name.value
                return self._use("with_name()", frozenset({name.value})) if ok else None
            got = self.final(name, depth + 1)
            return self._use("with_name()", got) if got and all(n.startswith("*") for n in got) else None
        if (isinstance(e, ast.Subscript) and self.argv is not None and self.names.resolve(e.value) == "sys.argv"
                and isinstance(e.slice, ast.Constant) and type(e.slice.value) is int and e.slice.value >= 1):
            return self._use("launch argument", self.argv(e.slice.value))
        if isinstance(e, ast.Name):
            return self._name(e, depth)
        return None

    def full(self, e: ast.AST | None, depth: int = 0) -> frozenset | None:
        """The whole paths e can be, as the resolver reads them, also from a comprehension or a nested scope: str() or
        Path() of one argument, and a module-level name bound once by a top-level assignment or tuple unpacking."""
        values = self.resolver.value(e)
        if values is not None or e is None or depth > 8:
            return values
        if (isinstance(e, ast.Call) and self.names.resolve(e.func) in ("str", "pathlib.Path") and len(e.args) == 1
                and not e.keywords):
            return self.full(e.args[0], depth + 1)
        if isinstance(e, ast.Name):
            bound = self.names.chain_bindings(e, e.id)
            if len(bound) == 1 and self.names.scopes(bound[0])[0] is self.tree:
                target, value = self.parents.get(id(bound[0])), bound[0]
                if isinstance(target, ast.Tuple):
                    value, target = target, self.parents.get(id(target))
                if isinstance(target, ast.Assign) and target in self.tree.body and len(target.targets) == 1:
                    if value is bound[0]:
                        return self.resolver.value(target.value)
                    if isinstance(target.value, ast.Tuple) and len(target.value.elts) == len(value.elts):
                        return self.resolver.value(target.value.elts[value.elts.index(bound[0])])
        return None

    def _use(self, form, out):
        if out is not None:
            self.used.add(form)
        return out

    def _name(self, e: ast.Name, depth: int):
        for scope in self.names.scopes(e):
            bound = self.names.binding_map(scope).get(e.id, [])
            if not bound:
                continue
            if isinstance(scope, ast.ClassDef):
                return None
            if isinstance(scope, ast.Module):  # bound once, by a top-level plain assignment or tuple unpacking:
                if len(bound) != 1:  # its value, from any scope (a comprehension's too), as the resolver reads it
                    return None
                target = self.parents.get(id(bound[0]))
                value = bound[0]
                if isinstance(target, ast.Tuple):
                    value, target = target, self.parents.get(id(target))
                if not (isinstance(target, ast.Assign) and target in scope.body and len(target.targets) == 1
                        and target.targets[0] is value):
                    return None
                if value is bound[0]:
                    return self.final(target.value, depth + 1)
                if (isinstance(target.value, ast.Tuple) and len(target.value.elts) == len(value.elts)
                        and all(isinstance(x, ast.Name) for x in value.elts)):
                    return self.final(target.value.elts[value.elts.index(bound[0])], depth + 1)
                return None
            out = set()
            for b in bound:
                parent = self.parents.get(id(b))
                if isinstance(parent, ast.comprehension):  # a comprehension's target binds in the comprehension only
                    if any(x is e for x in ast.walk(self.parents.get(id(parent)))):
                        return None
                    continue
                got = self._binding(b, scope, bound, depth)
                if got is None:
                    return None
                out |= got
            return self._use("local", frozenset(out))
        return None

    def _binding(self, b: ast.AST, scope: ast.AST, bound: list, depth: int):
        if isinstance(b, ast.arg):
            return self._parameter(b, scope, depth) if len(bound) == 1 else None
        if not isinstance(b, ast.Name):
            return None
        parent = self.parents.get(id(b))
        if isinstance(parent, ast.Assign) and len(parent.targets) == 1 and parent.targets[0] is b:
            return self.final(parent.value, depth + 1)
        if (isinstance(parent, ast.Tuple) and all(isinstance(x, ast.Name) for x in parent.elts)
                and isinstance(self.parents.get(id(parent)), ast.Assign)):
            assign = self.parents[id(parent)]
            if (len(assign.targets) == 1 and assign.targets[0] is parent and isinstance(assign.value, ast.Tuple)
                    and len(assign.value.elts) == len(parent.elts)):
                return self._use("tuple unpacking", self.final(assign.value.elts[parent.elts.index(b)], depth + 1))
            return None
        loop, at = (parent, None) if isinstance(parent, ast.For) else (self.parents.get(id(parent)), parent)
        if not (isinstance(loop, ast.For) and (loop.target is b or at is not None and loop.target is at)
                and isinstance(loop.iter, (ast.Tuple, ast.List))):
            return None
        if any(x is not b and any(x is y for s in loop.body for y in ast.walk(s)) for x in bound):
            return None  # rebound in the loop's body
        if at is not None and not all(isinstance(x, ast.Name) for x in at.elts):
            return None
        out = set()
        for element in loop.iter.elts:
            if at is not None:
                if not (isinstance(element, ast.Tuple) and len(element.elts) == len(at.elts)):
                    return None
                element = element.elts[at.elts.index(b)]
            got = self.final(element, depth + 1)
            if got is None:
                return None
            out |= got
        return self._use("for over a literal tuple", frozenset(out))

    def _plain(self, fn) -> list[str] | None:
        a = fn.args
        if (not all(_keeps_instance(d, self.tree) for d in fn.decorator_list) or a.posonlyargs or a.vararg
                or a.kwonlyargs or a.kwarg or a.defaults):
            return None  # decorated but by unittest's skip decorators (the coordinator, from #187's skipIf tests)
        return [x.arg for x in a.args]

    def _parameter(self, b: ast.arg, fn: ast.AST, depth: int):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or self._plain(fn) is None:
            return None
        params = self._plain(fn)
        outer = self.names.scopes(fn)[0] if self.parents.get(id(fn)) is not None else None
        if isinstance(outer, ast.ClassDef) and params and params[0] == "self" and b.arg != "self":
            calls = self._method_calls(outer, fn.name)
            form, at = "method parameter", params.index(b.arg) - 1
            params = params[1:]
        else:
            return None
        if not calls:
            return None
        out = set()
        for call in calls:
            if (call.keywords or len(call.args) != len(params)
                    or any(isinstance(x, ast.Starred) for x in call.args)):
                return None
            got = self.final(call.args[at], depth + 1)
            if got is None:
                return None
            out |= got
        return self._use(form, frozenset(out))

    def _method_calls(self, cls: ast.ClassDef, method: str) -> list[ast.Call] | None:
        """Every self.<method>(...) in cls and the module's classes deriving from it that do not define method;
        none (refused) if self.<method> stands there as anything but a call's callee, if the method is referred to
        anywhere else in the file in any way (Class.<method>(self, ...), super().<method>, a stored bound method, the
        bare name, a getattr by its name: GPT on 660c1df, F4), or if a class of the family is bound by another
        statement than its class statement (its calls could reach another class)."""
        if any(_bindings(self.tree, n, whole=True) != [c] for n, c in self.classes.items()):
            return []
        family, grew = {cls.name}, True
        while grew:
            grew = False
            for name, c in self.classes.items():
                if name not in family and any(isinstance(x, ast.Name) and x.id in family for x in c.bases) and not any(
                        isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == method for s in c.body):
                    family.add(name)
                    grew = True
        if any(isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == method
               and not all(_keeps_instance(d, self.tree) for d in s.decorator_list) for s in cls.body):
            return []  # a decorated method: its first parameter need not be the instance (GPT on 5a84be7, F4)
        calls = []
        for name in family:
            for n in ast.walk(self.classes[name]):
                if (isinstance(n, ast.Attribute) and n.attr == method and isinstance(n.value, ast.Name)
                        and n.value.id == "self"):
                    call = self.parents.get(id(n))
                    if not (isinstance(call, ast.Call) and call.func is n):
                        return []
                    if _self_method(n.value, lambda x: self.parents.get(id(x))) is None:
                        return []  # a self that is not its method's instance (GPT on 5a84be7, F3, F4)
                    calls.append(call)
        accepted = {id(c.func) for c in calls}
        bases = {id(b) for c in self.classes.values() for b in c.bases}
        for n in ast.walk(self.tree):  # every other way to reach the method, anywhere in the file
            if isinstance(n, ast.Attribute) and n.attr == method and id(n) not in accepted:
                if not self._outside(n.value, family, method):  # T.<method>(self, ...), other = self;
                    return []  # other.<method>, super(), a stored self.<method> ... (GPT on 660c1df, F4; 5a84be7, F3)
            elif isinstance(n, ast.Name) and (n.id == method or n.id in family and id(n) not in bases
                                              and not self._class_read(n, method)):
                return []  # the bare name; a class of the family used (an instance made, the class passed on)
            elif (isinstance(n, ast.Call) and any(isinstance(a, ast.Constant) and a.value == method for a in n.args)
                  and ast.unparse(n.func).split(".")[-1] in ("getattr", "hasattr", "setattr", "delattr",
                                                             "methodcaller", "attrgetter")):
                return []  # reached by its name
        return calls


    def _outside(self, e: ast.AST, family: set, method: str, depth: int = 0) -> bool:
        """e, a receiver of <method>, is proven never an instance of the family: a module (os.write); a class of
        the file outside the family (Broken.write); a name every binding of which is an import, or the value (or
        a with item's target) of a call of something outside the family (open, io.StringIO, Tee()); or self.<x>
        (x not method) whose every store in the file is such a value (self.wfile = Tee()), or which the file never
        stores (set by a library base class), and which no class of the file binds in its body (a def, a property or
        any other descriptor, a class attribute: what self.<x> gives is then unproven: GPT on eeed58f, F6). Anything
        else, self or a name bound to it included, is not."""
        if depth > 8:
            return False
        if isinstance(e, ast.Name):
            if e.id in ("self", "cls") or e.id in family:
                return False
            bound = self.names.chain_bindings(e, e.id)
            return bool(bound) and all(self._value_outside(b, family, method, depth) for b in bound)
        if (isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id == "self"
                and e.attr != method):
            if any(isinstance(c, ast.ClassDef) and e.attr in _class_body_names(c) for c in ast.walk(self.tree)):
                return False  # a def, property, descriptor or class attribute of that name: unproven
            stores = [n for n in ast.walk(self.tree) if isinstance(n, ast.Attribute) and n.attr == e.attr
                      and isinstance(n.ctx, (ast.Store, ast.Del))]
            return all(self._value_outside(s, family, method, depth) for s in stores)
        return False

    def _value_outside(self, b: ast.AST, family: set, method: str, depth: int) -> bool:
        """The value binding b (a binding node of a name, or a stored attribute) gets is proven outside the
        family."""
        if isinstance(b, (ast.Import, ast.ImportFrom)):
            return True
        if isinstance(b, ast.ClassDef):
            return b.name not in family and not any(isinstance(x, ast.Name) and x.id in family for x in b.bases)
        p = self.parents.get(id(b))
        value = None
        if isinstance(p, ast.withitem) and p.optional_vars is b:
            value = p.context_expr
        elif isinstance(p, ast.Assign) and p.targets == [b]:
            value = p.value
        elif isinstance(p, ast.Tuple) and isinstance(self.parents.get(id(p)), ast.Assign) and (
                self.parents[id(p)].targets == [p] and isinstance(self.parents[id(p)].value, ast.Tuple)
                and len(self.parents[id(p)].value.elts) == len(p.elts)):
            value = self.parents[id(p)].value.elts[p.elts.index(b)]
        if isinstance(value, ast.Call):
            f = value.func
            made = self.names.chain_bindings(f, f.id) if isinstance(f, ast.Name) else []
            if len(made) == 1 and isinstance(made[0], ast.ClassDef):  # an instance of a class of the file
                return self._value_outside(made[0], family, method, depth + 1)
            meaning = self.names.resolve(f) or ""
            return meaning == "open" or "." in meaning and meaning.split(".")[0] not in ("self", "cls")
        if value is not None:
            return self._outside(value, family, method, depth + 1)
        return False

    def _class_read(self, n: ast.Name, method: str) -> bool:
        """n, a class's name, used in no way that reaches method: <class>.<another attribute>; vars(<class>);
        setattr(<class>, "<another name>", ...) or setattr(<class>, <name>, None), which can only make an attribute
        None (a call of it fails, never reaches the method with other arguments); or an element of a literal tuple
        that a for loop iterates whose target is used only in vars(<target>)."""
        p = self.parents.get(id(n))
        if isinstance(p, ast.Attribute) and p.value is n and p.attr != method:
            return True
        if (isinstance(p, ast.Call) and isinstance(p.func, ast.Name) and p.func.id == "setattr" and len(p.args) == 3
                and p.args[0] is n and isinstance(p.args[1], ast.Constant) and p.args[1].value != method):
            return True
        if isinstance(p, ast.Call) and isinstance(p.func, ast.Name) and p.func.id == "vars" and p.args == [n]:
            return True
        if (isinstance(p, ast.Call) and isinstance(p.func, ast.Name) and p.func.id == "setattr" and len(p.args) == 3
                and p.args[0] is n and isinstance(p.args[2], ast.Constant) and p.args[2].value is None):
            return True
        loop = self.parents.get(id(p))
        if isinstance(p, ast.Tuple) and isinstance(loop, ast.For) and loop.iter is p and isinstance(loop.target,
                                                                                                    ast.Name):
            uses = [x for x in ast.walk(loop) if isinstance(x, ast.Name) and x.id == loop.target.id
                    and x is not loop.target]
            return all(isinstance(self.parents.get(id(x)), ast.Call) and isinstance(self.parents[id(x)].func, ast.Name)
                       and self.parents[id(x)].func.id == "vars" and self.parents[id(x)].args == [x] for x in uses)
        return False


def an(what: str) -> str:
    return ("an " if what[0] in "aeiou" else "a ") + what


def written_suffix(name: str) -> str:
    """A written name's class: ".py" for a script; else its suffix, or the whole name when it has none."""
    if name.startswith("*"):
        return name[1:]
    suffix = PurePosixPath(name).suffix
    return suffix or name


OPEN_KEYWORDS = ("file", "mode", "buffering", "encoding", "errors", "newline")  # open()'s that leave its file the
# one its name gives, in this process's directory: never opener, closefd or a descriptor's dir_fd (GPT on 7cc1cbf, F4)
CREATING_CALLS = {"os.rename": 1, "os.replace": 1, "os.link": 1, "os.symlink": 1, "os.mkfifo": 0, "os.mknod": 0,
                  "shutil.copy": 1, "shutil.copy2": 1, "shutil.copyfile": 1, "shutil.copytree": 1, "shutil.move": 1}
CREATING_METHODS = {"rename": 0, "replace": 0, "link_to": 0, "symlink_to": None, "hardlink_to": None, "touch": None}
COPIES_INTO = {"shutil.copy", "shutil.copy2", "shutil.move"}  # a directory destination: the source's name in it


def _write_target(call: ast.Call, names: Names):
    """(what, the written path's expression, the content's expression or None) of a write, else None; (what,
    None, None) for an open() whose mode is no literal. A write is also every call that creates or replaces a file
    (GPT on 660c1df, F3): CREATING_CALLS (its destination argument), classified by what the callee resolves to before
    any method is read, and CREATING_METHODS (pathlib's: the destination argument, or the path itself), of which
    .replace with other than one positional argument is str.replace."""
    f = call.func
    meaning = names.resolve(f)
    if meaning in CREATING_CALLS:
        k = CREATING_CALLS[meaning]
        return meaning, (call.args[k] if len(call.args) > k and not isinstance(call.args[k], ast.Starred)
                         and not call.keywords else None), None
    if isinstance(f, ast.Attribute) and f.attr in CREATING_METHODS and not (meaning or "").startswith(("os.",
                                                                                                         "shutil.")):
        k = CREATING_METHODS[f.attr]
        starred = any(isinstance(a, ast.Starred) for a in call.args) or any(x.arg is None for x in call.keywords)
        if starred:
            return "." + f.attr, None, None  # its arguments unread: refused
        if k is None:
            return "." + f.attr, f.value, None
        given = list(call.args) + [x.value for x in call.keywords if x.arg == "target"]
        if len(given) != 1 or any(x.arg != "target" for x in call.keywords):
            return None  # a shape pathlib's <method>(target) cannot bind raises before it writes: str.replace(a, b),
            # datetime.replace(microsecond=0) (GPT on 5a84be7, F2: target= is pathlib's, judged below)
        return "." + f.attr, given[0], None  # its target, given positionally or as target=
    if isinstance(f, ast.Attribute) and f.attr in ("write_text", "write_bytes"):
        return f.attr, f.value, call.args[0] if call.args else None
    meaning = names.resolve(f)
    unpacked = any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords)
    if meaning in ("open", "builtins.open", "io.open", "os.open") and unpacked:  # mode and file unreadable (GPT on
        return ("open" if meaning != "os.open" else "os.open"), None, None  # 660c1df, F1), never a read
    if meaning in ("open", "builtins.open", "io.open") and (len(call.args) > 6 or any(
            k.arg not in OPEN_KEYWORDS for k in call.keywords)):  # an opener, closefd: what it opens is not the
        return "open", None, None  # file its name gives (GPT on 7cc1cbf, F4), read or written: refused
    if meaning == "os.open" and (len(call.args) > 3 or any(k.arg not in ("path", "flags", "mode")
                                                           for k in call.keywords)):  # dir_fd: another directory
        return "os.open", None, None
    if meaning in ("open", "builtins.open", "io.open"):
        mode = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords if k.arg == "mode"), None)
        if mode is None:
            return None
        if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
            return "open", None, None
        return ("open", call.args[0] if call.args else None, None) if set(mode.value) & set("wax+") else None
    if meaning == "os.open":
        flags = call.args[1] if len(call.args) > 1 else None
        if flags is not None and names.resolve(flags) == "os.O_RDONLY":
            return None
        return "os.open", call.args[0] if call.args else None, None
    return None


# Launches (GPT on 660c1df, F2: a list beginning with sys.executable was judged wherever it stood, while another
# executable ran unjudged and a list could change before it ran). A launch is a call of a runner the host suites use
# (PROCESS_RUNNERS), of the code under test's supervisor (a name bound once to <module>.supervise: route.supervise
# runs its first argument), of a launch helper (LAUNCH_HELPERS) or of a module's main that runs what follows "--"
# (MAIN_RUNNERS); any other process-starting call is an error. Its command
# must be built by LAUNCH_FORMS only, from lists that are never changed; every sequence of elements it can be is
# judged: sys.executable (or the code under test's own interpreter, cmd[0] of a command it passes), LAUNCH_FLAGS,
# then "-c" and a literal script or a .py path the inventory names; the code under test's own command, passed on
# unchanged, is its own.
PROCESS_RUNNERS = {"subprocess.run", "subprocess.Popen", "subprocess.call"}
# The keywords a runner call may be given: those the host suites give, and check= (it only raises on a failed exit),
# none of which selects what runs (GPT on 5a84be7, F1: executable= starts another program than the command names,
# shell= runs it through a shell). Any other keyword, executable= and shell= included, is an error.
RUNNER_KEYWORDS = frozenset({"capture_output", "check", "cwd", "encoding", "env", "errors", "stderr", "stdout", "text",
                             "timeout"})
# and exactly one positional argument, the command: Popen's later positional parameters (bufsize, executable, ...)
# can select another program than the command names (GPT on eeed58f, F1), and args= is refused with them
RUNNERS_REFUSED = {"os.system", "os.popen", "os.startfile", "pty.spawn"}
RUNNERS_REFUSED_PREFIXES = ("subprocess.", "os.exec", "os.spawn", "os.posix_spawn", "asyncio.create_subprocess")
RUNNER_VALUES = ("subprocess.check_", "subprocess.getoutput", "subprocess.getstatusoutput", "os.exec", "os.spawn",
                 "os.posix_spawn", "asyncio.create_subprocess")  # with PROCESS_RUNNERS, RUNNERS_REFUSED: no value
SUPERVISOR_ATTRS = {"supervise"}
UNSTARTABLE = {  # a whole command the host suites run to see one that cannot start: no system has the program
    "holdshort-no-such-command-xyz": "test_host_watchdog's missing-executable tests: the watchdog fails closed",
    "synthetic-command": "test_host_watchdog's refusals before any run (their tripwire on subprocess.run)",
}
SUBSTITUTED_RUNNERS = {  # (file, the object and attribute a marked site substitutes): what follows "--" never starts
    ("tools/test_host_watchdog.py", "wd.host_execution", "run"): "host_watchdog starts commands only through it",
}
MAIN_RUNNERS = {  # (file, the module-level name a production module is loaded to): its main runs what follows "--"
    ("tools/test_host_watchdog.py", "wd"): "host_watchdog.main runs every argument after \"--\" as the command",
}
SCRIPT_RUNNERS = {  # (file, a repository script a launch runs): it runs what follows "--", judged at that launch
    ("tools/test_host_watchdog.py", "host_watchdog.py"):
        "host_watchdog.py runs every argument after \"--\" as the supervised command (the coordinator on F2/F3, F12)",
}
LAUNCH_HELPERS = {  # (file, module-level function, its parameter run as a command): why it is one
    ("tools/test_host_watchdog.py", "run_watchdog", "cmd"):
        "host_watchdog.py runs every argument after \"--\" as the supervised command",
}
LAUNCH_FORMS = (
    "literal list",  # [e, ...]: each element a value, or *x of a command form (spliced)
    "name",  # a name bound exactly once, by a plain assignment, read only as part of a launch's command
    "loop row",  # the target of a for over a literal tuple of literal rows, not rebound in its body
    "concatenation",  # a + b
    "conditional",  # a if c else b: either
    "method",  # self.m(...): a method of the test class whose every return is a command, called only as self.m(...)
    "element",  # x[k] or x[k:] of a command form, k a literal integer
    "helper parameter",  # a LAUNCH_HELPERS parameter: each call's argument is judged as a command
    "arguments",  # *x after the script, of no command form: arguments the script reads, never its script
    "forwarded",  # a parameter of a function a marked site installs: the code under test's own value, unchanged
    "launch argument",  # sys.argv[k:] in a script: its launch's elements from k after the script
    "unstartable",  # a whole command of one UNSTARTABLE program name
    "substituted runner",  # a main's command, in a with statement whose marked site substitutes its runner
)


class Unmodeled(Exception):
    """A command the inventory cannot model by LAUNCH_FORMS."""


class Commands:
    """Every launch in a file (or a script) and the element sequences its command can be. An element is ("node",
    expr), ("forwarded",) for the code under test's own values spliced in, ("exe",) for its interpreter (cmd[0] of
    a command it passes), or ("param", name) for a launch helper's own parameter. argv_slice(k), in a script: the
    sequences its launch gives from k after the script (None when unknown)."""

    def __init__(self, tree: ast.AST, parents: dict[int, ast.AST], names: Names, rel: str | None,
                 installed: set[int], argv_slice=None):
        self.tree, self.parents, self.names, self.rel = tree, parents, names, rel
        self.installed, self.argv_slice = installed, argv_slice
        self.used: set[str] = set()
        self.reads: set[int] = set()  # ids of the Name loads a command was built from
        self.bound: dict[int, ast.AST] = {}  # id of a binding a command reads -> the binding
        self.lists: set[int] = set()  # ids of the literal lists commands are built from
        self.launches: list[tuple[ast.Call, ast.AST | None, str]] = []  # (call, its command, what)
        self.errors: list[tuple[int, str]] = []
        self.classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
        helpers = {f: p for (file, f, p) in LAUNCH_HELPERS if file == rel}
        self.helpers = {}  # id of a helper's def -> its run parameter
        for n in tree.body:
            if isinstance(n, ast.FunctionDef) and n.name in helpers and _bindings(tree, n.name) == [n]:
                self.helpers[id(n)] = helpers[n.name]
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            meaning = names.resolve(node.func) or ""
            if meaning in PROCESS_RUNNERS:
                cmd = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
                self.launches.append((node, cmd, meaning))
                if len(node.args) != 1 or isinstance(node.args[0], ast.Starred):
                    self.errors.append((node.lineno, f"{meaning} given {len(node.args)} positional argument(s): the "
                                                     "inventory accepts exactly one, the command (GPT on eeed58f, F1)"))
                odd = sorted(str(k.arg) for k in node.keywords if k.arg not in RUNNER_KEYWORDS)
                if odd:
                    self.errors.append((node.lineno, f"{meaning} given {odd}: the inventory accepts only "
                                                     f"{sorted(RUNNER_KEYWORDS)}, none of which selects what runs "
                                                     "(GPT on 5a84be7, F1)"))
            elif meaning in RUNNERS_REFUSED or meaning.startswith(RUNNERS_REFUSED_PREFIXES):
                self.errors.append((node.lineno, f"{meaning}: a way of starting a process no host suite uses"))
            elif self._supervisor(node.func):
                self.launches.append((node, node.args[0] if node.args else None, "the code under test's supervisor"))
            elif (isinstance(node.func, ast.Attribute) and node.func.attr == "main"
                  and isinstance(node.func.value, ast.Name) and (rel, node.func.value.id) in MAIN_RUNNERS
                  and len(self.names.chain_bindings(node.func.value, node.func.value.id)) == 1
                  and self.names.scopes(self.names.chain_bindings(node.func.value, node.func.value.id)[0])[0] is tree):
                self.launches.append((node, node.args[0] if node.args else None, f"{node.func.value.id}.main --"))
            elif isinstance(node.func, ast.Name) and self._helper(node.func) is not None:
                fn, p = self._helper(node.func)
                args = [a.arg for a in fn.args.args]
                cmd = next((k.value for k in node.keywords if k.arg == p), None)
                if cmd is None and p in args and args.index(p) < len(node.args):
                    cmd = node.args[args.index(p)]
                if not (isinstance(cmd, ast.Constant) and cmd.value is None):
                    self.launches.append((node, cmd, f"{fn.name}'s {p}"))

    def runner_values(self) -> list[tuple[int, str]]:
        """Every reference to a process runner that is not the callee of a call: an alias (runner = subprocess.run),
        an argument, a stored or returned runner. The inventory follows none (GPT on 5a84be7, F1)."""
        out = []
        for node in ast.walk(self.tree):
            if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
                continue
            meaning = self.names.resolve(node) or ""
            if not (meaning in PROCESS_RUNNERS or meaning in RUNNERS_REFUSED or meaning.startswith(RUNNER_VALUES)):
                continue
            parent = self.parents.get(id(node))
            if isinstance(parent, ast.Call) and parent.func is node:
                continue
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue  # a member read through it (subprocess.run.__name__ is no launch), judged as itself
            out.append((node.lineno, f"{meaning} referred to other than by calling it ({ast.unparse(node)[:40]}): "
                                     "the inventory follows no alias of a process runner (GPT on 5a84be7, F1)"))
        return out

    def _supervisor(self, func) -> bool:
        if isinstance(func, ast.Attribute):
            return func.attr in SUPERVISOR_ATTRS
        if not isinstance(func, ast.Name):
            return False
        bound = self.names.chain_bindings(func, func.id)
        stmt = self.parents.get(id(bound[0])) if len(bound) == 1 else None
        if (isinstance(stmt, ast.Tuple) and isinstance(self.parents.get(id(stmt)), ast.Assign)
                and self.parents[id(stmt)].targets == [stmt]):  # orig, pol = route.supervise, ... (#187's h7)
            value, k = self.parents[id(stmt)].value, stmt.elts.index(bound[0])
            return (isinstance(value, ast.Tuple) and len(value.elts) == len(stmt.elts)
                    and isinstance(value.elts[k], ast.Attribute) and value.elts[k].attr in SUPERVISOR_ATTRS)
        return (isinstance(stmt, ast.Assign) and stmt.targets == [bound[0]] and isinstance(stmt.value, ast.Attribute)
                and stmt.value.attr in SUPERVISOR_ATTRS)

    def _helper(self, func: ast.Name):
        bound = self.names.chain_bindings(func, func.id)
        if len(bound) == 1 and id(bound[0]) in self.helpers:
            return bound[0], self.helpers[id(bound[0])]
        return None

    def sequences(self, expr: ast.AST | None, depth: int = 0) -> list[list[tuple]]:
        """Every element sequence expr can be, by LAUNCH_FORMS; raises Unmodeled. A launch's first argument *a, of a
        forwarded parameter, is the code under test's own command passed on."""
        if expr is None or depth > 24:
            raise Unmodeled("no command")
        if isinstance(expr, ast.Starred) and depth == 0:
            got = self.sequences(expr.value, depth + 1)
            if got != [[("forwarded",)]]:
                raise Unmodeled("an unpacked command other than the code under test's own")
            return got
        if isinstance(expr, (ast.List, ast.Tuple)):
            self.lists.add(id(expr))
            out = [[]]
            for e in expr.elts:
                if isinstance(e, ast.Starred):
                    try:
                        parts = self.sequences(e.value, depth + 1)
                    except Unmodeled:
                        parts = [[("args", e)]]  # judged: only after the script
                        self.used.add("arguments")
                    out = [a + b for a in out for b in parts]
                elif isinstance(e, ast.Subscript) and isinstance(e.slice, ast.Constant) and e.slice.value == 0:
                    try:
                        got = self.sequences(e, depth + 1)
                    except Unmodeled:
                        got = None
                    out = [a + (got[0] if got == [[("exe",)]] else [("node", e)]) for a in out]
                else:
                    out = [a + [("node", e)] for a in out]
            return self._use("literal list", out)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            left, right = self.sequences(expr.left, depth + 1), self.sequences(expr.right, depth + 1)
            return self._use("concatenation", [a + b for a in left for b in right])
        if isinstance(expr, ast.IfExp):
            return self._use("conditional", self.sequences(expr.body, depth + 1)
                             + self.sequences(expr.orelse, depth + 1))
        if isinstance(expr, ast.Subscript) and self.names.resolve(expr.value) == "sys.argv":
            k = expr.slice.lower if isinstance(expr.slice, ast.Slice) else None
            if (self.argv_slice is None or not isinstance(expr.slice, ast.Slice) or expr.slice.upper is not None
                    or expr.slice.step is not None or not (isinstance(k, ast.Constant) and type(k.value) is int)
                    or k.value < 1):
                raise Unmodeled("sys.argv other than sys.argv[k:] in a script whose launch is known")
            got = self.argv_slice(k.value)
            if got is None:
                raise Unmodeled("a script's arguments whose launch the inventory cannot read")
            return self._use("launch argument", got)
        if isinstance(expr, ast.Subscript):
            index = expr.slice
            whole = self.sequences(expr.value, depth + 1)
            out = []
            for seq in whole:
                if seq == [("forwarded",)] and isinstance(index, ast.Constant) and index.value == 0:
                    out.append([("exe",)])
                elif seq == [("forwarded",)] and isinstance(index, ast.Slice):
                    out.append([("forwarded",)])
                elif (isinstance(index, ast.Constant) and type(index.value) is int and index.value >= 0
                      and all(x[0] == "node" for x in seq[:index.value + 1]) and index.value < len(seq)):
                    out.append([seq[index.value]])
                elif (isinstance(index, ast.Slice) and index.upper is None and index.step is None
                      and isinstance(index.lower, ast.Constant) and type(index.lower.value) is int
                      and all(x[0] == "node" for x in seq[:index.lower.value])):
                    out.append(seq[index.lower.value:])
                else:
                    raise Unmodeled(f"an element of a command ({ast.unparse(expr)[:40]})")
            return self._use("element", out)
        if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
                and isinstance(expr.func.value, ast.Name) and expr.func.value.id == "self"):
            return self._method(expr, depth)
        if isinstance(expr, ast.Name):
            return self._name(expr, depth)
        raise Unmodeled(f"{ast.unparse(expr)[:40]}")

    def _use(self, form, out):
        self.used.add(form)
        return out

    def _name(self, e: ast.Name, depth: int):
        bound = self.names.chain_bindings(e, e.id)
        if len(bound) != 1:
            raise Unmodeled(f"{e.id}, bound {len(bound)} times")
        out = self._bound_value(e, bound[0], depth)
        self.reads.add(id(e))  # a command read it: every other read or change of it is judged (unchanged())
        self.bound[id(bound[0])] = bound[0]
        return out

    def _bound_value(self, e: ast.Name, b: ast.AST, depth: int):
        if isinstance(b, ast.arg):
            fn = self._function_of(b)
            if id(fn) in self.installed:
                return self._use("forwarded", [[("forwarded",)]])
            if id(fn) in self.helpers:  # its run parameter, or another (the arguments before "--")
                return self._use("helper parameter", [[("param", b.arg)]])
            raise Unmodeled(f"the parameter {b.arg}")
        stmt = self.parents.get(id(b))
        if isinstance(stmt, ast.Assign) and stmt.targets == [b]:
            return self._use("name", self.sequences(stmt.value, depth + 1))
        if isinstance(stmt, ast.Tuple) and isinstance(self.parents.get(id(stmt)), ast.For):
            loop = self.parents[id(stmt)]
            if (loop.target is stmt and isinstance(loop.iter, ast.Tuple)
                    and all(isinstance(r, ast.Tuple) and len(r.elts) == len(stmt.elts) for r in loop.iter.elts)
                    and all(isinstance(x, ast.Name) for x in stmt.elts)):
                k = stmt.elts.index(b)
                out = []
                for row in loop.iter.elts:
                    out += self.sequences(row.elts[k], depth + 1)
                return self._use("loop row", out)
        raise Unmodeled(f"{e.id}, bound otherwise than by one plain assignment or a literal loop's rows")

    def _function_of(self, b: ast.arg):
        p = self.parents.get(id(b))
        while p is not None and not isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            p = self.parents.get(id(p))
        return p

    def _method(self, call: ast.Call, depth: int):
        owner = self.parents.get(id(call))
        while owner is not None and not isinstance(owner, ast.ClassDef):
            owner = self.parents.get(id(owner))
        name = call.func.attr
        found = [s for s in (owner.body if owner else []) if isinstance(s, ast.FunctionDef) and s.name == name]
        if len(found) != 1 or any(isinstance(n, ast.Attribute) and n.attr == name and not (
                isinstance(self.parents.get(id(n)), ast.Call) and self.parents[id(n)].func is n
                and isinstance(n.value, ast.Name) and n.value.id == "self") for n in ast.walk(self.tree)):
            raise Unmodeled(f"self.{name}(): no method of the test class called only as self.{name}(...)")
        returns = [r for r in ast.walk(found[0]) if isinstance(r, ast.Return)]
        if not returns or any(r.value is None for r in returns):
            raise Unmodeled(f"self.{name}() returns no command")
        out = []
        for r in returns:
            out += self.sequences(r.value, depth + 1)
        return self._use("method", out)

    def unchanged(self) -> list[tuple[int, str]]:
        """Every read or change of a name a command was built from but as part of a launch's command: an assignment
        to an item, an augmented assignment, a method call (append, extend, ...), a deletion, any other read."""
        out = []
        for b in self.bound.values():
            if isinstance(b, ast.arg):
                fn = self._function_of(b)
                if any(isinstance(n, ast.Name) and n.id == b.arg and isinstance(n.ctx, (ast.Store, ast.Del))
                       for n in ast.walk(fn)):
                    out.append((b.lineno, f"{b.arg}, a parameter a command is built from, is rebound"))
                continue
            scope = self.names.scopes(b)[0]
            for n in ast.walk(scope):
                if not (isinstance(n, ast.Name) and n.id == b.id) or n is b:
                    continue
                if self.names.chain_bindings(n, n.id) != [b] and not isinstance(n.ctx, (ast.Store, ast.Del)):
                    continue
                if isinstance(n.ctx, ast.Load) and id(n) in self.reads:
                    continue
                out.append((n.lineno, f"{b.id}, a list a command is built from, is changed or read otherwise "
                                      f"({ast.unparse(self.parents.get(id(n), n))[:50]}): the inventory judges a "
                                      "command only from lists never changed"))
        return out


def write_problems(text: str, tree: ast.AST, parents: dict[int, ast.AST], names: Names, resolver: Resolver,
                   judged: set[str], argv=None, seen: dict | None = None, rel: str | None = None,
                   argv_slice=None, launched: dict | None = None, predict: list | None = None
                   ) -> list[tuple[int, str]]:
    """Every write whose file the inventory cannot name, or names with a suffix no host suite writes; every .py write
    whose content is no script the inventory judges (but PRODUCTION_COPY_WRITES); every .open method on anything
    but an opener; every launch outside the accepted form; and, where a .py file is run or loaded, every other
    writer whose destination the inventory cannot name, or that names the file run (the coordinator's direction on
    de1295d, item 4; GPT on de1295d, F3). judged: the code of every script the file's inventory judged. seen, if
    given, collects the forms accepted ("forms"), the suffixes written ("suffixes"), and the UNNAMED_WRITES and
    PRODUCTION_COPY_WRITES lines met ("unnamed", "production"). predict, if given, collects what the inventory
    accepted, for the runtime cross-check (audit_problems): (kind, first line, last line, detail) of each write
    ("write", its final names, or "*" for a pinned one), each launch ("launch", ("c", the script's node), ("py", its
    final names), ("forwarded",) or ("unstartable", the command))."""
    seen = seen if seen is not None else {}
    predict = predict if predict is not None else []
    for key in ("forms", "suffixes", "unnamed", "production", "launch"):
        seen.setdefault(key, set() if key in ("forms", "suffixes", "launch") else [])
    out, wn = [], WrittenNames(tree, parents, names, resolver, argv)
    note = "(the coordinator's direction on de1295d; GPT on de1295d, F3)"
    lines, unnamed, carriers, launches, unnamed_refused = text.split("\n"), [], [], [], []
    marked = _installed(text, tree, names, parents)  # the functions a marked line installs, by binding
    run: dict[int, frozenset] = {}  # scope -> the .py names run or loaded there
    commands = Commands(tree, parents, names, rel, _installed(text, tree, names, parents), argv_slice)
    out += commands.errors + commands.runner_values()
    launched = launched if launched is not None else {}
    launched.setdefault("places", [])

    def judge(seq: list, call: ast.Call, into: list | None = None):
        """Judge one element sequence a launch at call can run (see Commands); its problems go to into (a script's
        arguments, judged after this file's problems are returned), else to this file's."""
        out_ = out if into is None else into
        what = "a launch (GPT on 660c1df, F2)"
        if seq in ([("forwarded",)], [("judged",)]):
            predict.append(("launch", call.lineno, call.end_lineno, seq[0]))
            return  # the code under test's own command, unchanged; or one judged where its script is launched
        if (len(seq) == 1 and seq[0][0] == "node" and isinstance(seq[0][1], ast.Constant)
                and seq[0][1].value in UNSTARTABLE):
            seen["launch"].add("unstartable")
            predict.append(("launch", call.lineno, call.end_lineno, ("unstartable", seq[0][1].value)))
            return
        if not seq or seq[0] != ("exe",) and not (seq[0][0] == "node" and names.resolve(seq[0][1]) == "sys.executable"):
            shown = ast.unparse(seq[0][1])[:40] if seq and seq[0][0] == "node" else "none"
            out_.append((call.lineno, f"{what} of {shown}: the inventory accepts sys.executable, or the code under "
                                     "test's own interpreter, only"))
            return
        k = 1
        for flags in LAUNCH_FLAGS:
            got = tuple(x[1].value if x[0] == "node" and isinstance(x[1], ast.Constant) else None
                        for x in seq[k:k + len(flags)])
            if got == flags:
                k += len(flags)
        first = seq[k] if k < len(seq) else None
        dash_c = first and first[0] == "node" and isinstance(first[1], ast.Constant) and first[1].value == "-c"
        if any(x[0] == "args" for x in seq[:k + (2 if dash_c else 1)]):
            out_.append((call.lineno, f"{what} whose script or flags come from an unpacked value the inventory cannot "
                                     "read"))
            return
        if first and first[0] == "node" and isinstance(first[1], ast.Constant) and first[1].value == "-c":
            script = seq[k + 1] if k + 1 < len(seq) else None
            if not (script and script[0] == "node" and isinstance(script[1], (ast.Constant, ast.JoinedStr, ast.Name))):
                out_.append((call.lineno, f"{what} whose -c script is no literal the inventory reads"))
                return
            launched["places"].append((call, seq, k + 1, None))
            predict.append(("launch", call.lineno, call.end_lineno, ("c", script[1])))
            return  # its script: a carrier, judged
        got = wn.final(first[1]) if first and first[0] == "node" else None
        if not got or any(not n.endswith(".py") for n in got):
            shown = ast.unparse(first[1])[:40] if first and first[0] == "node" else "none"
            out_.append((call.lineno, f"{what} whose script is neither a literal -c script nor a .py path the "
                                     f"inventory names ({shown}) {note}"))
            return
        scope = names.scopes(call)[0]
        run[id(scope)] = run.get(id(scope), frozenset()) | got
        launched["places"].append((call, seq, k, got))
        predict.append(("launch", call.lineno, call.end_lineno, ("py", got)))
        if len(got) == 1 and (rel, next(iter(got))) in SCRIPT_RUNNERS:  # the command it forwards: judged here too
            dash = [i for i, x in enumerate(seq) if i > k and x[0] == "node" and isinstance(x[1], ast.Constant)
                    and x[1].value == "--"]
            if dash and not any(x[0] == "param" for x in seq[dash[0] + 1:dash[0] + 2]):  # a helper's: at each call
                judge(seq[dash[0] + 1:], call, into)
        places = wn.full(first[1])
        if not (places and all(p.startswith(FAKE_ROOT + "/") for p in places)):  # not a repo file: a carrier
            launches.append((call, _test_function(call, names), got))
    launched["judge"] = judge
    for call, cmd, kind in commands.launches:
        try:
            seqs = commands.sequences(cmd)
        except Unmodeled as e:
            out.append((call.lineno, f"a launch ({kind}) whose command the inventory cannot model by LAUNCH_FORMS "
                                     f"({e}) (GPT on 660c1df, F2)"))
            continue
        if kind.endswith(".main --") and _substituted(call, parents, lines, rel):
            seen["launch"].add("substituted runner")
            continue  # its runner substituted by a marked site in the with statement around it: nothing starts
        for seq in seqs:
            if any(x[0] == "param" for x in seq[:1]):
                continue  # a launch helper's own command: judged at each call
            if kind.endswith(".main --"):  # what follows "--" runs; a main given no "--" runs nothing
                dash = [i for i, x in enumerate(seq) if x[0] == "node" and isinstance(x[1], ast.Constant)
                        and x[1].value == "--"]
                if dash:
                    judge(seq[dash[0] + 1:], call)
                continue
            judge(seq, call)
    out += commands.unchanged()
    seen["launch"] |= commands.used
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and names.resolve(node) == "sys.executable":
            parent = parents.get(id(node))
            if not (isinstance(parent, (ast.List, ast.Tuple)) and id(parent) in commands.lists):  # element 0: judged
                out.append((node.lineno, f"sys.executable outside the literal list of a launch's command {note}"))
        elif isinstance(node, ast.Call) and names.resolve(node.func) == "importlib.util.spec_from_file_location":
            places = resolver.value(node.args[1]) if len(node.args) > 1 else None
            if places:
                scope = names.scopes(node)[0]
                run[id(scope)] = run.get(id(scope), frozenset()) | {PurePosixPath(p).name for p in places}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "open" and names.resolve(f) != "os.open":
            opener = f.value
            bound = names.chain_bindings(opener, opener.id) if isinstance(opener, ast.Name) else []
            if not (len(bound) == 1 and isinstance(parents.get(id(bound[0])), ast.Assign)
                    and isinstance(parents[id(bound[0])].value, ast.Call)
                    and names.resolve(parents[id(bound[0])].value.func) == "urllib.request.build_opener"):
                out.append((node.lineno, f"a .open method on {ast.unparse(f.value)[:40]}, which the inventory cannot "
                                         f"tell from a file's: it accepts .open only on a build_opener's opener "
                                         f"{note}"))
            continue
        target = _write_target(node, names)
        if target is None:
            continue
        what, path, content = target
        if path is None:
            out.append((node.lineno, f"{an(what)} whose mode or file the inventory cannot read {note}"))
            continue
        if (ast.get_source_segment(text, node) in PRODUCTION_COPY_WRITES and _host(rel)
                and _copied_tree(node, path, names, parents)):
            seen["production"].append(ast.get_source_segment(text, node))
            predict.append(("write", node.lineno, node.end_lineno, "*"))
            predict.append(("copy-edit", node.lineno, node.end_lineno, None))  # the copy it edits (GPT on eeed58f, F3)
            continue  # edited production source in a copy of the host's own tree (pinned)
        got = wn.final(path)
        if got is not None and what in COPIES_INTO:  # into a directory, it lands under the source's own name: the
            src = node.args[0] if node.args and not isinstance(node.args[0], ast.Starred) else None  # both judged
            source = wn.final(src)  # (GPT on 5a84be7, F2)
            got = None if source is None else got | source
        if got is None:
            line = unnamed_code(lines[node.lineno - 1]) if node.lineno <= len(lines) else ""
            if line in UNNAMED_WRITES and _host(rel) and _accounted(node, lines, names, parents, marked):
                unnamed.append(node)
                seen["unnamed"].append(line)
                predict.append(("write", node.lineno, node.end_lineno, "*"))
                continue
            unnamed_refused.append(node)
            why = ("is not in UNNAMED_WRITES" if line not in UNNAMED_WRITES or not _host(rel) else
                   "is no accounted act (an act or no-act line, an act block, a function a marked line installs)")
            out.append((node.lineno, f"{an(what)} of a file the inventory cannot name ({ast.unparse(path)[:50]}) that "
                                     f"{why} {note}"))
            continue
        for name in got:
            if written_suffix(name) == ".py":
                carriers.append((_test_function(node, names), name))
        seen["suffixes"] |= {written_suffix(n) for n in got} - {".py"}
        unpinned = sorted({written_suffix(n) for n in got} - WRITTEN_SUFFIXES - {".py"})
        if unpinned:
            out.append((node.lineno, f"{an(what)} of {unpinned}, which no host suite writes {note}"))
        accepted = not unpinned
        for name in sorted(got):
            if written_suffix(name) == ".py":
                literal = _literal(content, tree, _salt(text, tree)) if what == "write_text" else None
                if literal is not None and literal[0] in judged:
                    predict.append(("carrier", node.lineno, node.end_lineno, literal[0]))  # what it writes (GPT on
                    continue  # eeed58f, F3: a carrier is bound to the write of its own path, and to that script)
                accepted = False
                out.append((node.lineno, f"{an(what)} of a .py file ({name}) whose content is no script the "
                                         f"inventory judges {note}"))
        if accepted:
            predict.append(("write", node.lineno, node.end_lineno, tuple(sorted(got))))
    reach = _reach(tree, names)
    unnamed = unnamed + unnamed_refused  # pinned or refused, a write the inventory cannot name taints its callers
    launched["reach"], launched["carrier_launches"], launched["unnamed"] = reach, launches, unnamed
    for node, scope, got in launches:  # a carrier run: written by name in the same function, no unnamed write there
        if not all(any(s is scope and n == name for s, n in carriers) for name in got):
            out.append((node.lineno, f"a launch of {sorted(got)}, a .py file not written by name in the same function "
                                     f"{note}"))
        called = reach(scope)  # the function and every function it can call in the file (GPT on 660c1df, F6)
        if any(_enclosing(w, parents) & called for w in unnamed):
            out.append((node.lineno, f"a launch of a written .py file where the test, or a function it calls, holds a "
                                     f"write the inventory cannot name (GPT on 660c1df, F6)"))
    seen["forms"] |= wn.used
    return out


def _host(rel: str | None) -> bool:
    """rel is a host suite, or a script in one: the only files whose lines UNNAMED_WRITES and PRODUCTION_COPY_WRITES
    pin (a pin's text in any other file is no pin: GPT on 660c1df, F6)."""
    return rel is not None and (rel in HOST_SUITES or rel.endswith(" script") and rel[:-7] in HOST_SUITES)


def _enclosing(node: ast.AST, parents: dict[int, ast.AST]) -> set[int]:
    """The ids of the functions and lambdas holding node, and of the module."""
    out, p = set(), parents.get(id(node))
    while p is not None:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.Module)):
            out.add(id(p))
        p = parents.get(id(p))
    return out


def _reach(tree: ast.AST, names: Names):
    """reach(scope): the ids of scope and of every function of the file it can call, transitively: a name bound to a
    def (called or passed on), and <anything>.<m> or a getattr of the string "<m>" (every method of that name in the
    file, whatever the receiver: T.<m>(self), other.<m>, super().<m>: GPT on 5a84be7, F5); a name bound to a class
    of the file (instantiated, called, entered or used as a value): every method of it and of its bases in the file,
    the implicit ones (__init__, __call__, __enter__, __exit__, __iter__ ...) included; a name bound by any other
    statement: what that statement's value refers to (RECORDER = Recorder(), then RECORDER(): GPT on eeed58f, F7).
    A class read as <Class>.<name> reaches only the methods of that name.
    More than Python may call, never less (GPT on 660c1df, F6: a helper's unnamed write counts for every test
    calling it)."""
    defs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    parents = _parents(tree)
    postponed = _postponed(tree)  # from __future__ import annotations: none is evaluated where it stands (F8)
    inert = {id(x) for a in _annotations(tree) if _inert_annotation(a, postponed) for x in ast.walk(a)}
    classes: dict[str, list[ast.ClassDef]] = {}
    for c in ast.walk(tree):
        if isinstance(c, ast.ClassDef):
            classes.setdefault(c.name, []).append(c)

    def class_methods(c: ast.ClassDef, seen: set) -> list:
        if id(c) in seen:
            return []
        seen.add(id(c))
        out = [s for s in c.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for b in c.bases:
            for base in classes.get(b.id, []) if isinstance(b, ast.Name) else []:
                out += class_methods(base, seen)
        return out
    methods: dict[str, list[ast.AST]] = {}
    for c in ast.walk(tree):
        if isinstance(c, ast.ClassDef):
            for s in c.body:
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods.setdefault(s.name, []).append(s)
    ids = {id(d) for d in defs}
    memo: dict[int, frozenset] = {}

    def reach(scope):
        if id(scope) in memo:
            return memo[id(scope)]
        found, todo = {id(scope)}, [scope]
        while todo:
            f = todo.pop()
            for n in ast.walk(f):
                targets = []
                if id(n) in inert:
                    continue
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    for b in names.py_bindings(n, n.id):  # the binding Python uses: a comprehension's target or
                        if id(b) in ids:  # a shadowed outer name is none (the coordinator on #187's merge of f8771df)
                            targets.append(b)
                        elif isinstance(b, ast.ClassDef):  # called, entered or passed: every method may run (as
                            up = parents.get(id(n))  # <Class>.<name>, only the named one: the Attribute's edge)
                            if not (isinstance(up, ast.Attribute) and up.value is n):
                                targets += class_methods(b, set())
                        else:  # a name another statement binds: what its value refers to
                            stmt = parents.get(id(b))
                            while stmt is not None and not isinstance(stmt, ast.stmt):
                                stmt = parents.get(id(stmt))
                            if stmt is not None and id(stmt) not in found and not isinstance(
                                    stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                                found.add(id(stmt))
                                value = getattr(stmt, "value", None) or getattr(stmt, "iter", None)
                                items = [i.context_expr for i in getattr(stmt, "items", [])]
                                todo += [x for x in [value, *items] if x is not None]
                elif isinstance(n, ast.Attribute):
                    targets = methods.get(n.attr, [])
                elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                    targets = methods.get(n.value, [])  # getattr(x, "<m>"), operator.methodcaller("<m>") ...
                for d in targets:
                    if id(d) not in found:
                        found.add(id(d))
                        todo.append(d)
        memo[id(scope)] = frozenset(found)
        return memo[id(scope)]
    return reach


def _annotations(tree: ast.AST) -> list[ast.AST]:
    """Every annotation: of a parameter (any kind), a function's return, an annotated assignment."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.arg) and n.annotation is not None:
            out.append(n.annotation)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.returns is not None:
            out.append(n.returns)
        elif isinstance(n, ast.AnnAssign):
            out.append(n.annotation)
    return out


def _postponed(tree: ast.AST) -> bool:
    """The module holds from __future__ import annotations: its annotations are kept as strings, evaluated only by
    something that reads them (typing.get_type_hints, inspect.get_annotations, __annotations__, annotationlib),
    none of which the inventory accepts (the import allowlist and the dunder rules refuse each: GPT on c53d5cc, F8)."""
    return any(isinstance(n, ast.ImportFrom) and n.module == "__future__" and any(a.name == "annotations"
                                                                                  for a in n.names)
               for n in getattr(tree, "body", []))


def _inert_annotation(a: ast.AST, postponed: bool) -> bool:
    """An annotation no code runs for, so reach does not follow its names (the coordinator on #187's trial merge of
    f8771df): with from __future__ import annotations, any the inventory accepts (ANNOTATION_SYNTAX; no reader of
    them is accepted); evaluated eagerly (where the def or assignment runs: Python 3.10 to 3.13, the interpreters
    this runs on), only a bare name, a constant or a tuple of those: a subscript may call __class_getitem__, an
    attribute a descriptor, X | Y an operator, so they are followed as code (GPT on c53d5cc, F8). Python 3.14
    evaluates annotations lazily (PEP 649), only when read: following them is more than Python may call there,
    never less. Any other annotation (a call, a lambda ...) is refused by the inventory and followed all the same."""
    if not all(type(x).__name__ in ANNOTATION_SYNTAX and (not isinstance(x, ast.BinOp) or isinstance(x.op, ast.BitOr))
               for x in ast.walk(a)):
        return False
    return postponed or all(isinstance(x, (ast.Name, ast.Constant, ast.Tuple, ast.expr_context)) for x in ast.walk(a))


def _forwards(call: ast.Call, fn: ast.FunctionDef, target: str, names: Names, parents: dict[int, ast.AST]) -> bool:
    """call is fn's forwarding to the function it replaces: <real>(<fn's positional parameters, in order>), no
    keyword, <real> a name bound once, by a plain assignment, to target (builtins.__import__ ...), no parameter of fn
    rebound in it (GPT on 660c1df, F7), no parameter's contents changed in place (_changed_in_place: GPT on
    5a84be7, F6), and fn's body exactly a recognized wrapper (_exact_wrapper: GPT on eeed58f, F8)."""
    a = fn.args
    params = [x.arg for x in a.posonlyargs + a.args]
    if a.vararg or a.kwonlyargs or a.kwarg or call.keywords:
        return False
    if [x.id if isinstance(x, ast.Name) else None for x in call.args] != params:
        return False
    if any(isinstance(n, ast.Name) and n.id in params and isinstance(n.ctx, (ast.Store, ast.Del))
           for n in ast.walk(fn)):
        return False
    if _changed_in_place(fn, params, call, names) or not _exact_wrapper(fn, call, names):
        return False
    if not isinstance(call.func, ast.Name):
        return False
    bound = names.chain_bindings(call.func, call.func.id)
    stmt = parents.get(id(bound[0])) if len(bound) == 1 else None
    return isinstance(stmt, ast.Assign) and stmt.targets == [bound[0]] and names.resolve(stmt.value) == target


GUARD_READERS = frozenset({"get"})  # the only methods a guard's test may call: reads


def _exact_wrapper(fn: ast.FunctionDef, forward: ast.Call, names: Names) -> bool:
    """fn's body is exactly: an optional docstring; then guards, each `if <test>: raise <exception>` with no else,
    whose test only reads (names, constants, comparisons, and/or/not, subscripts and attributes read, and calls of
    GUARD_READERS methods or of the readers that cannot change anything: len, isinstance ...); then the one statement
    `return <forward>`. Anything else (an alias of a parameter, a call that may change one, a loop, a second
    statement) is no recognized wrapper, whatever it does (GPT on eeed58f, F8: items = fromlist; items.append(...)).
    q15's no_fcntl_here is the host suites' one: a guard raising ImportError, then the forwarding return."""
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(
            body[0].value.value, str):
        body = body[1:]
    if not body or not (isinstance(body[-1], ast.Return) and body[-1].value is forward):
        return False

    def reads_only(e: ast.AST) -> bool:
        for n in ast.walk(e):
            if isinstance(n, ast.Call):
                f = n.func
                if not ((isinstance(f, ast.Attribute) and f.attr in GUARD_READERS)
                        or (names.resolve(f) or "") in NAMESPACE_READERS | {"isinstance"}):
                    return False
            elif isinstance(n, (ast.NamedExpr, ast.Lambda, ast.Await, ast.Yield, ast.YieldFrom)) or isinstance(
                    getattr(n, "ctx", None), (ast.Store, ast.Del)):
                return False
        return True
    def raised(e: ast.AST | None) -> bool:  # a builtin exception, or one built from read-only arguments
        if isinstance(e, ast.Call):
            if e.keywords or not all(reads_only(a) for a in e.args):
                return False
            e = e.func
        if e is None:
            return True
        meaning = names.resolve(e) or ""
        kind = getattr(builtins, meaning, None)
        return isinstance(kind, type) and issubclass(kind, BaseException)
    for s in body[:-1]:
        if not (isinstance(s, ast.If) and not s.orelse and len(s.body) == 1 and isinstance(s.body[0], ast.Raise)
                and s.body[0].cause is None and reads_only(s.test) and raised(s.body[0].exc)):
            return False
    return True


MUTATING = frozenset({"append", "extend", "insert", "pop", "remove", "clear", "update", "setdefault", "popitem",
                      "sort", "reverse", "add", "discard", "__setitem__", "__delitem__", "__iadd__", "__ior__"})


def _changed_in_place(fn: ast.AST, params: list[str], forward: ast.Call, names: Names) -> bool:
    """A parameter of fn may have its contents changed before it is forwarded (GPT on 5a84be7, F6): a subscript or
    attribute of it stored or deleted (fromlist[0] = ..., p.x = ...), a mutating method called on it
    (fromlist.append(...)), or it passed to any call but the forwarding itself and the readers that cannot change it
    (len, sorted, isinstance ...). Reading it (a comparison, (globals_ or {}).get(...)) changes nothing."""
    def holds(e):
        return any(isinstance(x, ast.Name) and x.id in params for x in ast.walk(e))
    for n in ast.walk(fn):
        if isinstance(n, (ast.Subscript, ast.Attribute)) and isinstance(n.ctx, (ast.Store, ast.Del)) and holds(n.value):
            return True
        if isinstance(n, ast.Call) and n is not forward:
            if isinstance(n.func, ast.Attribute) and n.func.attr in MUTATING and holds(n.func.value):
                return True
            if (names.resolve(n.func) or "") in NAMESPACE_READERS | {"isinstance", "type"}:
                continue
            if any(isinstance(a.value if isinstance(a, ast.Starred) else a, ast.Name) and
                   (a.value if isinstance(a, ast.Starred) else a).id in params
                   for a in n.args + [k.value for k in n.keywords]):
                return True
    return False


def _substituted(call: ast.Call, parents: dict[int, ast.AST], lines: list[str], rel: str | None) -> bool:
    """call stands in a with statement one of whose items is patch.object(<object>, "<attribute>", ...) of a
    SUBSTITUTED_RUNNERS entry of this file, on lines carrying a site marker."""
    p = parents.get(id(call))
    while p is not None:
        if isinstance(p, ast.With) and any(SITE.search(lines[k - 1]) for k in range(p.lineno, p.body[0].lineno)
                                           if 0 < k <= len(lines)):
            for item in p.items:
                c = item.context_expr
                if (isinstance(c, ast.Call) and len(c.args) >= 2 and ast.unparse(c.func).endswith("patch.object")
                        and isinstance(c.args[1], ast.Constant)
                        and (rel, ast.unparse(c.args[0]), c.args[1].value) in SUBSTITUTED_RUNNERS):
                    return True
        p = parents.get(id(p))
    return False


def _installed(text: str, tree: ast.AST, names: Names, parents: dict[int, ast.AST]) -> set[int]:
    """The ids of the functions a marked site installs: a def a name on a marked line is bound to (by its binding,
    never by its spelling), and a lambda in a statement whose lines carry a marker."""
    lines, out = text.split("\n"), set()

    def marked(lo, hi):
        return any(SITE.search(lines[k - 1]) or ACT.search(lines[k - 1]) for k in range(lo, hi + 1)
                   if 0 < k <= len(lines))
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and marked(n.lineno, n.lineno):
            bound = names.chain_bindings(n, n.id)
            if len(bound) == 1 and isinstance(bound[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.add(id(bound[0]))
        elif isinstance(n, ast.Lambda):
            stmt = parents.get(id(n))
            while stmt is not None and not isinstance(stmt, ast.stmt):
                stmt = parents.get(id(stmt))
            if stmt is not None and marked(stmt.lineno, stmt.end_lineno):
                out.add(id(n))
    return out


def unnamed_code(line: str) -> str:
    """A line's code, as UNNAMED_WRITES spells it: before its first two-space comment, stripped."""
    return line.split("  #")[0].strip()


def _test_function(node: ast.AST, names: Names) -> ast.AST:
    """The outermost function holding node (a test method, a helper; nested functions and lambdas are part of it), or
    the module."""
    found = [s for s in names.scopes(node) if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))]
    return found[-1] if found else names.tree


def _accounted(node: ast.AST, lines: list[str], names: Names, parents: dict[int, ast.AST], marked: set[int]) -> bool:
    """node is on a marked act line or a no-act line, in an act block, or in a function a marked line installs."""
    line = lines[node.lineno - 1]
    if ACT.search(line) or NOACT.search(line) or BLOCK.search(line):
        return True
    depth = 0
    for text in reversed(lines[:node.lineno - 1]):  # an act block open at node's line
        if END.search(text):
            depth += 1
        elif BLOCK.search(text):
            if depth == 0:
                return True
            depth -= 1
    return bool(_enclosing(node, parents) & marked)  # in a function a marked line installs, by binding (GPT on
    # 660c1df, F7: a same-named function elsewhere is not it)


def _copied_tree(node: ast.Call, path: ast.AST, names: Names, parents: dict[int, ast.AST]) -> bool:
    """path is <dst> / <file> (directly, or through a name bound once to it) where <dst> is the destination of a
    shutil.copytree in the same function: a copy of the host's own tree, its file rewritten."""
    if isinstance(path, ast.Name):
        bound = names.chain_bindings(path, path.id)
        if len(bound) != 1 or not isinstance(parents.get(id(bound[0])), ast.Assign):
            return False
        path = parents[id(bound[0])].value
    if not (isinstance(path, ast.BinOp) and isinstance(path.op, ast.Div)):
        return False
    scope = names.scopes(node)[0]
    return any(isinstance(n, ast.Call) and names.resolve(n.func) == "shutil.copytree" and len(n.args) == 2
               and ast.unparse(n.args[1]) == ast.unparse(path.left) for n in ast.walk(scope))


def _class_body_names(c: ast.ClassDef) -> set[str]:
    """The names a class body binds directly: its defs, classes and assigned attributes."""
    out = set()
    for s in c.body:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(s.name)
        for t in (s.targets if isinstance(s, ast.Assign) else [s.target] if isinstance(
                s, (ast.AnnAssign, ast.AugAssign)) else []):
            out |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    return out


def _only_self_called(tree: ast.AST, method: ast.FunctionDef, up) -> bool:
    """Every reference to method's name in the file is self.<name>(...) called in a method of method's class or of
    a subclass of it in the file (each self its method's instance, _self_method), or <Class>().<name>(...) on a new
    instance of one of those classes (its name bound once, to it), and no string in the file names it
    (a getattr): its self is then always an instance of that class, never another object an unbound call passes
    (GPT on eeed58f, F6: C.emit(SimpleNamespace(SCRIPT="print(2)")))."""
    name, owner = method.name, up(method)
    family, grew = {owner.name}, True
    classes = [c for c in ast.walk(tree) if isinstance(c, ast.ClassDef)]
    classes_by = {c.name: c for c in classes}
    while grew:
        grew = False
        for c in classes:
            if c.name not in family and any(isinstance(b, ast.Name) and b.id in family for b in c.bases):
                family.add(c.name)
                grew = True
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and n.value == name:
            return False
        if isinstance(n, ast.Name) and n.id == name:
            return False
        if isinstance(n, ast.Attribute) and n.attr == name:
            call = up(n)
            if not (isinstance(call, ast.Call) and call.func is n):
                return False
            v = n.value
            if (isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in family
                    and [b for b in _bindings(tree, v.func.id, whole=True)] == [classes_by[v.func.id]]):
                continue  # <Class>().<name>(...): a new instance of the family, bound to it
            if not (isinstance(v, ast.Name) and v.id == "self"):
                return False
            m = _self_method(v, up)
            if m is None or not isinstance(up(m), ast.ClassDef) or up(m).name not in family:
                return False
    return True


def _self_method(node: ast.Name, up) -> ast.FunctionDef | None:
    """The method whose instance node (a Name self) is, else None: the function holding node that stands directly in
    a class body, undecorated but by unittest's skip decorators (_keeps_instance: a staticmethod's or classmethod's
    first parameter is no instance: GPT on 5a84be7, F4),
    with self its first plain parameter and no other binding of self anywhere in it, nested functions, except and
    with names included (the whole binding index, not only assignments). up: a node's parent."""
    fn = up(node)
    while fn is not None and not (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                                  and isinstance(up(fn), ast.ClassDef)):
        if isinstance(fn, ast.ClassDef):
            return None
        fn = up(fn)
    if fn is None:
        return None
    module = fn
    while up(module) is not None:
        module = up(module)
    a = fn.args
    if (not all(_keeps_instance(d, module) for d in fn.decorator_list) or a.posonlyargs or not a.args
            or a.args[0].arg != "self"):
        return None
    return fn if _bindings(fn, "self", whole=True) == [a.args[0]] else None


UNITTEST_KEEPERS = frozenset({"skip", "skipIf", "skipUnless", "expectedFailure"})  # decorators that return the
# method itself, or one calling it with the same arguments (the coordinator, from #187's skipIf tests)


def _keeps_instance(d: ast.AST, tree: ast.AST) -> bool:
    """d, a decorator, is unittest's skip, skipIf, skipUnless or expectedFailure (called or bare), known by its
    binding: unittest.<it> with unittest bound once, by import unittest; or <it> bound once, by from unittest import
    <it>. Any other decorator (staticmethod, classmethod, functools.wraps ...) is refused."""
    f = d.func if isinstance(d, ast.Call) else d
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.attr in UNITTEST_KEEPERS:
        b = _bindings(tree, f.value.id, whole=True)
        return (len(b) == 1 and isinstance(b[0], ast.Import)
                and any(x.name == "unittest" and (x.asname or x.name) == f.value.id for x in b[0].names))
    if isinstance(f, ast.Name):
        b = _bindings(tree, f.id, whole=True)
        return (len(b) == 1 and isinstance(b[0], ast.ImportFrom) and b[0].module == "unittest" and not b[0].level
                and any(x.name in UNITTEST_KEEPERS and (x.asname or x.name) == f.id for x in b[0].names))
    return False


def _class_attribute(tree: ast.AST, e: ast.Attribute) -> str | None:
    """The str literal self.NAME or Class.NAME holds (the coordinator on de1295d, form (g)): NAME bound exactly once
    in the file, by a plain assignment of a str literal directly in a class body, and nowhere else (no other class,
    no self.NAME or other instance assignment, no setattr or delattr of it, no def or class of that name); read as
    Class.NAME, or as self.NAME in that class or a subclass of it in the file. Else None."""
    if not isinstance(e.value, ast.Name):
        return None
    name, binds = e.attr, []
    classes = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef):
            for s in n.body:
                targets = s.targets if isinstance(s, ast.Assign) else [s.target] if isinstance(
                    s, (ast.AnnAssign, ast.AugAssign)) else []
                if any(isinstance(x, ast.Name) and x.id == name for tgt in targets for x in ast.walk(tgt)):
                    binds.append((n, s))
                elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and s.name == name:
                    binds.append((n, s))
        elif isinstance(n, ast.Attribute) and n.attr == name and isinstance(n.ctx, (ast.Store, ast.Del)):
            binds.append((None, n))
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("setattr", "delattr")
              and len(n.args) >= 2 and isinstance(n.args[1], ast.Constant) and n.args[1].value == name):
            binds.append((None, n))
    if len(binds) != 1 or binds[0][0] is None:
        return None
    cls, s = binds[0]
    if not (isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name)
            and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str)):
        return None
    def bound_once(c: ast.ClassDef) -> bool:  # the class's name has no other binding in the file, in any scope
        return _bindings(tree, c.name, whole=True) == [c]
    if e.value.id != "self":  # Class.NAME: the name the class statement binds, bound nowhere else (GPT on 660c1df,
        return s.value.value if e.value.id == cls.name and bound_once(cls) else None  # F5: a local C shadowed it)
    up = lambda n: getattr(n, "fm_parent", None)  # noqa: E731
    node = _self_method(e.value, up)  # self: its method's instance, the method undecorated and self bound by nothing
    if node is None or not _only_self_called(tree, node, up):  # else in it (GPT on 5a84be7, F4), and the method
        return None  # reached only by self calls in its class family (GPT on eeed58f, F6)
    node = node.fm_parent
    seen = set()
    while node is not None and node.name not in seen:  # the method's class, or one of its bases in the file, each
        if not bound_once(node):  # bound by its class statement only (self's MRO, as the file defines it)
            return None
        if node.name == cls.name:
            return s.value.value
        seen.add(node.name)
        node = next((classes[b.id] for b in node.bases if isinstance(b, ast.Name) and b.id in classes), None)
    return None


# Unpacked call arguments (GPT on 660c1df, F1: open(*[...]) and open(..., **{...}) were read as reads). A * or **
# argument in any call is an error but in the exact calls the host suites make, pinned by their file (a script's:
# "<file> script"), the enclosing functions and classes, and the call's text, with their count in that file and the
# reason; and in a call that opens, writes, copies, renames, links or runs anything it is an error even pinned
# (UNPACKING_REFUSED). tools/test_fault_mutants.py checks the host suites make exactly these.
_FORWARD = "a wrapper passing its own *a and **k (its parameters, never rebound) on to the callable it wraps"
_MERGE = "a dict merged with a literal mapping"
_ROW = "the elements of a literal table row or a literal tuple"
STARRED_CALLS: dict[tuple[str, str, str], tuple[int, str]] = {
    ('tools/test_grok_host.py',
     'BreakTest46fa979.tes'
     't_b2_removing_lock_files_while_a_reservation_is_held_does_not_allow_a_second.scan',
     'real_scan(path, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'BreakTest742.test_k5b_the_loader_reads_at_most_its_bound_plus_one_byte.understated',
     'real_stat(self_, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'BreakTest993.test_k5_the_brief_loader_reads_no_more_than_its_bound_after_a_stale_stat.stale',
     'real_stat(self_, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'Dispatch.test_d12_a_different_profile_at_the_real_time_is_refused',
     "dict(cheap, id='mock-grok-FAKE-b', model='mock-grok-FAKE-b', **{'expires': (now +"
     " timedelta(days=20)).date().isoformat(), 'qualified-identity':"
     " dict(cheap['qualified-identity'], **{'host-profile-id': 'mock-grok-FAKE-b', 'model-id':"
     " 'mock-grok-FAKE-b'})})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'Dispatch.test_d12_a_different_profile_at_the_real_time_is_refused',
     "dict(cheap['qualified-identity'], **{'host-profile-id': 'mock-grok-FAKE-b', 'model-id':"
     " 'mock-grok-FAKE-b'})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'Dispatch.test_d13_a_duplicate_profile_id_policy_decides_and_sends_nothing',
     "dict(good, model='UNQUALIFIED-FAKE', **{'qualified-for': []})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'Dispatch.test_d3_every_blocked_brief_sends_nothing_and_starts_nothing',
     "dict(good, **{'task-id': b.get('taskId')})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'Dispatch.test_d4_tampering_and_substitution_are_refused',
     "dict(good, **{'all-in-bound-usd': 0.0})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'Dispatch.test_d4_tampering_and_substitution_are_refused',
     "dict(pol['allowances'], **{'cash-remaining-usd': 5.0})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'GPTReview6067c87.test_p1_partialmethod_backed_helpers_are_judged_by_their_function',
     'D._accepts(*args)'): (2, _ROW),
    ('tools/test_grok_host.py',
     'GPTReview7da420c.scripted_parent.load.<lambda>',
     'sup([cmd[0], str(recorder), str(exits), cmd[0], str(script), str(DISPATCH), mode, *cmd[2:]],'
     ' *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview7da420c.tes'
     't_q10_a_ledger_pair_binds_reservation_issuance_and_consumption_by_its_generation',
     "aside(*((A,) if which == 'auth ledger' else (L, A)))"): (1, _ROW),
    ('tools/test_grok_host.py',
     'GPTReview7da420c.test_q20_the_state_dir_probe_is_removed_whatever_its_close_raises.opener',
     'real_open(path, flags, mode, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview7da420c.tes'
     't_q24_a_refusal_before_the_send_closes_its_handoff_and_the_repair_sends_once.load.supervise',
     'sup(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview7da420c.test_q29c_two_first_reservations_on_a_new_pair_both_reserve.opening',
     'real_open(path, flags, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview7da420c.test_q29e_an_interrupted_unlock_still_closes_every_descriptor.opening',
     'real_open(path, flags, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview7da420c.tes'
     't_q56_a_committed_outcome_is_reported_with_the_ledgers_own_admission_verdict.read_pair',
     'real_read(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview8734a32.test_c2_a_dispatch_reserved_at_the_capacity_bound_completes.reserve',
     'real_reserve(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview8734a32.test_s1_async_or_generator_at_any_nested_call_layer_is_not_synchronous.wa',
     'a(*args, **kw)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview8734a32.test_s1_async_or_generator_at_any_nested_call_layer_is_not_synchronous.wg',
     'g(*args, **kw)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReview8734a32.test_s1_async_or_generator_at_any_nested_call_layer_is_not_synchronous.ws',
     'sync(*args, **kw)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReviewBde1039.tes'
     't_v1_a_class_or_an_async_call_at_any_layer_is_not_a_helper_function.<lambda>',
     'Helper(*a)'): (2, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReviewBde1039.tes'
     't_v1_a_class_or_an_async_call_at_any_layer_is_not_a_helper_function.SyncPartial.__call__',
     'super().__call__(*args, **kwargs)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReviewBfd78ba.tes'
     't_g2a_a_brief_replac'
     'ed_by_a_fifo_after_the_check_is_refused_without_blocking.checked_before_the_swap',
     'real_stat(regular if self_ == fifo else self_, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GPTReviewEb817e9.tes'
     't_w1_a_layer_reached_twice_is_not_a_cycle_and_a_class_is_not_a_helper.<lambda>',
     'sync(*args)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'GptRound1Routing.test_g2_gate5_without_economics_or_a_priced_lead_cannot_compare',
     "dict(p.get('economics') or {}, **{'delegate-overhead-usd': 0.001})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'OwnerDecisions46fa97'
     '9.test_o8_a_ledger_renamed_while_locked_is_still_the_one_scanned_and_appended_to.scan',
     'real_scan(path, *a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'Routing.test_r15_a_duplicate_profile_id_blocks_at_gate1',
     "dict(good, model='UNQUALIFIED-FAKE', **{'qualified-for': []})"): (1, _MERGE),
    ('tools/test_grok_host.py',
     'observed.run',
     'fn(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py script',
     '_wrapped_supervise2',
     '_async_supervise2(*args, **kwargs)'): (1, _FORWARD),
    ('tools/test_grok_host.py script',
     'consume',
     'real(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py script',
     'consume',
     'real_consume(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py script',
     'observed.run',
     'fn(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py script',
     'patched.supervise',
     'sup(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py script',
     'record',
     'real(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py script',
     'supervise',
     '_async_supervise(*args, **kwargs)'): (1, _FORWARD),
    ('tools/test_host_watchdog.py',
     'SupervisorPreflight.test_a_state_named_like_a_default_report_is_refused',
     "run_watchdog(a, 'a', '--timeout', '5', '--allowance', '0', *extra, cmd=fail)"): (1, _ROW),
    ('tools/test_host_watchdog.py',
     'SupervisorPreflight.test_distinct_states_never_share_a_default_report',
     "run_watchdog(s, 't', '--timeout', '5', '--allowance', '0', *extra, cmd=fail)"): (1, _ROW),
    ('tools/test_host_watchdog.py',
     'SupervisorPreflight.'
     'test_state_write_problem_refuses_a_rename_the_sticky_bit_forbids.faked.call',
     'real(p, *a, **k)'): (1, _FORWARD),
    ('tools/test_host_watchdog.py',
     'SupervisorPreflight.test_the_default_report_of_a_long_state_name_is_published',
     "run_watchdog(s, 't', '--timeout', '5', '--allowance', '0', *extra, cmd=fail)"): (1, _ROW),
    ('tools/test_host_watchdog.py',
     'Watchdog.test_a_usage_error_is_invalid_configuration_exit_3',
     "run_watchdog(root / 'state.json', 'usage', *extra, cmd=ran)"): (1, _ROW),
    ('tools/test_host_watchdog.py',
     'Watchdog.test_terminal_timeout_and_gate_survive_restart',
     'run_watchdog(state, name, *flags, cmd=command)'): (1, _ROW),
    ('tools/test_host_watchdog.py',
     'observed.run',
     'fn(*a, **k)'): (1, _FORWARD),
    # #187's real-mode work
    ('tools/test_grok_host.py',
     'IncompleteMock.dispatch',
     'super().dispatch(*a, **k)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'BreakTest3d215f8.test_h7_after_two_child_refusals_the_next_decision_is_refused_unused_not_burned.wrapped',
     'orig(cmd, task_id, state, timeout, **kw)'): (1, _FORWARD),
    ('tools/test_grok_host.py',
     'BreakTest3d215f8.test_gpt15_n5_a_length_cut_mock_reply_needs_a_message_and_the_mock_marker',
     "self.serve('length', **kw)"): (1, _ROW),
}
UNPACKING_REFUSED = {"open", "builtins.open", "io.open", "os.open", "os.fdopen", "os.rename", "os.replace", "os.link",
                     "os.symlink", "os.system", "os.popen", "os.truncate", "os.remove", "os.unlink"}
UNPACKING_REFUSED_PREFIXES = ("subprocess.", "os.exec", "os.spawn", "os.posix_spawn", "shutil.")
UNPACKING_REFUSED_METHODS = {"write_text", "write_bytes", "touch", "rename", "replace", "symlink_to", "hardlink_to",
                             "link_to", "open"}


def _qualname(node: ast.AST, parents: dict[int, ast.AST]) -> str:
    """The functions and classes enclosing node, outermost first, joined by "." (a lambda is <lambda>), or <module>."""
    chain, p = [], parents.get(id(node))
    while p is not None:
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            chain.append(p.name)
        elif isinstance(p, ast.Lambda):
            chain.append("<lambda>")
        p = parents.get(id(p))
    return ".".join(reversed(chain)) or "<module>"


def unpacking_calls(tree: ast.AST, parents: dict[int, ast.AST], names: Names, where: str | None):
    """([(key, line)] of the calls with a * or ** argument, [(line, error)] for those that may never unpack)."""
    calls, errors = [], []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and (any(isinstance(a, ast.Starred) for a in node.args)
                                                or any(k.arg is None for k in node.keywords))):
            continue
        meaning = names.resolve(node.func) or ""
        if (meaning in UNPACKING_REFUSED or meaning.startswith(UNPACKING_REFUSED_PREFIXES)
                or isinstance(node.func, ast.Attribute) and node.func.attr in UNPACKING_REFUSED_METHODS):
            errors.append((node.lineno, f"a call that opens, writes, copies, renames, links or runs with an unpacked "
                                        f"argument ({ast.unparse(node)[:60]}): the inventory reads only its explicit "
                                        "arguments (GPT on 660c1df, F1)"))
            continue
        calls.append(((where, _qualname(node, parents), ast.unparse(node)), node.lineno))
    return calls, errors


def unpacking_problems(calls: list, where: str | None) -> list[tuple[int, str]]:
    """Every unpacking call (from unpacking_calls, of a file and all its scripts) not pinned in STARRED_CALLS, and
    every pin of where whose count the file does not make exactly."""
    out, count, first = [], {}, {}
    for key, line in calls:
        count[key] = count.get(key, 0) + 1
        first.setdefault(key, line)
    for key, n in sorted(count.items(), key=lambda kv: first[kv[0]]):
        if key not in STARRED_CALLS:
            out.append((first[key], f"a call with an unpacked argument ({key[2][:60]}) the host suites do not make: "
                                    "the inventory reads only explicit arguments (GPT on 660c1df, F1)"))
        elif STARRED_CALLS[key][0] != n:
            out.append((first[key], f"{key[2][:60]} is made {n} time(s); STARRED_CALLS pins {STARRED_CALLS[key][0]}"))
    wheres = {where, f"{where} script"} if where else set()
    for key, (n, _) in STARRED_CALLS.items():
        if key[0] in wheres and key not in count:
            out.append((1, f"STARRED_CALLS pins {key[2][:60]} in {key[1]}, which this file no longer makes"))
    return out


def loop_problems(text: str, tree: ast.AST) -> list[tuple[int, str]]:
    """An act line (an act or act-block mark, or a site's act) inside a for or while loop of a test method with no
    subTest row (a with self.subTest(...) inside the loop) around it: every iteration would be one case, the trace
    one set of acts, so no row could be told from another (GPT on eeed58f, F9: a fault table uses subTest rows)."""
    lines = text.split("\n")
    marked = {n for n, line in enumerate(lines, 1) if MARK_IDS.search(line)}
    parents = _parents(tree)
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    out = []
    for fn in ast.walk(tree):
        if not (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test")):
            continue
        for loop in ast.walk(fn):
            if not isinstance(loop, (ast.For, ast.AsyncFor, ast.While)):
                continue
            p = parents.get(id(loop))
            while p is not None and not isinstance(p, funcs):
                p = parents.get(id(p))
            if p is not fn:  # a helper's loop: it runs inside whichever row calls the helper
                continue
            helpers = [(d.lineno, d.end_lineno) for d in ast.walk(loop) if isinstance(d, funcs)]
            marked_here = {n for n in marked if not any(lo <= n <= hi for lo, hi in helpers)}
            rows = [w for w in ast.walk(loop) if isinstance(w, (ast.With, ast.AsyncWith)) and any(
                isinstance(i.context_expr, ast.Call) and isinstance(i.context_expr.func, ast.Attribute)
                and i.context_expr.func.attr == "subTest" for i in w.items)]
            first = loop.body[0].lineno
            for n in sorted(marked_here):
                if first <= n <= loop.end_lineno and not any(w.lineno <= n <= w.end_lineno for w in rows):
                    out.append((n, "an act in a loop with no subTest row around it: its iterations are one case, "
                                   "no row told from another (GPT on eeed58f, F9)"))
    return sorted(set(out))


def control_sites(text: str, tree: ast.AST, rel: str | None = None, used: set | None = None,
                  written: dict | None = None, predicted: dict | None = None
                  ) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """([(line, what)], [(line, error)]): every place a test takes control (site_nodes, in the file and in each
    script it runs, each with its own imports) and every handler class a test defines; and what cannot be followed.
    rel, the file's path in the tree, is its __file__ to the resolver; a script's placeholders are resolved in the
    file (an f-string field with !r is the string it gives; any other is unresolvable). used, if given, collects
    the forms the resolvers accepted (ACCEPTED_FORMS); written, what write_problems saw (its seen); predicted, what
    the runtime cross-check reads (see predictions())."""
    sites, errors = [], []
    predicted = predicted if predicted is not None else {}
    lines_p, templates = predicted.setdefault("lines", []), predicted.setdefault("templates", [])
    names, parents = Names(tree), _parents(tree)
    outer = Resolver(tree, parents, names, file=f"{FAKE_ROOT}/{rel}" if rel else None)
    found, errs = site_nodes(tree, names, _methods(tree), parents, outer)
    sites += [(n, what) for _, n, what, _ in found]
    errors += errs
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any("RequestHandler" in ast.unparse(b) for b in node.bases):
            sites.append((node.lineno, "handler " + node.name))
    errors += script_problems(text, tree)
    errors += loop_problems(text, tree)
    unpacked, errs = unpacking_calls(tree, parents, names, rel)
    errors += errs
    judged = {code for _, _, code, _ in scripts(text, tree)}
    launched, outer_predict = {}, []
    errors += write_problems(text, tree, parents, names, outer, judged, seen=written, rel=rel, launched=launched,
                             predict=outer_predict)
    outer_names = WrittenNames(tree, parents, names, outer)
    template_of = {}

    def places_of(stree):
        """Where the file launches this script: [(call, sequence, the script's index)] (see write_problems)."""
        carrier = getattr(stree, "fm_carrier", None)
        out = [(call, seq, i) for call, seq, i, got in launched.get("places", [])
               if got is None and seq[i][0] == "node" and seq[i][1] is carrier]
        if out:
            return out
        writes = [getattr(carrier, "fm_parent", None)] if carrier is not None else []
        node = getattr(stree, "fm_node", None)  # a class attribute's literal (form (g)): every write of it
        if carrier is None and isinstance(node, ast.Constant) and isinstance(node.value, str):
            writes = [w for w in ast.walk(tree) if isinstance(w, ast.Call) and isinstance(w.func, ast.Attribute)
                      and w.func.attr == "write_text" and w.args and isinstance(w.args[0], ast.Attribute)
                      and _class_attribute(tree, w.args[0]) == node.value]
        written = set()
        for write in writes:  # the content written to a .py file: run under its name
            if isinstance(write, ast.Call) and isinstance(write.func, ast.Attribute):
                written |= outer_names.final(write.func.value) or set()
        return [(call, seq, i) for call, seq, i, got in launched.get("places", []) if got and got & written]
    for first, _, code, stree in scripts(text, tree):
        inner_scripts, inner_problems = _scripts(code, stree)
        if inner_scripts or inner_problems:  # no host suite's script carries one (GPT on de1295d, F2)
            errors.append((first, "script: a script that carries another script (a -c argument, a .py file's content "
                                  "or a scripted literal): the inventory accepts none (the coordinator's direction "
                                  "on de1295d; GPT on de1295d, F2)"))
        held = {k: outer.texts(v.value) if v.conversion == 114 and v.format_spec is None else None
                for k, v in enumerate(stree.fm_placeholders)}
        for k, v in enumerate(stree.fm_placeholders):  # (GPT on 76088b5, F7; where it stands: _scripts)
            if held[k] is None:
                errors.append((first, f"script: an f-string field {{{ast.unparse(v.value)[:40]}}} the inventory cannot "
                                      "read: it accepts only a !r field it resolves to literal strings, standing as a "
                                      "literal of its own"))
        snames, sparents = Names(stree), _parents(stree)
        template_of[id(getattr(stree, "fm_carrier", None))] = len(templates)
        templates.append({"first": first, "code": code, "coarse": stree.fm_coarse, "sentinels": stree.fm_sentinels,
                          "held": [sorted(v) if v is not None else None for v in held.values()]})
        inner = Resolver(stree, sparents, snames, placeholders=held,
                         sentinels={s: k for k, s in enumerate(stree.fm_sentinels)})
        lines_p += [("import", first + lo - 1, first + hi - 1, d)
                    for lo, hi, d in _import_lines(stree, snames, inner)]
        found, errs = site_nodes(stree, snames, _methods(stree), sparents, inner)
        calls, unpack_errs = unpacking_calls(stree, sparents, snames, f"{rel} script" if rel else None)
        unpacked += [(key, first + line - 1) for key, line in calls]
        errs = errs + unpack_errs
        places = places_of(stree)

        def argv(k, places=places):  # sys.argv[k] in this script: element k after the script, in every launch of it
            out = set()
            for _, seq, i in places:
                if i + k >= len(seq) or seq[i + k][0] != "node":
                    return None
                got = outer_names.final(seq[i + k][1])
                if got is None:
                    return None
                out |= got
            return frozenset(out) if places else None

        def argv_slice(k, places=places):  # sys.argv[k:] run by this script: judged where the file launches it
            if not places:
                return None
            for call, seq, i in places:
                launched["judge"](seq[i + k:], call, errors)
            return [[("judged",)]]
        inner_launched, inner_predict = {}, []
        errs = errs + write_problems(code, stree, sparents, snames, inner, judged, argv=argv, seen=written,
                                     rel=f"{rel} script" if rel else None, argv_slice=argv_slice,
                                     launched=inner_launched, predict=inner_predict)
        lines_p += [(kind, first + lo - 1, first + hi - 1, detail) for kind, lo, hi, detail in inner_predict]
        if inner_launched.get("unnamed"):  # a script writing a file the inventory cannot name: no test reaching its
            for node, scope, got in launched.get("carrier_launches", []):  # launch may launch a written carrier
                called = launched["reach"](scope)  # (GPT on 660c1df, F6)
                if any(_enclosing(call, parents) & called for call, _, _ in places):
                    errors.append((node.lineno, f"a launch of {sorted(got)}, a written .py file, where the test also "
                                                f"runs a script (line {first}) holding a write the inventory cannot "
                                                "name (GPT on 660c1df, F6)"))
        if used is not None:
            used |= inner.used
        if stree.fm_coarse:
            errors += [(first, "script: a control site in a script whose lines are not the file's (escaped line "
                               f"breaks, or pieces): its marker has no line ({what})") for _, n, what, _ in found]
        else:
            sites += [(first + n - 1, "script " + what) for _, n, what, _ in found]
        errors += [(first + n - 1 if n else first, "script: " + e) for n, e in errs]
    errors += unpacking_problems(unpacked, rel)
    lines_p += [("import", lo, hi, d) for lo, hi, d in _import_lines(tree, names, outer)]
    wrong = {n for n, _ in errors}  # an import the inventory refuses is no prediction
    lines_p[:] = [p for p in lines_p if p[0] != "import" or not any(p[1] <= n <= p[2] for n in wrong)]
    for kind, lo, hi, detail in outer_predict:  # a -c script's launch: by the template its script is
        if detail and detail[0] == "c":
            detail = ("c", template_of.get(id(detail[1])))
        lines_p.append((kind, lo, hi, detail))
    if used is not None:
        used |= outer.used
    return sorted(set(sites)), sorted(set(errors))


def _import_lines(tree: ast.AST, names: Names, resolver: Resolver) -> list[tuple[int, int, object]]:
    """Where a file may import, and what: (first line, last line, the module names, "file" or "stdlib"). An import
    statement imports its modules (and, from a package, each name as a submodule); an importer call the names it
    resolves to (none when it cannot: then only the standard library); a file loader, a module made from a spec and
    a loader's exec_module, "file" (a repository file the inventory judged as a location, or a judged script); a
    patch, the prefixes of its string target."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.append((node.lineno, node.end_lineno, frozenset(a.name for a in node.names)))
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            out.append((node.lineno, node.end_lineno,
                        frozenset([base] + [f"{base}.{a.name}" for a in node.names if a.name != "*"])))
        elif isinstance(node, ast.Call):
            meaning = names.resolve(node.func) or ""
            if meaning in IMPORTERS:
                got, _ = _import_target(node, meaning, resolver)
                out.append((node.lineno, node.end_lineno, got or "stdlib"))
            elif (meaning in FILE_LOADERS or meaning == "importlib.util.module_from_spec"
                  or isinstance(node.func, ast.Attribute) and node.func.attr == "exec_module"):
                out.append((node.lineno, node.end_lineno, "file"))
            elif meaning in PATCH_API:
                target = node.args[0] if node.args else None
                texts = resolver.strings(target) if meaning != "unittest.mock.patch.object" else None
                out.append((node.lineno, node.end_lineno,
                            frozenset(n.rsplit(".", 1)[0] for n in texts) if texts else "stdlib"))
    return out


def predictions(rel: str, root: Path | None = None) -> dict:
    """What the inventory accepts in one host suite, for the runtime cross-check: {"lines": [(kind, first line, last
    line, detail)] (kind "replacement": a function a control site puts in place), "templates": [every script it
    judges: its first line, code, placeholders' sentinels and values, and whether its lines are the file's]}:
    control_sites' own reading, the same that the inventory judges."""
    text = ((root or ROOT) / rel).read_text(encoding="utf-8")
    out: dict = {}
    tree = ast.parse(text)
    control_sites(text, tree, rel, predicted=out)
    out["lines"] += [("replacement", lo, hi, None) for lo, hi in _replacement_spans(text, tree)]
    return out


def _replacement_spans(text: str, tree: ast.AST) -> list[tuple[int, int]]:
    """The lines of every function a control site puts in place of a real target (replacements()), in the file and
    in its scripts: where the code under test runs a test's function."""
    names, methods, parents = Names(tree), _methods(tree), _parents(tree)
    out = []
    for outer in ast.walk(tree):
        if isinstance(outer, ast.FunctionDef):
            out += [(fn.lineno, fn.end_lineno) for fn in replacements(outer, names, methods, parents)]
    for first, _, code, stree in scripts(text, tree):
        if not stree.fm_coarse:
            out += [(first + fn.lineno - 1, first + fn.end_lineno - 1)
                    for fn in replacements(stree, Names(stree), _methods(stree), _parents(stree))]
    return sorted(set(out))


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


def replacements(scope: ast.AST, names: Names, methods: set[int], parents: dict[int, ast.AST]) -> list[ast.AST]:
    """The functions and lambdas a control site in scope puts in place of the real target (any argument of a patch
    call but its target, side_effect and return_value included; a rebinding's value; an assigned value), and every
    local function they call by name, transitively."""
    defs: dict[str, list[ast.FunctionDef]] = {}
    for node in ast.walk(scope):
        if isinstance(node, ast.FunctionDef) and node is not scope:
            defs.setdefault(node.name, []).append(node)
    found, todo = [], []
    sites, _ = site_nodes(scope, names, methods, parents)
    for expr in (e for _, _, _, exprs in sites for e in exprs):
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
    names, methods, parents = Names(tree), _methods(tree), _parents(tree)
    for outer in ast.walk(tree):
        if isinstance(outer, ast.FunctionDef):
            scan(replacements(outer, names, methods, parents))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any("RequestHandler" in ast.unparse(b) for b in node.bases):
            scan([m for m in node.body if isinstance(m, ast.FunctionDef)])
    for first, _, code, stree in scripts(text, tree):
        scan(replacements(stree, Names(stree), _methods(stree), _parents(stree)), first - 1)
    return found


def _inventory_file(rel: str) -> tuple[list[Act], list[str]]:
    """(acts, problems) of one test file: its reading, decoding, parsing, markers, scripts, control sites and
    candidates."""
    problems = []
    text = (ROOT / rel).read_text(encoding="utf-8")
    tree = ast.parse(text)
    compile(text, rel, "exec", dont_inherit=True)  # compiled, never run: "return" outside a function and the like
    lines = text.split("\n")  # are a problem at their line (GPT on 76088b5, F8)
    found = parse_markers(text, rel)
    ids = [a.id for a in found]
    problems += [f"{rel}: duplicate id {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    heads = statement_heads(tree)
    script_list = scripts(text, tree)
    in_string = {n for node in ast.walk(tree) if isinstance(node, (ast.Constant, ast.JoinedStr))
                 and node.end_lineno > node.lineno for n in range(node.lineno + 1, node.end_lineno + 1)}
    allowed = {n for lo, hi in heads.values() for n in range(lo, hi + 1)} - in_string
    for first, _, code, stree in script_list:
        if stree.fm_coarse:
            continue  # its lines are not the file's: no marker can be on them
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
    sites, errors = control_sites(text, tree, rel)
    problems += [f"{rel}:{n}: {e}" for n, e in errors]
    for n, what in sites:
        head = heads.get(n, (n, n))
        text_span = " ".join(lines[k - 1] for k in range(head[0], head[1] + 1))
        if not re.search(r"site \S+ (" + "|".join(SITE_CLASSES) + ")", text_span):
            problems.append(f"{rel}:{n}: unmarked control site: {what}")
    for n in sorted(candidates(text, tree)):
        head = heads.get(n, (n, n))
        text_span = " ".join(lines[k - 1] for k in range(head[0], head[1] + 1))
        if n not in covered and not NOACT.search(text_span) and not re.search(r"site \S+ \w+", text_span):
            problems.append(f"{rel}:{n}: unmarked candidate: {lines[n - 1].strip()[:100]}")
    for a in found:  # every site act has a removal: derived from its site, or given
        if a.site:
            try:
                mutate(text, a)
            except SystemExit as e:
                problems.append(str(e))
    return found, problems


def inventory():
    """Every act of every test file, and every problem. A file that cannot be read, decoded, parsed or judged, at
    any stage, is a problem at its line (line 1 when there is none) and is not judged further; the run fails. An
    interruption (KeyboardInterrupt, SystemExit) is never turned into a problem (GPT on b0804b5, F7)."""
    all_acts, problems = [], []
    for rel in FILES:
        try:
            found, more = _inventory_file(rel)
        except Exception as e:
            line = e.lineno if isinstance(e, SyntaxError) and e.lineno else 1
            problems.append(f"{rel}:{line}: the inventory failed on this file ({type(e).__name__}: {e}); nothing in "
                            "it is judged")
            continue
        problems += more
        all_acts += found
    return all_acts, problems


# ---- the trace and the per-case results (run inside a copy of the tree) ----

_CASE = ["-"]
_THREAD = threading.local()  # a thread's own case: the one open at its Thread.start (GPT on eeed58f, F11)
_ENDED: set = set()  # the cases (rows, tests) that have ended
_LATE: dict[str, list] = {}  # a case: what its threads did after it ended
_ENDS: dict[str, int] = {}  # a case: when it ended (time.monotonic_ns(), one clock for every process: F5)


def _case() -> str:
    """The case an event of this thread belongs to: the case open now, for the main thread; for any other thread, the
    case open when it was started (a per-request handler thread, the requesting row), whichever case is open when it
    acts. An event of a thread whose case has ended is recorded as late (_LATE): an error (the coordinator's rule on
    GPT on eeed58f, F11: a worker started in row A and released in row B acts for A, after A ended)."""
    mine = getattr(_THREAD, "case", None)
    if mine is None:
        return _CASE[0]
    if mine in _ENDED:
        late = _LATE.setdefault(mine, [])
        if len(late) < 8:
            late.append(threading.current_thread().name)
    return mine


def _thread_cases():
    """Capture the case open at each Thread.start and carry it into the thread (_case()). Returns a function that
    undoes it."""
    start, inner = threading.Thread.start, threading.Thread._bootstrap_inner

    def started(self):
        self._holdshort_case = _case()  # the starting thread's own case, never the one open now (GPT on f8771df, F5)
        return start(self)

    def bootstrap(self):
        _THREAD.case = getattr(self, "_holdshort_case", None)
        return inner(self)
    threading.Thread.start, threading.Thread._bootstrap_inner = started, bootstrap

    def undo():
        threading.Thread.start, threading.Thread._bootstrap_inner = start, inner
    return undo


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
        open_blocks = []  # every line of an act block, its act-end's too, runs the block's act (GPT on 660c1df,
        for n, line in enumerate(lines, 1):  # F8: a row's own act on a block's last line went unrecorded)
            b = BLOCK.search(line)
            if b:
                open_blocks.append((b.group(1), n))
            e = END.search(line)
            if e and open_blocks and open_blocks[-1][0] == e.group(1):
                ident, first = open_blocks.pop()
                for k in range(first, n + 1):
                    if k not in in_string and ident not in marks.get(k, []):
                        marks.setdefault(k, []).append(ident)
        _MARKS[filename] = marks
    return _MARKS[filename]


_ENTRY: dict[int, list] = {}  # a running frame of a host suite: the paths and commands it was called with
_OUT: dict[str, int] = {}  # a child's act trace: its descriptor, opened once (every occurrence is written: F5)
_WRITTEN: dict[int, set] = {}  # a frame that opened .py files for writing: (path, the write's token) for each; their
# digests are taken once its line is done, under that write's token (GPT on c53d5cc, F3)
_SYNC: dict[int, tuple] = {}  # a thread inside a synchronous write (SYNC_WRITES): (that call's token, its form)
COMPLETION_OPEN = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
                   | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_CLOEXEC", 0))  # a completion's own open (F5)
COMPLETION_LIMIT = 1 << 26  # the largest file a completion reads (64 MiB); a larger one is unverified (F5)
SYNC_WRITES = ("write_text", "write_bytes")  # pathlib.Path's: the call opens, writes and closes the file, and returns
# only once it is closed; the one form whose completion is the write's own (GPT on dd618a0, F3)


def _audit_sync(real, how: str):
    """pathlib.Path.write_text or write_bytes as the hook installs it: the open inside the call is recorded under this
    call's token, and once the call has returned (the file written and closed) the file's bytes then, under the same
    token, marked synchronous. A copy-edit is accepted only on such a completion: a write that is not one call that
    closes its file has no completion that is its own (GPT on dd618a0, F3)."""
    def write(self, *args, **kwargs):
        if not _AUDIT:
            return real(self, *args, **kwargs)
        me = threading.get_ident()
        outer, token = _SYNC.get(me), os.urandom(6).hex()
        slot = _SYNC[me] = [token, how, None]  # the file the call opened, by fstat of that open file (F4)
        try:
            out = real(self, *args, **kwargs)
        finally:
            if outer is None:
                _SYNC.pop(me, None)
            else:
                _SYNC[me] = outer
        path = os.path.realpath(self)
        # whatever its suffix: its completion ends the write (GPT on 7cc1cbf, F1)
        _AUDIT["busy"].add(me)  # its own read of the file: no event
        try:  # one descriptor: its identity, its link count and its bytes are one object's; the path must
            fd = os.open(path, COMPLETION_OPEN)  # still name it after (GPT on ea76fca, F6). Never blocking, never
            try:  # through a link, never a terminal: a FIFO or a device put there opens and is refused (F5)
                st = os.fstat(fd)
                same = (stat.S_ISREG(st.st_mode) and slot[2] is not None  # a regular file, the one the write
                        and [st.st_dev, st.st_ino] == slot[2] and st.st_size <= COMPLETION_LIMIT)  # opened, bounded
                sha = _fd_sha(fd, st.st_size) if same else None  # read only once it is that file (GPT on 7cc1cbf, F5)
                after = os.stat(path)
                same = (same and sha is not None and [after.st_dev, after.st_ino] == slot[2]
                        and after.st_nlink == st.st_nlink)
            finally:
                os.close(fd)
            _audit_record({"event": "written", "resolved": path, "write": token, "sync": how, "sha": sha,
                           "file_id": slot[2] if same else None,  # else unverified: refused
                           "nlink": st.st_nlink})  # its other names, if any, at completion (GPT on ebcdba2, F4)
        except OSError:
            pass  # no completion: the copy-edit is refused
        finally:
            _AUDIT["busy"].discard(me)
        return out
    return write


_OPS: dict[int, list] = {}  # a thread inside a wrapped namespace or truncating call (OPS_CALLS): [its token]
OPS_CALLS = {(os, "rename"): 1, (os, "replace"): 1, (os, "link"): 1, (os, "symlink"): 1, (os, "truncate"): 0,
             (shutil, "copyfile"): 1, (shutil, "copy"): 1, (shutil, "copy2"): 1, (shutil, "copytree"): 1,
             (shutil, "move"): 1}  # each: the index of the name it creates, replaces or cuts
NAME_CHANGES = {  # event: the index of the name it removes, or whose mode or owner it changes: a launch's relied-on
    "os.remove": 0, "os.rmdir": 0, "shutil.rmtree": 0,  # names and programs can change by these (GPT on 7f43e1a, F4)
    "os.chmod": 0, "os.chown": 0, "shutil.chown": 0, "shutil.copymode": 1, "shutil.copystat": 1,
    "os.mkdir": 0,  # a new directory can make a walked name reachable (GPT on 9449a74, F3)
    "socket.bind": 1}  # a pathname AF_UNIX bind creates a name (GPT on 313010f, F4; _bind_form)
CHANGES_ATOMIC = ("os.remove", "os.rmdir", "os.chmod", "os.chown", "os.mkdir",
                  "socket.bind")  # one system call: raised, unchanged
OPS_CALLS.update({(os, name): 0 for name in ("remove", "unlink", "rmdir", "chmod", "fchmod", "lchmod", "chown",
                                             "fchown", "lchown", "mkdir") if hasattr(os, name)})  # completion (F4)
OPS_CALLS.update({(shutil, "rmtree"): 0, (shutil, "chown"): 0, (shutil, "copymode"): 1, (shutil, "copystat"): 1,
                  (socket.socket, "bind"): 1})
OPS_EVENTS = ("os.rename", "os.link", "os.symlink", "os.truncate", "shutil.copyfile", "shutil.copytree",
              "shutil.move")  # their audit events (os.replace raises os.rename; shutil.copy and copy2, copyfile)


def _audit_op(real, k: int):
    """A namespace or truncating call (OPS_CALLS) as the hook installs it: the call's judged write event carries
    this call's token, and once the call has returned (or raised), a "done" record under that token says when, with
    the identity its destination name then has (lstat: the name itself). That is the write's completion: a write
    with none stays live to the run's end (GPT on 7cc1cbf, F1). Inside an outer wrapped call, the outer call's. A
    removal or a mode or owner change (NAME_CHANGES) is completed the same way (GPT on 7f43e1a, F4)."""
    def op(*args, **kwargs):
        me = threading.get_ident()
        if not _AUDIT or me in _OPS:
            return real(*args, **kwargs)
        slot = _OPS[me] = [None]
        try:
            out = real(*args, **kwargs)
        except BaseException as e:
            _OPS.pop(me, None)
            if slot[0] is not None:
                try:
                    _audit_record({"event": "done", "op": slot[0], "failed": type(e).__name__})
                except Exception:
                    pass  # no completion: the write stays live
            raise
        _OPS.pop(me, None)
        if slot[0] is not None:
            dest = out if isinstance(out, (str, bytes, os.PathLike)) else (
                args[k] if len(args) > k else kwargs.get("dst", kwargs.get("path")))
            rec = {"event": "done", "op": slot[0]}
            try:
                st = os.lstat(dest)
                rec["file_id"] = [st.st_dev, st.st_ino]
            except (OSError, TypeError, ValueError) as e:
                rec["file_id"], rec["file_id_error"] = None, type(e).__name__
            try:
                _audit_record(rec)
            except Exception:
                pass  # no completion: the write stays live
        return out
    op.__dict__.update(getattr(real, "__dict__", {}))  # what the call carries (shutil.rmtree.avoids_symlink_attacks)
    return op


def _rebind_captured(module, originals) -> None:
    """Point module's own references to a wrapped call (OPS_CALLS) at the wrapper: a module-level name bound to the
    original at import, and a default argument holding it, of the module's functions and of its classes' methods.
    Identity is the only test: a reference to anything else is left as it is. Only tempfile is passed: its removals
    are recorded within tempfile and must complete (the wrapped call's "done"), and it captures two of them:
    - Debian's and Ubuntu's system Pythons (3.11, 3.12) bind _rmtree = shutil.rmtree at import, which
      TemporaryDirectory's cleanup calls (r44_f4 on Ubuntu's 3.11 and 3.12);
    - every build binds unlink=_os.unlink as a default of _TemporaryFileCloser.cleanup (3.12, 3.13) or close (3.10,
      3.11), which closing a NamedTemporaryFile calls (the break test of 33f8ce2, H1).
    A reference taken elsewhere before the install, or later than this, keeps what it has."""
    def wrapped(value):
        for original, owner, name in originals:
            if value is original:
                return getattr(owner, name)
        return value

    def rebind_defaults(fn):
        fn = getattr(fn, "__func__", fn)  # a classmethod's or staticmethod's function
        if not isinstance(fn, types.FunctionType):
            return
        if fn.__defaults__:
            fn.__defaults__ = tuple(wrapped(d) for d in fn.__defaults__)
        if fn.__kwdefaults__:
            fn.__kwdefaults__ = {k: wrapped(v) for k, v in fn.__kwdefaults__.items()}

    for attr, value in list(vars(module).items()):
        if wrapped(value) is not value:
            setattr(module, attr, wrapped(value))
        elif isinstance(value, types.FunctionType) and value.__module__ == module.__name__:
            rebind_defaults(value)
        elif isinstance(value, type) and value.__module__ == module.__name__:
            for member in vars(value).values():
                rebind_defaults(member)


def _walk(path: str | None, search: bool = False, start: tuple | None = None) -> tuple:
    """(names, directories, files, proved): _walk_full without its failure."""
    return _walk_full(path, search, start)[:4]


def _walk_full(path: str | None, search: bool = False, start: tuple | None = None) -> tuple:
    """(names, directories, files, proved): a path walked by the kernel itself (GPT on 313010f, F2), one component at a
    time from this process's working directory or the root: each component opened with openat(the directory reached,
    component, O_PATH | O_NOFOLLOW), so the kernel's own search permission and type checks apply at each step; a
    symbolic link is read and its target's components walked in its place (a ".." after a link applies to the
    directory the link led to); "." and ".." are opened through the kernel too; a component followed by anything, a
    trailing "/" included, must be a directory. Only the directory reached is held open (and the step being opened):
    each step's identity is recorded, then the previous descriptor closed (GPT on 56a5a29, F2). Every name walked is
    listed, each named in the directory reached so far (its real path), the last included, whether or not it exists:
    a rename, a removal, a creation or a mode change of any of them, or of a directory above one, can change what the
    path reaches. The identities (st_dev, st_ino) of each step, by fstat of the descriptor the kernel opened:
    directories (the start directory included) apart from every other object (a link, an earlier PATH candidate's
    file, the program or script reached: files); a file written is never compared with the directories. Proved, the
    conjunction of the walk and the raw lookup the child will make (GPT on 56a5a29, F2): every step opened, and
    os.stat of the exact string given succeeds with the identity the walk ended on; or, for an absence, the walk's last
    step and the raw lookup both fail with ENOENT, every earlier step opened. Anything else is unproved: ENOENT before
    the last component, ENOTDIR, EACCES, ELOOP past 40 links, ENAMETOOLONG of the whole string, a raw lookup that
    disagrees, any error. With search (a working directory), the walk must end on a directory that is also searchable:
    openat of "." in it, as resolving any name inside it needs (GPT on 56a5a29, F1). With start (a descriptor of the
    directory the child enters, and its real path), a relative path is walked and looked up from that directory
    (os.stat with dir_fd), as the child looks it up once there: never as the working directory's spelling joined to
    it, a longer string the kernel can refuse (GPT on 48447fa, F1). Last, the failure: for an unproved walk, the
    errno it stopped on when the raw lookup of the exact string fails with the same errno (the kernel's own lookup
    agreeing on why), else None (GPT on 48447fa, F3)."""
    import errno as errnos
    if path is None:
        return [], [], [], True, None
    p = os.fsdecode(path)
    names, dirs, files, hops = [], [], [], 0
    proved, absent, last, at, stopped = True, False, None, None, None

    def ident(fd: int) -> tuple:
        st = os.fstat(fd)
        return [st.st_dev, st.st_ino], st.st_mode

    def move(fd: int) -> list:  # the directory reached is now fd: the previous one is closed
        nonlocal at
        if at is not None:
            os.close(at)
        at = fd
        return ident(fd)[0]
    relative = start is not None and not os.path.isabs(p)
    try:
        here = os.sep if os.path.isabs(p) else start[1] if relative else os.getcwd()
        last = move(os.open(os.sep if os.path.isabs(p) else os.curdir, os.O_PATH | os.O_DIRECTORY,
                            dir_fd=start[0] if relative else None))
        dirs.append(last)
        pending = p.split(os.sep)
        while pending:
            part = pending.pop(0)
            if part == "":
                continue
            if part in (".", ".."):
                try:
                    last = move(os.open(part, os.O_PATH | os.O_DIRECTORY, dir_fd=at))
                except OSError as e:
                    proved, stopped = False, e.errno
                    break
                if part == "..":
                    here = os.path.dirname(here)
                    dirs.append(last)
                continue
            name = os.path.join(here, part)
            names.append(name)
            try:
                fd = os.open(part, os.O_PATH | os.O_NOFOLLOW, dir_fd=at)
            except FileNotFoundError:
                proved, absent = proved and not pending, not pending  # the last component absent: an absence
                stopped = None if absent else errnos.ENOENT
                break
            except OSError as e:
                proved, stopped = False, e.errno
                break
            try:
                step, mode = ident(fd)
            except OSError:
                os.close(fd)
                raise
            if stat.S_ISDIR(mode):
                dirs.append(step)
                last = move(fd)
                here = name
                continue
            os.close(fd)
            files.append(step)
            if stat.S_ISLNK(mode):
                hops += 1
                if hops > 40:
                    proved, stopped = False, errnos.ELOOP
                    break
                target = os.readlink(part, dir_fd=at)
                if os.path.isabs(target):  # the walk restarts at the root: its identity is where it is now (GPT
                    last = move(os.open(os.sep, os.O_PATH | os.O_DIRECTORY))  # on 48447fa, F2: a link to "/" with
                    dirs.append(last)  # nothing after it ends there)
                    here = os.sep
                pending = target.split(os.sep) + pending
                continue
            last = step
            if pending:  # a component, or a trailing "/", follows a file: ENOTDIR
                proved, stopped = False, errnos.ENOTDIR
                break
            here = name
        proved = proved and not (search and absent)  # a working directory must exist
        if proved and search:  # a working directory: a directory, searchable itself
            proved = stat.S_ISDIR(ident(at)[1]) and last == ident(at)[0]
            os.close(os.open(os.curdir, os.O_PATH | os.O_DIRECTORY, dir_fd=at))
    except OSError:
        proved = False
    finally:
        if at is not None:
            os.close(at)
    try:  # the raw lookup the child makes, on the exact string: parity by construction
        st = os.stat(p, dir_fd=start[0] if relative else None)
        failed = None
        proved = proved and not absent and [st.st_dev, st.st_ino] == last
    except OSError as e:
        failed = stopped if not proved and stopped is not None and e.errno == stopped else None
        proved = proved and absent and e.errno == errnos.ENOENT
    except ValueError:
        failed, proved = None, False
    return names, dirs, files, proved, failed


def _route(path: str | None) -> list:
    """The names a path is reached by, walked as the kernel walks it (_walk)."""
    return _walk(path)[0]


def _entry(path: str) -> str:
    """The directory entry a call on path acts on (its last name unfollowed), named as the kernel reaches it: the real
    path of its directory, then its last name (GPT on 7f43e1a, F2); never a lexical normalization, which takes a ".."
    after a link to the wrong directory. A path ending in "", "." or "..": its real path."""
    head, tail = os.path.split(os.fsdecode(path))
    if tail in ("", ".", ".."):
        return os.path.realpath(path)
    return os.path.join(os.path.realpath(head or os.curdir), tail)


def _bind_form(args) -> str:
    """What a socket.bind does to the filesystem (GPT on 313010f, F4): "none" for an Internet address (AF_INET,
    AF_INET6) or an AF_UNIX address that is abstract (a leading NUL) or unnamed (empty: the kernel picks an abstract
    one); "name" for a pathname AF_UNIX address, which creates a name, a change (NAME_CHANGES); "other" for any other
    family or address form: refused, as an event the hook does not judge."""
    family = getattr(args[0], "family", None) if args else None
    address = args[1] if len(args) > 1 else None
    if family in (socket.AF_INET, socket.AF_INET6):
        return "none"
    if family == getattr(socket, "AF_UNIX", None) and isinstance(address, (str, bytes)):
        return "none" if address[:1] in ("", b"", "\0", b"\0") else "name"
    return "other"


def _name_change(event: str, args) -> dict:
    """What a removal or a mode or owner change (NAME_CHANGES) acts on, taken in the process that makes it, before the
    call (GPT on 7f43e1a, F4): its target's names (its directory entry, its last name unfollowed, and its real path:
    _entry, realpath) and identities (lstat of the one, stat of the other), or, for a descriptor (fchmod, fchown), the
    identity of the file it names (fstat): a directory's included, matched against the directories a launch's routes
    walk (GPT on 9449a74, F1). A name relative to a directory descriptor (dir_fd) is named from that descriptor's own
    path as the kernel gives it (/proc/self/fd). "unknown" when they cannot be established: a directory descriptor
    whose path is not given, a target of another type, an error other than its absence."""
    out: dict = {"change": True}
    target = args[NAME_CHANGES[event]]
    dir_fd = args[-1] if event in ("os.remove", "os.rmdir", "os.chmod", "os.chown", "shutil.rmtree",
                                   "os.mkdir") else None
    if isinstance(target, int):
        try:
            st = os.fstat(target)
            out.update(names=[], ids=[[st.st_dev, st.st_ino]])
        except OSError as e:
            out["unknown"] = type(e).__name__
        return out
    if not isinstance(target, (str, bytes, os.PathLike)):
        out["unknown"] = type(target).__name__
        return out
    path = os.fsdecode(target)
    if isinstance(dir_fd, int) and dir_fd != -1 and not os.path.isabs(path):
        try:
            base = os.readlink(f"/proc/self/fd/{dir_fd}")
        except OSError:
            base = None
        if not base or not os.path.isabs(base) or base.endswith(" (deleted)"):
            out["unknown"] = "dir_fd"
            return out
        path = os.path.join(base, path)
    entry, real = _entry(path), os.path.realpath(path)
    ids = []
    for look, name in ((os.lstat, entry), (os.stat, real)):
        try:
            st = look(name)
            ids.append([st.st_dev, st.st_ino])
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError as e:
            out["unknown"] = type(e).__name__
    out.update(target=path, names=sorted({entry, real}), ids=ids)
    return out


_OPENS: dict[int, list] = {}  # a thread inside a wrapped open (builtins.open, io.open, os.open): [its token]


def _audit_opened(real):
    """builtins.open, io.open or os.open as the hook installs it: a judged write's open event inside the call carries
    this call's token, and once the call has returned, an "opened" record under that token gives the identity
    (st_dev, st_ino) of the file it opened, by fstat of the descriptor itself: the object written, whatever the name
    or the directory it was reached by (a dir_fd, an opener). A call that raised ("failed") returned no descriptor,
    but that is no proof it changed nothing: the open itself can truncate or create the file before the call fails
    (open(p, "w", buffering=0) truncates p, then refuses unbuffered text: ValueError). Only an open whose flags
    neither truncate nor create (its event's "destroys", false) is known to have changed nothing when it raised;
    any other is unknown (GPT on 7f43e1a, F1). A write with no such record has no identity established: unknown (GPT
    on 7cc1cbf, F4)."""
    def opened(*args, **kwargs):
        me = threading.get_ident()
        if not _AUDIT or me in _OPENS:
            return real(*args, **kwargs)
        slot = _OPENS[me] = [None]
        try:
            f = real(*args, **kwargs)
        except BaseException as e:
            _OPENS.pop(me, None)
            if slot[0] is not None:
                try:
                    _audit_record({"event": "opened", "open": slot[0], "failed": type(e).__name__})
                except Exception:
                    pass
            raise
        _OPENS.pop(me, None)
        if slot[0] is not None:
            try:
                st = os.fstat(f if isinstance(f, int) else f.fileno())
                _audit_record({"event": "opened", "open": slot[0], "file_id": [st.st_dev, st.st_ino]})
            except Exception:
                pass  # no identity: unknown
        return f
    return opened


def _audit_sync_open(real):
    """pathlib.Path.open as the hook installs it: inside a synchronous write (SYNC_WRITES), the identity (st_dev,
    st_ino) of the file it opened, by fstat of the open file itself, bound to that write's token: the object the
    bytes went to, whatever name reached it (GPT on ebcdba2, F4). Elsewhere, the open as it is."""
    def open_(self, *args, **kwargs):
        f = real(self, *args, **kwargs)
        slot = _SYNC.get(threading.get_ident()) if _AUDIT else None
        if slot is not None and slot[2] is None:
            try:
                st = os.fstat(f.fileno())
                slot[2] = [st.st_dev, st.st_ino]
            except (OSError, AttributeError, ValueError):
                pass
        return f
    return open_


def _entry_values(frame) -> list:
    """The values a function was called with that a write or a launch could forward: each parameter, *args element
    and **kwargs value that is a path (as a string) or a sequence of them (as a tuple), as they were at its entry."""
    code, loc = frame.f_code, frame.f_locals
    k = code.co_argcount + code.co_kwonlyargcount
    values = [loc.get(n) for n in code.co_varnames[:k]]
    if code.co_flags & inspect.CO_VARARGS:
        values += list(loc.get(code.co_varnames[k], ()) or ())
        k += 1
    if code.co_flags & inspect.CO_VARKEYWORDS:
        values += list((loc.get(code.co_varnames[k], {}) or {}).values())
    out = []
    for v in values:
        if isinstance(v, (str, bytes, os.PathLike)):
            out.append(os.fsdecode(v))
        elif isinstance(v, (list, tuple)) and v and all(isinstance(x, (str, bytes, os.PathLike)) for x in v):
            out.append(tuple(os.fsdecode(x) for x in v))
    return out


def _tracer(out=None):
    def local(frame, event, arg):
        if _WRITTEN and id(frame) in _WRITTEN and event in ("line", "return") and _AUDIT:
            for path, token in sorted(_WRITTEN.pop(id(frame))):  # the statement that wrote them is done: what they
                _audit_record({"event": "written", "resolved": path, "write": token,  # hold, as that write's
                               "sha": _file_sha(path)})  # completion (GPT on f8771df, F3; on c53d5cc, F3)
        if event == "return":
            _ENTRY.pop(id(frame), None)
        if event == "line":
            ids = _marks_for(frame.f_code.co_filename).get(frame.f_lineno)
            if ids:
                case = _case()  # a child's: the case its launch carried in (F5), or its own thread's
                _HITS.setdefault(case, set()).update(ids)  # coverage: once per case
                if out:  # a child's every occurrence, with its time: an act repeated after its case ended is late
                    if out not in _OUT:  # (F5; each one, not the first only: GPT on c53d5cc, F5)
                        _OUT[out] = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                    os.write(_OUT[out], "".join(f"{case}\t{i}\t{time.monotonic_ns()}\n" for i in ids).encode())
        return local

    def glob(frame, event, arg):
        if not _marks_for(frame.f_code.co_filename):
            return None
        try:  # what a replacement was called with, for the runtime check's forwarding evidence (GPT on eeed58f, F4)
            _ENTRY[id(frame)] = _entry_values(frame)
        except Exception:
            _ENTRY.pop(id(frame), None)
        return local
    return glob


# ---- layer B: the runtime cross-check (the coordinator's direction on 5a84be7; GPT on 660c1df, F1-F7) ----
# The traced run, and every Python it starts that keeps the trace's sitecustomize, carries an audit hook
# (sys.addaudithook). Each event is attributed to the first frame outward from it that is neither the standard
# library nor this tool: a host test file (a test effect, at its line), the main code of a child Python or a file
# no repository holds (code a test wrote or passed: a judged script when its text is one the inventory judges, at the
# script's line in the host file), or any other repository file (the code under test: a production function writing
# a path the test chose is production's, never checked here; its own acts cover what tests make it do). A test
# effect is checked against what the static inventory accepted at its line (audit_problems()): a write, a launch, an
# import, an exec or compile. Deletes, removes, truncates, chmods and the like are recorded and counted only
# (AUDIT_RECORDED): none creates code that runs or a name the inventory reads; a removal and a mode or owner change
# are also checked against every launch's relied-on names (NAME_CHANGES, GPT on 7f43e1a, F4). Every other event from
# a test frame fails closed unless AUDIT_IGNORED pins it with its reason.
AUDIT_JUDGED = {  # event: (kind, the index of the path it creates or replaces, for a write)
    "open": ("write", 0), "os.rename": ("write", 1), "os.link": ("write", 1), "os.symlink": ("write", 1),
    "shutil.copyfile": ("write", 1), "shutil.copytree": ("write", 1), "shutil.move": ("write", 1),
    "tempfile.mkstemp": ("write", 0), "os.truncate": ("write", 0),  # a truncation cuts or extends the content (GPT
    "subprocess.Popen": ("launch", None), "os.exec": ("launch", None),  # on eeed58f, F10)
    "os.posix_spawn": ("launch", None),
    "os.spawn": ("launch", None), "os.system": ("launch", None), "os.fork": ("launch", None),
    "os.forkpty": ("launch", None), "pty.spawn": ("launch", None), "os.startfile": ("launch", None),
    "import": ("import", None), "exec": ("exec", None), "compile": ("exec", None),
}
AUDIT_RECORDED = {  # event: why it is counted, never judged
    "os.remove": "removes a name, writes none (checked against every launch's names: NAME_CHANGES)",
    "os.rmdir": "removes an empty directory (checked against every launch's names: NAME_CHANGES)",
    "shutil.rmtree": "removes a tree (checked against every launch's names: NAME_CHANGES)",
    "os.chmod": "changes a mode, never a name or content (checked against every launch's: NAME_CHANGES)",
    "os.chown": "changes an owner, never a name or content (checked against every launch's: NAME_CHANGES)",
    "shutil.chown": "changes an owner, never a name or content (checked against every launch's: NAME_CHANGES)",
    "os.utime": "changes times, never a name or content",
    "os.mkdir": "creates a directory: no code (checked against every launch's names: NAME_CHANGES)",
    "tempfile.mkdtemp": "creates a directory by os.mkdir, which is checked against every launch's names",
    "os.mkfifo": "never raised (CPython audits no mkfifo or mknod): a fifo's name is judged statically only",
    "shutil.copymode": "copies a mode (checked against every launch's: NAME_CHANGES)",
    "shutil.copystat": "copies a mode and times (checked against every launch's: NAME_CHANGES)",
    "socket.bind": "a pathname AF_UNIX bind creates a name (checked against every launch's: NAME_CHANGES); an "
                   "Internet or abstract or unnamed AF_UNIX address creates none and is not recorded (_bind_form)",
    "os.kill": "signals a process a test started: no name, no content, no code",
    "os.killpg": "signals a process group a test started: no name, no content, no code",
    "signal.pthread_kill": "signals a thread: no name, no content, no code",
}
AUDIT_IGNORED = {  # pinned: an event a host suite's own frame raises that neither writes, launches, imports nor runs
    "sys._getframe": "frame introspection (the hook's own, and unittest's)",
    "builtins.id": "an object's identity",
    "object.__getattr__": "a read of a function's or a frame's code attribute (mock and inspect read __code__ to "
                          "copy a signature): a read, no effect",
    "os.scandir": "lists a directory: a read", "os.listdir": "lists a directory: a read",
    "glob.glob": "lists names: a read", "glob.glob/2": "lists names: a read",
    "pathlib.Path.glob": "lists names: a read", "pathlib.Path.rglob": "lists names: a read",
    "time.sleep": "a pause: no file, no process, no code",
    "_thread.start_new_thread": "starts a thread of this process: its frames are attributed like any other",
    "_thread.start_joinable_thread": "starts a thread of this process: its frames are attributed like any other",
    "fcntl.flock": "a lock on a descriptor already opened (its open judged there)",
    "fcntl.lockf": "a lock on a descriptor already opened (its open judged there)",
    "fcntl.fcntl": "a descriptor's flags or lock (its open judged there)",
    "socket.__new__": "a socket to a host suite's own loopback server: no file, no process, no code",
    "socket.connect": "a socket to a host suite's own loopback server: no file, no process, no code",
    "socket.getaddrinfo": "a name lookup: a read", "socket.gethostbyaddr": "a name lookup: a read",
    "socket.gethostbyname": "a name lookup: a read", "socket.getnameinfo": "a name lookup: a read",
    "http.client.connect": "a request to a host suite's own loopback server: no file, no process, no code",
    "http.client.send": "a request to a host suite's own loopback server: no file, no process, no code",
    "urllib.Request": "a request to a host suite's own loopback server: no file, no process, no code",
}
IMPORT_MACHINERY = frozenset({"importlib", "importlib._bootstrap", "importlib._bootstrap_external"})
STDLIB_ABSENT_IMPORTS = {  # pinned: a module a standard module's own code tries, that no CPython has (it catches the
    # ImportError); its name, and each package of it, is the standard library's own import, as a standard name is
    "org.python.core": "pickle and copy (Python 3.10, 3.11) try Jython's PyStringMap at import",
}


def _stdlib_own(name: str) -> bool:
    """A module a standard module's own code may import on its own account: a standard one, or a pinned
    STDLIB_ABSENT_IMPORTS name or package of one (GPT on eeed58f, F5, on Python 3.10 and 3.11)."""
    return _stdlib_module(name) or any(n == name or n.startswith(name + ".") for n in STDLIB_ABSENT_IMPORTS)
AUDIT_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
AUDIT_SHUTIL = {"copytree", "copy", "copy2", "copyfile", "move", "rmtree", "copymode", "copystat", "copyfileobj"}
_AUDIT: dict = {}


def _audit_text(path: str) -> str | None:
    """A main script's text (its first MiB), read only from a regular file, never blocking (F5: the class)."""
    try:
        fd = os.open(path, COMPLETION_OPEN & ~getattr(os, "O_NOFOLLOW", 0))  # a script may be reached by a link
    except (OSError, TypeError, ValueError):
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return os.pread(fd, 1 << 20, 0).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)


def _audit_class(filename: str) -> tuple[str, str | None]:
    """('tool'|'stdlib'|'site'|'test'|'repo'|'code', the stdlib module, or the repository-relative path): 'site' is
    an installed package's (site-packages, and its startup .pth code); 'code' any other file, or code with no file (a
    child's -c script, a string something ran)."""
    got = _AUDIT["classes"].get(filename)
    if got is None:
        if filename in _AUDIT["tools"]:
            got = ("tool", None)
        elif filename.startswith("<frozen "):
            got = ("stdlib", filename[8:-1])
        else:
            path = os.path.realpath(filename) if not filename.startswith("<") else filename
            lib = next((p for p in _AUDIT["stdlib"] if path.startswith(p)), None)
            root = _AUDIT["root"] + os.sep
            site = next((p for p in _AUDIT["third"] if path.startswith(p)), None)
            if site:  # an installed package's module, by its name under that directory (GPT on f8771df, F7)
                got = ("site", path[len(site):].rsplit(".", 1)[0].replace(os.sep, "."))
            elif lib:
                got = ("stdlib", path[len(lib):].rsplit(".", 1)[0].replace(os.sep, "."))
            elif path.startswith(root):
                rel = path[len(root):].replace(os.sep, "/")
                got = ("test" if rel in _AUDIT["files"] else "repo", rel)
            else:
                got = ("code", None)
        _AUDIT["classes"][filename] = got
    return got


def _audit_where(frame):
    """(the attributing frame's class, its file, its line, the stdlib modules and functions inside it, innermost
    first): the first frame outward that is not the standard library's. When it is this tool's (the harness's
    subTest wrapper, the tracer, this hook), the event is the harness's own: no host suite can call this tool (no
    import of it is allowed), and nothing outward of the tool's frame caused the event."""
    inside = []
    while frame is not None:
        code = frame.f_code
        if code in _AUDIT_WRAPPERS:  # the hook's own wrappers (a child's start, a synchronous write): no frame
            frame = frame.f_back  # of their own
            continue
        c, what = _audit_class(code.co_filename)
        if c != "stdlib":
            return c, code.co_filename, frame.f_lineno, inside, frame
        inside.append((what, code.co_name))
        frame = frame.f_back
    return None, None, None, inside, None


def _audit_caller(frame) -> list | None:
    """[class, file (repository-relative for a host suite), line] of the first frame outward of frame's that is not
    the standard library's: who called a test's function ("repo": the code under test ran a replacement)."""
    frame = frame.f_back if frame is not None else None
    while frame is not None:
        if frame.f_code in _AUDIT_WRAPPERS:
            frame = frame.f_back
            continue
        c, rel = _audit_class(frame.f_code.co_filename)
        if c != "stdlib":
            return [c, rel if c == "test" else frame.f_code.co_filename, frame.f_lineno]
        frame = frame.f_back
    return None


def _audit_frames(frame) -> list:
    """[class, file (repository-relative for a host suite, else its real path), line] of each host-suite or
    judged-script frame outward of frame, innermost first: the lines a launch was reached from (the coordinator on
    F2/F3, F12)."""
    out = []
    while frame is not None and len(out) < 32:
        c, rel = _audit_class(frame.f_code.co_filename)
        if c == "test":
            out.append([c, rel, frame.f_lineno])
        elif c == "code":
            name = frame.f_code.co_filename
            out.append([c, name if name.startswith("<") else os.path.realpath(name), frame.f_lineno])
        frame = frame.f_back
    return out


def _audit_record(rec: dict):
    rec["t"] = time.monotonic_ns()  # one clock for every process: writes ordered before a child's start (F3)
    rec["pid"], rec["proc"] = os.getpid(), _AUDIT["proc"]  # a process: its pid and its hook's own token (a pid
    rec["case"] = _case()  # can be reused) and the case of this thread, a child's from its launch (F5)
    line = (json.dumps(rec, default=repr) + "\n").encode("utf-8")
    if os.write(_AUDIT["fd"], line) != len(line):  # a short or empty write is no record (GPT on 7cc1cbf, F2)
        raise OSError(f"an audit record written short (of {len(line)} bytes)")


def _audit_hook(event, args):
    if event == "holdshort.challenge":  # audit_install's: the hook answers only once it is in place (F3)
        if _AUDIT and args and args[0] == _AUDIT.get("challenge"):
            _AUDIT["answered"] = args[0]
        return
    if event in AUDIT_IGNORED or not _AUDIT:
        return
    me = threading.get_ident()
    if me in _AUDIT["busy"]:
        return
    _AUDIT["busy"].add(me)
    try:
        _audit_event(event, args)
    except Exception as e:  # a hook that cannot judge an event is no pass: the record says so
        try:
            _audit_record({"event": event, "error": f"{type(e).__name__}: {e}"})
        except Exception:
            pass
    finally:
        _AUDIT["busy"].discard(me)


def _audit_event(event, args):
    if event in ("cpython.run_command", "cpython.run_file", "cpython.run_module"):  # this child's main code
        what = args[0]
        if event == "cpython.run_file":
            what = os.path.realpath(what)
            _AUDIT["main"] = what
        elif event == "cpython.run_command":
            _AUDIT["main"] = "<string>"
        _audit_record({"event": event, "main": what, "argv": list(getattr(sys, "orig_argv", [])),
                       "text": _audit_text(what) if event == "cpython.run_file" else what})
        return
    try:
        frame = sys._getframe(2)  # outward of this function and _audit_hook: the frame the event was raised in
    except ValueError:
        return
    c, filename, line, inside, at_frame = _audit_where(frame)
    if event == "subprocess.Popen" and c not in ("test", "code"):
        _audit_record({"event": event, "kind": "elsewhere", "begins": time.monotonic_ns(),  # before its reads (F1)
                       "class": c, "argv": _audit_argv(args[1]),
                       "executable": os.fsdecode(args[0]) if args[0] is not None else None, "python": sys.executable,
                       "python_id": _AUDIT.get("python_id"),
                       "unhooked": _audit_unhooked(args[3]), "hook_ready": _audit_hook_ready(args[3]),
                       "spawn": _AUDIT["spawning"].get(threading.get_ident()),
                       "tests": _audit_frames(frame), **_launch_identity(args[0], _audit_argv(args[1]), args[2],
                                                                          args[3])})
        return  # a launch by the code under test, or the tool: recorded only to tell which children run the hook
    if c not in ("test", "code"):
        return  # the standard library or this tool alone, or the code under test: not the test's effect
    if c == "test":
        filename = _audit_class(filename)[1]  # repository-relative
    if _lazy_own(event, args, inside):
        return  # a standard module's own (lazy) import of the standard library, within a call the test made; any
        # other module a standard function imports on the test's behalf is judged at its line (GPT on eeed58f, F5)
    if any(m.startswith("importlib") for m, _ in inside) and not (
            event in AUDIT_JUDGED and AUDIT_JUDGED[event][0] in ("write", "launch")):  # those: judged below, as such
        # the import machinery, on the test's behalf: judged as the import at this line, by what it loads
        if event == "exec" and inside[0][0].startswith("importlib") and hasattr(args[0], "co_filename"):
            loaded = args[0].co_filename
            if _audit_class(loaded)[0] == "code":
                _audit_code(loaded)
            _audit_record({"event": event, "kind": "import", "class": c, "file": filename, "line": line,
                           "loaded": os.path.realpath(loaded) if not loaded.startswith("<") else loaded,
                           "loaded_class": _audit_class(loaded)[0], "loaded_module": _audit_class(loaded)[1]})
        elif event == "import":
            _audit_record({"event": event, "kind": "import", "class": c, "file": filename, "line": line,
                           **_import_fields(args)})
        return  # the reads, compiles and loads of the import itself, and what a standard module's body does
    if event == "socket.bind" and _bind_form(args) != "name":
        if _bind_form(args) == "other":  # neither an Internet nor an AF_UNIX address: not judged, refused (F4)
            _audit_record({"event": event, "class": c, "file": filename, "line": line, "kind": "unknown",
                           "inside": [f"{s_}.{n}" for s_, n in inside][:4], "args": repr(args)[:200]})
        return  # an Internet or abstract socket: no name
    change = None  # a removal, or a mode or owner change: its own call, never a step of another shutil call (that
    if event in NAME_CHANGES and all(f == ("shutil", event[len("shutil."):]) for f in inside  # call's event covers
                                     if f[0] == "shutil"):  # its steps: copytree's copystat, move's rmtree), F4
        change = _name_change(event, args)
        op = _OPS.get(threading.get_ident())  # the wrapped call this is the act of: its return, its completion
        if op is not None and op[0] is None:
            op[0] = change["op"] = os.urandom(6).hex()
    outer = inside[-1] if inside else None
    if outer and (outer[0] == "shutil" and outer[1] in AUDIT_SHUTIL and not (
            event == "shutil." + outer[1] or outer[1] in ("copy", "copy2") and event == "shutil.copyfile")
            or outer[0] == "tempfile" and event not in ("tempfile.mkstemp", "tempfile.mkdtemp")
            or outer[0] == "subprocess" and event != "subprocess.Popen"):  # its pipes and os.devnull
        _audit_record({"event": event, "kind": "within", "within": f"{outer[0]}.{outer[1]}", "class": c,
                       "file": filename, "line": line, **(change or {})})  # tempfile's own removal: checked (F4)
        return  # one step of the shutil, tempfile or subprocess call the test made: that call's event is judged
    if c == "code":
        _audit_code(filename)
    rec = {"event": event, "class": c, "file": filename, "line": line,
           "inside": [f"{s}.{n}" for s, n in inside][:4], "caller": _audit_caller(at_frame)}
    if event in AUDIT_JUDGED:
        kind, k = AUDIT_JUDGED[event]
        if event == "open":
            path, mode, flags = args
            writes = (bool(set(mode) & set("wax+")) if isinstance(mode, str) else
                      bool((flags or 0) & AUDIT_WRITE_FLAGS))
            if not writes:
                return  # a read
            if isinstance(path, int):
                rec.update(kind="recorded", why="a descriptor opened earlier (its own open was judged there)")
                _audit_record(rec)
                return
            rec["destroys"] = not isinstance(flags, int) or bool(flags & (os.O_TRUNC | os.O_CREAT))  # what opening
            # alone can do to the file: truncate it, or create it (GPT on 7f43e1a, F1); unknown flags: both
        rec["kind"] = kind
        if kind == "write" and isinstance(args[k], int):  # os.ftruncate's descriptor, say: judged where it was opened
            rec.update(kind="recorded", why="a descriptor opened earlier (its own open was judged there)")
            _audit_record(rec)
            return
        if kind == "write":
            rec["path"] = os.fsdecode(args[k]) if isinstance(args[k], (str, bytes, os.PathLike)) else repr(args[k])
            if isinstance(args[k], (str, bytes, os.PathLike)):
                rec["resolved"] = os.path.realpath(rec["path"])  # where it lands, from this process's directory
                rec["absolute"] = _entry(rec["path"])  # the name it acts on, its last link unfollowed (F1), its
                # directory reached as the kernel reaches it (GPT on 7f43e1a, F2)
                sync = _SYNC.get(threading.get_ident())
                rec["file_id"], err = _ident(rec["resolved"])  # the file its path names as it opens, if any,
                if err:  # whatever its suffix (GPT on ebcdba2, F4; on ea76fca, F4)
                    rec["file_id_error"] = err
                opening = _OPENS.get(threading.get_ident()) if event == "open" else None  # the wrapped open this
                if opening is not None and opening[0] is None:  # is: the file it opened (GPT on 7cc1cbf, F4)
                    opening[0] = rec["open"] = os.urandom(6).hex()
                if sync is not None and event == "open":  # inside a synchronous write, whatever its suffix (F1):
                    rec["write"], rec["sync"] = sync[0], sync[1]  # its call's token; completed at its return
                elif rec["resolved"].endswith(".py") and at_frame is not None:  # its bytes, once written (F3),
                    rec["write"] = os.urandom(6).hex()  # bound to this write: its token (GPT on c53d5cc, F3)
                    _WRITTEN.setdefault(id(at_frame), set()).add((rec["resolved"], rec["write"]))
            op = _OPS.get(threading.get_ident())  # the wrapped call this event is the act of: its return is the
            if op is not None and op[0] is None and event in OPS_EVENTS:  # write's completion (GPT on 7cc1cbf, F1)
                op[0] = rec["op"] = os.urandom(6).hex()
            if event in ("shutil.copyfile", "shutil.move", "shutil.copytree", "os.link", "os.symlink", "os.rename"):
                rec["source"] = os.fsdecode(args[0]) if isinstance(args[0], (str, bytes, os.PathLike)) else None
                rec["source_id"], err = _ident(rec["source"])  # the file it links, moves or copies (F5)
                if err:
                    rec["source_id_error"] = err
                if event in ("os.rename", "shutil.move", "os.link"):  # the names it takes away or links, here, in
                    try:  # this process, before the call: never resolved later or elsewhere (GPT on 7f43e1a, F3)
                        rec["source_names"] = [_entry(rec["source"]), os.path.realpath(rec["source"])]
                    except (TypeError, ValueError, OSError) as e:
                        rec["source_names_error"] = type(e).__name__  # none: its source is unknown
            if event in ("os.rename", "os.link", "os.symlink") and any(
                    isinstance(a, int) and a != -1 for a in args[2:]):  # a name relative to a directory descriptor
                rec["dir_fd"] = True  # is not one this process's directory gives: unknown (GPT on 7f43e1a, F3)
        elif kind == "launch":
            if event == "subprocess.Popen":
                rec["argv"] = _audit_argv(args[1])
                rec["executable"] = os.fsdecode(args[0]) if args[0] is not None else None
                rec["unhooked"] = _audit_unhooked(args[3])
                rec["hook_ready"] = _audit_hook_ready(args[3])
                rec["python"] = sys.executable
                rec["python_id"] = _AUDIT.get("python_id")
                rec["spawn"] = _AUDIT["spawning"].get(threading.get_ident())
                rec["tests"] = _audit_frames(frame)
                rec["begins"] = time.monotonic_ns()  # before its identity and digest reads (GPT on 7cc1cbf, F1)
                rec.update(_launch_identity(args[0], rec["argv"], args[2], args[3]))
            else:
                rec["argv"] = [repr(a)[:200] for a in args[:2]]
        elif kind == "exec":
            code = args[0]
            rec["code"] = getattr(code, "co_filename", None) or (code[:200] if isinstance(code, str) else
                                                                 repr(code)[:80])
        elif kind == "import":
            rec.update(_import_fields(args))
        if kind in ("write", "launch") and rec["caller"] and rec["caller"][0] == "repo":
            rec["forwarded"] = _audit_forwarded(at_frame, rec)
        _audit_record(rec)
    elif event in AUDIT_RECORDED:
        rec["kind"] = "recorded"
        rec.update(change or {})
        _audit_record(rec)
    else:
        rec.update(kind="unknown", args=repr(args)[:200])
        _audit_record(rec)


def _lazy_own(event: str, args, inside: list) -> bool:
    """A standard module's own (lazy) import of the standard library, within a call a test made: an import event of
    a standard name (or the pinned absent fallback, _stdlib_own), or a load whose file is the standard library's,
    by its path (positively verified, _audit_class), made by a standard module's body or function, not the import
    machinery alone. Never an installed package (site-packages): its load is judged at the test's line like any
    other module a standard function imports on the test's behalf (GPT on f8771df, F7). An import event that
    carries a file (an extension module's load) is a load: the standard library's own only when that file is under
    the standard library's paths, whatever its name (GPT on c53d5cc, F6)."""
    importer = next((m for m, _ in inside if m not in IMPORT_MACHINERY), None)  # a standard module's own body or
    # function (importlib.util's body importing importlib._abc), not the machinery doing the import itself
    if event not in ("import", "exec") or importer is None or not (event == "import" or any(
            m.startswith("importlib") for m, _ in inside)):
        return False
    if event == "import":
        loaded = _import_file(args)
        if loaded is not None:  # a load, by its file: never by its name alone (F6)
            return _audit_class(loaded)[0] == "stdlib" and _stdlib_own(str(args[0]))
        return _stdlib_own(str(args[0]))
    return _audit_class(getattr(args[0], "co_filename", None) or "<?>")[0] == "stdlib"


def _import_file(args) -> str | None:
    """The file an import audit event names (args[1]: an extension module's, as _imp.create_dynamic loads it), or
    None (an import statement's event, before anything is found)."""
    f = args[1] if len(args) > 1 else None
    return os.fsdecode(f) if isinstance(f, (str, bytes, os.PathLike)) else None


def _import_fields(args) -> dict:
    """An import event's record fields: the module it names, and for a load (a file named: F6) that file, its class
    by its path, and the module's own name."""
    out = {"module": str(args[0])}
    loaded = _import_file(args)
    if loaded is not None:
        out.update(loaded=os.path.realpath(loaded), loaded_class=_audit_class(loaded)[0], loaded_module=str(args[0]))
    return out


def _audit_forwarded(frame, rec: dict) -> bool:
    """Forwarding evidence for an effect inside a function the code under test called (GPT on eeed58f, F4): a write's
    destination, or a launch's whole command, is a value that code passed in, unchanged since the function's entry
    (_entry_values, taken by the trace when the frame started). The event is the operation forwarded; anything else
    the function does is its own effect."""
    entry = _ENTRY.get(id(frame))
    if not entry:
        return False
    if rec.get("kind") == "write":
        target = os.path.realpath(str(rec.get("path", "")))
        return any(isinstance(v, str) and os.path.realpath(v) == target for v in entry)
    return tuple(rec.get("argv") or ()) in [v for v in entry if isinstance(v, tuple)]


def _audit_argv(argv) -> list[str]:
    return [os.fsdecode(a) if isinstance(a, (str, bytes, os.PathLike)) else repr(a)
            for a in (argv if isinstance(argv, (list, tuple)) else [argv])]


def _audit_unhooked(env) -> bool:
    """A child given this environment cannot run the hook (its PYTHONPATH lacks the trace's site directory)."""
    return env is not None and _AUDIT["site"] not in str(env.get("PYTHONPATH", "")).split(os.pathsep)


HOOK_ENV = ("PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE")  # the PYTHON* variables a
# hook-ready environment may set: none of them chooses or runs code before site (#187's trial of 6208d75)


def _hook_path(site: str, outer: str | None) -> str:
    """The PYTHONPATH a traced process gives its children: the trace's site directory first, then the outer one's
    entries, never an empty entry (an empty entry is the working directory, searched before the standard library:
    an encodings package there runs before site, and so before the hook's first record: #187's trial of 6208d75)."""
    return os.pathsep.join([site, *[e for e in (outer or "").split(os.pathsep) if e]])


def _audit_hook_ready(env) -> bool:
    """A Python child given this environment (env=, else this process's own), with no interpreter option, writes the
    hook's starting record before any code but its interpreter's own startup runs: its PYTHONPATH is exactly the
    trace's site directory (no other entry, an empty one included), its trace directory is this one, and it sets no
    PYTHON* variable but HOOK_ENV (#187's trial of 6208d75). Limit, as for every child: what CPython runs before
    site imports sitecustomize (the installed interpreter's own .pth files) is outside the evidence."""
    try:
        items = {os.fsdecode(k): os.fsdecode(v) for k, v in (os.environ if env is None else env).items()}
    except (AttributeError, TypeError, ValueError):
        return False
    trace = items.get("HOLDSHORT_ACT_TRACE")
    return (items.get("PYTHONPATH") == _AUDIT["site"] and trace is not None
            and os.path.join(trace, "site") == _AUDIT["site"]
            and all(k in HOOK_ENV for k in items if k.startswith("PYTHON")))


def _audit_code(filename: str):
    """Record, once per process and file, the text of code that is no repository's: matched to the scripts the
    inventory judges (audit_problems)."""
    if filename in _AUDIT["seen"]:
        return
    _AUDIT["seen"].add(filename)
    text = None if filename.startswith("<") else _audit_text(filename)
    _audit_record({"event": "code", "file": filename, "text": text})


def _site_dirs() -> list[str]:
    import site
    try:
        return [*site.getsitepackages(), site.getusersitepackages()]
    except AttributeError:  # a virtual environment's old site module
        return []


SPAWN_FAILURES = {  # what a start that fails may raise, for a command judged UNSTARTABLE (GPT on f8771df, F6)
    "FileNotFoundError": "no program of that name",
    "PermissionError": "a file that is not executable",
    "NotADirectoryError": "a path through a file",
}


def _child_env(env, case: str, spawn: str | None = None):
    """The environment a hooked child is given, carrying the case of the thread that launches it: the child's
    events and acts are that case's, never the row open when it runs (GPT on f8771df, F5); and the token of the
    launch that starts it, which its startup records name (never a pid the system may reuse: GPT on dd618a0, F1).
    Unchanged for a child that does not keep the trace, or an environment of bytes."""
    base = os.environ if env is None else env
    if "HOLDSHORT_ACT_TRACE" not in base or not all(isinstance(k, str) for k in base):
        return env
    out = dict(base)
    out["HOLDSHORT_ACT_CASE"] = case
    if spawn is not None:
        out["HOLDSHORT_ACT_SPAWN"] = spawn
    return out


def _audit_execute_child(self, *args, **kwargs):
    """subprocess.Popen._execute_child as the hook installs it: every child's start is recorded under the token its
    subprocess.Popen record carries, with the child's pid once it started, or that it did not start (an attempted
    launch, no child: GPT on eeed58f, F2)."""
    me = threading.get_ident()
    token = os.urandom(6).hex()
    _AUDIT["spawning"][me] = token
    if len(args) > 6:  # (args, executable, preexec_fn, close_fds, pass_fds, cwd, env, ...): its initiating case
        args = (*args[:6], _child_env(args[6], _case(), token), *args[7:])
    elif "env" in kwargs:
        kwargs["env"] = _child_env(kwargs["env"], _case(), token)
    try:
        _AUDIT["execute_child"](self, *args, **kwargs)
    except BaseException as e:  # a start that failed: what it raised, never "error" (a record the hook could not
        _audit_record({"event": "spawn", "spawn": token, "ok": False, "raised": type(e).__name__})  # make: F6)
        raise
    finally:
        _AUDIT["spawning"].pop(me, None)
    self._holdshort_spawn = token  # its exit is recorded under this launch's token, never a pid alone (GPT on c53d5cc,
    _audit_record({"event": "spawn", "spawn": token, "ok": True, "child": self.pid})  # F1)
    try:  # the keeper's launch: its reports, as host_execution reads them, are observed (GPT on ea76fca, F1)
        if _keeper_form(_audit_argv(args[0]) if args else None):
            _AUDIT.setdefault("keepers", set()).add(token)
            frame = sys._getframe(1)
            while frame is not None:
                if str(frame.f_globals.get("__file__", "")).replace(os.sep, "/").endswith("/tools/host_execution.py"):
                    _keeper_observe(frame.f_globals)
                    break
                frame = frame.f_back
    except Exception:
        pass


_KEEPER_RUNS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # a keeper run's report reader: [its keeper
# launch's token, the reports recorded so far] (GPT on ea76fca, F1; the coordinator's option R)
_OBSERVED: set = set()  # the host_execution classes whose methods the hook observes (each wrapped once)


def _keeper_form(argv) -> bool:
    """argv in the keeper's launch form, as production makes it: <python> -E -s <tree>/tools/host_keeper.py REPORT
    CONTROL LC_CTYPE -- <command> (host_execution's keeper launch). The matcher verifies the rest (the interpreter's
    and the script's identity and bytes: _keeper_launch); this only picks the launches whose reports are observed."""
    argv = [os.fsdecode(a) if isinstance(a, (bytes, os.PathLike)) else a for a in (argv or [])]
    return (len(argv) >= 9 and argv[1:3] == ["-E", "-s"] and isinstance(argv[3], str) and argv[7] == "--"
            and argv[3].replace(os.sep, "/").endswith("/" + KEEPER))


def _keeper_observe(names: dict) -> None:
    """Observe, without changing, the keeper's reports as host_execution (the module whose globals names are) reads
    them: _KeeperRun.__init__ binds a run's report reader to the keeper's Popen, and so to that launch's token;
    _Reports.next returns each report line, parsed; _Reports.close ends the reader. The wrappers call the original
    first and return its value, or let its exception through, unchanged. Only then, and only for a reader bound to a
    recorded keeper launch, every read is recorded under that launch's token: its outcome (a report, a timeout
    (None), empty ({}: the keeper's end or an unreadable line, with the reader's end flag), or an exception) and its
    seq, the count of reads recorded so far, taken only once its record was written whole. At close, a closing
    record says how many reads there were and how many were recorded: a missing closing record, or a count that does
    not match, leaves that launch's observation incomplete (flagged where its evidence is needed). A recording failure
    is swallowed and leaves no evidence (GPT on ea76fca, F1, F2, F3; the coordinator's option R; GPT on 7cc1cbf,
    F2)."""
    run, reader = names.get("_KeeperRun"), names.get("_Reports")
    if not (isinstance(run, type) and isinstance(reader, type)) or id(reader) in _OBSERVED:
        return
    real_init, real_next, real_close = run.__init__, reader.next, reader.close

    def __init__(self, keeper, control, reports, *args, **kwargs):
        real_init(self, keeper, control, reports, *args, **kwargs)
        try:
            token = getattr(keeper, "_holdshort_spawn", None)
            if token is not None and token in _AUDIT.get("keepers", ()):
                _KEEPER_RUNS[reports] = [token, 0, 0, False]  # token, recorded, reads, closed
        except Exception:
            pass

    def observed(self, fields: dict) -> None:
        try:
            slot = _KEEPER_RUNS.get(self)
            if slot is None or slot[3]:
                return
            slot[2] += 1
            _audit_record({"event": "keeper_read", "spawn": slot[0], "seq": slot[1] + 1, **fields})
            slot[1] += 1  # only once its record is written whole
        except Exception:
            pass

    def next(self, *args, **kwargs):
        try:
            out = real_next(self, *args, **kwargs)
        except BaseException as e:
            observed(self, {"outcome": "raised", "error": type(e).__name__})
            raise
        if out is None:
            observed(self, {"outcome": "timeout"})
        elif isinstance(out, dict) and out:
            observed(self, {"outcome": "report", "report": out})
        elif isinstance(out, dict):
            observed(self, {"outcome": "empty", "eof": bool(getattr(self, "_eof", None))})
        else:
            observed(self, {"outcome": "other", "value": repr(out)[:80]})
        return out

    def close(self, *args, **kwargs):
        try:
            return real_close(self, *args, **kwargs)
        finally:
            try:
                slot = _KEEPER_RUNS.get(self)
                if slot is not None and not slot[3]:
                    slot[3] = True
                    _audit_record({"event": "keeper_observed", "spawn": slot[0], "reads": slot[2],
                                   "recorded": slot[1]})
            except Exception:
                pass
    functools.update_wrapper(__init__, real_init)
    functools.update_wrapper(next, real_next)
    functools.update_wrapper(close, real_close)
    _OBSERVED.update({id(run), id(reader)})
    run.__init__, reader.next, reader.close = __init__, next, close


KEEPER_CLEANUPS = ("verified", "not-verified", "failed", "none-left")  # host_execution's VERIFIED, NOT_VERIFIED,
# FAILED and NONE_LEFT (tools/host_execution.py:145-148): the cleanup reports _keeper_cleanup accepts (:1258-1262)


def _keeper_line(line) -> str | None:
    """The kind of one keeper report, by its exact shape and types as tools/host_keeper.py writes it (:92, :168,
    :176, :189, :211, :214), or None for any other (GPT on 7cc1cbf, F2)."""
    if not isinstance(line, dict):
        return None
    keys = set(line)

    def num(v) -> bool:
        return type(v) is int
    if keys == {"keeper"} and num(line["keeper"]):
        return "hello"
    if keys == {"error", "errno", "strerror", "filename"} and isinstance(line["error"], str) and num(
            line["errno"]) and isinstance(line["strerror"], (str, type(None))) and isinstance(
            line["filename"], (str, type(None))):
        return "error"
    if keys == {"pid"} and num(line["pid"]):
        return "pid"
    if keys == {"exit"} and num(line["exit"]):
        return "exit"
    if (keys == {"cleanup", "detail", "exit"} and line["cleanup"] in KEEPER_CLEANUPS
            and isinstance(line["detail"], str) and (line["exit"] is None or num(line["exit"]))):
        return "cleanup"
    return None


def _audit_reaped(real):
    """subprocess.Popen.wait or poll as the hook installs it: once the child's exit status is known, it is recorded,
    once, under the token of the launch that started it (termination evidence for a child stopped before its code
    ran: GPT on f8771df, F1; bound to the launch, not to a pid the system may reuse: GPT on c53d5cc, F1)."""
    def reaped(self, *args, **kwargs):
        try:
            return real(self, *args, **kwargs)
        finally:
            if _AUDIT and self.returncode is not None and not getattr(self, "_holdshort_exit", False):
                self._holdshort_exit = True
                try:
                    _audit_record({"event": "exit", "child": self.pid, "status": self.returncode,
                                   "spawn": getattr(self, "_holdshort_spawn", None)})
                except Exception:
                    pass
    return reaped


_AUDIT_WRAPPERS = {_audit_execute_child.__code__, _audit_sync(None, "").__code__,
                   _audit_sync_open(None).__code__, _audit_op(None, 0).__code__,
                   _audit_opened(None).__code__}  # the hook's own frames


def audit_install(out_dir: str, root: str, files, child: bool, proc: str | None = None):
    """Install the hook: records to out_dir/audit-<pid>.jsonl (a forked child keeps the parent's file: each record
    carries its pid). Every child this process starts names it (HOLDSHORT_ACT_PROC, its token) and is recorded with
    its pid (_audit_execute_child); a child that installs the hook records a handshake naming its parent's token and
    pid, after the hook is in place: a started Python child with no handshake ran unchecked (GPT on eeed58f, F2).
    The handshake also names the token of the launch that started it (HOLDSHORT_ACT_SPAWN, taken out of the
    environment so no process it starts inherits it), and every record carries this process's own token (proc,
    the one its startup record already gave): startup, main code and end are matched by those tokens, never by a
    pid (GPT on dd618a0, F1)."""
    import subprocess
    import sysconfig
    paths = sysconfig.get_paths()
    parent = os.environ.get("HOLDSHORT_ACT_PROC") if child else None
    launch = os.environ.pop("HOLDSHORT_ACT_SPAWN", None)
    _AUDIT.update(
        fd=os.open(os.path.join(out_dir, f"audit-{os.getpid()}.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                   0o600),
        root=os.path.realpath(root), files=frozenset(files), child=child, busy=set(), classes={}, seen=set(),
        python_id=_ident(os.path.realpath(sys.executable))[0],  # the tracing interpreter, by identity (F2)
        proc=proc or os.urandom(8).hex(),
        main=None, site=os.path.join(out_dir, "site"),
        stdlib=tuple({os.path.realpath(paths[k]) + os.sep for k in ("stdlib", "platstdlib")}),
        third=tuple({os.path.realpath(p) + os.sep for p in [paths["purelib"], paths["platlib"], *_site_dirs()]}),
        tools=frozenset({__file__, os.path.realpath(__file__), os.path.join(out_dir, "site", "sitecustomize.py")}),
        spawning={}, execute_child=subprocess.Popen._execute_child)
    os.environ["HOLDSHORT_ACT_PROC"] = _AUDIT["proc"]
    subprocess.Popen._execute_child = _audit_execute_child
    subprocess.Popen.wait = _audit_reaped(subprocess.Popen.wait)
    subprocess.Popen.poll = _audit_reaped(subprocess.Popen.poll)
    import pathlib
    for name in SYNC_WRITES:  # the synchronous writes: their completion is their own (GPT on dd618a0, F3)
        setattr(pathlib.Path, name, _audit_sync(getattr(pathlib.Path, name), "Path." + name))
    pathlib.Path.open = _audit_sync_open(pathlib.Path.open)  # their file, by identity (GPT on ebcdba2, F4)
    originals = [(getattr(module, name), module, name) for (module, name) in OPS_CALLS]
    for (module, name), k in OPS_CALLS.items():  # their completion (GPT on 7cc1cbf, F1)
        setattr(module, name, _audit_op(getattr(module, name), k))
    import tempfile
    _rebind_captured(tempfile, originals)  # tempfile's own references to them, taken when it was imported
    builtins.open = io.open = _audit_opened(io.open)  # the file each open opened, by its descriptor (F4)
    os.open = _audit_opened(os.open)
    accessor = getattr(pathlib, "_NormalAccessor", None)  # Python 3.10: pathlib's own reference to io.open
    if accessor is not None and getattr(accessor, "open", None) is not None:
        accessor.open = staticmethod(builtins.open)
    for name in ("unlink", "rmdir", "chmod", "lchmod", "rename", "replace", "link", "symlink", "mkdir"):  # its refs to
        if accessor is not None and getattr(accessor, name, None) is not None and hasattr(os, name):  # the wrapped
            setattr(accessor, name, staticmethod(getattr(os, name)))  # calls: their completion (GPT on 7f43e1a, F4)
    sys.addaudithook(_audit_hook)
    _AUDIT["challenge"] = os.urandom(8).hex()  # sys.addaudithook can return without adding the hook (an existing
    sys.audit("holdshort.challenge", _AUDIT["challenge"])  # hook raising RuntimeError on its event): no answer from
    if _AUDIT.get("answered") != _AUDIT["challenge"]:  # the hook in place, no handshake, no start (GPT on 7cc1cbf, F3)
        raise RuntimeError("the audit hook did not answer its challenge: it is not in place")
    if child:
        _audit_record({"event": "handshake", "parent": parent, "spawn": launch if child else None,
                       "ppid": os.getppid(), "hooked": True, "argv": list(getattr(sys, "orig_argv", [])),
                       "exe_id": _ident("/proc/self/exe")[0]})  # the image this process runs, as the kernel has it
        # (Linux, the proof's platform; elsewhere none, and the matcher refuses: GPT on ebcdba2, F3)


AUDIT_STDLIB_CODEGEN: dict[str, str] = {}  # pinned: a standard module whose own exec/compile a test call may cause


def _template_pattern(t: dict, root: str):
    """A script's text as it runs: its code, each field the repr of one of the texts the inventory resolved for it
    ((kind, text) pairs; the fake root the resolver reads __file__ under read as the tree's own); a field it could
    not resolve, any string literal."""
    pattern = re.escape(t["code"])
    for s, values in zip(t["sentinels"], t["held"]):
        if values:
            alt = "|".join(re.escape(repr(text.replace(FAKE_ROOT, root))) for _, text in values)
        else:
            alt = r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\""
        pattern = pattern.replace(re.escape(repr(s)), f"(?:{alt})", 1)
    return re.compile(pattern, re.S)


def _python(r: dict) -> int | None:
    """The index after the interpreter and LAUNCH_FLAGS of a launch of this Python, else None: its argv[0] by the
    identity the hook took as the launch was made (named_id: the file argv[0] names, resolved in the child's
    directory or on its PATH), equal to the tracing interpreter's (python_id, taken as the hook was installed); never
    a path resolved in the matcher's directory (GPT on c53d5cc, F2; on dd618a0, F2)."""
    argv, named, python = r.get("argv") or [], r.get("named_id"), r.get("python_id")
    if not argv or named is None or python is None or list(named) != list(python):
        return None
    k = 1
    for flags in LAUNCH_FLAGS:
        if tuple(argv[k:k + len(flags)]) == flags:
            k += len(flags)
    return k


def _script_operand(argv: list) -> str | None:
    """The script a Python command runs (python [flags] <file> ...), or None (-c, -m, stdin, none)."""
    k = 1
    while k < len(argv) and argv[k].startswith("-") and argv[k] != "-c":
        k += 2 if argv[k] in ("-X", "-W") else 1
    return None if k >= len(argv) or argv[k] in ("-c", "-m", "-") else argv[k]


def _file_id(path: str | None) -> list | None:
    """A file's identity (st_dev, st_ino), taken now: what a launch's program is, whatever spelling named it and
    wherever the matcher runs (GPT on dd618a0, F2). None when there is no such file (no path, ENOENT, ENOTDIR); any
    other failure is raised, never taken for an absence (GPT on ea76fca, F3)."""
    if path is None:
        return None
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return [st.st_dev, st.st_ino]


def _ident(path: str | None) -> tuple:
    """(_file_id(path), None), or (None, the error's name) when the identity is unknown: recorded as such (F3)."""
    try:
        return _file_id(path), None
    except (OSError, ValueError) as e:
        return None, type(e).__name__


def _lookup(name: str, where: str, entries: list, dir_fd: int | None = None) -> tuple:
    """(the real path of the program a child given name would run, "found"), or (None, "absent") when every
    candidate (the one path, or name in each of the child's absolute PATH entries) is missing (ENOENT, ENOTDIR): a
    positive absence; or (None, "unknown"): a candidate present but not an executable file, or any other error (GPT on
    ea76fca, F3). A name with a separator is looked up as the child spells it: a relative one from dir_fd, the
    directory the child enters (else from this process's working directory, the one it inherits), never joined to
    where's spelling (GPT on 6208d75, F2)."""
    import stat
    path = os.sep in name or (os.altsep and os.altsep in name)
    candidates = ([(name, None if os.path.isabs(name) else dir_fd)] if path
                  else [(os.path.join(e, name), None) for e in entries])
    for c, fd in candidates:
        try:
            st = os.stat(c, dir_fd=fd)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            return None, "unknown"
        if stat.S_ISREG(st.st_mode) and os.access(c, os.X_OK, dir_fd=fd):
            return os.path.realpath(os.path.join(where, c)), "found"
        return None, "unknown"
    return None, "absent"


def _fd_sha(fd: int, size: int) -> str | None:
    """The sha256 of the bytes an open descriptor reads, from its start (the file it names, whatever its path names
    now: GPT on ea76fca, F6): exactly size bytes, the size its fstat gave, read with that bound; None when it has
    fewer, or more (GPT on 7cc1cbf, F5)."""
    h, at = hashlib.sha256(), 0
    while at < size:
        chunk = os.pread(fd, min(1 << 16, size - at), at)
        if not chunk:
            return None
        h.update(chunk)
        at += len(chunk)
    return None if os.pread(fd, 1, size) else h.hexdigest()


def _file_sha(path: str | None, dir_fd: int | None = None, expect: list | None = None) -> str | None:
    """The sha256 of the regular file path names, read as a completion reads it (COMPLETION_OPEN: never blocking on
    a FIFO, never through a last link, within COMPLETION_LIMIT, exactly its size); None for anything else (GPT on
    7cc1cbf, F5: the class, a launch's script digest and a line's written digest). A relative path with dir_fd: from
    that directory (GPT on 48447fa, F1). With expect, a launch's operand: read as the child's own lookup reads it (a
    last link followed), and only from a descriptor that is the object of that identity, the proved walk's; else
    None (GPT on 6208d75, F1). A completion's evidence never follows a last link."""
    flags = COMPLETION_OPEN if expect is None else COMPLETION_OPEN & ~getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
    except (OSError, TypeError, ValueError):
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > COMPLETION_LIMIT:
            return None
        if expect is not None and [st.st_dev, st.st_ino] != list(expect):
            return None
        return _fd_sha(fd, st.st_size)
    except OSError:
        return None
    finally:
        os.close(fd)


def _launch_identity(executable, argv: list, cwd, env) -> dict:
    """What a launch runs, as the child will see it (GPT on f8771df, F2), taken by the hook as the launch is made:
    its effective working directory (cwd=, else this process's); the program that runs (executable=, else argv[0]: a
    path with a separator resolved in that directory, a bare name on the PATH the child is given); the script it is
    told to run (its operand resolved in that directory, as the child resolves it) and that file's sha256 then; and,
    for a command after "--" (the keeper's), the same for that command's script. Real paths: the matcher never
    resolves a name in its own directory. The names each program and script is reached by (routes, script_routes)
    are walked as the kernel walks them, through the working directory as given (cwd=, a link in it included), not
    its real path (GPT on 7f43e1a, F2); a bare name's, every PATH candidate's up to the one found, or all of them
    when none is (GPT on 9449a74, F2); and the working directory itself, given or inherited, always, whatever the
    operands' spelling (GPT on 313010f, F3)."""
    import shutil
    given_cwd = os.fsdecode(cwd) if cwd is not None else None
    where = os.path.realpath(given_cwd if given_cwd is not None else os.getcwd())

    entered = None  # the directory the child enters (cwd=), opened by the very lookup its chdir makes: a relative
    if given_cwd is not None:  # name is walked and looked up from it, never joined to the cwd's spelling (GPT on
        try:  # 48447fa, F1)
            entered = os.open(given_cwd, os.O_PATH | os.O_DIRECTORY)
        except (OSError, ValueError):
            entered = None

    def walk(name: str) -> tuple:  # the names (and identities) a child given this working directory reaches name by
        if given_cwd is None or os.path.isabs(name):
            return _walk(name)
        return _walk(name, start=(entered, where)) if entered is not None else ([], [], [], False)

    def at(name: str, real: str | None) -> tuple:  # a relative name's identity, from the directory entered (F1)
        if given_cwd is None or os.path.isabs(name) or entered is None:
            return _ident(real)
        try:
            st = os.stat(name, dir_fd=entered)
            return [st.st_dev, st.st_ino], None
        except (FileNotFoundError, NotADirectoryError):
            return None, None
        except (OSError, ValueError) as e:
            return None, type(e).__name__
    known: dict = {}  # a resolved name's identity, taken from the directory entered (F1)
    search = None  # why a name's PATH search is not one this function models (GPT on c53d5cc, F2): refused

    routes: list = []  # the names the kernel's walk to each program passes through (_route): what a rename can
    # change (GPT on 7cc1cbf, F1; walked in the kernel's order, GPT on 7f43e1a, F2)
    script_routes: list = []  # the same for the script: relied on only where it runs unhooked (the keeper's)
    route_ids: list = []  # the identities of every directory and link those walks pass through (GPT on 9449a74, F1)
    script_route_ids: list = []
    route_files: list = []  # the identities of every other object they pass through (GPT on 313010f, F1)
    script_route_files: list = []
    unproved: list = []  # what a walk could not prove reachable (a missing component on its way, F3): refused

    def through(walked: tuple, names: list, ids: list, files: list):
        names.extend(walked[0])
        ids.extend(walked[1])
        files.extend(walked[2])
    here = _walk(given_cwd if given_cwd is not None else os.getcwd(), search=True)  # the working directory, as the
    # child's chdir spells it (no "/" appended: GPT on 48447fa, F1), a searchable directory (GPT on 56a5a29, F1); an
    # empty one given (cwd="") is invalid, an omitted one inherited; as
    through(here, routes, route_ids, route_files)  # given (or this process's), walked to a directory, always: a
    if not here[3]:  # dependency of the launch whatever its operands' spelling (GPT on 313010f, F3)
        unproved.append("cwd")

    def resolve(name, kind: str):
        nonlocal search
        if name is None:
            return None
        name = os.fsdecode(name)
        if os.sep in name or (os.altsep and os.altsep in name):
            walked = walk(name)
            through(walked, routes, route_ids, route_files)
            if not walked[3]:
                unproved.append(kind)
            real = os.path.realpath(os.path.join(where, name))
            known[real] = at(name, real)
            return real
        if env is not None and not any(k in env for k in ("PATH", b"PATH")):
            search = "the child's environment has no PATH (it would search the platform's default)"
            return None
        entries = os.get_exec_path(env)  # the PATH the child is given (env=, else this process's)
        relative = [e for e in entries if not os.path.isabs(e)]
        if relative:  # an empty or relative entry is searched in the child's directory, not this one
            search = f"a PATH entry that is not absolute ({relative[0]!r})"
            return None
        found = shutil.which(name, path=os.pathsep.join(entries))
        for entry in entries:  # every candidate the lookup tries, in order, up to the one it finds (all of them when
            candidate = os.path.join(entry, name)  # it finds none): an earlier one's absence, or its not being an
            walked = _walk_full(candidate)  # executable file, is what made the found one win, and the absence of all
            through(walked, routes, route_ids, route_files)  # of them is an absence (GPT on 9449a74, F2)
            if found is not None and candidate == found:
                if not walked[3]:
                    unproved.append(kind)
                break
            if not walked[3] and walked[4] not in (errno.ENOENT, errno.ENOTDIR):  # a candidate skipped part way is
                unproved.append(kind)  # supported only for a missing or non-directory component the raw lookup
                # confirms: its names walked to that component and the directories before it are its dependencies;
                # any other failure is no modeled skip (GPT on 48447fa, F3)
        else:
            through(_walk(found), routes, route_ids, route_files)
        return os.path.realpath(found) if found else None
    program = resolve(executable if executable is not None else (argv[0] if argv else None), "program")
    named = resolve(argv[0] if argv else None, "named")  # the program the command itself names, resolved the same way
    (program_id, e1), (named_id, e2) = known.get(program) or _ident(program), known.get(named) or _ident(named)
    out = {"cwd": where, "program": program, "named": named, "program_id": program_id,
           "named_id": named_id}  # what each is, by identity, as the launch was made (GPT on dd618a0, F2)
    if e1 or e2:
        out["identity_error"] = e1 or e2  # unknown, not absent: refused (F3)
    if search is not None:
        out["search"] = search

    def script(command, kind: str):
        operand = _script_operand(command)
        walked = walk(operand) if operand else ([], [], [], True)
        if kind == "script":  # the keeper's script, relied on where it runs unhooked; a forwarded command's script
            through(walked, script_routes, script_route_ids, script_route_files)  # is bound by its own recorded text
        if not walked[3]:  # in its hooked child, never by a walk (GPT on 313010f, F1)
            unproved.append(kind)
        if not operand:
            return None
        real = os.path.realpath(os.path.join(where, operand))
        known[real] = at(operand, real)
        ident = known[real][0]  # the proved walk's object: its bytes, read as the child's lookup reads them (a last
        relative = given_cwd is not None and not os.path.isabs(operand) and entered is not None  # link followed),
        digests[real] = (None if ident is None else _file_sha(operand, entered, expect=ident) if relative  # from
                         else _file_sha(real, expect=ident))  # the directory entered, of that object (GPT on
        return real  # 6208d75, F1)
    digests: dict = {}
    out["script"] = script(argv, "script")
    out["script_sha"] = digests.get(out["script"])
    out["script_id"] = (known.get(out["script"]) or (None, None))[0]  # its identity then: what a later write could
    # reach (F4)
    if "--" in argv:
        given = argv[argv.index("--") + 1:]
        out["forward_script"] = script(given, "forward_script")
        out["forward_sha"] = digests.get(out["forward_script"])
        out["forward_program"] = resolve(given[0] if given else None,  # the forwarded command's program, as the
                                         "forward_program")
        out["forward_program_id"], err = known.get(out["forward_program"]) or _ident(out["forward_program"])  # (F2)
        if given and search is None and out["forward_program_id"] is None:  # none: the lookup's own verdict, a
            first = os.fsdecode(given[0])  # positive absence only when every candidate is missing (GPT on ea76fca,
            lost = given_cwd is not None and entered is None and not os.path.isabs(first)  # F3); a relative operand
            out["forward_lookup"] = "unknown" if lost else _lookup(  # looked up from the directory entered, as the
                first, where, os.get_exec_path(env), entered if given_cwd is not None else None)[1]  # child spells
            # it (GPT on 6208d75, F2)
        out["forward_missing"] = out.get("forward_lookup") == "absent" and err is None
        if search is not None:
            out["search"] = search
    out["routes"], out["script_routes"] = sorted(set(routes)), sorted(set(script_routes))
    out["route_ids"] = sorted({tuple(i) for i in route_ids})
    if unproved:
        out["unproved"] = sorted(set(unproved))
    out["script_route_ids"] = sorted({tuple(i) for i in script_route_ids})
    out["route_files"] = sorted({tuple(i) for i in route_files})
    out["script_route_files"] = sorted({tuple(i) for i in script_route_files})
    if entered is not None:
        os.close(entered)
    return out


KEEPER = "tools/host_keeper.py"  # the one repository program the code under test runs without the hook (GPT on
# ea76fca, F1): production's form, `python -E -s <tree>/tools/host_keeper.py REPORT CONTROL LC_CTYPE -- <command>`


def _keeper_launch(x: dict | None, root: str, head: dict) -> bool:
    """A launch that is the verified keeper, exactly: the code under test's (class "repo") launch of the tracing
    interpreter (by identity) with -E -s, of KEEPER under the traced tree with the head's bytes as the launch was
    made, with its three arguments, "--" and a command. No other repository program is trusted to start or reap a
    command for the matcher (GPT on ea76fca, F1)."""
    argv = (x or {}).get("argv") or []
    if not x or x.get("kind") != "elsewhere" or not _python_program(x) or len(argv) < 9:
        return False
    if argv[1:3] != ["-E", "-s"] or argv[7] != "--" or not _repo_program(x, root, head):
        return False
    return os.path.relpath(x["script"], os.path.realpath(root)).replace(os.sep, "/") == KEEPER


def _repo_program(r: dict, root: str, head: dict) -> bool:
    """A launch made in a production frame (class "repo") of a repository program whose bytes, as the launch was made,
    are that file's at the head under proof (head: path -> sha256, taken before the run; never a path suffix): the
    keeper, started -E -s. Its own effects are production's, which layer B never judges, and it may run without the
    hook. Limit: what such a program starts is seen only if it keeps the hook (its children's handshakes name the
    process that started it, F3's launcher())."""
    path = r.get("script")  # its identity as the launch was made: resolved in the child's directory (F2)
    if r.get("class") != "repo" or path is None or not path.endswith(".py"):
        return False
    rel = os.path.relpath(path, os.path.realpath(root))
    return not rel.startswith("..") and r.get("script_sha") is not None and head.get(rel) == r["script_sha"]


def _stdlib_module(name: str) -> bool:
    return name.split(".")[0] in sys.stdlib_module_names


def _import_allowed(module: str, ds) -> bool:
    """An import event's module is one the line's import predictions give it (GPT on eeed58f, F5): a name they give,
    or a package of one (imported first); any standard module where the line imports by a name the inventory cannot
    resolve ("stdlib"); any where it loads a file ("file", its code judged as it loads). A module imported before,
    and so cached, raises no event: layer B cannot see that import, which the static judge alone covers."""
    for d in ds:
        if d == "file" or d == "stdlib" and _stdlib_module(module):
            return True
        if isinstance(d, frozenset) and any(module == n or n.startswith(module + ".") for n in d):
            return True
    return False


def _import_shown(ds) -> list:
    return sorted({x for d in ds for x in (d if isinstance(d, frozenset) else [d])})[:4]


NON_PYTHON_PROGRAMS: dict[str, str] = {}  # the programs other than the tracing interpreter a started launch may run,
# by real path (each identified at its launch by its recorded identity): none. Neither host suite starts any program
# but the tracing interpreter (directly, or handed to the keeper); the one other command they use is an UNSTARTABLE
# name, which starts nothing. Only the tracing interpreter is supported (GPT on ebcdba2, F2).


def _python_program(r: dict) -> bool:
    """A launch record whose program is the tracing interpreter, by identity alone: the identity the hook recorded
    as the launch was made (program_id, the file that runs) equals the tracing interpreter's (python_id, recorded as
    the hook was installed). Never a name or a spelling resolved in the matcher's filesystem (GPT on dd618a0, F2;
    on ebcdba2, F2: no basename test)."""
    ident, python = r.get("program_id"), r.get("python_id")
    return ident is not None and python is not None and list(ident) == list(python)


def _plain_program(r: dict, pinned: dict) -> bool:
    """A launch record whose program is a pinned non-Python program: its recorded real path is in pinned, and its
    recorded identity is not the interpreter's (GPT on ebcdba2, F2). Anything neither this nor _python_program is
    unknown, and refused."""
    return (r.get("program") in pinned and r.get("program_id") is not None
            and not _python_program(r))


def _given(command: str | None) -> str | None:
    """A -c command as its launch gave it: CPython reports it with one line break appended."""
    return command[:-1] if command and command.endswith("\n") else command


def _module_of(path: str, root: str) -> str:
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    rel = rel[:-3] if rel.endswith(".py") else rel
    return rel[:-9].replace("/", ".") if rel.endswith("/__init__") else rel.replace("/", ".")


def audit_problems(audit: list[dict], preds: dict[str, dict], root: str, head: dict | None = None,
                   non_python: dict | None = None) -> tuple[list[str], dict]:
    """(problems, counts): every test effect the traced run recorded that the inventory did not accept at its line
    (see AUDIT_JUDGED), every child whose main code is neither a repository file nor a script the inventory judges,
    and per test the counts of what was recorded only (AUDIT_RECORDED, and the steps of a shutil or tempfile call).
    preds: predictions() of each host suite (extra_predictions()); root: the traced tree.

    A script's effect stands at the script's line in the host file. A child a test launched is tied to that launch
    (the same command, given to the same case): its main code is judged as the script the inventory judged at the
    launch's line, so two scripts of one text at two lines, launched with different arguments, are never confused.
    A child the code under test launched (a test's command it runs, after "--") has no such tie: its code is matched
    to every script of its text, and an effect stands if it is accepted at one of their lines."""
    problems, counts = [], {}
    pinned = NON_PYTHON_PROGRAMS if non_python is None else non_python
    patterns = {(rel, i): _template_pattern(t, root) for rel, p in preds.items() for i, t in enumerate(p["templates"])}
    texts: dict[tuple, str | None] = {}
    mains: dict[tuple, dict] = {}
    popens: dict[tuple, dict] = {}  # (proc, pid, token): a subprocess.Popen record, the test's or another's
    writes: dict[str, list] = {}  # a resolved destination: the write records landing there
    spawns: dict[tuple, dict] = {}  # (proc, pid, token): a child's start, or its failure
    shas: dict[str, str] = dict(head or {})
    starts: dict[tuple, list] = {}  # (the launching process's token, the launch's token): its children's starts
    exits: dict[tuple, dict] = {}  # (the reaping process's token, the launch's token): its exit status (F1)
    written: dict[tuple, dict] = {}  # (process token, write token): that write's digest once its statement was done
    returned: dict[tuple, dict] = {}  # (process token, op token): a wrapped namespace call's return (F1)
    opened_by: dict[tuple, dict] = {}  # (process token, open token): the file a wrapped open opened (F4)

    def head_shas() -> dict:  # the repository's .py files as they were before the run (prove()), else read now
        if head is None and not shas:
            for dirpath, _, names in os.walk(root):
                for n in names:
                    if n.endswith(".py"):
                        full = os.path.join(dirpath, n)
                        with open(full, "rb") as f:
                            shas[os.path.relpath(full, root)] = hashlib.sha256(f.read()).hexdigest()
        return shas
    shakes: dict[str, list] = {}  # a child process's own token: its handshakes (its hook installed)
    by_launch: dict[tuple, list] = {}  # (the launching process's token, the launch's token): the handshakes naming it
    for r in audit:
        ev = r.get("event")
        if ev == "spawn":
            spawns[(r.get("proc"), r["pid"], r.get("spawn"))] = r
        elif ev == "handshake":  # by tokens, never by pids the system may reuse (GPT on dd618a0, F1)
            shakes.setdefault(r.get("proc"), []).append(r)
            by_launch.setdefault((r.get("parent"), r.get("spawn")), []).append(r)
        elif ev == "exit":  # a launch's end, by its token (GPT on c53d5cc, F1)
            exits[(r.get("proc"), r.get("spawn"))] = r
        elif ev == "written":  # one write's completion, by its process and its token (GPT on c53d5cc, F3)
            written.setdefault((r.get("proc"), r.get("write")), r)
        elif ev == "done" and r.get("op"):  # a namespace or truncating call's return, by its token (F1)
            returned.setdefault((r.get("proc"), r.get("op")), r)
        elif ev == "opened" and r.get("open"):  # the file an open opened, by its descriptor (GPT on 7cc1cbf, F4)
            opened_by.setdefault((r.get("proc"), r.get("open")), r)
        elif ev == "starting":  # began installing the hook; a handshake follows unless it stopped before its code
            starts.setdefault((r.get("parent"), r.get("spawn")), []).append(r)
        elif ev == "cpython.run_module":
            problems.append(f"AUDIT\t{r.get('case', '-')}\ta child ran -m {r.get('main')}: an entry mode the matcher "
                            "does not model (GPT on eeed58f, F2)")
        if ev == "cpython.run_command":  # its code as given (CPython runs it with a line break added)
            texts[(r.get("proc"), r["pid"], "<string>")] = _given(r["text"])
        elif ev in ("cpython.run_file", "code") and r.get("text") is not None:
            key = r["main"] if ev == "cpython.run_file" else r["file"]
            texts.setdefault((r.get("proc"), r["pid"], os.path.realpath(key) if not key.startswith("<") else key),
                             r["text"])
        if ev in ("cpython.run_command", "cpython.run_file"):  # one process, one main code: a second is an error,
            if (r.get("proc"), r["pid"]) in mains:  # never a replacement of the first (GPT on c53d5cc, F1)
                problems.append(f"AUDIT\t{r.get('case', '-')}\ta process (pid {r['pid']}) that recorded a second main "
                                "code: one process runs one (GPT on c53d5cc, F1)")
            else:
                mains[(r.get("proc"), r["pid"])] = r
        if ev == "subprocess.Popen" and r.get("kind") in ("launch", "elsewhere"):
            popens[(r.get("proc"), r["pid"], r.get("spawn"))] = r
        if r.get("kind") == "write" and r.get("resolved"):
            writes.setdefault(r["resolved"], []).append(r)
    launches = {(s.get("proc"), s.get("spawn")): s for s in spawns.values() if s.get("ok")}
    reports: dict[tuple, list] = {}  # (the launching process's token, the keeper launch's token): its reads (F1)
    observed: dict[tuple, list] = {}  # the same: its closing records (GPT on 7cc1cbf, F2)
    for r in audit:
        if r.get("event") == "keeper_read":
            reports.setdefault((r.get("proc"), r.get("spawn")), []).append(r)
        elif r.get("event") == "keeper_observed":
            observed.setdefault((r.get("proc"), r.get("spawn")), []).append(r)

    def keeper_outcome(s: dict | None) -> dict | None:
        """What the verified keeper reported for this launch of it, read as host_execution reads it (_supervise,
        _keeper_cleanup), when its observation is complete and coherent (GPT on ea76fca, F1, F2, F3; the
        coordinator's option R; GPT on 7cc1cbf, F2): one closing record whose counts of reads and of reads recorded
        both equal the reads recorded, numbered 1 to n; every report of production's exact shape (_keeper_line); and
        the reads in production's order: the hello naming the keeper's own pid (the launch's child), then either its
        error starting the command (the last read), or the command's pid, then an exit report or a timeout, then, for
        a cleanup (after a timeout always), at most one exit report and the cleanup report, the last read; at most one
        exit report in all, and the exits given agree. {"error": report} or {"pid", "exit"}; None for anything else
        (no reads, a gap, a duplicate, a lost record, another order, an empty read, a crash, a missing end)."""
        if s is None:
            return None
        key = (s.get("proc"), s.get("spawn"))
        found = sorted(reports.get(key, []), key=lambda r: r.get("seq", 0))
        ends, n = observed.get(key, []), len(found)
        if [r.get("seq") for r in found] != list(range(1, n + 1)) or len(ends) != 1 or n < 2:
            return None
        if ends[0].get("reads") != n or ends[0].get("recorded") != n:
            return None  # a read whose record was lost, the last one's included
        kinds = [_keeper_line(r.get("report")) if r.get("outcome") == "report" else r.get("outcome") for r in found]
        lines = [r.get("report") for r in found]
        if kinds[0] != "hello" or lines[0]["keeper"] != s.get("child"):
            return None
        if kinds[1] == "error":
            return {"error": lines[1]} if n == 2 else None
        if kinds[1] != "pid" or n < 3 or kinds[2] not in ("exit", "timeout"):
            return None
        rest = kinds[3:]
        if kinds[2] == "timeout" and rest not in (["cleanup"], ["exit", "cleanup"]):
            return None
        if kinds[2] == "exit" and rest not in ([], ["cleanup"]):
            return None
        exits = [line["exit"] for kind, line in zip(kinds, lines) if kind in ("exit", "cleanup")
                 and type(line["exit"]) is int]
        if not exits or len(set(exits)) != 1:
            return None
        return {"pid": lines[1]["pid"], "exit": exits[-1]}

    def hookless_end(r: dict, given: list, s: dict | None) -> bool:
        """A Python command the verified keeper was handed, whose child left no record at all, ran none of its own
        code when, by positive evidence, it would have written the hook's starting record before any (#187's trial of
        6208d75: the watchdog's 0.1 s timeout ended the command 0.09 ms after its start, before its interpreter
        reached site): the keeper launch's environment, which the keeper hands on with LC_CTYPE alone changed, was
        hook-ready as the launch was made (_audit_hook_ready); the command is the tracing interpreter given -c first,
        no other option (none skips site or the environment); and the keeper's own coherent report (keeper_outcome)
        gives the command's reaped status as a signal's. A started command writes its record first, before any
        import, and one whose hook fails exits HOOK_FAILED: with no record, a signal ended it before."""
        status = keeper_exit(s)
        return (r.get("hook_ready") is True and len(given) >= 3 and given[1] == "-c"
                and type(status) is int and status < 0)

    def keeper_exit(s: dict | None) -> int | None:
        """The verified keeper's own report of its command's reaped status for this keeper launch, from a coherent
        sequence: the forwarded child's end as the process that reaped it saw it (GPT on ea76fca, F1). None when it
        reported none (a keeper killed before its report: flagged)."""
        out = keeper_outcome(s)
        return out["exit"] if out and "exit" in out else None
    def established(x: dict) -> set | None:
        """The identities (st_dev, st_ino) a write reached, as established after it acted (GPT on 7cc1cbf, F4): an
        open's, the file its descriptor names (opened); a namespace or truncating call's, its source's and its
        destination name's once it returned (done); a mkstemp's, a new file (created exclusively). None when not
        established: unknown, never a known other file (no record, an error, an identity not read, a non-atomic copy
        that raised, an open that raised whose flags truncate or create: it may have done so before it failed, GPT on
        7f43e1a, F1). The empty set for a call that raised having changed nothing: an open whose flags neither
        truncate nor create (its event's "destroys", false), a rename, a link."""
        proc = x.get("proc")
        if x.get("event") == "open":
            o = opened_by.get((proc, x.get("open"))) if x.get("open") else None
            if o is None:
                return None
            if o.get("failed"):
                return set() if x.get("destroys") is False else None
            if not o.get("file_id"):
                return None
            return {tuple(o["file_id"])} | ({tuple(x["file_id"])} if x.get("file_id") else set())
        if x.get("event") == "tempfile.mkstemp":
            return set()
        after = returned.get((proc, x.get("op"))) if x.get("op") else None
        if after is None or x.get("source_id_error") or x.get("file_id_error") or x.get("dir_fd"):
            return None
        if after.get("failed"):
            return set() if x.get("event") in ("os.rename", "os.link", "os.symlink", "os.truncate") else None
        if not after.get("file_id"):
            return None
        return {tuple(i) for i in (x.get("file_id"), x.get("source_id"), after["file_id"]) if i}
    by_file: dict[tuple, list] = {}  # a file's identity: the writes that reached it, by any name (GPT on ebcdba2, F4)
    for found in writes.values():
        for x in found:
            done = written.get((x.get("proc"), x.get("write"))) if x.get("write") else None
            ids = {tuple(i) for i in (x.get("file_id"), x.get("source_id"), (done or {}).get("file_id")) if i}
            for ident in ids | (established(x) or set()):
                by_file.setdefault(ident, []).append(x)
    unknown = [x for found in writes.values() for x in found  # a write whose file is not established: it could be
               if established(x) is None]  # any, whatever its name or suffix (GPT on ea76fca, F5; on 7cc1cbf, F4)

    def launch_of(h: dict) -> tuple:
        """(the spawn record of the launch that started the process whose startup record h is, "direct" or
        "keeper"), or (None, None): the launch h names by its launching process's token and the launch's own token
        (GPT on dd618a0, F1). Direct: that launch's child is h's process. Through the keeper: that launch started
        the repository program (unhooked) whose child h's process is, and it is the keeper, verified as chain()
        verifies it (the code under test's launch, of a repository program whose bytes are the head's, handed a
        command after "--"); any other intermediate process is no ancestry the matcher accepts (GPT on ebcdba2,
        F1). Every caller, the main-code chain and the handshake-without-main closure alike, goes through here."""
        s = launches.get((h.get("parent"), h.get("spawn"))) if h.get("spawn") else None
        if s is None:
            return None, None
        x = popen_of(s)
        image = h.get("exe_id")  # the image the child runs, as its own hook read it: the program its launch
        if s.get("child") == h.get("pid") and s.get("pid") == h.get("ppid"):  # recorded, or no launch of it
            ok = x is not None and image is not None and list(image) == list(x.get("program_id") or [])
            return (s, "direct") if ok else (None, None)  # (GPT on ebcdba2, F3)
        if (s.get("child") == h.get("ppid") and x is not None and x.get("kind") == "elsewhere"
                and _keeper_launch(x, root, head_shas())
                and image is not None and list(image) == list(x.get("forward_program_id") or [])):
            return s, "keeper"
        return None, None

    def popen_of(s: dict | None) -> dict | None:
        return popens.get((s.get("proc"), s["pid"], s.get("spawn"))) if s else None
    for proc, found in sorted(shakes.items(), key=str):  # a hooked child's image is its launch's program (F3)
        for h in found:
            s = launches.get((h.get("parent"), h.get("spawn"))) if h.get("spawn") else None
            if s is not None and launch_of(h)[0] is None and h.get("exe_id") is not None:
                x = popen_of(s) or {}
                want = x.get("program_id") if s.get("child") == h.get("pid") else x.get("forward_program_id")
                if want is not None and list(h["exe_id"]) != list(want):
                    problems.append(f"AUDIT\t{h.get('case', '-')}\ta child (pid {h.get('pid')}) running an image "
                                    "other than the program its launch recorded: refused (GPT on ebcdba2, F3)")
    every_write = [w for found in writes.values() for w in found]
    changes = [r for r in audit if r.get("change")]  # removals, mode and owner changes (GPT on 7f43e1a, F4)

    def finished(w: dict) -> float | None:
        """When w is known to have ended: its synchronous write's verified completion, or its wrapped namespace
        call's return (returned), or its wrapped open's raising (opened, failed: no descriptor is left to write
        through, GPT on 7f43e1a, F1); else None: it stays live to the run's end, as an open descriptor can be written
        at any time (GPT on 7cc1cbf, F1)."""
        end = written.get((w.get("proc"), w.get("write"))) if w.get("write") and w.get("sync") else None
        if end is not None and end.get("sync") == w["sync"] and end.get("file_id") is not None:
            return end.get("t")
        end = opened_by.get((w.get("proc"), w.get("open"))) if w.get("open") else None
        if end is not None and end.get("failed"):
            return end.get("t")
        end = returned.get((w.get("proc"), w.get("op"))) if w.get("op") else None
        return end.get("t") if end is not None else None

    def unstable(r: dict, s: dict | None) -> str | None:
        """A traced write, rename or link, or a removal or a mode or owner change (NAME_CHANGES: its names, an ancestor
        of one, its identities, GPT on 7f43e1a, F4), reaching a program this launch relies on, from the launch's start
        (taken before its identities and digest were read) to its end (its exit, else the run's end), a write being live
        from its open to its completion (finished: else to the run's end): the program that runs and the one its command
        names, the forwarded command's program, and the verified keeper's own script. It reaches one by a name it is
        reached by (its real path, or a name the kernel's walk to it passes through, GPT on 7f43e1a, F2: routes; the
        keeper's script's, script_routes), by a directory above such a name (a namespace change), or by its identity:
        the write's destination's, before and after, and a rename's, a move's or a link's source's (a rename or a move
        also by its source's name; a copy only reads its source). Its launch-time snapshot is then no evidence of what
        ran (GPT on ea76fca, F4; on 7cc1cbf, F1)."""
        keeper = _keeper_launch(r, root, head_shas())
        paths = {p for p in (r.get("program"), r.get("named"), r.get("forward_program"),
                             r.get("script") if keeper else None) if p} | set(r.get("routes") or ()) | set(
            r.get("script_routes") or () if keeper else ())
        ids = {tuple(i) for i in (r.get("program_id"), r.get("named_id"), r.get("forward_program_id"),
                                  r.get("script_id") if keeper else None) if i}
        dirs = {tuple(i) for i in r.get("route_ids") or ()} | ({tuple(i) for i in r.get("script_route_ids") or ()}
                                                               if keeper else set())  # the directories walked (F1)
        files = {tuple(i) for i in r.get("route_files") or ()} | (  # every other object walked: links, earlier
            {tuple(i) for i in r.get("script_route_files") or ()} if keeper else set())  # candidates (313010f, F1)
        not_proved = set(r.get("unproved") or ()) & ({"cwd", "program", "named", "forward_program"} | (
            {"script"} if keeper else set()))
        if not_proved:  # a missing component on the way: its real path is no evidence it can be reached (F3)
            return f"the {min(not_proved)}'s name has a component that does not exist or is no directory at the launch"
        end = exits.get((s.get("proc"), s.get("spawn"))) if s else None
        lo, hi = r.get("begins", r.get("t", float("-inf"))), (end or {}).get("t", float("inf"))
        for w in every_write:
            t, over, known = w.get("t"), finished(w), established(w)
            if t is not None and t > hi or over is not None and over < lo:
                continue
            if known == set() and w.get("event") != "tempfile.mkstemp":
                continue  # a call that raised having changed nothing (an open: only by its flags, F1)
            names = {w.get("resolved"), w.get("absolute")}
            if w.get("event") in ("os.rename", "shutil.move"):  # takes its source's name away; a copy or a link only
                if not w.get("source_names"):  # reads its source (a link's alias: by identity). Its names as the
                    return f"{w.get('event')} of {w.get('source')} (its source's names not recorded)"  # process that
                names |= set(w["source_names"])  # moved it had them, never resolved here (GPT on 7f43e1a, F3)
            read = ({tuple(w["source_id"])} if w.get("source_id") and w.get("event") not in (
                "os.rename", "shutil.move", "os.link") else set())  # a copy's source: read, never changed
            names.discard(None)
            spaced = w.get("event") != "open"  # a namespace change reaches what lies under a directory it moves
            if names & paths or spaced and any(p.startswith(n.rstrip(os.sep) + os.sep) for n in names for p in paths):
                return f"{w.get('event')} of {w.get('resolved')}"
            if known is None:  # its file not established: it could be one this launch relies on (GPT on 7cc1cbf, F4)
                return f"{w.get('event')} of {w.get('resolved')} (its file not established)"
            against = ids | files if w.get("event") in ("open", "os.truncate", "tempfile.mkstemp") else (
                ids | dirs | files)  # a file
            # written, cut or made is never a directory: a directory's identity equal to its is that number reused
            if (({tuple(i) for i in (w.get("file_id"), w.get("source_id")) if i} | known) - read) & against:
                return f"{w.get('event')} of {w.get('resolved')} (by its identity)"
        for c in changes:  # a removal, or a mode or owner change, of a name walked or a program (GPT on 7f43e1a, F4)
            t, over = c.get("t"), finished(c)
            if t is not None and t > hi or over is not None and over < lo:
                continue
            end = returned.get((c.get("proc"), c.get("op"))) if c.get("op") else None
            if end is not None and end.get("failed") and c.get("event") in CHANGES_ATOMIC:
                continue  # one system call that raised: nothing changed
            what = f"{c.get('event')} of {c.get('target', 'a descriptor')}"
            if c.get("unknown") or end is not None and end.get("failed"):  # its target not known, or a tree's
                return f"{what} (its target not established)"  # removal that raised part way
            names = set(c.get("names") or ())
            if names & paths or any(p.startswith(n.rstrip(os.sep) + os.sep) for n in names for p in paths):
                return what
            if {tuple(i) for i in c.get("ids") or ()} & (ids | dirs | files):
                return f"{what} (by its identity)"
        return None
    for proc, found in sorted(shakes.items(), key=str):  # one process, one hook, one handshake
        if len(found) > 1:
            problems.append(f"AUDIT\t{found[0].get('case', '-')}\ta child (pid {found[0].get('pid')}) that recorded "
                            f"{len(found)} startup handshakes, not one (GPT on f8771df, F1)")

    def chain(main: dict) -> tuple:
        """(the launch that started this child, the command it gave, None), or (None, None, why not): one chain per
        child (GPT on f8771df, F1): its own process's one handshake; the spawn record of its parent naming its pid
        (or, through the keeper, the keeper's pid and the launch that started the keeper: the command after "--");
        that launch's subprocess.Popen record."""
        found = [h for h in shakes.get(main.get("proc"), []) if h.get("pid") == main["pid"]]
        if len(found) != 1:
            return None, None, f"{len(found)} startup handshakes in its own process, not one"
        s, how = launch_of(found[0])  # by tokens: the launch the handshake names (GPT on dd618a0, F1)
        x = popen_of(s)
        if how == "direct":
            return (x, x.get("argv"), None) if x is not None else (None, None, "no launch record of its start")
        if _keeper_launch(x, root, head_shas()):  # the verified keeper alone (GPT on ea76fca, F1)
            argv = x.get("argv") or []
            return x, (argv[argv.index("--") + 1:] if "--" in argv else None), None
        return None, None, "no launch started it"
    matched: dict[str, list] = {}

    def templates(text: str | None) -> list:
        if text is None:
            return []
        if text not in matched:
            matched[text] = [(rel, i) for (rel, i), pat in patterns.items() if pat.fullmatch(text)]
        return matched[text]

    repo_texts: dict[str, str | None] = {}

    def same_test(a: dict, b: dict) -> bool:
        return a.get("case", "-").split(" ")[0] == b.get("case", "-").split(" ")[0]

    def copy_of_repo(path: str, text: str | None, r: dict) -> bool:
        """A .py file outside the tree that is a copy of the code under test: its path ends with a repository file's
        path of at least two parts, and its text is that file's bytes as they were before the traced run (its pre-run
        digest, never the file as it stands now), or the bytes of an edited copy: the last write of that very path
        before the child ran (as carriers()) is the child's own case's (its full case key), at a pinned
        PRODUCTION_COPY_WRITES line, and the child ran exactly what that write left: the digest the hook took once
        that write's statement was done, recorded under that write's own token by its own process, before the
        child's main (a digest of another writer, or one taken after the child ran, is none). A name alone is no
        copy (GPT on eeed58f, F3; on f8771df, F3; on c53d5cc, F3). The write must be synchronous (SYNC_WRITES: its
        open inside one call that returns once the file is closed, its digest taken at that return), and no other
        write of that path may overlap it: another opened before its completion whose own synchronous completion
        is not before this write's open (a write with no such completion never ends). Any other form is refused
        (GPT on dd618a0, F3)."""
        if not path.endswith(".py") or text is None:
            return False
        ran = hashlib.sha256(text.encode("utf-8")).hexdigest()
        parts = PurePosixPath(path.replace("\\", "/")).parts
        for k in range(1, len(parts) - 1):
            rel = os.path.join(*parts[k:])
            if rel not in head_shas():
                continue
            if ran == head_shas()[rel]:
                return True
            before = [w for w in writes.get(os.path.realpath(path), [])
                      if w.get("t") is not None and r.get("t") is not None and w["t"] < r["t"]]
            if not before:
                continue
            w = max(before, key=lambda x: x["t"])
            where = at(w)
            if w.get("case") != r.get("case") or isinstance(where, str) or not any(
                    predicted(rel2, line, "copy-edit") for rel2, line in where):
                continue
            done = written.get((w.get("proc"), w.get("write"))) if w.get("write") else None  # that write's own
            if (done is not None and done.get("resolved") == os.path.realpath(path)  # completion, never another
                    and w.get("sync") and done.get("sync") == w.get("sync")  # writer's digest, at the return of a
                    and w["t"] <= done.get("t", -1) < r["t"] and done.get("sha") == ran  # synchronous write (F3)
                    and done.get("file_id") is not None and done.get("nlink") == 1  # one verified file, one
                    and w.get("file_id") in (None, done["file_id"])  # name, at completion (GPT on ebcdba2, F4)
                    and not overlapping(w, done, os.path.realpath(path))):
                return True
        return False

    def overlapping(w: dict, done: dict, path: str) -> bool:
        """Another write of path, or of the file w wrote by any name (its identity, from the open file: GPT on
        ebcdba2, F4), whose interval meets w's (its open to its completion): opened no later than w's completion,
        and not completed, synchronously, before w's open (GPT on dd618a0, F3). A rename, link, move or copy has no
        completion of its own (its event comes before it acts): it stays unresolved, and overlaps every later write it
        reaches (GPT on ea76fca, F6)."""
        same = by_file.get(tuple(done["file_id"]), []) if done.get("file_id") else []
        seen: set = set()
        for x in writes.get(path, []) + same + unknown:  # by path, by identity, and any write of an unknown one,
            if id(x) in seen:  # which could reach it, whatever its name or suffix (GPT on ea76fca, F5)
                continue
            seen.add(id(x))
            if x is w or x.get("t") is None or x["t"] > done["t"]:
                continue
            end = written.get((x.get("proc"), x.get("write"))) if x.get("write") and x.get("sync") else None
            if end is None or end.get("sync") != x.get("sync") or end.get("t", float("inf")) >= w["t"]:
                return True
        return False

    def carriers(path: str, text: str | None, r: dict) -> list:
        """The scripts a written .py file may be: the one the inventory judges at the last write of that resolved
        path before the code ran (its "carrier" prediction), if its text is that script (GPT on eeed58f, F3: no
        basename, no other path's script; the coordinator: a path rewritten after its judged write, or a child running
        other content than the last judged write, is no carrier). The write may be another test's (a file a class's
        tests share, written by the first that needs it)."""
        out, found = [], writes.get(os.path.realpath(path), [])
        if r.get("t") is not None:
            before = [w for w in found if w.get("t") is not None and w["t"] < r["t"]]
            found = [max(before, key=lambda w: w["t"])] if before else []
        for w in found:
            where = at(w)
            for rel, line in ([] if isinstance(where, str) else where):
                for code in predicted(rel, line, "carrier"):
                    out += [(rel2, i) for rel2, i in templates(text)
                            if rel2 == rel and preds[rel]["templates"][i]["code"] == code]
        return sorted(set(out))

    def launcher(main: dict) -> dict | None:
        """The subprocess.Popen record that started this child, by its tokens: the child's handshake names the launch
        (its launching process's token and the launch's own), never a pid (GPT on dd618a0, F1). Through the keeper
        (a repository program the code under test started without the hook): the launch that started that program,
        whose token the child inherited. None when no launch did."""
        for h in shakes.get(main.get("proc"), []):
            if h.get("pid") != main["pid"]:
                continue
            s, how = launch_of(h)
            p = popen_of(s)
            if how == "direct":
                return p
            if _keeper_launch(p, root, head_shas()):
                return p
        return None

    def predicted(rel: str, line: int, kind: str) -> list:
        return [d for k, lo, hi, d in preds.get(rel, {}).get("lines", []) if k == kind and lo <= line <= hi]

    def launched_as(main: dict, text: str | None) -> list:
        """The scripts judged at the one launch that started this child (by process identity, in the child's own case:
        GPT on eeed58f, F3), that its code is: a -c script judged at that line; a carrier file of a name judged there,
        whose last write before it ran judged that text (carriers()). A launch by the code under test (a command a test
        handed it, run directly or forwarded by the keeper) stands at the lines it was reached from (origin(): the
        coordinator on F2/F3, F12), never at any line of the suite. No launch, or one of another case: none."""
        x = launcher(main)
        if x is None or x.get("case") != main.get("case"):
            return []
        found = templates(text)
        if x.get("kind") == "elsewhere":
            places = origin(x)
        elif x.get("class") != "test":
            where = at(x)
            places = [] if isinstance(where, str) else where
        else:
            places = [(x["file"], x["line"])]
        out = []
        for rel, line in places:
            for d in predicted(rel, line, "launch"):
                if d[0] == "c" and (rel, d[1]) in found:
                    out.append((rel, d[1]))
                elif (d[0] == "py" and main.get("event") == "cpython.run_file"
                      and PurePosixPath(main["main"].replace("\\", "/")).name in d[1]):  # the file the line names
                    out += carriers(main["main"], text, main)
                elif d[0] == "judged":  # a script running the command it was given (sys.argv[k:], its launch checked
                    out += (carriers(main["main"], text, main) if main.get("event") == "cpython.run_file" else
                            [(rel2, i) for rel2, i in found if rel2 == rel])  # by launch_ok): bound the same way
        return sorted(set(out))

    def origin(x: dict, seen: frozenset = frozenset()) -> list:
        """The host-suite lines a launch was reached from: the test frames on its stack, and the lines of the judged
        scripts on it (a script calling the code under test); for a launch in a process with neither (a repository
        program a launch started), the origin of that launch, in the same case. A command the code under test runs is
        the test's to judge at these lines (the coordinator on F2/F3: bound to its own test case's launch)."""
        frames = x.get("tests")
        if frames is None and x.get("class") == "test":  # a record written without its frames: its line and caller
            frames = [["test", x["file"], x["line"]]] + ([x["caller"]] if (x.get("caller") or [""])[0] == "test"
                                                         else [])
        out = []
        for c, f, line in frames or []:
            if c == "test":
                out.append((f, line))
            else:
                where = at({"class": "code", "file": f, "line": line, "proc": x.get("proc"), "pid": x["pid"],
                            "case": x.get("case")})
                out += [] if isinstance(where, str) else where
        key = (x.get("proc"), x.get("pid"))
        if not out and key not in seen:
            m = mains.get(key)
            y = launcher(m) if m is not None else None
            if y is not None and y.get("case") == x.get("case"):
                out = origin(y, seen | {key})
        return sorted(set(out))

    def judged_unstartable(r: dict) -> bool:
        """A launch whose command is one its line (or, for the code under test, a line it was reached from) judges
        UNSTARTABLE, exactly: a start that fails is expected for it alone (F6)."""
        argv = r.get("argv") or []
        if r.get("kind") == "elsewhere":
            return judged_plain(argv, r)
        where = at(r)
        return not isinstance(where, str) and any(d[0] == "unstartable" and argv == [d[1]] for rel, line in where
                                                  for d in predicted(rel, line, "launch"))

    def judged_plain(argv: list, x: dict) -> bool:
        """A command of no Python program (no hook can start in it) that a line the launch x was reached from judges
        as it stands: an UNSTARTABLE name, alone (the coordinator on F2/F3, F12)."""
        return any(d[0] == "unstartable" and argv == [d[1]] for rel, line in origin(x)
                   for d in predicted(rel, line, "launch"))

    def at(r: dict) -> list[tuple[str, int]] | str:
        """Where a record's effect stands in a host suite: its line, or each judged script's line; else why not."""
        if r["class"] == "test":
            return [(r["file"], r["line"])]
        key = r["file"] if r["file"].startswith("<") else os.path.realpath(r["file"])
        text = texts.get((r.get("proc"), r["pid"], key))
        main = mains.get((r.get("proc"), r["pid"]))
        is_main = main is not None and key == (main["main"] if main["event"] == "cpython.run_file" else "<string>")
        found = launched_as(main, text) if is_main else carriers(key, text, r) if not key.startswith("<") else []
        if not found and copy_of_repo(key, text, r):
            return []  # a copy of the code under test (a judged copytree; edited only by pinned writes)
        if not found:
            return f"code no script the inventory judges (at its launch) ran it ({r['file']}:{r['line']})"
        out = []
        for rel, i in found:
            t = preds[rel]["templates"][i]
            out.append((rel, t["first"] if t["coarse"] else t["first"] + r["line"] - 1))
        return out

    def launch_ok(r: dict, rel: str, d) -> bool:
        argv = r.get("argv") or []
        if d[0] == "forwarded":  # (the program that ran is checked first, for every launch: program_problem())
            return True
        if d[0] == "judged":  # a script's own arguments, as its launch gave them (judged at that launch)
            given = (mains.get((r.get("proc"), r["pid"])) or {}).get("argv") or []
            return bool(argv) and len(argv) < len(given) and given[-len(argv):] == argv
        if d[0] == "unstartable":
            return argv == [d[1]]
        k = _python(r)
        if k is None or k >= len(argv):
            return False
        if d[0] == "c":
            return (argv[k] == "-c" and k + 1 < len(argv) and d[1] is not None
                    and patterns[(rel, d[1])].fullmatch(argv[k + 1]) is not None)
        return d[0] == "py" and argv[k] != "-c" and PurePosixPath(argv[k].replace("\\", "/")).name in d[1]

    def name_ok(path: str, names) -> bool:
        if names == "*":
            return True
        base = PurePosixPath(str(path).replace("\\", "/")).name
        return any(base == n or n.startswith("*") and base.endswith(n[1:]) for n in names)

    def program_problem(r: dict) -> str | None:
        """The program that ran is the one the launch's command names (GPT on eeed58f, F1): checked first, for
        every launch, before any exemption (forwarding, a replacement, the keeper), which none can override (GPT on
        f8771df, F4). By the identities the hook took as the launch was made (F2), never resolved here. A program
        found by a PATH search this does not model (an entry that is not absolute, or no PATH given) is refused
        (GPT on c53d5cc, F2)."""
        if r.get("search"):
            return f"a program found by a PATH search with {r['search']}: refused (GPT on c53d5cc, F2)"
        exe, argv = r.get("executable"), r.get("argv") or []
        if exe is None or not argv:
            return None
        ran, named = r.get("program_id"), r.get("named_id")
        if ran is not None and named is not None and list(ran) == list(named):
            return None  # one file, by the identities recorded at the launch, under any two names (GPT on ebcdba2, F3)
        if (ran is None or named is None) and exe == argv[0]:
            return None  # one name, one lookup: nothing to compare (a start that fails is judged on its own)
        return (f"the program that ran ({str(exe)[:80]}) is not the one its command names ({str(argv[0])[:80]}), by "
                "the identities recorded at its launch: checked before any exemption (GPT on eeed58f, F1; on "
                "f8771df, F4; on ebcdba2, F3)")

    def check(r: dict, kind: str, rel: str, line: int) -> str | None:
        """Why the inventory does not accept this effect at this line; None when it does."""
        place, what = f"{rel}:{line}", f"{r['event']} ({kind})"
        if kind == "launch" and program_problem(r):
            return f"{place}: {what} of {str(r.get('argv'))[:120]}: {program_problem(r)}"
        if kind == "unknown":
            return (f"{place}: {r['event']}, an event the hook does not judge and AUDIT_IGNORED does not pin "
                    f"({r.get('args', '')[:80]})")
        if kind == "exec":
            return (f"{place}: {r['event']} of {str(r.get('code'))[:60]}: no host suite runs code it builds (the "
                    "inventory refuses exec, eval and compile)")
        if kind == "import":
            ds = predicted(rel, line, "import")
            if not ds:
                return f"{place}: {what} of {r.get('module') or r.get('loaded')} at a line where the inventory " \
                       "accepts no import"
            if r["event"] == "import" and not _import_allowed(str(r.get("module")), ds):
                return (f"{place}: an import of {r.get('module')} at a line whose imports the inventory resolves to "
                        f"others ({_import_shown(ds)}: GPT on eeed58f, F5)")
            if r["event"] == "exec" and r.get("loaded_class") == "stdlib":
                module = str(r.get("loaded_module"))
                module = module[:-9] if module.endswith(".__init__") else module
                if not _import_allowed(module, ds):
                    return (f"{place}: the standard module {module} loaded at a line whose imports the inventory "
                            f"resolves to others ({_import_shown(ds)}: GPT on eeed58f, F5)")
            native = r["event"] == "import" and r.get("loaded") is not None  # a load by an import event (F6)
            if native and r.get("loaded_class") not in ("stdlib", "site"):
                return (f"{place}: a native module {r.get('module')} loaded from {r['loaded']}: no host suite loads "
                        "one from outside the standard library and installed packages (GPT on c53d5cc, F6)")
            if (r["event"] == "exec" or native) and r.get("loaded_class") == "site":  # an installed package: by the
                module = str(r.get("loaded_module"))  # names its line imports, never as the standard library (F7)
                module = module[:-9] if module.endswith(".__init__") else module
                if _stdlib_module(module):  # a standard name from an installed directory: not the module judged
                    return (f"{place}: the installed module {module} loaded under a standard module's name: the "
                            "inventory judged the standard library's (GPT on c53d5cc, F6)")
                if not any(d == "file" or isinstance(d, frozenset) and any(module == n or n.startswith(module + ".")
                                                                           for n in d) for d in ds):
                    return (f"{place}: the installed module {module} loaded at a line whose imports the inventory "
                            f"resolves to others ({_import_shown(ds)}: GPT on f8771df, F7)")
            loaded_text = texts.get((r.get("proc"), r["pid"], r.get("loaded")))
            if r["event"] == "exec" and r.get("loaded_class") == "code" and copy_of_repo(r["loaded"], loaded_text, r):
                return None if "file" in ds else f"{place}: a copy of {r['loaded']} loaded where no file loader is " \
                                                 "judged"
            if r["event"] == "exec" and r.get("loaded_class") == "code":
                if "file" not in ds or not carriers(r["loaded"], loaded_text, r):
                    return (f"{place}: a module loaded from {r['loaded']}, whose text is no script the inventory "
                            "judges at that line")
            elif r["event"] == "exec" and r.get("loaded_class") in ("repo", "test"):
                module = _module_of(r["loaded"], root)
                if not any(d == "file" or isinstance(d, frozenset) and any(
                        n == module or n.startswith(module + ".") for n in d) for d in ds):
                    return (f"{place}: the repository module {module} loaded at a line whose imports the inventory "
                            f"resolves to others ({sorted(x for d in ds if isinstance(d, frozenset) for x in d)[:4]})")
            return None
        if kind == "write":
            names = predicted(rel, line, "write")
            if not names:
                return f"{place}: {what} of {r.get('path')} at a line where the inventory accepts no write"
            if not any(name_ok(r.get("path", ""), n) for n in names):
                return (f"{place}: {what} of {r.get('path')}, a name the inventory does not give that line "
                        f"({sorted({x for n in names for x in n})[:6]})")
            return None
        if kind == "launch":
            ds = predicted(rel, line, "launch")
            if not ds:
                return f"{place}: {what} of {r.get('argv')} at a line where the inventory accepts no launch"
            if not any(launch_ok(r, rel, d) for d in ds):
                return f"{place}: {what} of {str(r.get('argv'))[:160]}, no command the inventory judged at that line"
            if r.get("unhooked") and _python(r) is not None:
                return f"{place}: a Python child started with an environment that drops the hook: its effects would " \
                       "go unchecked"
            return None
        return f"{place}: {what}, a kind the matcher does not know"

    def replaced(r: dict, kind: str, rel: str, line: int) -> str | None:
        """check(), but for a write or launch inside a replacement (a function a control site puts in place) that
        the inventory does not accept at that line: judged where its caller stands. Called by the code under test, it
        passes only with forwarding evidence (_audit_forwarded: the destination or command that code passed in,
        unchanged), and never for a .py file; no file extension or caller alone is evidence (GPT on eeed58f, F4).
        Called by a test, it is that test line's own (a write through a patched Path.write_text, say)."""
        why = check(r, kind, rel, line)
        caller = r.get("caller")
        if why is None or kind not in ("write", "launch") or not caller or not predicted(rel, line, "replacement"):
            return why
        if kind == "launch" and program_problem(r):  # no forwarding evidence passes another program (F4)
            return why
        if caller[0] == "repo":
            return None if r.get("forwarded") and not str(r.get("path", "")).endswith(".py") else why
        if caller[0] == "test" and caller[1] in preds:
            return check(r, kind, caller[1], caller[2])
        return why

    refused: set = set()  # launches whose program is not the one their command names: reported once, never attributed
    for r in audit:  # every started Python child, the test's or the code under test's, installed the hook
        if r.get("event") != "subprocess.Popen" or r.get("kind") not in ("launch", "elsewhere"):
            continue
        place = (f"{r['file']}:{r['line']}: a launch" if r.get("class") == "test" else
                 f"a launch by {'the code under test' if r.get('kind') == 'elsewhere' else r.get('file')}")
        s = spawns.get((r.get("proc"), r["pid"], r.get("spawn")))
        if program_problem(r):  # every launch, first: before any attribution, copy or replacement exemption (an
            refused.add(id(r))  # empty attribution included), the code under test's too (GPT on c53d5cc, F4)
            problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]}: "
                            f"{program_problem(r)}")
        moved = unstable(r, s) if s is not None and s.get("ok") else None
        if moved:  # a launch-time snapshot the run changed: no proof of what ran (GPT on ebcdba2, F3; on ea76fca, F4)
            problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]}: a program it "
                            f"relies on (the program, the one its command names, the forwarded program, the keeper's "
                            f"script) was reached by a traced write during the launch ({moved[:100]}): its launch-time "
                            "identity is no proof of what ran: refused (GPT on ea76fca, F4)")
        if s is None:
            problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]} whose start the "
                            "hook did not record (GPT on eeed58f, F2)")
        elif not s.get("ok"):
            test = r.get("case", "-").split(" ")[0]
            counts.setdefault(test, {}).setdefault("launch attempted, not started", 0)
            counts[test]["launch attempted, not started"] += 1
            if s.get("raised") not in SPAWN_FAILURES or not judged_unstartable(r):  # expected only as judged
                problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]} that did not "
                                f"start ({s.get('raised')}): a failure no line judged (an UNSTARTABLE command "
                                "raising one of SPAWN_FAILURES): GPT on f8771df, F6")
        elif r.get("program_id") is None or r.get("python_id") is None:  # what started is not known (F2)
            problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]}: a started program "
                            "whose identity the hook did not record at the launch: whether it is Python cannot be "
                            "decided: refused (GPT on dd618a0, F2)")
        elif not _python_program(r) and not _plain_program(r, pinned):  # unknown, whatever its name (F2)
            problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]}: a started program "
                            "that is neither the tracing interpreter nor a pinned non-Python program, by the identity "
                            "recorded at its launch: only the tracing interpreter is supported: refused (GPT on "
                            "ebcdba2, F2)")
        elif not _python_program(r) and r.get("kind") == "elsewhere" and not judged_plain(r.get("argv") or [], r):
            problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]}: a program no hook "
                            "can start in, that no line it was reached from judges: what it ran would go unchecked "
                            "(the coordinator on F2/F3, F12)")
        elif _python_program(r):
            mine = by_launch.get((r.get("proc"), s.get("spawn")), [])  # the handshakes naming this launch (F1)
            n = len([x for x in mine if launch_of(x)[1] == "direct"])
            test = r.get("case", "-").split(" ")[0]
            began = [x for x in starts.get((r.get("proc"), s.get("spawn")), [])
                     if x.get("pid") == s.get("child") and x.get("ppid") == r["pid"]]
            if n == 0 and began:  # stopped while installing the hook (a
                counts.setdefault(test, {}).setdefault("Python child stopped before its code ran", 0)  # kill, or an
                counts[test]["Python child stopped before its code ran"] += 1  # install failure: it exits 97)
                end = exits.get((s.get("proc"), s.get("spawn")))  # its end, as the process that started it saw it:
                status = end.get("status") if end else None  # killed by a signal, or its hook not in place
                if type(status) is not int or not (status < 0 or status == HOOK_FAILED):  # (HOOK_FAILED); any other
                    problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]}: a Python "
                                    f"child (pid {s.get('child')}) that began installing its hook and ended with "
                                    f"status {status}: no evidence it ran none of its code (killed by a signal, or "
                                    f"its hook not in place, {HOOK_FAILED}): GPT on f8771df, F1; on ea76fca, F2")
            elif n == 0 and _keeper_launch(r, root, head_shas()):  # the verified keeper alone (F1)
                counts.setdefault(test, {}).setdefault("repository program started without the hook", 0)
                counts[test]["repository program started without the hook"] += 1
                argv = r.get("argv") or []
                given = argv[argv.index("--") + 1:] if "--" in argv else []
                handed = {"program": r.get("forward_program"), "program_id": r.get("forward_program_id"),
                          "python_id": r.get("python_id")}  # the forwarded command's identity, recorded at its launch
                if given and handed["program_id"] is None and not r.get("forward_missing"):
                    problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(argv)[:120]}: a forwarded command "
                                    "whose program's identity was not recorded at the launch, nor its lookup's finding "
                                    "no such program: refused (GPT on ebcdba2, F2)")
                elif given and handed["program_id"] is not None and not (_python_program(handed)
                                                                         or _plain_program(handed, pinned)):
                    problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(argv)[:120]}: a forwarded command "
                                    "whose program is neither the tracing interpreter nor a pinned non-Python program, "
                                    "by the identity recorded at the launch: refused (GPT on ebcdba2, F2)")
                elif given and _python_program(handed):  # (GPT on dd618a0, F2) a Python command it was handed must
                    # show its child:
                    hooked = {x.get("proc") for x in mine  # one child: its handshake naming this launch, the
                              if launch_of(x)[1] == "keeper"}  # program its parent, or its start (each child
                    started = {x.get("proc") for x in starts.get((r.get("proc"), s.get("spawn")), [])  # writes both,
                               if x.get("ppid") == s.get("child")}  # under its own token: F1)
                    shown = len(hooked | started)
                    status = keeper_exit(s)
                    pids = {x.get("pid") for x in starts.get((r.get("proc"), s.get("spawn")), [])
                            if x.get("ppid") == s.get("child")}  # its reported pid is its own start's (a check only)
                    if status is not None and pids != {keeper_outcome(s)["pid"]}:
                        status = None
                    if shown == 1 and not hooked and (status is None or status >= 0):
                        problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(argv)[:120]}: its Python "
                                        "child stopped before its code ran, and no report of the keeper's shows it "
                                        f"killed there (its reaped status: {status}); the keeper's own exit is no "
                                        "evidence of its child's end (GPT on ea76fca, F1)")
                    if shown == 0 and hookless_end(r, given, s):  # killed before its hook's first record: none
                        counts.setdefault(test, {}).setdefault("Python command stopped before its hook", 0)  # of
                        counts[test]["Python command stopped before its hook"] += 1  # its code ran (#187's trial)
                    elif shown != 1:
                        problems.append(f"AUDIT	{r.get('case', '-')}	{place} of {str(argv)[:120]}: a repository "
                                        f"program given a Python command whose child shows {shown} hooked starts, "
                                        "not one: what it ran would go unchecked (GPT on eeed58f, F2)")
                elif given and not judged_plain(given, r):  # no hook can start in it: judged as it stands, or none
                    problems.append(f"AUDIT	{r.get('case', '-')}	{place} of {str(argv)[:120]}: a repository "
                                    f"program given a command of no Python program ({str(given)[:60]}) that no line "
                                    "it was reached from judges (the coordinator on F2/F3, F12)")
                elif given and handed["program_id"] is None:  # a judged UNSTARTABLE name its lookup found absent:
                    out = keeper_outcome(s) or {}  # and the keeper's own report that it could not start that very
                    err = out.get("error") or {}  # command (GPT on ea76fca, F3)
                    if (err.get("error"), err.get("errno"), err.get("filename")) != ("FileNotFoundError", 2, given[0]):
                        problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(argv)[:120]}: a forwarded "
                                        f"UNSTARTABLE command ({str(given)[:60]}) with no report of the keeper's that "
                                        "it failed to start (FileNotFoundError, ENOENT, for that command): a snapshot "
                                        "of its absence is no evidence it never ran: refused (GPT on ea76fca, F3)")
            elif n != 1:
                problems.append(f"AUDIT\t{r.get('case', '-')}\t{place} of {str(r.get('argv'))[:120]}: a Python child "
                                f"(pid {s.get('child')}) that recorded {n} startup handshakes, not one: its effects "
                                "would go unchecked (GPT on eeed58f, F2)")
    for proc, found in sorted(shakes.items(), key=str):  # a handshake completes to its own main code, or to its
        h = found[0]  # launch's recorded end (GPT on c53d5cc, F1): a child whose hook is in place but whose code was
        if len(found) != 1 or (proc, h.get("pid")) in mains:  # never reported ran unchecked
            continue
        s, how = launch_of(h)  # by tokens; through the keeper, the keeper's launch (it reaps its child unhooked;
        x = popen_of(s)  # its own end is the evidence), and the launch of the handshake's own full case, as for a
        test = h.get("case", "-").split(" ")[0]  # main code (GPT on dd618a0, F1). An indirect end closes only the
        argv = (x or {}).get("argv") or []  # keeper's judged forwarded command: the child's own argv is the one
        ran = argv if how == "direct" else argv[argv.index("--") + 1:] if "--" in argv else None  # the launch gave
        direct = exits.get((s.get("proc"), s.get("spawn"))) if s is not None else None  # killed by a signal (F2)
        ended = ((type((direct or {}).get("status")) is int and direct["status"] < 0) if how == "direct" else
                 (keeper_exit(s) is not None and keeper_exit(s) < 0 and keeper_outcome(s)["pid"] == h.get("pid"))
                 ) if s is not None else False  # the keeper, its
        # report of its child killed, never the keeper's own exit (GPT on ea76fca, F1)
        if (s is not None and x is not None and x.get("case") == h.get("case") and h.get("argv") == ran
                and ended):
            counts.setdefault(test, {}).setdefault("Python child stopped after its handshake, before its code", 0)
            counts[test]["Python child stopped after its handshake, before its code"] += 1
            continue
        problems.append(f"AUDIT\t{h.get('case', '-')}\ta Python child (pid {h.get('pid')}) that completed its startup "
                        "handshake but recorded no main code, and whose launch's end was not recorded: what it ran "
                        "would go unchecked (GPT on c53d5cc, F1)")
    for r in mains.values():  # every child's main code, as it ran: a repository file, or a script the inventory judges
        main = r["main"]
        x, given, why = chain(r)  # first, whatever its content: the launch that started it, in its case, with the
        if why is None and x.get("case") != r.get("case"):  # command that ran (GPT on f8771df, F1)
            why = f"the launch that started it is another case's ({x.get('case')})"
        if why is None and r.get("argv") != given:
            why = f"it ran {str(r.get('argv'))[:100]}, where its launch gave {str(given)[:100]}"
        if why is not None:
            problems.append(f"AUDIT\t{r.get('case', '-')}\ta child ran {'-c' if main == '<string>' else main}: no "
                            f"launch of its own case started it as it ran ({why}: GPT on f8771df, F1)")
            continue
        named = x.get("script") if x.get("argv") == given else x.get("forward_script")
        if r["event"] == "cpython.run_file" and main != named:  # the file the launch named, resolved in the child's
            problems.append(f"AUDIT\t{r.get('case', '-')}\ta child ran {main}, not the file its launch named "
                            f"({named}, resolved in the child's directory: GPT on f8771df, F2)")
            continue
        if r["event"] == "cpython.run_file" and (main + os.sep).startswith(root.rstrip(os.sep) + os.sep):
            rel = os.path.relpath(main, root)
            text = r.get("text")
            if text is None or head_shas().get(rel) != hashlib.sha256(text.encode("utf-8")).hexdigest():
                problems.append(f"AUDIT\t{r.get('case', '-')}\ta child ran {rel}, whose bytes are not that file's at "
                                "the head under proof (the coordinator on F2/F3, F12)")
            continue  # the code under test's own file (or the harness's), as the head has it
        if r["event"] == "cpython.run_file" and copy_of_repo(main, r.get("text"), r):
            continue  # a copy of it
        text = _given(r["text"]) if r["event"] == "cpython.run_command" else r.get("text")
        if not launched_as(r, text):
            x = launcher(r)
            problems.append(f"AUDIT\t{r.get('case', '-')}\ta child ran {'-c ' if main == '<string>' else main}"
                            f"{str(text)[:80]!r}: code no script the inventory judges at the launch that started it"
                            + ("" if x is not None and x.get("case") == r.get("case") else
                               " (no launch of its own case started it: GPT on eeed58f, F3)"))
    for r in audit:
        case = r.get("case", "-")
        test = case.split(" ")[0]
        if "error" in r:
            problems.append(f"AUDIT\t{case}\ta record the hook could not make or read: {r['error']}")
            continue
        kind = r.get("kind")
        if kind == "unknown" and r.get("event") in AUDIT_IGNORED:
            continue
        if kind == "unknown" and r.get("event") in AUDIT_RECORDED:
            kind = "recorded"
        if kind in ("recorded", "within"):
            counts.setdefault(test, {}).setdefault(r["event"], 0)
            counts[test][r["event"]] += 1
            continue
        if kind == "elsewhere" or kind is None or id(r) in refused:  # (a refused launch: reported where it was
            continue  # checked, before anything could exempt it: F4)
        if kind == "exec" and r.get("inside") and r["inside"][0].split(".")[0] in AUDIT_STDLIB_CODEGEN:
            counts.setdefault(test, {}).setdefault(r["event"], 0)
            counts[test][r["event"]] += 1
            continue
        where = at(r)
        if isinstance(where, str):
            problems.append(f"AUDIT\t{case}\t{r['event']} ({kind}): {where}")
            continue
        why = [replaced(r, kind, rel, line) for rel, line in where]
        if all(why):  # accepted at none of the lines it can stand at
            problems += [f"AUDIT\t{case}\t{w}" for w in why]
    return sorted(set(problems)), counts


HOOK_FAILED = 97  # a child's exit status when its hook could not be put in place: none of its own code ran (F2)
SITECUSTOMIZE = """import os, sys
if os.environ.get("HOLDSHORT_ACT_TRACE"):  # the per-case execution trace of tools/fault_mutants.py
    try:  # the whole startup: site would swallow an exception and run the child's code unhooked (GPT on ea76fca, F2)
        _fd = os.open(os.path.join(os.environ["HOLDSHORT_ACT_TRACE"], "audit-%d.jsonl" % os.getpid()),
                      os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        _proc = os.urandom(8).hex()  # this process's own token: its startup, handshake and main code carry it (F1)
        _tok = [os.environ.get(k) for k in ("HOLDSHORT_ACT_PROC", "HOLDSHORT_ACT_SPAWN")]
        _tok = ['"%s"' % v if v and len(v) <= 64 and v.strip("0123456789abcdef") == "" else "null" for v in _tok]
        _line = ('{"event": "starting", "pid": %d, "ppid": %d, "proc": "%s", "parent": %s, "spawn": %s}\\n'
                 % (os.getpid(), os.getppid(), _proc, *_tok)).encode()  # first, before any import: a child
        if os.write(_fd, _line) != len(_line):  # stopped early is seen to have begun (F1), the whole record
            raise OSError("a short write of the starting record")
        os.close(_fd)  # its own code runs only once this file has returned
        import importlib.util
        _spec = importlib.util.spec_from_file_location(
            "_holdshort_fault_trace", os.path.join(os.environ["HOLDSHORT_ACT_ROOT"], "tools", "fault_mutants.py"))
        _fm = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_fm)
        _fm._CASE[0] = os.environ.get("HOLDSHORT_ACT_CASE", "-")  # the case its launch carried in (F5)
        _t = _fm._tracer(os.path.join(os.environ["HOLDSHORT_ACT_TRACE"], "child-%d.tsv" % os.getpid()))
        sys.settrace(_t)
        import threading
        threading.settrace(_t)
        _fm.audit_install(os.environ["HOLDSHORT_ACT_TRACE"], os.environ["HOLDSHORT_ACT_ROOT"],
                          os.environ["HOLDSHORT_ACT_FILES"].split(os.pathsep), True, _proc)
        _fm._thread_cases()  # its threads keep the case of the thread that started them, as the parent's do (F5)
    except BaseException:  # a child whose hook is not in place runs none of its own code (GPT on eeed58f, F2):
        os._exit(97)  # HOOK_FAILED, before or after its first record (GPT on ea76fca, F2)
"""


class Unkeyable(ValueError):
    """A subtest part with no canonical, deterministic encoding: the case cannot be keyed."""


def canonical(value, depth: int = 0):
    """A JSON-able, type-tagged form of value that two values share only when they are equal and of the same exact type
    and in the same order: None, bool, int, float, complex, str, bytes, and tuples, lists and dicts of them (a dict as
    its items in insertion order, which list(d) and a test's assertions see; GPT on 0383ee1, F4). A set or a frozenset
    is refused: its iteration order is not determined by its value. Every scalar inside must be a literal:
    ast.literal_eval of its repr gives back an equal value of the same exact type and the same repr (so no nan or
    infinity, whose reprs distinct values share, and no complex whose repr reads back as another signed zero), and every
    string inside (a dict's keys too) holds no surrogate code point (U+D800-U+DFFF), so its JSON escapes give it back
    exactly (a lone surrogate pair and the character it would encode share them; GPT on cc3d645, F2). Anything else
    (another type or a subclass, whatever its repr; an object whose repr is fixed or is its id; a cycle) raises
    Unkeyable: never a key (GPT on b484f44, F2). from_canonical() is its inverse."""
    if depth > 32:
        raise Unkeyable("nested too deep, or a cycle")
    t = type(value)
    if value is None:
        return ["none"]
    if t in (bool, int, float, complex, str, bytes):
        try:
            back = ast.literal_eval(repr(value))
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError) as e:
            raise Unkeyable(f"a {t.__name__} whose repr is not a literal: {type(e).__name__}") from None
        if type(back) is not t or back != value or repr(back) != repr(value):  # complex(0, -0.0) reads back
            raise Unkeyable(f"a {t.__name__} whose repr does not give it back")    # as (-0-0j): equal, not it
    if t is bool:
        return ["bool", value]
    if t is int:
        return ["int", str(value)]
    if t in (float, complex):
        return [t.__name__, repr(value)]
    if t is str:
        return ["str", _plain(value)]
    if t is bytes:
        return ["bytes", value.hex()]
    if t in (tuple, list):
        return [t.__name__, [canonical(v, depth + 1) for v in value]]
    if t is dict:
        return ["dict", [[canonical(k, depth + 1), canonical(v, depth + 1)] for k, v in value.items()]]
    raise Unkeyable(f"a {t.__module__}.{t.__qualname__} value has no canonical form")


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _plain(text: str) -> str:
    """text, if it holds no surrogate code point; else Unkeyable."""
    if any("\ud800" <= c <= "\udfff" for c in text):
        raise Unkeyable("a str holding a surrogate code point")
    return text


def from_canonical(form):
    """The value canonical() encoded, of the same exact type."""
    tag = form[0]
    if tag == "none":
        return None
    if tag in ("bool", "str"):
        return form[1]
    if tag == "int":
        return int(form[1])
    if tag in ("float", "complex"):
        return ast.literal_eval(form[1])
    if tag == "bytes":
        return bytes.fromhex(form[1])
    if tag in ("tuple", "list"):
        return {"tuple": tuple, "list": list}[tag](from_canonical(v) for v in form[1])
    if tag == "dict":
        return {from_canonical(k): from_canonical(v) for k, v in form[1]}
    raise ValueError(f"not a canonical form: {tag!r}")


class _Absent:
    def __repr__(self):
        return "ABSENT"


ABSENT = _Absent()  # a subTest given no message: its level has no "msg" member at all


def case_level(chain, msg, params: dict) -> str:
    """One level of a case key: " @" and a JSON object {"at": the call chain as [[path, line], ...] (null when it does
    not reach the test method), "msg": canonical(msg) (absent when no message was given: ABSENT, never the same as None
    or ""), "params": canonical(params), the call's keyword arguments in the order given}, encoded with ASCII escapes,
    sorted keys and no spaces. Every string in it (a path, a message, a param's key or value) holds no surrogate code
    point, so its escapes give it back exactly. A JSON value ends where its own syntax says, so the levels after a test
    id (which holds no whitespace) decode one way only (decode_case() is the inverse): the key is injective, and a
    level's text can never forge another level, a parent or a separator. Raises Unkeyable for a message, param or path
    that has no canonical form (GPT on b484f44, F2; on cc3d645, F2)."""
    if chain is not None and not (type(chain) is list and all(
            type(x) is tuple and len(x) == 2 and type(x[0]) is str and type(x[1]) is int for x in chain)):
        raise TypeError(f"a call chain is a list of (path, line) tuples, not {chain!r}")  # GPT on 0383ee1, F5
    level = {"at": None if chain is None else [[_plain(path), line] for path, line in chain],
             "params": canonical(dict(params))}  # one encoder for every mapping, in order (GPT on 56f2d59, F3)
    if msg is not ABSENT:
        level["msg"] = canonical(msg)
    return " @" + _dumps(level)


UNKEYABLE_LEVEL = " @" + _dumps({"unkeyable": True})  # a row with no key: its case an error (no keyed row has it)


def decode_case(key: str):
    """(test id, [(chain, msg, params) or "unkeyable", ...]) from a case key: the inverse of case_level(), each value
    of its exact type (chain a list of (path, line) or None; msg ABSENT when none was given)."""
    test, sep, rest = key.partition(" @")
    levels, rest = [], sep + rest
    decoder = json.JSONDecoder()
    while rest:
        if not rest.startswith(" @"):
            raise ValueError(f"not a case key: {key!r}")
        level, end = decoder.raw_decode(rest, 2)
        rest = rest[end:]
        if level == {"unkeyable": True}:
            levels.append("unkeyable")
            continue
        if set(level) - {"at", "msg", "params"} or not {"at", "params"} <= set(level):
            raise ValueError(f"not a case level: {level!r}")
        chain = None if level["at"] is None else [(path, line) for path, line in level["at"]]
        msg = from_canonical(level["msg"]) if "msg" in level else ABSENT
        params = from_canonical(level["params"])
        if type(params) is not dict:
            raise ValueError(f"not a case level's params: {level['params']!r}")
        levels.append((chain, msg, params))
    return test, levels


def _call_chain(test):
    """The call sites from test's own test method down to the subTest call, outermost first: a list of (path
    relative to the tree (an absolute path outside it), line) tuples, the one form case_level() takes and
    decode_case() gives back (GPT on 0383ee1, F5); None when the stack does not reach the test method. The
    harness's own frames and contextlib's are not call sites."""
    sites, frame = [], sys._getframe(2)
    while frame is not None:
        code = frame.f_code
        if code.co_filename not in (contextlib.__file__, __file__):
            path = Path(code.co_filename)
            try:
                where = path.resolve().relative_to(ROOT.resolve()).as_posix()
            except ValueError:
                where = str(path)
            sites.append((where, frame.f_lineno))
            if code.co_name == test._testMethodName and frame.f_locals.get("self") is test:
                return sites[::-1]
        frame = frame.f_back
    return None


def harness(out: Path, trace_dir: Path | None, names: list[str]) -> int:
    """Run the named tests (full unittest ids; all, if none) of FILES in this tree: per-case results and, with
    trace_dir, the acts each case executed. Writes out (JSON).

    A case is a test, keyed by its full unittest id (module, class, method; one holding whitespace is an error), or
    one subTest of it, keyed by its parent's key (the test's, or the enclosing subtest's: the whole stack of active
    subtests, outermost first) and case_level(): its call chain from the test method down to the subTest call (each
    site a path relative to the tree and a line), its raw message and its own params, as structured JSON, never as
    unittest's display text, which two different rows can share (GPT on b484f44, F2). So a row a shared helper opens
    is told apart by where the test called the helper, two helper files with one name by their paths, a child row by
    the parent row it opened under (GPT on 4298e71, F2), and rows whose params display alike by their params. Chain,
    message and params are the same in the baseline and in a mutant (a mutation keeps every line where it was), so a
    case is matched across the two runs by what it is, never by how many subtests ran before it (GPT on 62999b9, F4;
    on eb84b1a, F3; on ccac7d5, F2). A case the mutant never ran is missing (HARNESS). One chain giving one message and
    params twice under one parent is an ambiguous case, an error, and so is a subTest whose chain does not reach its
    test method (opened from another thread, say) or whose message or params have no canonical form. The trace and
    the result use the same key, carried on the subtest itself. A key recorded twice, a key holding a tab or a
    newline, a subtest whose key is unknown, a test id loaded twice and a named test not found are all errors of that
    case, never a result."""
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
        os.environ["PYTHONPATH"] = _hook_path(str(trace_dir / "site"), os.environ.get("PYTHONPATH"))  # no empty
        # entry (#187's trial of 6208d75)
        os.environ["HOLDSHORT_ACT_FILES"] = os.pathsep.join(FILES)
        audit_install(str(trace_dir), str(ROOT), FILES, False)  # before any test module is imported
        _thread_cases()
    original_subtest = unittest.TestCase.subTest

    def set_case(case):
        _CASE[0] = case
        os.environ["HOLDSHORT_ACT_CASE"] = case

    @contextlib.contextmanager
    def subTest(self, msg=unittest.case._subtest_msg_sentinel, **params):
        with original_subtest(self, msg, **params):
            previous = _CASE[0]  # the case open around this subtest: the test, or its enclosing subtest
            chain = _call_chain(self)
            given = ABSENT if msg is unittest.case._subtest_msg_sentinel else msg
            try:
                key = previous + case_level(chain, given, params)
                if chain is None:
                    broken.setdefault(key, "a subtest whose call chain does not reach its test method")
            except Unkeyable as e:  # no key that could match this row, and only it, in another run
                key = previous + UNKEYABLE_LEVEL  # no keyed row's level has this shape
                broken.setdefault(key, f"a subtest whose message, params or call chain cannot be keyed: {e}")
            self._subtest._fault_case = key
            set_case(key)
            try:
                yield
            finally:
                _ENDED.add(key)
                _ENDS[key] = time.monotonic_ns()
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
            set_case(test.id())

        def stopTest(self, test):
            _ENDED.add(test.id())
            _ENDS[test.id()] = time.monotonic_ns()
            super().stopTest(test)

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
            if any(c.isspace() for c in t.id()):  # a case key's levels begin at " @": a test id must hold no space
                broken.setdefault(t.id(), "a test id holding whitespace")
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
    child_acts = _child_acts(trace_dir, hits) if trace_dir is not None else []
    audit = []
    if trace_dir is not None:
        for f in sorted(trace_dir.glob("audit-*.jsonl")):
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    audit.append(json.loads(line))
                except ValueError:  # a record cut short (a killed child): an error of its own
                    audit.append({"event": "?", "error": f"a record that does not parse in {f.name}"})
    out.write_text(json.dumps({"results": results, "hits": hits, "audit": audit, "late": _LATE, "ends": _ENDS,
                               "child_acts": child_acts, "pid": os.getpid()}), encoding="utf-8")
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
    in_scripts, in_file = _statement_ends(text)
    return line, in_scripts.get(line, in_file.get(line, line))


@functools.lru_cache(maxsize=4)
def _statement_ends(text: str) -> tuple[dict[int, int], dict[int, int]]:
    """For _statement_span, from one parse of text and its scripts: each line a simple statement starts on -> its last
    line, in the scripts (the first script, and the first statement in walk order, that has one) and in the file."""
    tree = ast.parse(text)
    in_scripts: dict[int, int] = {}
    for first, _, code, stree in scripts(text, tree):
        for node in ast.walk(stree) if not stree.fm_coarse else ():
            if isinstance(node, ast.stmt) and not hasattr(node, "body"):
                in_scripts.setdefault(node.lineno + first - 1, node.end_lineno + first - 1)
    in_file: dict[int, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt) and not hasattr(node, "body"):
            in_file.setdefault(node.lineno, node.end_lineno)
    return in_scripts, in_file


@functools.lru_cache(maxsize=4)
def _analysis(text: str):
    """(names, statement heads, sites) of the file, and of each script in it ([(first, last, ...)]), lines absolute."""
    tree = ast.parse(text)
    sites, _ = site_nodes(tree, Names(tree), _methods(tree), _parents(tree))
    out = [(1, len(text.split("\n")), Names(tree), statement_heads(tree), sites)]
    for first, last, code, stree in scripts(text, tree):
        if stree.fm_coarse:
            continue  # a site in it is an inventory error: no act there to remove
        ssites, _ = site_nodes(stree, Names(stree), _methods(stree), _parents(stree))
        out.insert(0, (first, last, Names(stree), statement_heads(stree, first - 1),
                       [(n, line + first - 1, what, exprs) for n, line, what, exprs in ssites]))
    return out


def mutate(text: str, act: Act) -> str:
    """The text with the act replaced by its removal. Every line keeps its number (a removal shorter than what it
    replaces is padded with blank lines, or newlines inside the call it edits), so line numbers, the subtest call
    sites the case keys name among them, are the same in the baseline and the mutant (GPT on eb84b1a, F3)."""
    out = _mutate(text, act)
    if out.count("\n") != text.count("\n"):
        raise SystemExit(f"{act.file}:{act.first}: the removal of {act.id} moves lines")
    return out


def _lines_replaced(lines: list[str], first: int, last: int, new: str) -> str:
    """lines[first - 1:last] replaced by new and blank lines, one per line replaced."""
    lines[first - 1:last] = [new] + [""] * (last - first)
    return "\n".join(lines)


def _mutate(text: str, act: Act) -> str:
    lines = text.split("\n")
    first = lines[act.first - 1]
    indent = first[:len(first) - len(first.lstrip())]
    if not act.site:  # the marked lines, or the whole statement a one-line marker starts, become the removal
        last = act.last if act.last > act.first else _statement_span(text, act.first)[1]
        return _lines_replaced(lines, act.first, last, indent + (act.removal or "pass"))
    if act.removal:  # an explicit removal replaces the statement the marker is on
        return _lines_replaced(lines, act.first, _statement_span(text, act.first)[1], indent + act.removal)
    # derived: the real target in place of the replacement, for the site the marker names among the sites of its
    # statement (in order of position, as the markers are written)
    data = text.encode("utf-8")
    blines = data.split(b"\n")
    in_script, names, heads, sites = next((first > 1, nm, hd, st) for first, last, nm, hd, st in _analysis(text)
                                          if first <= act.first <= last)
    spans = [(lo, hi) for lo, hi in heads.values() if lo <= act.first <= hi]
    lo, hi = min(spans, key=lambda s: s[1] - s[0]) if spans else (act.first, act.first)
    here = sorted((n for n, line, _, _ in sites if lo <= line <= hi), key=lambda n: (n.lineno, n.col_offset))
    marked = [m.group(1) for k in range(lo, hi + 1) if "#" in lines[k - 1]
              for m in SITE.finditer(lines[k - 1][lines[k - 1].index("#"):])]
    if len(marked) != len(here) or act.id not in marked:
        raise SystemExit(f"{act.file}:{act.first}: {len(here)} sites, {len(marked)} site markers")
    node = here[marked.index(act.id)]
    if in_script and isinstance(node, ast.Call):  # a script's positions are not the file's: give its removal
        raise SystemExit(f"{act.file}:{act.first}: site {act.id}: a call in a script: give its removal (-> code)")

    def splice(expr, replacement):
        a = _abs(blines, expr.lineno, expr.col_offset)
        b = _abs(blines, expr.end_lineno, expr.end_col_offset)
        pad = b"\n" * data[a:b].count(b"\n")  # inside the call's parentheses: the lines after keep their numbers
        return (data[:a] + replacement.encode() + pad + data[b:]).decode("utf-8")
    if isinstance(node, ast.Call):
        meaning = names.resolve(node.func)
        if meaning == "unittest.mock.patch.object" and len(node.args) >= 2:
            target = node.args[2] if len(node.args) > 2 else next((k.value for k in node.keywords if k.arg == "new"),
                                                                    None)
            if target is not None:
                obj, name = ast.unparse(node.args[0]), ast.unparse(node.args[1])
                return splice(target, f"getattr({obj}, {name})")
        if meaning in ("setattr", "builtins.setattr") and len(node.args) == 3:
            obj, name = ast.unparse(node.args[0]), ast.unparse(node.args[1])
            return splice(node.args[2], f"getattr({obj}, {name})")
        raise SystemExit(f"{act.file}:{act.first}: site {act.id}: no removal can be derived for "
                         f"{ast.unparse(node.func)}: give one (-> code)")
    m = re.match(r"^(\s*)([\w.\[\]\"']+)\s*=\s*(.+?)(\s*#.*)?$", lines[act.first - 1])
    if not (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and m):
        raise SystemExit(f"{act.file}:{act.first}: site {act.id}: no removal can be derived: give one (-> code)")
    return _lines_replaced(lines, act.first, _statement_span(text, act.first)[1],
                           f"{m.group(1)}{m.group(2)} = {m.group(2)}")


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


def _scripts_outside(text: str, act: Act) -> list[str]:
    """The code of every script the file runs outside the act's lines (a mutant keeps every line's number): a mutant
    must leave each of them, and only a script inside the act's own lines may go with its removal (the coordinator on
    de1295d: an injected fault that is itself a script, removed); every script left must still compile (compiles)."""
    return sorted(code for first, last, code, _ in scripts(text, ast.parse(text))
                  if last < act.first or first > act.last)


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
    if r is None:  # a test or a parent row with no record of its own: its subtests reported (a child's failure
        subs = [v for k, v in results.items() if k.startswith(case + " @")]  # leaves its parent none)
        if subs and all(v["outcome"] in ("pass", "fail") for v in subs) and any(v["outcome"] == "fail" for v in subs):
            return "RED", next(v["detail"] for v in subs if v["outcome"] == "fail")
        if subs and any(v["outcome"] not in ("pass", "fail") for v in subs):
            return "HARNESS", next(v["detail"] for v in subs if v["outcome"] not in ("pass", "fail"))
    if r is None:
        return "HARNESS", "case missing"
    return {"fail": "RED", "pass": "GREEN"}.get(r["outcome"], "HARNESS"), r.get("detail", r["outcome"])


# The subTest cases that execute no act in a test where another of its subTest cases executes one (the coordinator on
# de1295d, Q2): each is a control row, valid by design, pinned by its test id and its levels' messages and params
# (case_label()) with the reason. Every other such case is an error: a fault-table entry that bypasses its act.
def _rows(test: str, reason: str, *rows) -> dict[tuple[str, str], str]:
    """CONTROL_CASES entries for one test of the grok host suite: each row a one-level subTest's message (a str) or
    its params (a dict), pinned as case_label() gives it."""
    test = "tools.test_grok_host." + test
    return {(test, _dumps({"msg": canonical(r), "params": canonical({})} if isinstance(r, str) else
                          {"params": canonical(dict(r))})): reason for r in rows}


CONTROL_CASES: dict[tuple[str, str], str] = {
    **_rows("GPTReview7da420c.test_q40_complete_responses_resolve_and_release",
            "control: the outcome server's valid MOCK reply (its no-act branch), completed beside the faulted rows",
            {"first": "mock", "rerun": False}, {"first": "mock", "rerun": True}),
    **_rows("GPTReview7da420c.test_q50_an_error_inside_a_choice_or_a_choice_count_other_than_one_blocks",
            "input: a body given to classify() as its argument (the served rows above are the faulted ones)",
            *({"body": b} for b in ("an error in the only choice", "an error in a choice without finish_reason",
                                    "a second choice with an error", "two clean choices", "no choices",
                                    "finish_reason error", "choices not a list", "an error in the message",
                                    "a user message", "a message that is not an object"))),
    **_rows("GPTReview7da420c.test_q53_a_bare_constant_or_a_duplicate_member_is_malformed",
            "input: a RAW_REPLIES body given to classify() as its argument (the served rows are the faulted ones)",
            *({"body": b} for b in ("nan", "infinity", "duplicate-finish", "duplicate-mock", "duplicate-content"))),
    **_rows("GPTReview7e9564d.test_l2_a_ledger_past_its_bounds_or_not_utf8_is_refused",
            "input: the ledger's bytes, written before the call (only the too-large row substitutes a bound)",
            "long-line", "long-last-line", "not-utf8"),
    **_rows("BreakTest742.test_k5b_the_loader_reads_at_most_its_bound_plus_one_byte",
            "input: a file of the size given, its stat as the loader reads it (the stale rows substitute one)",
            *({"what": w, "multibyte": m, "size": s, "stale": False} for w, s in (("brief", 262144),
                                                                                  ("decision", 2097152))
              for m in (False, True))),
    **_rows("GPTReview7da420c.test_q10_a_ledger_pair_binds_reservation_issuance_and_consumption_by_its_generation",
            "input: the ledger pair's state, written before the call (only the capacity row substitutes a bound)",
            "both, before the issuance", "the auth ledger alone", "the ledger alone", "after issuance: auth ledger",
            "after issuance: both"),
    **_rows("OwnerDecisions46fa979.test_o5_a_ledger_another_user_owns_or_can_write_is_refused",
            "input: the file's real mode, set before the call (only another owner is substituted, by site o5/fstat)",
            "ledger writable by group", "ledger writable by others", "auth ledger writable by others"),
    **_rows("IncompleteMock.test_i3_an_unverified_or_incomplete_reply_spends_no_watchdog_repair",
            "control: a successful \"stop\" reply spends no repair (its no-act branch), beside the faulted outcomes",
            {"finish": "stop"}),
}


def case_label(case: str) -> str:
    """A case's levels without their call chains: each level's message (when given) and params, as canonical JSON,
    outermost first, separated by " / "; the text CONTROL_CASES pins a case by."""
    _, levels = decode_case(case)
    out = []
    for level in levels:
        if level == "unkeyable":
            out.append("unkeyable")
            continue
        _, msg, params = level
        out.append(_dumps(dict({} if msg is ABSENT else {"msg": canonical(msg)}, params=canonical(dict(params)))))
    return " / ".join(out)


def _pin_keys(cases: list[str]) -> set[tuple[str, str]]:
    """Every key a pin can name a case by: its test and its case_label(), or its full levels."""
    out = set()
    for c in cases:
        test = c.split(" ")[0]
        out |= {(test, case_label(c) if " @" in c else ""), (test, c[len(test):])}
    return out


def pinned_cases(cases: list[str], pins, what: str) -> tuple[dict[str, tuple], list[str]]:
    """({case: the pin naming it}, problems): a pin (test, levels) names the cases of its test whose case_label() is
    levels, or whose own levels, call chains included, are levels exactly (case[len(test):]: a full pin). It must
    name exactly one: a label that two cases share (one message at two call sites) names neither, and is an error
    (pin each by its full levels); a case two pins name is an error too (GPT on 5a84be7, F8)."""
    by_label: dict[tuple, list[str]] = {}
    for c in cases:
        test = c.split(" ")[0]
        by_label.setdefault((test, case_label(c) if " @" in c else ""), []).append(c)
        if " @" in c:
            by_label.setdefault((test, c[len(test):]), []).append(c)
    out, problems = {}, []
    for key in sorted(pins):
        named = sorted(set(by_label.get(key, [])))
        if len(named) > 1:
            problems.append(f"{what}\t{key[0]}\ta pin naming {len(named)} cases ({key[1][:80]}): pin each by its full "
                            "levels (GPT on 5a84be7, F8)")
        elif named:
            if named[0] in out:
                problems.append(f"{what}\t{named[0]}\tnamed by two pins")
            out[named[0]] = key
    return out, problems


def uncovered_cases(results: dict, hits: dict, pins: dict, traced: set[str] | None = None) -> list[str]:
    """The problems of the control rule: in a test where at least one subTest case executed an act, a subTest case
    that executed none (a leaf: one that opened no subTest of its own; skipped cases aside) and is not pinned in pins;
    and a pin that names no case at all, for a test traced (traced: the full ids of the tests run; None: all)."""
    by_test: dict[str, list[str]] = {}
    for case, r in results.items():
        if " @" in case and r.get("outcome") != "skip":
            by_test.setdefault(case.split(" ")[0], []).append(case)
    named, problems = pinned_cases([c for cs in by_test.values() for c in cs], pins, "UNCOVERED")
    for test, cases in sorted(by_test.items()):
        leaves = [c for c in cases if not any(o != c and o.startswith(c + " @") for o in cases)]
        if not any(hits.get(c) for c in leaves):
            continue
        for c in sorted(leaves):
            if not hits.get(c) and c not in named:
                problems.append(f"UNCOVERED\t{c}\tno act ran in this case; another case of the test ran one")
    for key in sorted(set(pins) - _pin_keys([c for cs in by_test.values() for c in cs])):  # a control is also a
        if traced is None or key[0] in traced:  # fault table's row with no applying act: stale only naming no case
            problems.append(f"UNCOVERED\tstale control pin {key!r}: no such case")
    return problems


# The fault tables' rows (GPT on 660c1df, F8; the coordinator's direction): each row of a table whose entries are
# applied while the code under test runs (Part 34's B), by its test and its case's levels (case_label()), and the
# acts that apply that row's own fault. b_row_problems() checks the traced run against them.
def _b(test: str, *rows) -> dict[tuple[str, str], tuple[str, ...]]:
    """B_ROWS entries for one test (its id after "tools."): each row a one-level subTest's message (a str) or params
    (a dict), with the acts that apply that row's fault. A table iterated without subTest rows has no row to pin
    (GPT on eeed58f, F9)."""
    test = "tools." + test
    return {(test, _dumps({"msg": canonical(r), "params": canonical({})}) if isinstance(r, str)
             else _dumps({"params": canonical(dict(r))})): tuple(acts) for r, acts in rows}


B_ROWS: dict[tuple[str, str], tuple[str, ...]] = {
    # #187's mock-reply tables: each row serves its own reply shape through the incomplete-mock server
    **_b('test_grok_host.BreakTest3d215f8.test_gpt15_an_empty_error_object_in_a_mock_reply_is_an_error',
         ({'finish': 'stop'}, ('incomplete-mock/shape',)),
         ({'finish': 'length'}, ('incomplete-mock/shape',))),
    **_b('test_grok_host.BreakTest3d215f8.test_gpt15_n5_a_length_cut_mock_reply_needs_a_message_and_the_mock_marker',
         ('no message', ('incomplete-mock/shape',)),
         ('not marked MOCK', ('incomplete-mock/shape',))),
    **_b('test_grok_host.BreakTest3d215f8.test_gpt20_an_error_on_the_mock_reply_choice_is_an_error',
         ({'finish': 'stop'}, ('incomplete-mock/shape',)),
         ({'finish': 'length'}, ('incomplete-mock/shape',))),
    **_b('test_grok_host.IncompleteMock.test_i2_an_unknown_or_missing_mock_finish_reason_is_not_a_success',
         ({'finish': None}, ('incomplete-mock/shape',)),
         ({'finish': 'content_filter'}, ('incomplete-mock/shape',)),
         ({'finish': 1}, ('incomplete-mock/shape',))),
    **_b('test_grok_host.IncompleteMock.test_i3_an_unverified_or_incomplete_reply_spends_no_watchdog_repair',
         ({'finish': 'content_filter'}, ('incomplete-mock/shape',)),
         ({'finish': 'length'}, ('incomplete-mock/shape',))),
    **_b('test_grok_host.IncompleteMock.test_i4_a_mock_reply_from_another_model_is_not_a_success',
         ({'model': 'different-model'}, ('incomplete-mock/shape',)),
         ({'model': ''}, ('incomplete-mock/shape',))),
    **_b('test_grok_host.IncompleteMock.test_i5_a_malformed_stop_mock_reply_is_not_a_success',
         ({'case': 'no message'}, ('incomplete-mock/shape',)),
         ({'case': 'content null'}, ('incomplete-mock/shape',))),
    # GPT on 5a84be7, F7: tables whose rows share their acts and supply different values while the code under
    # test runs (a bound, a stat result, a broken copy, a repeated failure): live substitutions, so B
    **_b('test_grok_host.BreakTest742.test_h2_a_module_that_cannot_be_loaded_is_a_refusal_whatever_the_error',
         ('AttributeError', ('h2/here', 'bt742/attributeerror')),  # each row applies its own fault (GPT on eeed58f,
         ('ModuleNotFoundError', ('h2/here', 'bt742/modulenotfounderror')),  # F9)
         ('SyntaxError', ('h2/here', 'bt742/syntaxerror'))),
    **_b('test_grok_host.GPTReview7da420c.test_q16_a_new_ledger_pair_is_published_with_its_directory_flushed',
         ({'attempt': 0}, ('q16/dir-flush-raise', 'q16/fsync-fails')),
         ({'attempt': 1}, ('q16/dir-flush-raise', 'q16/fsync-fails')),
         ({'attempt': 2}, ('q16/dir-flush-raise', 'q16/fsync-fails'))),
    **_b('test_grok_host.GPTReview7da420c.test_q16b_a_new_ledger_directory_is_published_in_its_parent',
         ({'attempt': 0}, ('q16b/fsync-fails', 'q16b/raise')),
         ({'attempt': 1}, ('q16b/fsync-fails', 'q16b/raise'))),
    **_b('test_grok_host.GPTReviewBfd78ba.test_g4_the_decision_bytes_checked_are_the_bytes_written',
         ({'row': 'its size'}, ('g4/limit', 'g4/module')),
         ({'row': 'one byte under it'}, ('g4/limit', 'g4/module'))),
    **_b('test_grok_host.GPTReviewEb817e9.test_k1_admissions_count_what_earlier_reservations_still_owe',
         ({'label': 'issued and consumed', 'fits': 'fits'}, ('k1/bound',)),
         ({'label': 'issued and consumed', 'fits': 'one byte short'}, ('k1/bound',)),
         ({'label': 'issued, consumed and resolved', 'fits': 'fits'}, ('k1/bound',)),
         ({'label': 'issued, consumed and resolved', 'fits': 'one byte short'}, ('k1/bound',)),
         ({'label': 'issued, not yet consumed', 'fits': 'fits'}, ('k1/bound',)),
         ({'label': 'issued, not yet consumed', 'fits': 'one byte short'}, ('k1/bound',)),
         ({'label': 'two admissions before any auth write', 'fits': 'fits'}, ('k1/bound',)),
         ({'label': 'two admissions before any auth write', 'fits': 'one byte short'}, ('k1/bound',))),
    **_b('test_host_watchdog.SupervisorPreflight.test_state_write_problem_refuses_a_rename_the_sticky_bit_forbids',
         ({'owner': 4242}, ('wd-sticky/geteuid', 'wd-sticky/lstat', 'wd-sticky/stat')),
         ({'owner': 4244}, ('wd-sticky/geteuid', 'wd-sticky/lstat', 'wd-sticky/stat'))),
    **_b('test_grok_host.BreakTest742.test_k5b_the_loader_reads_at_most_its_bound_plus_one_byte',
         ({'what': 'brief', 'multibyte': False, 'size': 262144, 'stale': True}, ('k5b/stat',)),
         ({'what': 'brief', 'multibyte': False, 'size': 262145, 'stale': True}, ('k5b/stat',)),
         ({'what': 'brief', 'multibyte': False, 'size': 266241, 'stale': True}, ('k5b/stat',)),
         ({'what': 'brief', 'multibyte': True, 'size': 262144, 'stale': True}, ('k5b/stat',)),
         ({'what': 'brief', 'multibyte': True, 'size': 262145, 'stale': True}, ('k5b/stat',)),
         ({'what': 'brief', 'multibyte': True, 'size': 266241, 'stale': True}, ('k5b/stat',)),
         ({'what': 'decision', 'multibyte': False, 'size': 2097152, 'stale': True}, ('k5b/stat',)),
         ({'what': 'decision', 'multibyte': False, 'size': 2097153, 'stale': True}, ('k5b/stat',)),
         ({'what': 'decision', 'multibyte': False, 'size': 2101249, 'stale': True}, ('k5b/stat',)),
         ({'what': 'decision', 'multibyte': True, 'size': 2097152, 'stale': True}, ('k5b/stat',)),
         ({'what': 'decision', 'multibyte': True, 'size': 2097153, 'stale': True}, ('k5b/stat',)),
         ({'what': 'decision', 'multibyte': True, 'size': 2101249, 'stale': True}, ('k5b/stat',))),
    **_b('test_grok_host.GPTReview7da420c.test_q10_a_ledger_pair_binds_reservation_issuance_and_consumption_by_its_'
         'generation',
         ('the capacity bound', ('q10/bound',))),
    **_b('test_grok_host.GPTReview7da420c.test_q20_the_state_dir_probe_is_removed_whatever_its_close_raises',
         ('EIO', ('q20/close-raise',)),
         ('interrupt', ('q20/close-raise',))),
    **_b('test_grok_host.GPTReview7da420c.test_q25_a_child_killed_after_its_consumption_leaves_the_job_blocked',
         ({'killed': 'after'}, ('q25/kill-after',)),
         ({'killed': 'before'}, ('q25/kill-before',))),
    **_b('test_grok_host.GPTReview7da420c.test_q29e_an_interrupted_unlock_still_closes_every_descriptor',
         ('the release after use', ('q29e/unlock-interrupt',)),
         ('the renamed-snapshot retry', ('q29e/partner-appears', 'q29e/unlock-interrupt'))),
    **_b('test_grok_host.GPTReview7da420c.test_q40_complete_responses_resolve_and_release',
         ({'first': 'length', 'rerun': True}, ('outcome-server/finish',)),
         ({'first': 'unmarked', 'rerun': True}, ('outcome-server/unmarked',))),
    **_b('test_grok_host.GPTReview7da420c.test_q41_an_unrecognised_reply_leaves_the_task_unresolved',
         ({'reply': '502'}, ('outcome-server/status',)),
         ({'reply': '504'}, ('outcome-server/status',)),
         ({'reply': 'error200'}, ('outcome-server/error200',)),
         ({'reply': 'filter'}, ('outcome-server/finish',)),
         ({'reply': 'length-and-chunked'}, ('outcome-server/chunked',)),
         ({'reply': 'tools'}, ('outcome-server/finish',)),
         ({'reply': 'truncated'}, ('outcome-server/truncated',)),
         ({'reply': 'two-lengths'}, ('outcome-server/two-lengths',))),
    **_b('test_grok_host.GPTReview7da420c.test_q42_crashes_around_the_completion_record',
         ('child killed after the response', ('kill-after-response/kill', 'kill-after-response/write-private',
                                              'scripted_parent/load', 'scripted_parent/supervise')),  # its own sites
         ('parent killed after completion', ('after-completion/kill', 'scripted-parent/record')),  # (F8)
         ('parent killed before completion', ('before-completion/kill', 'scripted-parent/record'))),
    **_b('test_grok_host.GPTReview7da420c.test_q44_a_completion_record_that_cannot_be_written_leaves_the_task_unres'
         'olved',
         ({'closure': 'closed_flush_fails'}, ('q44/closed-flush-raise', 'q44/closed-flush-write')),
         ({'closure': 'closed_marker_fails'}, ('q44/closed-marker-raise', 'q44/closed-marker-write')),
         ({'closure': 'closed_not_written'}, ('q44/closed-not-written-raise',))),
    **_b('test_grok_host.GPTReview7da420c.test_q50_an_error_inside_a_choice_or_a_choice_count_other_than_one_blocks',
         ({'reply': 'choice-error'}, ('outcome-server/choice-error',)),
         ({'reply': 'choice-error-unfinished'}, ('outcome-server/choice-error',)),
         ({'reply': 'finish-error'}, ('outcome-server/finish-error',)),
         ({'reply': 'message-error'}, ('outcome-server/message-error',)),
         ({'reply': 'no-choices'}, ('outcome-server/no-choices',)),
         ({'reply': 'role-user'}, ('outcome-server/role-user',)),
         ({'reply': 'two-choices'}, ('outcome-server/two-choices',))),
    **_b('test_grok_host.GPTReview7da420c.test_q52_an_explicit_null_finish_reason_or_a_deep_body_blocks',
         ({'reply': 'deep'}, ('outcome-server/deep',)),
         ({'reply': 'no-finish'}, ('outcome-server/no-finish',)),
         ({'reply': 'null-finish'}, ('outcome-server/null-finish',))),
    **_b('test_grok_host.GPTReview7da420c.test_q53_a_bare_constant_or_a_duplicate_member_is_malformed',
         ({'reply': 'duplicate-finish'}, ('outcome-server/raw',)),
         ({'reply': 'nan'}, ('outcome-server/raw',))),
    **_b('test_grok_host.GPTReview7da420c.test_q54_the_child_and_the_parent_share_one_completion_point',
         ({'mode': 'fail-final-dir-flush'}, ('fail-final-dir-flush/raise', 'fail-final-dir-flush/sync')),
         ({'mode': 'marker-flush-fails'},  # the shared write wrapper (its site) and the raise after the write
          ('marker-flush-fails/raise', 'marker-flush-fails/write', 'marker-write-fails/write-private')),
         ({'mode': 'marker-torn'},
          ('marker-flush-fails/raise', 'marker-torn/write', 'marker-write-fails/write-private')),
         ({'mode': 'marker-write-fails'}, ('marker-write-fails/raise', 'marker-write-fails/write-private'))),
    **_b('test_grok_host.GPTReview7da420c.test_q57_a_malformed_handoff_file_is_reported_as_an_unknown_outcome_witho'
         'ut_a_traceback',
         ('a list as the nonce', ('q57/replace', 'q57/write')),
         ('a nonce of another form', ('q57/replace', 'q57/write')),
         ('a number as the nonce', ('q57/replace', 'q57/write')),
         ("a refusal note nested past the decoder's limit", ('q57/replace', 'q57/write')),
         ("another hand-off's nonce", ('q57/replace', 'q57/write')),
         ("nested past the decoder's limit", ('q57/replace', 'q57/write')),
         ('not an object', ('q57/replace', 'q57/write'))),
    **_b('test_grok_host.GPTReview7da420c.test_q59_a_refusal_after_consumption_survives_an_unreadable_replacement',
         ("nested past the decoder's limit",
          ('refuse_after_consumption_with/replace', 'refuse_after_consumption_with/write')),
         ('not UTF-8', ('refuse_after_consumption_with/replace', 'refuse_after_consumption_with/write')),
         ('removed', ('refuse_after_consumption_with/replace',))),
    **_b('test_grok_host.GPTReview7da420c.test_q60_the_parent_reports_a_childs_closure_whatever_became_of_the_autho'
         'rization_file',
         ("another hand-off's", ('q60/foreign', 'q60/replace', 'q60/write')),
         ("nested past the decoder's limit", ('q60/nested', 'q60/replace', 'q60/write')),
         ('one space more', ('q60/one-space', 'q60/replace', 'q60/write')),
         ('removed', ('q60/replace',)),
         ('removed, the pair moved aside', ('q60/move-aside', 'q60/replace'))),
    **_b('test_grok_host.GPTReview7da420c.test_q61_a_genuine_publication_or_refusal_of_another_dispatch_never_resol'
         'ves_this_one',
         ('publication', ('q61/copy',)),
         ('refusal note', ('q61/copy',))),
    **_b('test_grok_host.GPTReview7e9564d.test_l2_a_ledger_past_its_bounds_or_not_utf8_is_refused',
         ('too-large', ('l2/bounds',))),
    **_b('test_grok_host.GPTReview9d89e01.test_f1a_the_parent_refuses_helper_exports_of_the_wrong_shape',
         ('BRIEF_MAX_BYTES-zero', ('malformed/brief_max_bytes-zero',)),
         ('BriefError-not-a-class', ('malformed/brieferror-not-a-class',)),
         ('DECISION_MAX_BYTES-a-string', ('malformed/decision_max_bytes-a-string',)),
         ('POLICY_MAX_BYTES-missing', ('malformed/policy_max_bytes-missing',)),
         ('decide-generator', ('malformed/decide-generator',)),
         ('decide-now-required', ('malformed/decide-now-required',)),
         ('decide-one-argument', ('malformed/decide-one-argument',)),
         ('load_brief-async-generator', ('malformed/load_brief-async-generator',)),
         ('load_brief-not-callable', ('malformed/load_brief-not-callable',)),
         ('load_host_policy-async-callable-object', ('malformed/load_host_policy-async-callable-object',)),
         ('load_host_policy-async-partial-subclass', ('malformed/load_host_policy-async-partial-subclass',)),
         ('supervise-a-class', ('malformed/supervise-a-class',)),
         ('supervise-async', ('malformed/supervise-async',)),
         ('supervise-async-behind-wraps', ('malformed/supervise-async-behind-wraps',)),
         ('supervise-async-partialmethod-call', ('malformed/supervise-async-partialmethod-call',)),
         ('supervise-one-argument', ('malformed/supervise-one-argument',)),
         ('supervise-partial-of-a-class', ('malformed/supervise-partial-of-a-class',)),
         ('supervise-partial-of-wrapped-async', ('malformed/supervise-partial-of-wrapped-async',))),
    **_b('test_grok_host.GPTReview9d89e01.test_f1b_the_sending_child_refuses_helper_exports_of_the_wrong_shape',
         ('DECISION_MAX_BYTES-a-string', ('malformed/decision_max_bytes-a-string',)),
         ('decide-generator', ('malformed/decide-generator',)),
         ('decide-now-required', ('malformed/decide-now-required',)),
         ('decide-one-argument', ('malformed/decide-one-argument',)),
         ('supervise-async', ('malformed/supervise-async',)),
         ('supervise-one-argument', ('malformed/supervise-one-argument',))),
    **_b('test_grok_host.GPTReview9d89e01.test_f2a_the_parent_hashes_the_brief_within_its_bound_and_refuses_otherwi'
         'se',
         ('fifo', ('f2a/to-fifo',)),
         ('oversized', ('f2a/oversized',))),
    **_b('test_grok_host.GPTReview9d89e01.test_f2b_the_sending_child_hashes_brief_and_policy_within_their_bounds',
         ('brief-fifo', ('f2b/to-fifo',)),
         ('policy-oversized', ('f2b/oversized',))),
    **_b('test_grok_host.GPTReviewBfd78ba.test_g1a_the_parent_refuses_a_helper_that_exits_or_is_an_incompatible_ver'
         'sion',
         ('SyntaxError-in-route', ('breakages/syntaxerror',)),
         ('SystemExit', ('breakages/systemexit',)),
         ('old-brief_route', ('breakages/old-brief-route',)),
         ('old-route', ('breakages/old-route',))),
    **_b('test_grok_host.GPTReviewBfd78ba.test_g1b_the_sending_child_refuses_a_helper_that_exits_or_is_an_incompati'
         'ble_version',
         ('SyntaxError-in-route', ('breakages/syntaxerror',)),
         ('SystemExit', ('breakages/systemexit',)),
         ('old-brief_route', ('breakages/old-brief-route',)),
         ('old-route', ('breakages/old-route',))),
    **_b('test_grok_host.OwnerDecisions46fa979.test_o5_a_ledger_another_user_owns_or_can_write_is_refused',
         ('auth ledger owned by another user', ('o5/fstat',)),
         ('ledger owned by another user', ('o5/fstat',))),
    **_b('test_host_watchdog.SupervisorPreflight.test_a_directory_too_short_for_a_default_report_is_refused_before_'
         'the_command',
         ({'limit': 32}, ('wd-short-dir/pathconf',)),
         ({'limit': 33}, ('wd-short-dir/pathconf',)),
         ({'status': 'blocked'}, ('wd-short-dir/pathconf-minimum',)),
         ({'status': 'needs-human'}, ('wd-short-dir/pathconf-minimum',))),
    **_b('test_host_watchdog.SupervisorPreflight.test_state_write_problem_removes_its_sibling_when_interrupted',
         ('close', ('wd-sibling-interrupt/close-raise',)),
         ('fsync', ('wd-sibling-interrupt/fsync-raise', 'wd-sibling-interrupt/fsync'))),  # its own site (F8)
    **_b('test_host_watchdog.Watchdog.test_cleanup_on_exit_is_off_by_default_and_its_result_is_printed_beside_the_o'
         'utcome',
         ({'code': 0, 'cleanup': ''}, ('wd-cleanup/run',)),  # subTest rows, by their labels (GPT on eeed58f, F9)
         ({'code': 0, 'cleanup': 'none-left'}, ('wd-cleanup/run',)),
         ({'code': 1, 'cleanup': 'failed'}, ('wd-cleanup/run',))),
}


def _shared(test: str, *acts: str) -> dict[str, tuple[str, ...]]:
    """A TABLE_SHARED_ACTS entry (the test's id after "tools.")."""
    return {"tools." + test: tuple(acts)}


TABLE_SHARED_ACTS: dict[str, tuple[str, ...]] = {  # setup every row of a fault table runs, declared: each a site that
    # puts the code under test's own loader, supervisor or helper in place for every row, or a substitution every row
    # (and a control) shares; measured on a traced run of both host suites (GPT on f8771df, F8)
    **_shared('test_grok_host.BreakTest742.test_k5b_the_loader_reads_at_most_its_bound_plus_one_byte', 'k5b/read'),
    **_shared('test_grok_host.GPTReview7da420c.test_q10_a_ledger_pair_binds_reservation_issuance_and_consumption_by'
              '_its_generation', 'q10/aside'),
    **_shared('test_grok_host.GPTReview7da420c.test_q20_the_state_dir_probe_is_removed_whatever_its_close_raises',
              'q20/close'),
    **_shared('test_grok_host.GPTReview7da420c.test_q25_a_child_killed_after_its_consumption_leaves_the_job_blocked',
              'q25/consume', 'q25/load', 'q25/supervise'),
    **_shared('test_grok_host.GPTReview7da420c.test_q29e_an_interrupted_unlock_still_closes_every_descriptor',
              'q29e/flock'),
    **_shared('test_grok_host.GPTReview7da420c.test_q44_a_completion_record_that_cannot_be_written_leaves_the_task_'
              'unresolved', 'q44/append-closure', 'q44/load', 'q44/no-child'),
    **_shared('test_grok_host.GPTReview7da420c.test_q54_the_child_and_the_parent_share_one_completion_point',
              'scripted_parent/load', 'scripted_parent/supervise'),
    **_shared('test_grok_host.GPTReview7da420c.test_q57_a_malformed_handoff_file_is_reported_as_an_unknown_outcome_'
              'without_a_traceback', 'q57/load', 'q57/supervise'),
    **_shared('test_grok_host.GPTReview7da420c.test_q59_a_refusal_after_consumption_survives_an_unreadable_'
              'replacement', 'refuse_after_consumption_with/verify'),
    **_shared('test_grok_host.GPTReview7da420c.test_q60_the_parent_reports_a_childs_closure_whatever_became_of_the_'
              'authorization_file', 'q60/brief-change', 'q60/load', 'q60/supervise', 'q60/verify'),
    **_shared('test_grok_host.GPTReview7da420c.test_q61_a_genuine_publication_or_refusal_of_another_dispatch_never_'
              'resolves_this_one', 'q61/consume', 'q61/load', 'q61/supervise'),
    **_shared('test_grok_host.GPTReview9d89e01.test_f1a_the_parent_refuses_helper_exports_of_the_wrong_shape',
              'f1a/here'),
    **_shared('test_grok_host.GPTReview9d89e01.test_f1b_the_sending_child_refuses_helper_exports_of_the_wrong_shape',
              'captured_child/load', 'captured_child/supervise', 'parent-keeps-auth/complete', 'run_child/here'),
    **_shared('test_grok_host.GPTReview9d89e01.test_f2a_the_parent_hashes_the_brief_within_its_bound_and_refuses_'
              'otherwise', 'swap_after_reservation/reserve'),
    **_shared('test_grok_host.GPTReview9d89e01.test_f2b_the_sending_child_hashes_brief_and_policy_within_their_'
              'bounds', 'captured_child/load', 'captured_child/supervise', 'parent-keeps-auth/complete'),
    **_shared('test_grok_host.GPTReviewBfd78ba.test_g1a_the_parent_refuses_a_helper_that_exits_or_is_an_'
              'incompatible_version', 'g1a/here'),
    **_shared('test_grok_host.GPTReviewBfd78ba.test_g1b_the_sending_child_refuses_a_helper_that_exits_or_is_an_'
              'incompatible_version', 'g1b/here', 'g1b/load-capturing', 'g1b/supervise', 'parent-keeps-auth/complete'),
    **_shared('test_host_watchdog.SupervisorPreflight.test_state_write_problem_removes_its_sibling_when_interrupted',
              'wd-sibling-interrupt/close'),
}


def b_row_problems(results: dict, hits: dict, rows: dict, controls: dict, traced: set[str] | None = None,
                   shared: dict | None = None) -> list[str]:
    """The fault-table rule (GPT on 660c1df, F8; the coordinator's direction): every row of B_ROWS (a test and its
    case's levels, as case_label() gives them) executes each of its declared acts, the acts that apply its own fault;
    in a test with a B row, every leaf row is a B row or a CONTROL_CASES control; and a test with two or more leaf
    rows any of which executes an act is a fault table, so has B rows, whether or not its rows' acts differ (rows
    sharing their acts can supply different values while the code under test runs: GPT on 5a84be7, F7).
    Every act a row or control of a table runs is classified (GPT on f8771df, F8): a row's own declared act, or one
    its table declares shared (shared: TABLE_SHARED_ACTS, setup every row of the table runs); anything else is an
    error, and so is a declared shared act some row does not run. A control runs exactly the declared shared acts
    (no fewer, no more), never compared with what its rows happened to share; every declared row is classified, a
    nested one as a leaf (GPT on c53d5cc, F9).
    A pin naming no case of a test
    traced (traced: the full ids of the tests run; None: all) is an error."""
    by_test: dict[str, list[str]] = {}
    for case, r in results.items():
        if r.get("outcome") != "skip":
            by_test.setdefault(case.split(" ")[0], []).append(case)
    every = [c for cases in by_test.values() for c in cases]
    b_named, problems = pinned_cases(every, rows, "B_ROW")
    c_named, _ = pinned_cases(every, controls, "B_ROW")  # (its own problems: uncovered_cases())
    for case in sorted(set(b_named) & set(c_named)):
        problems.append(f"B_ROW\t{case}\tpinned both as a fault row (B_ROWS) and as a control (CONTROL_CASES)")
    for key in sorted(set(rows) - _pin_keys(every)):
        if traced is None or key[0] in traced:
            problems.append(f"B_ROW\tstale B_ROWS pin {key!r}: no such case")
    for case, key in sorted(b_named.items()):  # every row, by its own case
        missing = sorted(set(rows[key]) - set(hits.get(case, [])))
        if missing:
            problems.append(f"B_ROW\t{case}\tthis row did not execute its own declared acts {missing}")
    declared = {t for t, _ in rows}
    for test, label in sorted(rows):
        if label == "" and (traced is None or test in traced):
            problems.append(f"B_ROW\t{test}\ta fault table iterated without subTest rows: no row told from another "
                            "(GPT on eeed58f, F9)")
    shared = shared or {}
    for test, cases in sorted(by_test.items()):  # GPT on eeed58f, F9: a row's fault applies in that row alone
        own = {case: set(rows[b_named[case]]) for case in cases if case in b_named}
        if not own:
            continue
        common = set.intersection(*own.values())
        declared_shared = set(shared.get(test, ()))
        everyone = set().union(*own.values())
        leaves = [c for c in cases if " @" in c and not any(o != c and o.startswith(c + " @") for o in cases)]
        for case in sorted(set(leaves) | set(own)):  # GPT on f8771df, F8: every act a row runs, classified: every
            if case in c_named:  # leaf, and every declared row at any level (GPT on c53d5cc, F9); a control below
                continue
            extra = sorted(set(hits.get(case, [])) - own.get(case, set()) - declared_shared - everyone)
            if extra:
                problems.append(f"B_ROW\t{case}\tran {extra}, acts no row of its table declares (B_ROWS) and the "
                                "table does not declare shared (TABLE_SHARED_ACTS): GPT on f8771df, F8")
        for case in sorted(own):
            missing = sorted(declared_shared - set(hits.get(case, [])))
            if missing:
                problems.append(f"B_ROW\t{case}\tdid not run {missing}, its table's declared shared acts "
                                "(TABLE_SHARED_ACTS: setup every row runs): GPT on f8771df, F8")
        for case in cases:
            if case in own or case in c_named:
                continue
            stray = sorted((set(hits.get(case, [])) & everyone) - common)
            if stray:  # a parent, or an enclosing level: its verdict is any row's, so a sibling's failure would do
                problems.append(f"B_ROW\t{case}\tran {stray}, acts of single rows, outside those rows (each fault is "
                                "applied inside its own row: GPT on eeed58f, F9)")
        for case in cases:
            if case in own:
                stray = sorted((set(hits.get(case, [])) & set().union(*own.values())) - own[case])
                if stray:
                    problems.append(f"B_ROW\t{case}\tran {stray}, another row's own acts")
    for test, cases in sorted(by_test.items()):  # a control: no act every row does not share, and its checks passed
        controls = [c for c in cases if c in c_named]
        if not controls:
            continue
        declared_shared = set(shared.get(test, ()))  # the declared set, never the rows' observed intersection (F8)
        for c in controls:
            missing = sorted(declared_shared - set(hits.get(c, [])))  # exactly the declared set (GPT on c53d5cc, F9)
            if missing:
                problems.append(f"B_ROW\t{c}\ta control (CONTROL_CASES) that did not run {missing}, its table's "
                                "declared shared acts: a control runs exactly them (GPT on c53d5cc, F9)")
            extra = sorted(set(hits.get(c, [])) - declared_shared)
            if extra:
                problems.append(f"B_ROW\t{c}\ta control (CONTROL_CASES) that ran {extra}, acts its table does not "
                                "declare shared (TABLE_SHARED_ACTS): a fault applied in a control (GPT on eeed58f, "
                                "F9; on f8771df, F8)")
            if results.get(c, {}).get("outcome") != "pass":
                problems.append(f"B_ROW\t{c}\ta control (CONTROL_CASES) that did not pass its own checks "
                                f"({results.get(c, {}).get('outcome')}): its declared behaviour is unshown")
    for test, cases in sorted(by_test.items()):
        leaves = [c for c in cases if " @" in c and not any(o != c and o.startswith(c + " @") for o in cases)]
        if test in declared:
            for c in leaves or [test]:
                if c not in b_named and c not in c_named:
                    problems.append(f"B_ROW\t{c}\ta row of a fault table neither in B_ROWS nor in CONTROL_CASES")
            continue
        if len(leaves) > 1 and any(hits.get(c) for c in leaves):  # rows that run acts: a fault table, declared row
            problems.append(f"B_ROW\t{test}\tits rows execute acts: a fault table with no B_ROWS (its rows must be "
                            "declared, whether or not they differ in acts: GPT on 5a84be7, F7)")
    return problems


LATE_EXEMPT_EVENTS = frozenset({"exit"})  # a parent's record of a child's end: bookkeeping, not an act of its case


def _child_acts(trace_dir: Path, hits: dict) -> list:
    """The children's act traces (child-<pid>.tsv: one line per occurrence, with its time): each act added to its
    case's hits (coverage: once), and (case, act, the latest time it ran, child pid) for the lifetime check: an act
    a child repeated after its case ended is late even if it first ran within it (GPT on c53d5cc, F5)."""
    latest: dict[tuple, int] = {}
    for f in sorted(trace_dir.glob("child-*.tsv")):
        pid = f.stem.split("-", 1)[1]
        for line in f.read_text(encoding="utf-8").splitlines():
            case, ident, when = line.split("\t")
            hits.setdefault(case, [])
            if ident not in hits[case]:
                hits[case].append(ident)
            key = (case, ident, pid)
            latest[key] = max(latest.get(key, 0), int(when))
    return [(case, ident, when, pid) for (case, ident, pid), when in sorted(latest.items())]


def late_descendants(audit: list[dict], child_acts: list, ends: dict[str, int], harness: int | None) -> list[str]:
    """THREAD problems: a child process's act, or any record it made (but LATE_EXEMPT_EVENTS), after the case it
    carries ended (its launch's case: _child_env), by one clock for every process (GPT on f8771df, F5). The traced
    run's own process is judged by thread (_case(), _LATE)."""
    late: dict[str, set] = {}
    for r in audit:
        end = ends.get(r.get("case"))
        if (r.get("pid") != harness and r.get("t") is not None and end is not None and r["t"] > end
                and r.get("event") not in LATE_EXEMPT_EVENTS):
            late.setdefault(r["case"], set()).add(f"pid {r.get('pid')} {r.get('event')}")
    for case, ident, when, pid in child_acts:
        end = ends.get(case)
        if end is not None and when > end:
            late.setdefault(case, set()).add(f"pid {pid} act {ident}")
    return [f"THREAD\t{case}\ta child process of this case acted after it ended ({', '.join(sorted(seen))[:160]}): "
            "what it did has no case of its own (GPT on f8771df, F5)" for case, seen in sorted(late.items())]


def extra_predictions(preds: dict[str, dict], extra: list) -> dict[str, dict]:
    """preds with extra lines added: [rel, kind, first, last, detail], detail as JSON gives it ("c-text" and a code
    names the script template with that code). Development only: the static rules as they stood before a fix
    accepted these, and the runtime cross-check must flag what ran without any static rule (GPT on 660c1df, F1-F7)."""
    out = {rel: {"lines": list(p["lines"]), "templates": p["templates"]} for rel, p in preds.items()}
    for rel, kind, lo, hi, detail in extra:
        if isinstance(detail, list) and detail and detail[0] == "c-text":
            detail = ("c", next(i for i, t in enumerate(out[rel]["templates"]) if t["code"] == detail[1]))
        elif isinstance(detail, list) and detail and detail[0] == "py":
            detail = ("py", frozenset(detail[1]))
        elif isinstance(detail, list):
            detail = tuple(detail)
        out[rel]["lines"].append((kind, lo, hi, detail))
    return out


def prove(acts_: list[Act], base: Path, jobs: int, timeout: int, only: list[str] = (), extra: list = ()):
    snapshot = base / "snapshot"
    copy_tree(ROOT, snapshot)
    head = {}  # the tree's .py files before the traced run: a repository program is these bytes (GPT on eeed58f, F2)
    for path in snapshot.rglob("*.py"):
        head[str(path.relative_to(snapshot))] = hashlib.sha256(path.read_bytes()).hexdigest()
    traced = run_harness(snapshot, list(only), True, timeout * 6)
    if isinstance(traced, str):
        raise SystemExit(f"the traced run failed: {traced}")
    results, hits = traced["results"], traced["hits"]
    bad_base = {c: r for c, r in results.items() if r["outcome"] not in ("pass", "skip")}
    skipped = {c: r for c, r in results.items() if r["outcome"] == "skip"}  # environment skips: no act ran in them
    for c, r in sorted(skipped.items()):
        print(f"SKIPPED\t{c}\t{r.get('detail', '')}", flush=True)
    traced_tests = {c.split(" ")[0] for c in results} if only else None
    pins = {k: v for k, v in CONTROL_CASES.items()  # the pins of the files under proof (FILES) only
            if k[0].rsplit(".", 2)[0].replace(".", "/") + ".py" in FILES}
    uncovered = uncovered_cases(results, hits, pins, traced_tests)
    b_pins = {k: v for k, v in B_ROWS.items() if k[0].rsplit(".", 2)[0].replace(".", "/") + ".py" in FILES}
    shared_pins = {k: v for k, v in TABLE_SHARED_ACTS.items() if k.rsplit(".", 2)[0].replace(".", "/") + ".py" in FILES}
    uncovered += b_row_problems(results, hits, b_pins, pins, traced_tests, shared_pins)
    preds = extra_predictions({rel: predictions(rel, snapshot) for rel in FILES}, list(extra))
    audit, counts = audit_problems(traced.get("audit", []), preds, str(snapshot.resolve()), head)
    uncovered += audit
    uncovered += [f"THREAD\t{case}\ta thread started in this case acted after it ended ({', '.join(names)[:120]}): "
                  "what it did has no case of its own (GPT on eeed58f, F11)"
                  for case, names in sorted(traced.get("late", {}).items())]
    uncovered += late_descendants(traced.get("audit", []), traced.get("child_acts", []), traced.get("ends", {}),
                                  traced.get("pid"))
    for test, n in sorted(counts.items()):  # deletes, chmods and the like: counted, never judged (AUDIT_RECORDED)
        print(f"RECORDED\t{test}\t" + ", ".join(f"{e} {k}" for e, k in sorted(n.items())), flush=True)
    for line in uncovered:
        print(line, flush=True)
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
            if problem is None and _scripts_outside(mutated, act) != _scripts_outside(before, act):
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
    return rows, bad_base, uncovered


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fault-injection inventory and its per-case mutants (GPT on 680fb49 and 8f6150e: close the class by design).")
    ap.add_argument("--inventory", action="store_true")
    ap.add_argument("--harness")
    ap.add_argument("--trace-dir")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--dev", action="store_true", help="development only: prove despite inventory problems")
    ap.add_argument("--dev-tests", nargs="*", default=[], help="development only: trace just these tests (full ids)")
    ap.add_argument("--files", nargs="+", help="the test files, relative to the tree (default: the two host suites)")
    ap.add_argument("--dev-extra-predictions", help="development only: a JSON file of predictions to add (see "
                                                    "extra_predictions())")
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
        extra = json.loads(Path(args.dev_extra_predictions).read_text(encoding="utf-8")) if (
            args.dev_extra_predictions) else []
        rows, bad_base, uncovered = prove(found, base, args.jobs, args.timeout, args.dev_tests, extra)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    if bad_base:
        print(f"{len(bad_base)} case(s) not passing in the traced run:")
        for c, r in sorted(bad_base.items()):
            print(f"    {c}\t{r['outcome']}\t{r.get('detail', '')}")
    red = sum(1 for _, _, o, _ in rows if o == "RED")
    cases = sum(len(c) for _, c, _, _ in rows)
    print(f"{len(rows)} acts, {cases} act-case pairs; {red} acts red in every case; {len(rows) - red} not; "
          f"{len(uncovered)} control-rule problem(s)")
    return 0 if red == len(rows) and not bad_base and not uncovered and not problems and not (
        args.dev or args.dev_tests or args.dev_extra_predictions) else 1


if __name__ == "__main__":
    sys.exit(main())
