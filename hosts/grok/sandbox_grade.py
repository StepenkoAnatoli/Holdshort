#!/usr/bin/env python3
"""Sandboxed grading of model-written code (offline, local), with the candidate in its own process.

Every candidate runs twice, and a pass needs both runs (grade(); README.md has the table of verdicts). The split run,
described here, keeps the tests from the candidate, but re-implements parts of Python over a channel. The plain run
(PLAIN) is one ordinary Python process, which the candidate could forge. A candidate that only the plain run passes is
`needs-review`, never a pass.

Architecture of the split run (review 3, F-01/F-02/F-05): two processes, each in its own bubblewrap sandbox.

  executor  the ONLY process that runs candidate code. bwrap with new user, PID, network, IPC, UTS and cgroup
            namespaces, no /proc (F-03), a read-only system, a seccomp filter installed by the trusted stub
            BEFORE any candidate code is imported (network sockets, fork/vfork/exec, non-thread clone, ptrace,
            process_vm_*, mount/unshare/setns, bpf, io_uring, keyctl, pidfd_getfd ... kill the process), and
            rlimits. It holds no hidden test, no expected value, no key and no verdict. It answers requests
            ("import m", "getattr", "call f(args)", "iter", "next", ...) with observations: return values,
            raised exception types and arguments, printed output, and the contents of shared input containers.

  runner    the trusted test runner, in a second, separate sandbox (no network, no /proc). It receives the
            hidden tests on stdin, never from disk, and never imports or executes candidate code: a meta-path
            finder turns `import solution` into a proxy module, so every candidate object is a RemoteRef and
            every call is a request over a pipe pair to the executor. Assertions and comparisons run here, on
            decoded data. Equality of a candidate object with another candidate object is the candidate's
            __eq__, evaluated in the executor. Equality (and membership) against a value owned by the runner (an
            expected value) is evaluated in the runner (review 6 G-01 / G-02): the executor sends a plain-data
            snapshot of the candidate value (builtin containers and scalars read through the builtin slots, any
            other object an opaque handle that equals nothing in runner data) and the runner compares it with its
            own value; an expected value is never sent to the executor, including as the operand of `in` (review 7):
            membership of a runner value is decided in the runner from the snapshot of a builtin
            container, or by enumerating the object (`__iter__`, then `keys()`) and comparing each
            element here; a non-enumerable candidate object is a deterministic error (`model-failure`),
            never a pass, and the operand is never sent. Snapshots are untrusted executor output: a
            forged or malformed node is unequal (or a protocol violation if it cannot be decoded) and
            cannot match an expected value it does not name. A forged snapshot can only describe data
            the candidate already knows. A candidate object's own hash is its __hash__ value computed once, when
            it is handed to the runner.

The channel is newline-delimited, size-limited, tagged JSON (no pickle, no eval). Decoding in the runner
only builds builtin data types (int, float as exact hex, str, bytes, list, tuple, dict, set, frozenset,
Decimal, Fraction, date/time, a few collections types, namedtuples by field names) and proxies; anything
else, an unknown tag or handle, an oversized or malformed message, or an unsolicited reply is a protocol
violation and the grade is `security-failure`, as is a set or mapping with more than MAX_HASH_BUCKET members
sharing one hash value (hash flooding would stall the runner inside C code). Repeated references (and cycles) inside one value the
executor sends (a reply, a callback's arguments) keep their identity (review 4 F-05; repeated tuples and
frozensets too, review 5 N-02; a cycle that goes through a tuple or frozenset cannot be rebuilt and is a
deterministic error in the candidate call). Mutable containers (list, dict, set, bytearray, deque, OrderedDict,
Counter, defaultdict) are shared by identity in both directions, whichever side made them: their contents are
re-synchronised on every message, so tests that check whether an input was mutated, or that rely on aliasing, still
work. Environment variables a test
sets reach the executor as a delta (the runner starts from a cleared environment: no secrets to leak); the
candidate's own changes come back only into a read-only mirror (holdshort_grade.candidate_environ()), never
into the runner's os.environ.
Callbacks (a test's lambda or clock passed to candidate code) run in the runner; a callback's exception
goes back to the executor as its builtin type only, never with its message.

Both sandboxes see the same /work (the candidate files) and the same /tmp, so file paths in the tests mean the same
thing on both sides. The two are folders of the host's, measured while the run lasts (_over) and removed after it
(_remove). Hidden tests may import the
trusted helper `holdshort_grade` (watch_fs(): inotify on /work and /tmp, observed from the runner;
candidate_environ(): the candidate's environment mirror).

Faking a pass therefore requires producing the expected observations: the expected values, the hidden test
source, the result key and the verdict never enter the executor. Inputs the tests pass to candidate code
(call arguments, item keys, attribute values set with mock.patch) do enter it, by design; the member of a
membership test does not (a candidate container is enumerated in the runner). In legacy tasks the names of the
candidate's that the hidden test reads are in its namespace, except builtins and unittest's hooks (load_tests,
setUpModule, tearDownModule): a candidate's load_tests got the runner's loader, whose discover() ran a file of the
candidate's in the runner, and every wrong answer passed (review of 2026-12-24, A1). The runner runs no file that the
candidate can write, whoever asks for it, and the candidate can use nothing of unittest's own that a test hands it but
the assert methods.

The runner reports one final record authenticated with HMAC-SHA256 and a nonce on a descriptor the executor
does not have. That HMAC is defence in depth (the trust anchor is that the record comes from a process
running no candidate code), not the reason a forgery fails. The grader decides from that record, never from
an exit code. No record, or an executor that never started, is `invalid-run`; a candidate that crashes,
exits, times out or is killed for a forbidden system call fails its remaining tests (`model-failure`).
PROTOCOL-66 v9 (break test F3 of PR #188, GPT review of ceabc8c): the runner also writes authenticated progress
records (same key and nonce, seq 1, 2, 3, ...): "interaction" once the first bytes of the first candidate request of
each segment (hidden-module loading, each test class, each test; never for the hello handshake) are on the
candidate's pipe, before any reply is read (a request that missed the deadline was never sent and writes none), and
once runner-side code first opens a file under /work for reading in a segment (op "open": the reply wrote those
files, so their content is candidate data; break test of d1e29df, H6), "violation" when it records a protocol
violation, and "class" / "start" / "end" for per-test reporting only. Each record's seq number (or violation entry)
and its write happen under one hold of the runner's alarm. A hidden test doing C work on candidate data
(assertCountEqual on ints crafted to share one hash value) can stall the runner past its alarm. A runner that then
produces no final record is a `security-failure` after a violation record, a `model-failure` after an interaction
record (the running test `timeout`, finished tests keep their outcome, the rest `not-run`), and otherwise
`invalid-run`. A final record decides only if it agrees with the progress records (seq in order and all counted, the
same violations, the same outcome for every finished test); any disagreement is `invalid-run`. A final record that
reports a timeout with no interaction record before it is `invalid-run` too: the timeout is the runner's own (break
test of b4ac1f2). Trade-off: once the candidate has been called, a genuine runner fault (even runner-side work that
did not touch candidate data) counts against the model; the reference-solution validator limits that. Every result
says what decided it in `decided_by` (v9, amended in place): "final-record", "progress-records" (the runner stopped
without a final record) or "none" (no record decided: the sandbox, the hidden tests or the runner failed first, or
the records are inconsistent); tools/validate_calibration_tasks.py rejects task material graded by
"progress-records".
If bwrap or seccomp is unavailable the result is `invalid-run` (fail closed); there is no fallback.
"""
from __future__ import annotations

import ast
import builtins
import hashlib
import hmac
import itertools
import json
import marshal
import os
import resource
import secrets
import selectors
import shutil
import signal
import stat
import struct
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

MARK = "@@HOLDSHORT-GRADE@@"
OUTCOMES = ("pass", "model-failure", "needs-review", "security-failure", "invalid-run")
DECIDED_BY = ("final-record", "progress-records", "plain-run", "none")   # what decided a grade
LIMITS = {"cpu_s": 20, "as_bytes": 2 << 30, "fsize_bytes": 32 << 20, "nofile": 256, "stack_bytes": 8 << 20,
          "nproc_extra": 1024,   # above the user's processes now: others may start some meanwhile, and the filter forbids new ones
          "runner_cpu_s": 60,
          # what may be written: a candidate's /work and /tmp together (in memory in the plain run, see _tmpfs; on the host's
          # disk in the split run, see _over), what has to be free there first, /dev/shm, and a check's /tmp (run_checks.py)
          "files_bytes": 256 << 20, "files": 20000, "levels": 100, "closed_bytes": 1 << 20, "free_bytes": 512 << 20, "shm_bytes": 64 << 20,
          "check_tmp_bytes": 1 << 30, "remove_s": 30}
# why the executor ended itself, by its exit status (EXIT_VALUE and the others in STUB)
EXIT_NOTES = {91: "; the test changed a container in a way the grader cannot represent, so the run was ended",
              92: "; an object's hash changed after it was sent to the test, and the object was then used as a key or set "
                  "member: the grader cannot represent that, so the run was ended",
              93: "; the test made an instance of its own subclass of a candidate's exception class that has code of its "
                  "own: the grader cannot run that code there, so the run was ended",
              94: "; the test used an operator, a with statement, a slice or a conversion that the candidate's class "
                  "defines: the grader cannot run it, so the run was ended",
              95: "; the test read an exception's chain of causes past the third: the grader cannot represent it, so the run "
                  "was ended",
              96: "; the candidate showed the test objects of more than 4,096 classes: the grader cannot represent more, so "
                  "the run was ended"}
CODEC = r'''
import base64 as _b64, builtins as _bi, collections as _co, collections.abc as _abc, contextlib as _ctx
import datetime as _datetime, decimal as _dec, fractions as _fr, numbers as _num, os as _os
import itertools as _it, json as _json, keyword as _kw, sys as _sys, zoneinfo as _zi
from io import BytesIO as _BytesIO
from zoneinfo._common import load_data as _zone_data
from zoneinfo._zoneinfo import ZoneInfo as _PyZoneInfo


def _kept(module):
    """The module's names as they are now. The grader's own code runs beside the test's or the candidate's: a mock of
    theirs (time.monotonic, os.read) must change what they see, never the messages, the clock or the checks. Live on
    purpose: _os.environ, sys.stdout and sys.modules, which a test may replace for the candidate."""
    return type(_sys.implementation)(**vars(module))


_dt, _b64, _co, _dec, _fr, _it, _kw, _sys = map(_kept, (_datetime, _b64, _co, _dec, _fr, _it, _kw, _sys))

MAX_MSG = 16 << 20
MAX_DEPTH = 64
MAX_INT_BITS = 1 << 15
# break test of PR #188: json needs int <-> str for every integer, and the default 4300-digit limit is below
# MAX_INT_BITS (about 9865 digits), so a correct 10**5000 answer killed the executor (ExecutorGone)
if hasattr(_sys, "set_int_max_str_digits"):
    _sys.set_int_max_str_digits(max(_sys.get_int_max_str_digits(), 10000))
MAX_STR = 4 << 20
MAX_EXPANDED = 1 << 24   # nodes one decoded value may expand to through {"~": "a"} references: above any 16 MB reply without them
MAX_DECIMAL = 10000   # characters of one Decimal's text: read in linear time (200 refused an honest 300-digit result)
# of the system's time zones, read at the start: it has some 600 names, 550 KB in all, the longest file 4 KB
MAX_ZONE_FILES, MAX_ZONE_BYTES, MAX_ZONES_BYTES = 5000, 16 << 10, 2 << 20
MAX_CLASS_NAME, MAX_CLASS_BASES = 80, 8   # of an exception class described to the runner
MAX_ENV = 512   # environment variables one message may carry
MAX_KEY_NODES = 1 << 20   # parts of one container's keys, counted as often as they are met: hashing a tuple meets them all
MAX_HASH_BUCKET = 32   # members of one set / mapping that may share one hash value (hash flooding, see _spread)
# new shared containers one message may define (the executor's, under negative ids; break test of 6eb89d5, N1/N2/N4)
MAX_NEW_SHARED = 1 << 16
EXC_NAMES = frozenset(n for n in dir(_bi) if isinstance(getattr(_bi, n), type) and issubclass(getattr(_bi, n), BaseException))
BASE_ONLY = frozenset(("BaseException", "SystemExit", "KeyboardInterrupt", "GeneratorExit", "BaseExceptionGroup"))


# The special methods an object's class may have or not, beyond object's own. The runner's stand-in for a candidate's
# object gets those that the object's class has, so that callable(), isinstance() with an ABC, hasattr() and a missing
# operator answer as they do for the object
_BINARY = "add sub mul matmul truediv floordiv mod divmod pow lshift rshift and xor or".split()
_SPECIAL = tuple("__%s__" % n for n in ("call iter next len getitem setitem delitem contains reversed bool lt le gt ge neg pos abs "
    "invert int float complex index round trunc floor ceil bytes fspath enter exit await aiter anext aenter aexit "
    "missing instancecheck subclasscheck").split() + _BINARY + ["r" + n for n in _BINARY] + ["i" + n for n in _BINARY if n != "divmod"])
_ABCS = tuple(getattr(_abc, n) for n in sorted(_abc.__all__)) + (_num.Number, _num.Complex, _num.Real, _num.Rational,
                                                                 _num.Integral, _ctx.AbstractContextManager,
                                                                 _ctx.AbstractAsyncContextManager, _os.PathLike)
_BASES = (int, float, complex, str, bytes, bytearray, tuple, list, dict, set, frozenset) + tuple(   # an object of a subclass is one
    v for n, v in sorted(vars(_bi).items()) if isinstance(v, type) and issubclass(v, BaseException))
MAX_KINDS = 4096   # classes of the candidate's whose objects a run may show the test


class ProtocolError(Exception):
    """A message that does not follow the protocol (malformed, oversized, unknown tag or handle)."""


class TupleCycle(ProtocolError):
    """A message would write out a tuple, frozenset or namedtuple two or more times on a cycle through a shared
    container: the runner would build one copy per time, so the cycle is refused (N-02), never silently changed."""


class SharedLimit(ProtocolError):
    """The executor would define more than MAX_NEW_SHARED shared containers in one message: it ends instead (the
    candidate may catch an exception, and a message over the limit is a violation)."""


class _Copy(dict):
    """The encoding of one tuple, frozenset or namedtuple the executor writes, with the object it was made from: JSON
    has no place for that, and check_tuple_cycles needs to know which copies are of one object. Holding the object
    keeps its id() from being reused before the message has gone out."""
    __slots__ = ("src",)


def _reject_constant(name):
    raise ProtocolError("non-finite JSON constant " + name)


_ENCODER = _json.JSONEncoder(separators=(",", ":"), allow_nan=False, ensure_ascii=True)
_DECODER = _json.JSONDecoder(parse_constant=_reject_constant)


def dumps(obj):
    return _ENCODER.encode(obj)


def _spread(members, is_proxy=lambda x: False):
    """Refuse a set or mapping whose members share one hash value more than MAX_HASH_BUCKET times.

    Building such a container takes quadratic time inside set() / dict() / frozenset(), C code that the
    runner's alarm cannot interrupt, so one forged reply (for example ints that are all multiples of the int
    hash modulus 2**61 - 1) held the runner until the grade became invalid-run (review of PR #186, finding 4).
    Counting here is linear Python. The counting dict cannot be flooded in turn: 64-bit hash values that are
    congruent modulo the int hash modulus number at most nine."""
    if len(members) <= MAX_HASH_BUCKET:
        return
    seen = {}
    for x in members:
        if is_proxy(x):  # compared by Python code the alarm can interrupt (and honest weak __hash__ is legal)
            continue
        try:
            h = hash(x)
        except TypeError:
            raise ProtocolError("unhashable member")
        n = seen.get(h, 0) + 1
        if n > MAX_HASH_BUCKET:
            raise ProtocolError("too many members share one hash value")
        seen[h] = n


def loads(raw):
    if len(raw) > MAX_MSG:
        raise ProtocolError("message too large")
    try:
        return _DECODER.decode(raw if type(raw) is str else raw.decode())
    except ProtocolError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ProtocolError("malformed message: " + type(exc).__name__)


_NT_CACHE = {}


def _namedtuple(name, fields):
    """The namedtuple class of this name and these fields, or ProtocolError. A field may start with "_" only when it is
    exactly "_" and its own index in ASCII digits, what namedtuple(rename=True) makes of a name it cannot use: no
    such name is an attribute of tuple or of a namedtuple class."""
    if not (isinstance(name, str) and name.isidentifier() and not _kw.iskeyword(name) and isinstance(fields, list)
            and len(fields) <= 64 and all(isinstance(f, str) and (f == "_%d" % i or (
                f.isidentifier() and not _kw.iskeyword(f) and not f.startswith("_"))) for i, f in enumerate(fields))
            and len(set(fields)) == len(fields)):
        raise ProtocolError("bad namedtuple")
    key = (name, tuple(fields))
    if key not in _NT_CACHE:
        try:
            cls = _co.namedtuple(name, fields, rename=True)   # rename: it refuses "_1" otherwise; it changes no other
        except (SyntaxError, ValueError):   # two names, or a keyword, only once Python normalizes them (NFKC)
            raise ProtocolError("bad namedtuple")
        if cls._fields != key[1]:
            raise ProtocolError("bad namedtuple")
        _NT_CACHE[key] = cls
    return _NT_CACHE[key]


def _tag_text(tag):
    # GPT review of 324b5de: a tag is quoted only when it is a short string. The repr of any other decoded value
    # recurses through it (nested lists), and a RecursionError there came instead of the protocol violation.
    return repr(tag) if type(tag) is str and len(tag) <= 40 else "of type " + type(tag).__name__


_SYNC_EXACT = (type(None), bool, int, str, bytes)                     # compared with == (builtin, exact type)
_SYNC_REPR = (_dec.Decimal, _fr.Fraction, _dt.datetime, _dt.date, _dt.time, _dt.timedelta, range)  # exact by repr
_SYNC_MAPS = (dict, _co.OrderedDict, _co.Counter, _co.defaultdict)    # ordered pairs
# travel as shared containers, by identity: the same only when the very same object. tag -> exact type
_SHARED_KINDS = {"L": list, "D": dict, "S": set, "BA": bytearray, "DQ": _co.deque, "OD": _co.OrderedDict,
                 "CT": _co.Counter, "DD": _co.defaultdict}
_SYNC_SHARED = tuple(_SHARED_KINDS.values())
_TAG_BY_ID = {id(t): tag for tag, t in _SHARED_KINDS.items()}
# a defaultdict's factory that travels by name: the same builtin type on both sides (anything else is a reference)
_FACTORIES = {t.__name__: t for t in (list, dict, set, frozenset, tuple, int, float, complex, str, bytes, bytearray, bool,
                                      _co.deque, _co.OrderedDict, _co.Counter)}


def _sync_is_one_of(t, types):
    # identity only: `t in types` would ask a candidate metaclass's __eq__ (break test of 81b2419, K7)
    for u in types:
        if t is u:
            return True
    return False


def _sync_is_namedtuple(t):
    for c in _NT_CACHE.values():   # only the decoder's own namedtuple classes, never a candidate's
        if t is c:
            return True
    return False


_TYPE_MRO = type.__dict__["__mro__"].__get__
_TYPE_DICT = type.__dict__["__dict__"].__get__
_TYPE_NAME = type.__dict__["__name__"].__get__
_TYPE_BASES = type.__dict__["__bases__"].__get__
_TYPE_MODULE = type.__dict__["__module__"].__get__
_EXC_BY_ID = {id(getattr(_bi, n)): n for n in EXC_NAMES if getattr(_bi, n).__name__ == n}   # not the aliases (IOError)


def _cut(s, n):
    """The first n characters of a str as an exact str: a str subclass may define its own __getitem__."""
    return str.__getitem__(s, slice(n))


def _type_name(t):
    """A class's name, read without its metaclass (which can define __name__ or __getattribute__)."""
    return _cut(_TYPE_NAME(t), None)


def _type_module(t):
    """A class's __module__ as an exact str, or "", read without its metaclass."""
    try:
        m = _TYPE_MODULE(t)
    except AttributeError:
        return ""
    return _cut(m, None) if issubclass(type(m), str) else ""


def _od_items(x):
    """An OrderedDict's items in its own order. Walking one looks each key up by its hash, so it fails when a key's hash
    has changed or its __hash__ raises (in plain Python too). Its table's order is not its own after move_to_end, so
    there is no other answer to give: it cannot be represented (ChatGPT on 3ce9a92, P2-04)."""
    try:
        out = list(_it.islice(_co.OrderedDict.items(x), dict.__len__(x) + 1))   # such a walk can also go round for ever
    except BaseException:
        out = ()
    if len(out) != dict.__len__(x):   # a key that is not found can also end the walk early
        raise ProtocolError("an OrderedDict whose order cannot be read: the hash of a key has changed, or raises")
    return out


def _map_items(x):
    """A mapping's items in its own order (exact dict, OrderedDict, Counter or defaultdict). Read through the type: an
    instance of the last three can have attributes of its own."""
    return _od_items(x) if type(x) is _co.OrderedDict else list(dict.items(x))


def _new_shared(tag, v):
    """An empty shared container for the entry v."""
    if tag != "DQ":
        return _SHARED_KINDS[tag]()
    m = v.get("m")
    if not (m is None or (type(m) is int and 0 <= m <= _sys.maxsize)):
        raise ProtocolError("bad deque length")
    return _co.deque((), m)


def _sync_nt_shape(t):
    """(name, fields) of a plain namedtuple class, read through type's own descriptors (no metaclass code runs), or
    None: a class made by collections.namedtuple is tuple's direct subclass with its _fields in its own dict."""
    mro = _TYPE_MRO(t)
    if len(mro) != 3 or mro[1] is not tuple or mro[2] is not object:
        return None
    fields = _TYPE_DICT(t).get("_fields")
    if type(fields) is not tuple or not all(type(f) is str for f in fields):
        return None
    name = _TYPE_NAME(t)
    return (name, fields) if type(name) is str else None


def _own_zone(x):
    """Whether a datetime or time (exact type) has a tzinfo that is not the standard library's: its methods run Python
    code, which can answer differently each time."""
    z = type(x.tzinfo)
    return not (x.tzinfo is None or z is _dt.timezone or z is _ZONEINFO)


class _ZoneBytes(_BytesIO):
    """A time zone file's bytes. Reading on at their end raises, and so does the 1,000th read (a real file needs some 50): so
    every loop over them ends. Python 3.11 and 3.12 look for the end of the last line for ever in a file cut short there."""
    reads = 0

    def read(self, n=-1):
        self.reads += 1
        out = super().read(n)
        if self.reads >= 1000 or not out and n != 0:
            raise ValueError("a time zone file cut short, or not one")
        return out


def _read_zones():
    """name -> ZoneInfo, or None when its file is no use, for each zone that the system has a file of. Read once, at the
    start: later a test can have replaced os.stat or open, which ZoneInfo calls (break test of ab84dfb7, F1). Only regular
    files that are there are tried: for any other name ZoneInfo imports the package tzdata, which the candidate can have a
    file of. Whatever one file raises, that name alone is left out. Each file is read here first, and parsed from those
    bytes, so ZoneInfo opens only one that is short and whole. The limits depend on the files alone, so both processes
    have the same zones (GPT reviews of 30b778f4 and d13db590)."""
    out, whole, left, room = {}, set(), MAX_ZONE_FILES, MAX_ZONES_BYTES
    for top in _zi.TZPATH:
        todo = [""]
        while todo:
            folder = todo.pop()
            try:
                with _os.scandir(top + "/" + folder) as entries:
                    for e in entries:
                        left -= 1
                        if left < 0:
                            return out
                        name = folder + e.name
                        try:
                            if e.is_dir(follow_symlinks=False):
                                if name not in ("posix", "right"):   # each zone again
                                    todo.append(name + "/")
                            elif name not in out and e.is_file():
                                out[name] = None   # the first folder's file counts, usable or not, as for ZoneInfo
                                with open(e.path, "rb") as f:
                                    data = f.read(MAX_ZONE_BYTES + 1)
                                room -= len(data)
                                if room < 0:
                                    return out
                                if len(data) <= MAX_ZONE_BYTES:
                                    # the one written in Python first: it raises where 3.11's and 3.12's own reads past
                                    # the end of its lists, which can end the process. Many names are one file
                                    if data not in whole:
                                        if not {0, 1}.issuperset(_zone_data(_ZoneBytes(data))[3]):
                                            continue   # the parser below adds these flags up, and 255 is -1 to it
                                        _PyZoneInfo.from_file(_ZoneBytes(data))
                                        whole.add(data)
                                    out[name] = _zi.ZoneInfo(name)
                        except Exception:   # not a time zone's file (zone.tab), cut short, not readable
                            pass
            except OSError:   # no such folder, or not readable
                pass
    return out


_ZONEINFO, _ZONES = _zi.ZoneInfo, _read_zones()


def _zone_of(x):
    """What isoformat() does not tell of the zone of a datetime or time (exact type): ["k", key] of a ZoneInfo that its
    key gives, ["n", name] of a fixed offset with a name of its own, or None. None too for a zone that cannot be told
    (a class of its own, a ZoneInfo made without the cache or from a file): its copy has the offset alone."""
    z = x.tzinfo
    if z is None or z is _dt.timezone.utc:
        return None
    if type(z) is _ZONEINFO and type(z.key) is str and _ZONES.get(z.key) is z:
        return ["k", z.key]
    if type(z) is _dt.timezone:
        name = _cut(z.tzname(None), None)
        if name[:3] != "UTC" or name != _dt.timezone(z.utcoffset(None)).tzname(None):
            return ["n", name]
    return None


def _with_zone(x, zone, fold):
    """x, read from its text, with the zone (_zone_of) and the fold that were sent beside it, or ProtocolError. They are the
    other side's word, so they only ever make a new value; one the runner holds stays only when all of it is the same."""
    if zone is not None:
        if not (type(zone) is list and len(zone) == 2 and type(zone[1]) is str and len(zone[1]) <= MAX_STR
                and (zone[0] == "k" or zone[0] == "n" and x.tzinfo is not None)):
            raise ProtocolError("bad time zone")
        z = _ZONES.get(zone[1]) if zone[0] == "k" else _dt.timezone(x.tzinfo.utcoffset(None), zone[1])
        x = x if z is None else x.replace(tzinfo=z)
    if type(fold) is not int or fold not in (0, 1):
        raise ProtocolError("bad fold")
    return x.replace(fold=fold)


def _sync_plain(v, memo=None):
    """A value whose equality and hash are the builtin's own: no candidate code can run while it is compared or
    hashed. memo: the tuples seen, so that x = (x, x) many times over is judged once per object."""
    t = type(v)
    if _sync_is_one_of(t, _SYNC_EXACT) or _sync_is_one_of(t, (float, complex)) or _sync_is_one_of(t, _SYNC_REPR):
        return not ((t is _dt.datetime or t is _dt.time) and _own_zone(v))
    if not (_sync_is_one_of(t, (tuple, frozenset)) or _sync_is_namedtuple(t)):
        return False
    memo = {} if memo is None else memo
    if id(v) not in memo:
        memo[id(v)] = all(_sync_plain(i, memo) for i in v)
    return memo[id(v)]


# executor: id -> (datetime or time, the text it was last sent as), for one whose zone the text does not keep. What comes
# back from the runner is a copy with a fixed offset: by its text it is known to be the same one, which then stays
_SENT_TEXTS = {}


def _sent_text(x):
    """The text x was last sent as, if it is a datetime or time whose zone that text does not keep, else None."""
    sent = _SENT_TEXTS.get(id(x))
    return sent[1] if sent is not None and sent[0] is x else None


def _sync_same(a, b, memo=None):
    """True only when a and b are the same data: the same object, or values of the same exact type that the decoder
    builds, in the same order, with every number the same bits (1, True and 1.0 differ, so do 0.0 and -0.0).
    A datetime or time is the same when its text, zone (_zone_of) and fold are. A value the codec carries with a loss is
    not the same as its copy, so a container holding one is rebuilt by every sync, as before 26a9aec: a datetime or time
    of the test's with a tzinfo class of its own.
    Anything else is not the same, so the caller replaces it, as before (Codex on 26a9aec: unchanged containers are
    left untouched; break test of 81b2419: every type the decoder builds, never a candidate's __eq__).
    A shared container (list, dict, set, bytearray, deque, OrderedDict, Counter, defaultdict) is the same only when it
    is the very same object, at any depth: it travels by its id, so which one a slot holds is part of the data (Codex on 811168c: x[0] = x[1] over [[1], [1]]
    was skipped, and the runner's d[0] is d[1] stayed False)."""
    if a is b:
        return True
    t = type(a)
    if _sync_is_one_of(t, _SYNC_SHARED) or _sync_is_one_of(type(b), _SYNC_SHARED):
        return False
    if t is not type(b):
        # a namedtuple of the hidden test's own class and the decoder's copy of it: the same name, fields and items
        sa, sb = _sync_nt_shape(t), _sync_nt_shape(type(b))
        return sa is not None and sa == sb and _sync_same_items(a, b, memo)
    if _sync_is_one_of(t, _SYNC_EXACT):
        return a == b
    if t is float:
        return a.hex() == b.hex()
    if t is complex:
        return a.real.hex() == b.real.hex() and a.imag.hex() == b.imag.hex()
    if _sync_is_one_of(t, _SYNC_REPR):
        if t is _dt.datetime or t is _dt.time:   # by all that travels
            sent = _sent_text(a)
            return a.fold == b.fold and _zone_of(a) == _zone_of(b) and not _own_zone(b) and (sent is not None or not _own_zone(a)) and (sent or a.isoformat()) == b.isoformat()
        return repr(a) == repr(b)
    if t is tuple or _sync_is_namedtuple(t) or _sync_nt_shape(t) is not None:
        # tuple's own length and iterator: a namedtuple-shaped class may define __len__ or __iter__ (break test of
        # 6eb89d5, N8)
        return _sync_same_items(a, b, memo)
    if t is frozenset:
        return _sync_same_members(a, b)
    return False


def _sync_same_items(a, b, memo):
    """_sync_same for two tuples, each pair of them once (x = (x, x) many times over is a long walk otherwise)."""
    memo = {} if memo is None else memo
    pair = (id(a), id(b))
    if pair not in memo:
        memo[pair] = tuple.__len__(a) == tuple.__len__(b) and all(
            _sync_same(x, y, memo) for x, y in zip(tuple.__iter__(a), tuple.__iter__(b)))
    return memo[pair]


def _made_of(k, memo, nan=False):
    """A value without shared containers in it, by its parts: objects by identity, plain values by type and exact text, a
    datetime or time by its text (the one it was last sent as, when its zone is the candidate's own), zone and fold, a NaN by identity,
    or with nan by its text. A number for each different one, and each shared part of nested tuples once (memo:
    x = (x, x) many times over). No __hash__ or __eq__ of an object runs."""
    if id(k) in memo:
        return memo[id(k)][1]
    t = type(k)
    shape = _sync_nt_shape(t)
    if t is tuple or shape is not None:
        parts = (shape, tuple([_made_of(i, memo, nan) for i in tuple.__iter__(k)]))
    elif t is frozenset:
        parts = ("frozenset", tuple(sorted([_made_of(i, memo, nan) for i in k])))
    elif t is _dt.datetime or t is _dt.time:
        text = _sent_text(k)
        parts = ("object", id(k)) if text is None and _own_zone(k) else (
            id(t), text or k.isoformat(), k.fold, *(_zone_of(k) or ()))
    elif not _sync_plain(k):
        parts = ("object", id(k))
    else:
        text = repr(k)
        parts = (id(t), id(k) if not nan and not _sync_is_one_of(t, _SYNC_EXACT) and "nan" in text.lower() else text)
    numbers = memo.setdefault("numbers", {})
    memo[id(k)] = (k, numbers.setdefault(parts, len(numbers)))
    return memo[id(k)][1]


def _sync_same_members(a, b):
    """Whether two collections of set members are the same data, in any order."""
    memo = {}
    return len(a) == len(b) and sorted([_made_of(m, memo, True) for m in a]) == sorted([_made_of(m, memo, True) for m in b])


def _sync_same_raw(obj, raw, items=_map_items):
    """Whether a shared set's or dict's decoded entry (members, or key/value pairs in order, before any set or dict is
    built) is exactly what it holds. Nothing is hashed with the candidate's __hash__ or compared with its __eq__ (break
    test of c32e045, O5 (a)). Members and keys are compared by what they are made of: a decoded tuple or frozenset of
    objects is a new one each time, and taken as another member it had the set rebuilt in the middle of the test's own
    lookup, which Python then started again, for ever (break test of 77f302e, F2)."""
    if len(obj) != len(raw):
        return False
    if type(obj) is set:
        return _sync_same_members(list(set.__iter__(obj)), raw)
    return all(_sync_same(k1, k2) and _sync_same(v1, v2) for (k1, v1), (k2, v2) in zip(items(obj), raw))


def _sync_same_contents(obj, new):
    """Whether a list, deque or bytearray holds exactly these new contents (a list, or bytes): then it is left
    untouched, so a live iterator over it is not disturbed by an unchanged sync (Codex on 26a9aec). Its items are
    compared with _sync_same, so a nested shared container must be the very same object (Codex on 811168c)."""
    if type(obj) is bytearray:
        return obj == new   # bytes compare exactly
    return len(obj) == len(new) and all(_sync_same(x, y) for x, y in zip(list(obj), new))


class Codec:
    """Tagged JSON values. JSON null/true/false/int/str stand for themselves; everything else is an object
    {"~": tag, ...}. Floats are exact (hex). Containers created by the runner are shared by identity: they
    travel as {"~": "t", "id": n} and their contents are re-synchronised in both directions on every message.
    A shared container (_SHARED_KINDS) the executor places in shared data, returns, or passes to a runner callable is
    shared the same way, under a negative id the executor assigns in sequence (-1, -2, ...); the runner accepts a
    new negative id only as the next in that sequence, at most MAX_NEW_SHARED (65,536) per message. A message's
    value is encoded first and its sync block after it, so the block defines every id the value names (break test
    of 6eb89d5, N1/N2/N4, and O5: such a container travelled as a copy, which lost its identity, its aliases and
    its cycles, and let a candidate hand out its internal list).
    Each message the runner sends drops ("d") the tracked containers that only its table references, after a last entry
    for each in its block, and the executor applies the block and forgets them (F1; N7: each was sent in every message for the rest of the run). Each sync entry has its own
    value references, and none reach across entries (O5 (b)). Limits: a container in a reference cycle is never
    dropped; more than 65,536 (MAX_NEW_SHARED) new shared containers in one message end the run (ExecutorGone,
    model-failure; never a violation); a tuple or frozenset that appears both in a value and in a shared container,
    or in two shared containers, arrives as one copy in each (a cycle through it is an error, O5 (c)); a namedtuple
    keeps no identity even within one value: it arrives as one copy each time it appears (on a cycle through a shared
    container, two copies are an error as well), and one of the candidate's own class goes back as that object (F6).
    A set, mapping or namedtuple the runner would refuse (_fits, _nt_shape) travels as a reference to the candidate's
    own object; one already shared that becomes such ends the run (model-failure), since a shared container cannot
    change its form. An honest value is never a violation.
    Objects that are not data travel as references to the side that owns them ("R": executor object,
    "P": runner object). Decoding builds only builtin data types and proxies; it never unpickles or evaluates."""

    def __init__(self, side):
        self.side = side
        self.tracked = {}
        self.tid_of = {}
        self.next_tid = 1
        self.next_neg = -1     # the executor's shared containers: -1, -2, ... in the order the executor defines them
        self.syncing = False   # executor: encoding a sync block, where a new container becomes shared
        # executor: negative ids defined since the last message went out. The runner limits the new ids of ONE
        # message, and every pass (registration, the block itself, a nested callback's) adds to the same message,
        # so the count is reset only by announced(), never by a pass (Codex on 7a257a5, P2-B)
        self.new_shared = 0
        self.drops = []        # runner: ids dropped since its last message, sent as "d" (O5/N7)
        self.wrap = 0          # > 0 while the members of a tuple, frozenset or namedtuple are encoded
        self.wrapped = False   # a tuple, frozenset or namedtuple around a container was encoded (check_tuple_cycles)
        self.own = {}
        self.own_id = {}
        self.next_h = 1
        self.proxies = {}
        # runner: > 0 while a request compares two of the candidate's objects. Python asks for that in the middle of an
        # operation too: storing a key in an OrderedDict compares keys with equal hashes when the key is in its table and
        # not yet in its order. Such a half-changed one is left out of that request, and of its reply; the next request
        # that is not a comparison sends it
        self.comparing, self.left_out = 0, set()
        self.guarded, self.disturbed = 0, False   # runner: see Channel.op
        # runner: handles of the candidate's objects hashed since the last message, except by the codec itself, whose
        # hash can change (ExecCodec.check_hashed)
        self.hashed = set()
        # runner: id -> (a decoded namedtuple of a class of the candidate's own, the handle of the candidate's object).
        # Handed back, it goes as that very object: the copy has no methods, and is not an instance of the class (F6)
        self.origins = {}
        self.kinds = {}   # runner: number -> (what a class of the candidate's has, its stand-in class or None)
        self.quiet = 0   # > 0 while decoding / synchronising: no request may be sent (review 4 F-01)
        # review 4 F-05: repeated references inside ONE value (a reply, a call's arguments) keep their identity:
        # the first occurrence of a candidate list / dict / set / bytearray carries "k", later ones are {"~": "a"}
        self.memo = None       # encoding: id(obj) -> (k, obj) while enc_value runs
        self.dmemo = None      # decoding: k -> obj while dec_value runs
        # break test of PR #188: value references let a short reply decode to a tuple DAG whose hash / repr /
        # comparison is exponential C work the runner's alarm cannot interrupt (invalid-run); every decoded
        # value is charged the size it expands to, and more than MAX_EXPANDED nodes is a protocol error
        self.dsize = None      # k -> expanded size of the referenced value
        self.dcount = 0
        self.next_k = 1
        self.ecount = 0        # encoding: nodes the runner will charge for this value or block (see _charge, _grew)
        self.esize = {}        # encoding: k -> expanded size of the referenced value
        self.texts = {}        # encoding: id -> (datetime or time, its text), for this value or entry (see _text_of)
        self.building = set()  # ids of tuples / frozensets whose contents are being encoded (review 5 N-02)

    def enc_value(self, x, share=False):
        """One value. With share (the executor's result or a call's arguments): a shared container (_SHARED_KINDS) in it
        is shared, as the runner's arguments are, so the runner sees the very object the candidate handed over
        (break test of c32e045, O5: a copy let audit.entries() hand out its internal list); tuples and frozensets
        keep value references."""
        saved, self.memo = self.memo, {}
        saved_size, self.ecount, self.esize = (self.ecount, self.esize), 1, {}
        saved_texts, self.texts = self.texts, {}
        saved_syncing = self.syncing
        self.syncing = saved_syncing or (share and self.side == "executor")
        try:
            return self.enc(x)
        finally:
            self.memo = saved
            self.ecount, self.esize = saved_size
            self.texts = saved_texts
            self.syncing = saved_syncing

    def check_tuple_cycles(self, msg):
        """Executor, once a message is encoded (its values and its sync block): refuse a tuple, frozenset or namedtuple
        that it writes out two or more times and that lies on a cycle through a shared container. The runner would
        build one copy per time, so N-02 makes that an error, never a silent change (Codex on 87f0a2f).
        It reads the encoded message itself, never the objects: a walk over the objects had its own rules for which
        types have members and when they are read, so it missed a namedtuple's members and could read other exception
        args than were sent (GPT review of 653534c). Every nested part of the message is visited, whatever its tag.
        It holds only JSON data, so no candidate code runs. One iterative walk, then one iterative
        strongly-connected-components pass: linear in the message. Run only once a tuple around a shared container
        has been encoded; that stays set, since another message (a callback's) can go out while this one is built."""
        if not self.wrapped:
            return
        edges, copies, shared = [], [], []
        by_tid, by_src, by_k, refs = {}, {}, {}, []

        def node(table, key, is_shared=False):
            n = None if table is None else table.get(key)
            if n is None:
                n = len(edges)
                edges.append([])
                copies.append(0)
                shared.append(is_shared)
                if table is not None:
                    table[key] = n
            return n
        top = node(None, None)
        todo = [(top, part) for key, part in msg.items() if key != "s"]
        todo.extend((node(by_tid, int(tid), True), entry) for tid, entry in msg["s"].items())
        while todo:
            at, x = todo.pop()
            t = type(x)
            if t is list:
                todo.extend((at, i) for i in x if type(i) is dict or type(i) is _Copy or type(i) is list)
                continue
            if t is not dict and t is not _Copy:
                continue
            tag = x.get("~")
            if tag == "t":
                edges[at].append(node(by_tid, x["id"], True))
                continue
            if tag == "a":
                refs.append((at, x["k"]))
                continue
            if t is _Copy or "k" in x:   # a copy, or a container inside the value that a reference can name
                n = node(by_src, id(x.src)) if t is _Copy else node(None, None)
                copies[n] += 1
                edges[at].append(n)
                at = n
                if "k" in x:
                    by_k[x["k"]] = n
            todo.extend((at, i) for key, i in x.items() if key != "f"   # "f": a namedtuple's field names
                        and (type(i) is list or type(i) is dict or type(i) is _Copy))
        for at, k in refs:
            if k in by_k:
                edges[at].append(by_k[k])
        # iterative Tarjan
        low, num, onstack, stack, counter = {}, {}, set(), [], [0]
        for start in range(len(edges)):
            if start in num:
                continue
            work = [(start, 0)]
            while work:
                v, i = work.pop()
                if i == 0:
                    num[v] = low[v] = counter[0]
                    counter[0] += 1
                    stack.append(v)
                    onstack.add(v)
                recurse = False
                for j in range(i, len(edges[v])):
                    w = edges[v][j]
                    if w not in num:
                        work.append((v, j + 1))
                        work.append((w, 0))
                        recurse = True
                        break
                    if w in onstack:
                        low[v] = min(low[v], num[w])
                if recurse:
                    continue
                if low[v] == num[v]:
                    comp = []
                    while True:
                        w = stack.pop()
                        onstack.discard(w)
                        comp.append(w)
                        if w == v:
                            break
                    if any(shared[w] for w in comp) and any(copies[w] > 1 for w in comp):
                        raise TupleCycle("a reference cycle through a tuple or frozenset is not supported")
                if work:
                    u = work[-1][0]
                    low[u] = min(low[u], low[v])

    def prune(self):
        """Runner: drop every tracked container that only this table references: the test can no longer reach it, so it
        cannot change again (N7: each one was sent in every message for the rest of the run). Only after the block of
        this message is made, which holds what the test did to it last: get().append(x) was lost when it was dropped
        first (break test of 77f302e, F1). Repeated, since dropping one can free the ones it held. A container in a
        reference cycle is kept."""
        while True:
            dead = [tid for tid in list(self.tracked) if tid not in self.left_out and _sys.getrefcount(self.tracked[tid]) <= 2]
            if not dead:
                break
            for tid in dead:
                del self.tid_of[id(self.tracked[tid])]
                del self.tracked[tid]
            self.drops.extend(dead)
        for i in [i for i, e in self.origins.items() if _sys.getrefcount(e[0]) <= 2]:
            del self.origins[i]

    def take_drops(self):
        out, self.drops = self.drops, []
        return out

    def apply_drops(self, drops):
        """Executor: forget the containers the runner dropped; the same object handed over again gets a new id."""
        if drops is None:
            return
        if not (type(drops) is list and all(type(t) is int and t in self.tracked for t in drops)
                and len(set(drops)) == len(drops)):
            raise ProtocolError("bad drop list")
        for tid in drops:
            del self.tid_of[id(self.tracked[tid])]
            del self.tracked[tid]

    def dec_value(self, v):
        saved = self.dmemo, self.dsize, self.dcount
        self.dmemo, self.dsize, self.dcount = {}, {}, 0
        try:
            return self.dec(v)
        finally:
            self.dmemo, self.dsize, self.dcount = saved

    # ------------------------------------------------------------------ helpers implemented per side
    def make_proxy(self, tag, h, meta, d=0):  # pragma: no cover - overridden
        raise ProtocolError("no proxies on this side")

    def proxy_handle(self, x):  # (tag, handle) when x is a proxy for the other side's object, else None
        return None

    def _is_proxy(self, x):
        return self.proxy_handle(x) is not None

    def export(self, x):
        h = self.own_id.get(id(x))
        if h is None or self.own.get(h) is not x:
            h = self.next_h
            self.next_h += 1
            self.own[h] = x
            self.own_id[id(x)] = h
        return h

    def ref_meta(self, x, d=0):
        return {}

    # ------------------------------------------------------------------ encoding
    # The executor also encodes outside a request's own handler (the sync block, an error reply), where an exception
    # from candidate code ended it (GPT review of d8edf2a). So enc and enc_contents run none, except where what it
    # raises is caught: an object's __hash__ (ref_meta), a tzinfo (_iso) and an OrderedDict's key hashes (_od_items).
    # Types are compared with `is` (== and `in` ask a metaclass), a class's facts are read through type's own slots
    # (_type_name and the like), isinstance is not asked (it reads __class__), and members are read through the
    # builtin type's own methods. A caught __hash__ can still change the container being encoded: a dict, set or
    # deque is read into a list first, since walking it would raise; a list is walked as it is, additions included.
    # What is checked must be what is sent (ChatGPT's review of b0e2722): a value candidate code can answer for is read
    # once, and a check looks at what that reading decodes to on the other side.
    def _text_of(self, x):
        """A datetime's or time's text, or None when it has none the other side can read (a tzinfo of the candidate's
        own can raise). Made once per value or entry, so _fits judges the very text that enc sends."""
        if self.memo is not None and id(x) in self.texts:
            return self.texts[id(x)][1]
        try:
            text = x.isoformat()
            type(x).fromisoformat(text)
        except BaseException:
            text = None
        if self.memo is not None:
            self.texts[id(x)] = (x, text)   # x too: its id stays its own
        if self.side == "executor" and x.tzinfo is not None and type(x.tzinfo) is not _dt.timezone:
            if text is None:
                _SENT_TEXTS.pop(id(x), None)
            else:
                _SENT_TEXTS[id(x)] = (x, text)
        return text

    def _iso(self, tag, x, d):
        """A datetime or time as text, with its zone and fold; one without a text travels as a reference to the
        candidate's object."""
        text, zone = self._text_of(x), _zone_of(x)
        if text is None:
            return self._ref(x, d)
        out = {"~": tag, "v": text}
        if zone is not None:
            out["z"] = zone
        if x.fold:
            out["f"] = 1
        return out

    def _grew(self, n):
        """The value being encoded expands by n more nodes on the runner's side, which charges them (_charge). Counted
        only on the executor, and only inside a value or a sync entry: each starts a count of its own."""
        if self.side == "runner" or self.memo is None:
            return
        self.ecount += n
        if self.ecount > MAX_EXPANDED:
            raise ProtocolError("value expands to too many nodes through repeated references")

    def _fits(self, members, ask=True):
        """Whether the runner can build a set or mapping of these members (the executor overrides it)."""
        return True

    def _nt_shape(self, x, t):
        """_sync_nt_shape of x's class when the runner accepts it and builds it from x's members, else None: then x
        travels as a reference, as any other tuple subclass does."""
        shape = _sync_nt_shape(t)
        if shape is None or tuple.__len__(x) != len(shape[1]):
            return None
        try:
            _namedtuple(_cut(shape[0], None), list(shape[1]))
        except ProtocolError:
            return None
        return shape

    def _ref(self, x, d):
        out = {"~": "R" if self.side == "executor" else "P", "h": self.export(x)}
        out.update(self.ref_meta(x, d))
        return out

    def enc(self, x, d=0):
        if d > MAX_DEPTH:
            raise ProtocolError("value nested too deeply")
        t = type(x)
        if x is None or t is bool:
            return x
        if t is str:
            if len(x) > MAX_STR:
                raise ProtocolError("string too long")
            return x
        if t is int:
            if x.bit_length() > MAX_INT_BITS:
                raise ProtocolError("integer too large")
            return x
        if t is float:
            return {"~": "f", "v": x.hex()}
        if _sync_is_one_of(t, _SYNC_SHARED):
            if self.wrap:
                self.wrapped = True   # a tuple around a container: check for a cycle (check_tuple_cycles)
            tid = self.tid_of.get(id(x))
            if tid is not None and self.tracked.get(tid) is x:
                return {"~": "t", "id": tid}
            if self.side == "runner":
                tid = self.next_tid
                self.next_tid += 1
                self.tracked[tid] = x
                self.tid_of[id(x)] = tid
                return {"~": "t", "id": tid}
            if self.side == "executor" and not self._whole(x, t):
                return self._ref(x, d)
            keys = list(x) if t is set else list(dict.keys(x)) if _sync_is_one_of(t, _SYNC_MAPS) else ()
            if not self._fits(keys, ask=False) or not self._as_stored(x, keys):
                return self._ref(x, d)   # the runner cannot hold its members: the test uses the candidate's own
            if self.syncing:
                # in shared data: shared from now on, under the executor's next negative id (break test of 6eb89d5,
                # N1/N2/N4); a sync block never needs more than MAX_NEW_SHARED, so the executor stops (ExecutorGone)
                # rather than send what the runner refuses as a violation
                self.new_shared += 1
                if self.new_shared > MAX_NEW_SHARED:
                    raise SharedLimit("more than %d new shared containers in one message" % MAX_NEW_SHARED)
                tid = self.next_neg
                self.next_neg -= 1
                self.tracked[tid] = x
                self.tid_of[id(x)] = tid
                return {"~": "t", "id": tid}
            if self.memo is None:
                return self.enc_contents(x, d)
            seen = self.memo.get(id(x))
            if seen is not None:
                self._grew(self.esize.get(seen[0], 1) - 1)
                return {"~": "a", "k": seen[0]}
            k = self.next_k
            self.next_k += 1
            self.memo[id(x)] = (k, x)      # registered before the contents: cycles become references
            before = self.ecount
            out = self.enc_contents(x, d)
            self.esize[k] = 1 + self.ecount - before
            out["k"] = k
            return out
        if t is frozenset and (self.memo is None or id(x) not in self.memo) and not (
                self._fits(list(x)) and self._as_stored(x, list(x))):
            return self._ref(x, d)
        if t is tuple or t is frozenset:
            tag = "T" if t is tuple else "F"
            if self.memo is None or self.side == "runner":
                self.wrap += 1
                try:
                    out = {"~": tag, "v": [self.enc(i, d + 1) for i in x]}
                finally:
                    self.wrap -= 1
                return self._written(out, x)
            seen = self.memo.get(id(x))
            if seen is not None:
                if id(x) in self.building:
                    raise ProtocolError("a reference cycle through a tuple or frozenset is not supported")
                self._grew(self.esize.get(seen[0], 1) - 1)
                return {"~": "a", "k": seen[0]}
            k = self.next_k
            self.next_k += 1
            self.memo[id(x)] = (k, x)
            self.building.add(id(x))
            self.wrap += 1
            before = self.ecount
            try:
                self._grew(len(x))
                out = {"~": tag, "v": [self.enc(i, d + 1) for i in x]}
            finally:
                self.wrap -= 1
                self.building.discard(id(x))
            self.esize[k] = 1 + self.ecount - before
            out = self._written(out, x)
            out["k"] = k
            return out
        if t is bytes:
            return {"~": "b", "v": _b64.b64encode(x).decode()}
        if t is complex:
            return {"~": "c", "v": [x.real.hex(), x.imag.hex()]}
        if t is _dec.Decimal:
            text = str(x)
            if len(text) > MAX_DECIMAL:
                raise ProtocolError("decimal too long")
            return {"~": "dec", "v": text}
        if t is _fr.Fraction:
            n, m = x.numerator, x.denominator
            if type(n) is not int or type(m) is not int or m <= 0:
                return self._ref(x, d)   # its slots can be assigned to
            return {"~": "fr", "v": [self.enc(n), self.enc(m)]}
        if t is _dt.datetime:
            return self._iso("dt", x, d)
        if t is _dt.date:
            return {"~": "date", "v": x.isoformat()}
        if t is _dt.time:
            return self._iso("tm", x, d)
        if t is _dt.timedelta:
            return {"~": "td", "v": [x.days, x.seconds, x.microseconds]}
        if t is range:
            self._grew(3)
            return {"~": "rg", "v": [self.enc(x.start), self.enc(x.stop), self.enc(x.step)]}
        origin = self.origins.get(id(x))
        if origin is not None and origin[0] is x:
            return {"~": "R", "h": origin[1]}
        shape = self._nt_shape(x, t)
        if shape is not None:
            self._grew(len(shape[1]))
            # the members it holds (what p[0] and p.x give), not what an __iter__ of its own yields
            self.wrap += 1
            try:
                out = {"~": "NT", "n": _cut(shape[0], None), "f": list(shape[1]),
                       "v": [self.enc(i, d + 1) for i in tuple.__iter__(x)]}
            finally:
                self.wrap -= 1
            if self.side == "executor" and not _sync_is_namedtuple(t):
                out["h"] = self.export(x)
            return self._written(out, x)
        if t is type and id(x) in _EXC_BY_ID:
            return {"~": "X", "n": _EXC_BY_ID[id(x)]}
        back = self.proxy_handle(x)
        if back is not None:
            return {"~": back[0], "h": back[1]}
        return self._ref(x, d)

    def _written(self, out, x):
        """out, the encoding of the tuple, frozenset or namedtuple x, marked as a copy of x (executor)."""
        if self.side == "runner":
            return out
        out = _Copy(out)
        out.src = x
        return out

    def enc_contents(self, x, d=0):
        t = type(x)
        if t is list:
            n = len(x)
            self._grew(n)
            out = [self.enc(i, d + 1) for i in x]
            self._grew(len(out) - n)   # a __hash__ asked for meanwhile can make it longer
            return {"~": "L", "v": out}
        if t is _co.deque:
            members = list(x)
            self._grew(len(members))
            return {"~": "DQ", "v": [self.enc(i, d + 1) for i in members], "m": x.maxlen}
        if _sync_is_one_of(t, _SYNC_MAPS):
            if self.side == "executor" and (t is _co.OrderedDict or t is _co.Counter) and x.__dict__:
                raise ProtocolError("an OrderedDict or Counter with attributes of its own")
            pairs = self._ordered(x)   # read before any __hash__ is asked for, here or in ref_meta
            if not self._fits([k for k, _ in pairs]):
                raise ProtocolError("a mapping whose keys the grader cannot hold")
            if not self._as_stored(x, [k for k, _ in pairs]):
                raise HashChanged("a key stored under another hash than the runner has for it")
            self._grew(2 * len(pairs))
            out = {"~": _TAG_BY_ID[id(t)], "v": [[self.enc(k, d + 1), self.enc(v, d + 1)] for k, v in pairs]}
            if t is _co.defaultdict:
                out["df"] = self._enc_factory(x.default_factory, d)
            return out
        if t is set:
            members = list(x)
            if not self._fits(members):
                raise ProtocolError("a set whose members the grader cannot hold")
            if not self._as_stored(x, members):
                raise HashChanged("a member stored under another hash than the runner has for it")
            self._grew(len(members))
            return {"~": "S", "v": [self.enc(i, d + 1) for i in members]}
        return {"~": "BA", "v": _b64.b64encode(bytes(x)).decode()}

    def _whole(self, x, t):
        """Whether a container the test does not have yet can be shared: an OrderedDict or Counter can have attributes,
        and an OrderedDict an order that cannot be read. Such a one goes as a reference."""
        if t is not _co.OrderedDict and t is not _co.Counter:
            return True
        if self.side == "executor" and x.__dict__:
            return False
        try:
            return t is _co.Counter or self._ordered(x) is not None
        except ProtocolError:
            return False

    def _ordered(self, x):
        """A mapping's items in its own order (the executor keeps a candidate's __hash__ out of it)."""
        return _map_items(x)

    def _enc_factory(self, f, d):
        """A defaultdict's default_factory: None, the name of a builtin type, or [any other value]: a callable is a
        reference, and one that is not callable is plain data (assigning it is legal, and calling it a TypeError)."""
        if f is None:
            return None
        if type(f) is type and _FACTORIES.get(_TYPE_NAME(f)) is f:
            return _TYPE_NAME(f)
        self._grew(1)
        return [self.enc(f, d + 1)]

    def _dec_factory(self, v, d):
        if v is None:
            return None
        if type(v) is str and v in _FACTORIES:
            return _FACTORIES[v]
        if type(v) is not list or len(v) != 1:
            raise ProtocolError("bad factory")
        return self.dec(v[0], d + 1)

    def sync_state(self):
        saved, self.memo = self.memo, None   # no value references across entries; each entry sets its own
        saved_size, self.ecount, self.esize = (self.ecount, self.esize), 0, {}   # one count for the whole block
        saved_texts = self.texts
        # restored, not cleared: candidate code run while a block is encoded can send a callback, whose own block
        # must not end this one's sharing of new containers (Codex on 7a257a5)
        saved_syncing, self.syncing = self.syncing, self.side == "executor"
        # the runner's walk over an OrderedDict compares keys with equal hashes, and comparing two of the candidate's
        # objects asks the candidate: a request in the middle of this message, and both sides waited (author's check of
        # 3ce9a92). While this is raised they are compared by identity (RemoteRef.__eq__)
        self.quiet += 1
        try:
            return self._sync_state()
        finally:
            self.quiet -= 1
            self.memo = saved
            self.ecount, self.esize = saved_size
            self.texts = saved_texts
            self.syncing = saved_syncing
            if self.side == "runner":
                self.prune()

    def announced(self):
        """A message carrying every tracked container has gone out: its new ids are known to the runner."""
        self.new_shared = 0

    def _sync_state(self):
        # encoding a container can register nested ones (runner side): repeat until every tracked one is in
        out, done = {}, set()
        while True:
            pending = [tid for tid in list(self.tracked) if str(tid) not in out and tid not in done]
            if not pending:
                return out
            for tid in pending:
                # each entry has its own value references, as one value has: a tuple or frozenset repeated in one
                # container's contents stays one object (break test of c32e045, O5 (b)); none reach across entries
                self.memo, self.esize, self.texts = {}, {}, {}
                try:
                    if self.comparing and type(self.tracked[tid]) is _co.OrderedDict and not self._whole(
                            self.tracked[tid], _co.OrderedDict):
                        self.left_out.add(tid)
                        done.add(tid)
                        continue
                    out[str(tid)] = self.enc_contents(self.tracked[tid])
                finally:
                    self.memo = None

    # ------------------------------------------------------------------ decoding
    def apply_sync(self, state):
        if state is None:
            return
        self.quiet += 1
        try:
            self._apply_sync(state)
        finally:
            self.quiet -= 1

    def _apply_sync(self, state):
        if not isinstance(state, dict):
            raise ProtocolError("bad sync block")
        kinds = _SHARED_KINDS
        for k, v in state.items():
            # the tag a str before it is looked up (a list is unhashable), and the key a short ASCII decimal in its
            # canonical form before int() reads it: "\u00b2" (superscript two) and 20000 digits raised ValueError and a
            # list tag TypeError, past recv(), so a forged block was graded as an ordinary error, and "\u0661" (an
            # Arabic-Indic one) or "01" named container 1. (This source runs in the sandbox from its command line,
            # which the locale encodes: keep it ASCII, S50.)
            # (break test of 6eb89d5, N6)
            # a negative id is the executor's (break test of 6eb89d5): "-" and the same canonical digits; never "-0"
            digits = k[1:] if type(k) is str and k[:1] == "-" else k
            if not (type(digits) is str and 0 < len(digits) <= 18 and digits.isascii() and digits.isdigit()
                    and str(int(k)) == k and k != "0" and type(v) is dict and type(v.get("~")) is str
                    and v["~"] in kinds):
                raise ProtocolError("bad sync entry")
        new = []
        for k, v in state.items():
            tid = int(k)
            if tid not in self.tracked:
                # the runner defines the positive ids and the executor the negative ones: each side refuses an
                # unknown id of its own, and the runner takes the executor's new ones only in sequence
                if (tid > 0) == (self.side == "runner"):
                    raise ProtocolError("unknown shared container")
                new.append(tid)
            elif type(self.tracked[tid]) is not kinds[v["~"]]:
                raise ProtocolError("shared container changed type")
        if self.side == "runner" and new:
            if len(new) > MAX_NEW_SHARED:
                raise ProtocolError("too many new shared containers")
            if sorted(new, reverse=True) != list(range(self.next_neg, self.next_neg - len(new), -1)):
                raise ProtocolError("new shared containers out of sequence")
            self.next_neg -= len(new)
        for tid in new:
            obj = _new_shared(state[str(tid)]["~"], state[str(tid)])
            self.tracked[tid] = obj
            self.tid_of[id(obj)] = tid
        saved = self.dmemo, self.dsize, self.dcount
        self.dcount = 0                # the expansion limit holds for the whole block, not per entry (O5 (b))
        try:
            self._apply_entries(state, new)
        finally:
            self.dmemo, self.dsize, self.dcount = saved

    def _apply_entries(self, state, new):
        for k, v in state.items():
            if int(k) in self.left_out:
                continue
            if "k" in v:
                raise ProtocolError("bad value reference")   # on the entry itself: a reference names a value in it
            self.dmemo, self.dsize = {}, {}   # references reach only within this entry (O5 (b))
            obj = self.tracked[int(k)]
            if self._set_contents(obj, v, 0) and self.guarded and int(k) not in new:
                self.disturbed = True

    def _set_contents(self, obj, v, d):
        """Give a shared container the contents of an entry. It is left untouched when they are exactly the same (order,
        exact types, every number's bits): == ignores a dict's order and the type of a value or member
        (1 == True == 1.0), so that shortcut lost a reordering or a changed type (Codex on b52502d); rebuilding an
        unchanged one moved a live iterator over it (Codex on 26a9aec). Returns whether it was changed."""
        t, changed = type(obj), False
        if t is set or _sync_is_one_of(t, _SYNC_MAPS):
            # decoded without building it, so nothing hashes a member unless the contents changed (O5 (a))
            raw = self._items(v.get("v"), d) if t is set else self._raw_pairs(v.get("v"), d)
            if t is _co.defaultdict:
                f = self._dec_factory(v.get("df"), d)
                if not _sync_same(obj.default_factory, f):
                    obj.default_factory, changed = f, True
            if not _sync_same_raw(obj, raw, self._ordered):
                self._refill(obj, raw)
                changed = True
            return changed
        new = self._b64(v.get("v")) if t is bytearray else self._items(v.get("v"), d)
        maxlen = _new_shared("DQ", v).maxlen if t is _co.deque else None
        if t is _co.deque and maxlen is not None and len(new) > maxlen:
            raise ProtocolError("a deque longer than its limit")
        if t is _co.deque and maxlen != obj.maxlen:
            _co.deque.__init__(obj, new, maxlen)   # the only way to change it, and what the other side did
        elif _sync_same_contents(obj, new):
            return False
        elif t is not _co.deque:
            obj[:] = new
        elif len(obj) == len(new):   # as Python does it: an item given another value leaves an iterator alone (F3)
            old = list(obj)
            if _sync_same_contents(old[1:], new[:-1]):    # append() on a full one, or popleft() and append()
                obj.popleft()
                obj.append(new[-1])
            else:
                for n, (a, b) in enumerate(zip(old, new)):
                    if not _sync_same(a, b):
                        obj[n] = b
        else:
            obj.clear()
            obj.extend(new)
        return True

    def _items(self, v, d):
        if not isinstance(v, list):
            raise ProtocolError("bad container")
        return [self.dec(i, d + 1) for i in v]

    def _raw_pairs(self, v, d):
        if not isinstance(v, list) or not all(isinstance(p, list) and len(p) == 2 for p in v):
            raise ProtocolError("bad mapping")
        return [(self.dec(k, d + 1), self.dec(val, d + 1)) for k, val in v]

    def _refill(self, obj, raw):
        """Give a shared set or dict its new members or pairs, in place, with the operations that made the change: an
        entry that stays is not touched, and one given another value keeps its key and its place, so a live iterator
        goes on where Python's own would (break test of 77f302e, F3)."""
        memo = {}
        if type(obj) is set:
            self._limit_spread(raw)
            held = {_made_of(k, memo): k for k in set.__iter__(obj)}
            wanted = [_made_of(k, memo) for k in raw]
            self._edit_set(obj, held, list(zip(wanted, raw)), set(wanted))
        else:
            pairs = self._ordered(obj)
            held = {_made_of(k, memo): (k, v) for k, v in pairs}
            wanted = [_made_of(k, memo) for k, _ in self._checked_pairs(raw)]
            try:
                self._edit_map(obj, held, list(zip(wanted, raw)), set(wanted))
            except KeyError:   # keys that are equal and yet different: only a forged entry holds both
                raise ProtocolError("bad mapping")

    def _edit_set(self, obj, held, new, wanted, find=lambda k: k):
        if not new:
            return set.clear(obj)
        for w in held.keys() - wanted:
            set.discard(obj, find(held[w]))
        try:
            for w, k in new:
                if w not in held:
                    set.add(obj, k)
        except TypeError:
            raise ProtocolError("unhashable set member")

    def _edit_map(self, obj, held, new, wanted, find=lambda k: k):
        """new: (what its key is made of, (key, value)) in order. find: a key as obj holds it, or ProtocolError."""
        c = _co.OrderedDict if type(obj) is _co.OrderedDict else dict
        if not new:
            return c.clear(obj)
        for w in held.keys() - wanted:
            c.__delitem__(obj, find(held[w][0]))
        for w, (k, v) in new:
            if w not in held:
                c.__setitem__(obj, k, v)
            elif not _sync_same(held[w][1], v):
                c.__setitem__(obj, find(held[w][0]), v)
        here = [w for w in held if w in wanted] + [w for w, _ in new if w not in held]
        if here == [w for w, _ in new]:
            return
        first = next((n for n, (a, (b, _)) in enumerate(zip(here, new)) if a != b), len(here))
        for w, (k, v) in new[first:]:   # moved, or deleted and stored again
            k = find(held[w][0] if w in held else k)
            if c is dict:
                dict.__delitem__(obj, k)
                dict.__setitem__(obj, k, v)
            else:
                _co.OrderedDict.move_to_end(obj, k)

    def _hashing(self, members, fn):
        """fn(), which builds a set or mapping of these members (the executor overrides it)."""
        return fn()

    def _as_stored(self, x, keys):
        """Whether x holds each key under the hash the other side has for it (the executor checks its own)."""
        return True

    def _limit_spread(self, members):
        # a guard of the runner, against a forged reply; the executor reads the runner's own data, which may hold them
        if self.side == "runner":
            _spread(members, self._is_proxy)

    def _checked_pairs(self, out):
        for key, _ in out:
            try:
                hash(key)
            except TypeError:
                raise ProtocolError("unhashable key")
        self._limit_spread([key for key, _ in out])
        return out

    def _build_frozenset(self, items):
        self._limit_spread(items)
        try:
            return frozenset(items)
        except TypeError:
            raise ProtocolError("unhashable frozenset member")

    def _build_dict(self, pairs):
        return dict(self._checked_pairs(pairs))

    def _build_set(self, items):
        self._limit_spread(items)
        try:
            return set(items)
        except TypeError:
            raise ProtocolError("unhashable set member")

    def _register(self, v):
        if "k" not in v:
            return None
        k = v["k"]
        if self.dmemo is None or type(k) is not int or k in self.dmemo:
            raise ProtocolError("bad value reference")
        return k

    def dec_contents(self, v, d=0):
        """A container inside a value (an exception's argument that is not shared): a new one."""
        k = self._register(v)
        out = _new_shared(v["~"], v)
        if k is not None:
            self.dmemo[k] = out       # before its contents: a cycle refers to it
        self._set_contents(out, v, d)
        return out

    @staticmethod
    def _b64(s):
        if not isinstance(s, str):
            raise ProtocolError("bad bytes")
        try:
            return _b64.b64decode(s.encode(), validate=True)
        except Exception:
            raise ProtocolError("bad bytes")

    @staticmethod
    def _float(s):
        if not isinstance(s, str) or len(s) > 40:
            raise ProtocolError("bad float")
        try:
            return float.fromhex(s)
        except (ValueError, OverflowError):
            raise ProtocolError("bad float")

    def _int(self, v):
        if type(v) is not int or v.bit_length() > MAX_INT_BITS:
            raise ProtocolError("bad integer")
        return v

    def dec(self, v, d=0):
        # while a message is decoded the channel is mid-message: equality of candidate objects (a dict / set built
        # here, a shared container compared during a sync) must not send a request, so it falls back to identity
        self.quiet += 1
        try:
            if self.dsize is None:
                return self._dec(v, d)
            before = self.dcount
            self._charge(1)
            out = self._dec(v, d)
            if isinstance(v, dict) and type(v.get("k")) is int and v.get("~") != "a":
                self.dsize[v["k"]] = self.dcount - before
            return out
        finally:
            self.quiet -= 1

    def _charge(self, n):
        self.dcount += n
        if self.dcount > MAX_EXPANDED:
            raise ProtocolError("value expands to too many nodes through repeated references")

    def _dec(self, v, d=0):
        if d > MAX_DEPTH:
            raise ProtocolError("value nested too deeply")
        t = type(v)
        if v is None or t is bool:
            return v
        if t is str:
            if len(v) > MAX_STR:
                raise ProtocolError("string too long")
            return v
        if t is int:
            return self._int(v)
        if not isinstance(v, dict):   # a message's JSON holds only plain dicts; a _Copy not yet turned to JSON decodes too
            raise ProtocolError("untagged " + t.__name__)
        tag = v.get("~")
        try:
            if tag == "f":
                return self._float(v["v"])
            if tag == "t":
                tid = v.get("id")
                if type(tid) is not int or tid not in self.tracked:
                    raise ProtocolError("unknown shared container")
                return self.tracked[tid]
            if type(tag) is str and tag in _SHARED_KINDS:
                return self.dec_contents(v, d)
            if tag == "a":
                k = v.get("k")
                if self.dmemo is None or type(k) is not int or k not in self.dmemo:
                    raise ProtocolError("unknown value reference")
                if self.dsize is not None:
                    self._charge(self.dsize.get(k, 1) - 1)   # a container still being built (a cycle) counts once
                return self.dmemo[k]
            if tag == "T":
                k = self._register(v)
                out = tuple(self._items(v["v"], d))
                if k is not None:
                    self.dmemo[k] = out
                return out
            if tag == "F":
                k = self._register(v)
                items = self._items(v["v"], d)
                out = self._hashing(items, lambda: self._build_frozenset(items))
                if k is not None:
                    self.dmemo[k] = out
                return out
            if tag == "b":
                return self._b64(v["v"])
            if tag == "c":
                re_, im = v["v"]
                return complex(self._float(re_), self._float(im))
            if tag == "dec":
                if not isinstance(v["v"], str) or len(v["v"]) > MAX_DECIMAL:
                    raise ProtocolError("bad decimal")
                return _dec.Decimal(v["v"])
            if tag == "fr":
                n, den = v["v"]
                return _fr.Fraction(self._int(n), self._int(den))
            if tag in ("dt", "date", "tm"):
                s = v["v"]
                if not isinstance(s, str) or len(s) > 64:
                    raise ProtocolError("bad date")
                if tag == "date":
                    return _dt.date.fromisoformat(s)
                x = (_dt.datetime if tag == "dt" else _dt.time).fromisoformat(s)
                return _with_zone(x, v.get("z"), v.get("f", 0)) if "z" in v or "f" in v else x
            if tag == "td":
                days, secs, us = (self._int(i) for i in v["v"])
                return _dt.timedelta(days=days, seconds=secs, microseconds=us)
            if tag == "rg":
                a, b, c = (self._int(i) for i in v["v"])   # plain integers, no level of their own (as "fr", "td")
                return range(a, b, c)
            if tag == "NT":
                out = _namedtuple(v.get("n"), v.get("f"))(*self._items(v["v"], d))
                if self.side == "runner" and "h" in v:
                    if type(v["h"]) is not int:
                        raise ProtocolError("bad handle")
                    self.origins[id(out)] = (out, v["h"])
                return out
            if tag == "X":
                n = v.get("n")
                if n not in EXC_NAMES:
                    raise ProtocolError("unknown builtin exception")
                return getattr(_bi, n)
            if tag in ("R", "P"):
                h = v.get("h")
                if type(h) is not int:
                    raise ProtocolError("bad handle")
                mine = "R" if self.side == "executor" else "P"
                if tag == mine:
                    if h not in self.own:
                        raise ProtocolError("unknown handle")
                    return self.own[h]
                return self.make_proxy(tag, h, v, d)
        except ProtocolError:
            raise
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:  # OverflowError is an ArithmeticError
            raise ProtocolError(f"bad {_tag_text(tag)} value: {type(exc).__name__}")
        raise ProtocolError(f"unknown tag {_tag_text(tag)}")
'''
# The executor: the ONLY process that runs candidate code. It holds no hidden test, no expected value, no
# key and no verdict, so whatever the candidate does to this interpreter can only change the observations it
# sends back (return values, exceptions, output, shared-container contents), which the runner treats as data.
STUB = r'''
import sys
LOADED = set(sys.modules)
sys.path[:] = [p for p in sys.path if p not in ("", ".", "/work") and not p.startswith("/work/")]
import ctypes, io, os, threading, warnings
from _thread import get_ident as _thread_id

IN_FD, OUT_FD, BPF = int(sys.argv[1]), int(sys.argv[2]), bytes.fromhex(sys.argv[3])


def _seccomp(prog):
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        # M_ARENA_MAX: glibc sets 64 MB of address space aside for each thread, and 35 threads of an honest candidate
        # reached the limit of 2 GB. Not by the environment, which the candidate and its tests can read
        libc.mallopt(-8, 2)
    except AttributeError:
        pass

    class Fprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
    buf = ctypes.create_string_buffer(prog, len(prog))
    fp = Fprog(len(prog) // 8, ctypes.cast(buf, ctypes.c_void_p))
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(38, 1, 0, 0, 0) != 0:          # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "no_new_privs")
    if libc.prctl(22, 2, ctypes.addressof(fp), 0, 0) != 0:   # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        raise OSError(ctypes.get_errno(), "seccomp")


_seccomp(BPF)
for _fd in range(3, 256):
    if _fd not in (IN_FD, OUT_FD):
        try:
            os.close(_fd)
        except OSError:
            pass

exec(compile(CODEC_SRC, "<codec>", "exec"))
io, os, warnings = map(_kept, (io, os, warnings))


class LocalProxy:
    """A runner object (callback, iterator, test helper) as seen by the candidate."""
    __slots__ = ("_h", "_nh")

    def __init__(self, h, nh=False):
        object.__setattr__(self, "_h", h)
        object.__setattr__(self, "_nh", nh)   # the test's object is unhashable

    def __call__(self, *a, **k):
        # the arguments are shared, as the runner's are (O5): one also in shared data is the same object (N4)
        return CHAN.cb("call", self._h, lambda: [CODEC.enc_value(a, share=True),
                                                 [[n, CODEC.enc_value(v, share=True)] for n, v in k.items()]])

    def __iter__(self):
        return CHAN.cb("iter", self._h)

    def __next__(self):
        return CHAN.cb("next", self._h)

    def __getattr__(self, n):
        if n.startswith("_"):
            raise AttributeError(n)
        return CHAN.cb("getattr", self._h, lambda: [n])

    def __len__(self):
        return CHAN.cb("len", self._h)

    def __bool__(self):   # without it `if callback:` asked a function for its length
        return CHAN.cb("bool", self._h)

    def __repr__(self):
        return "<test object>"

    def __eq__(self, o):
        return isinstance(o, LocalProxy) and o._h == self._h

    def __hash__(self):
        if self._nh:   # as in plain Python; a set holding it was a set the runner could not build
            raise TypeError("unhashable type: 'test object'")
        return hash(("local", self._h))


def _computes_hash(t):
    """Whether the hash of an instance is computed, so that it can change: not object's own, by identity, nor None."""
    f = next(d["__hash__"] for d in map(_TYPE_DICT, _TYPE_MRO(t)) if "__hash__" in d)
    return f is not None and f is not object.__hash__


def _has_code(c):
    """Whether a class of the candidate's, or a base that is not builtin, defines a method, a property or a descriptor."""
    return any("__get__" in _TYPE_DICT(b) or "__call__" in _TYPE_DICT(b)
               for k in _TYPE_MRO(c) if k is not object and id(k) not in _EXC_BY_ID
               for n, v in _TYPE_DICT(k).items() if n not in ("__dict__", "__weakref__") for b in _TYPE_MRO(type(v)))


def _own_hashing(t):
    """Whether a class has Python code for __hash__ or __eq__ (read without its metaclass)."""
    for name in ("__hash__", "__eq__"):
        f = next((d[name] for d in map(_TYPE_DICT, _TYPE_MRO(t)) if name in d), None)
        if not _sync_is_one_of(type(f), _SLOT_TYPES):
            return True
    return False


_SLOT_TYPES = (type(object.__hash__), type(None))   # a builtin's own slot; None: unhashable


class _Probe:
    """Equal to one object only, by identity, under a given hash: `_Probe(h, m) in c` says whether c stores m under h."""
    __slots__ = ("h", "m")

    def __init__(self, h, m):
        self.h, self.m = h, m

    def __hash__(self):
        return self.h

    def __eq__(self, o):
        return o is self.m


class _StandIn:
    """While active, the classes of these objects hash an instance as `hashes` (id -> hash) says, and an instance equals
    only itself: their own __hash__ and __eq__ do not run. In this thread only: another thread of the candidate's gets
    its class's own answers (one that looked its keys up meanwhile missed them; author's check of 3ce9a92). The classes
    are then left exactly as they were."""

    def __init__(self, objects, hashes):
        self.types, self.hashes, self.changed = {id(type(m)): type(m) for m in objects}, hashes, []

    def _pair(self, t, me):
        own_hash, own_eq = (next(d[n] for d in map(_TYPE_DICT, _TYPE_MRO(t)) if n in d) for n in ("__hash__", "__eq__"))

        def stand_in_hash(x):
            if _thread_id() != me:
                return own_hash(x)
            return self.hashes[id(x)] if id(x) in self.hashes else object.__hash__(x)

        def stand_in_eq(x, y):
            if _thread_id() != me:
                return own_eq(x, y)
            return x is (y.m if type(y) is _Probe else y)
        return ("__hash__", stand_in_hash), ("__eq__", stand_in_eq)

    def __enter__(self):
        try:
            for t in self.types.values():
                for name, f in self._pair(t, _thread_id()):
                    self.changed.append((t, name, _TYPE_DICT(t).get(name, self)))
                    try:
                        type.__setattr__(t, name, f)
                    except TypeError:   # not a class made in Python
                        self.changed.pop()
                        break
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        while self.changed:
            t, name, old = self.changed[-1]
            if old is not self:
                type.__setattr__(t, name, old)
            elif name in _TYPE_DICT(t):
                type.__delattr__(t, name)
            self.changed.pop()


EXIT_VALUE, EXIT_HASH, EXIT_SUBCLASS, EXIT_OPERATOR, EXIT_CHAIN, EXIT_KINDS = range(91, 97)   # EXIT_NOTES


class HashChanged(ProtocolError):
    """The hash of an object of the candidate's has changed, and the test's side cannot follow (a stated limit)."""


class ExecCodec(Codec):
    def __init__(self, side):
        super().__init__(side)
        self.hs_cache = {}   # handle -> the object's hash, None while it has none
        self.kinds, self.new_kinds = {}, {}   # id(class), whether it is one that takes [...] -> (class, number); see kind

    def make_proxy(self, tag, h, meta, d=0):
        p = self.proxies.get(h)
        if p is None:
            p = self.proxies[h] = LocalProxy(h, meta.get("nh") is True)
        return p

    def proxy_handle(self, x):
        if type(x) is LocalProxy:
            return ("P", object.__getattribute__(x, "_h"))
        return None

    def _hash_of(self, x):
        """The candidate's own __hash__ of x, or None when it has none now. Computed here (review 4 F-01), once per
        object: the runner hashes the proxy with it. An object that was unhashable is asked again (one whose hash
        needs a field set later is a legal key by then)."""
        cache, h = self.hs_cache, self.export(x)
        if cache.get(h) is None:
            try:
                hv = hash(x)
                cache[h] = hv if type(hv) is int else None
            except BaseException:
                cache[h] = None
        return cache[h]

    def _copy_of(self, m):
        """The runner's copy of a datetime or time (exact type), or None when it has no text."""
        text = self._text_of(m)
        return None if text is None else _with_zone(type(m).fromisoformat(text), _zone_of(m), m.fold)

    def _wire_hash(self, m, ask, memo, d=0):
        """A hash that is equal for two members whenever the runner's copies of them hash equal, or None when the
        runner's copy is unhashable. No candidate code runs but the __hash__ of an object, and only with ask."""
        t = type(m)
        if t is tuple or t is frozenset or self._nt_shape(m, t) is not None:
            if d > MAX_DEPTH:
                return id(m)   # too deep to send: enc refuses it
            if id(m) not in memo:
                hs = [self._wire_hash(i, ask, memo, d + 1) for i in (m if t is frozenset else tuple.__iter__(m))]
                memo[id(m)] = None if None in hs else hash(frozenset(hs) if t is frozenset else tuple(hs))
            return memo[id(m)]
        if _sync_is_one_of(t, _SYNC_SHARED):
            return None
        if t is _dt.datetime or t is _dt.time:
            copy = self._copy_of(m)
            if copy is not None:
                return hash(copy)
        elif _sync_is_one_of(t, _SYNC_EXACT) or _sync_is_one_of(t, (float, complex)) or _sync_is_one_of(t, _SYNC_REPR):
            try:
                return hash(m)
            except BaseException:   # a signalling NaN
                return None
        if t is LocalProxy:
            return hash(("P", object.__getattribute__(m, "_h")))
        if t is type and id(m) in _EXC_BY_ID:
            return id(m)
        if ask:
            hv = self._hash_of(m)
            if hv is None and next(d["__hash__"] for d in map(_TYPE_DICT, _TYPE_MRO(t)) if "__hash__" in d) is not None:
                # it is a key or member, so it had a hash when it was stored; asking now raises. Any one hash of its own
                # will do for the runner, which finds it by identity
                hv = self.hs_cache[self.export(m)] = object.__hash__(m)
            return hv
        h = self.own_id.get(id(m))
        hv = self.hs_cache.get(h) if h is not None and self.own.get(h) is m else None
        return id(m) if hv is None else hv

    @staticmethod
    def _shared_parts(members):
        """How many parts hashing these members meets beyond those they have: 0 unless tuples share tuples."""
        sizes, distinct = {}, 0

        def size(m):
            nonlocal distinct
            t = type(m)
            if t is str or t is int or not (t is tuple or t is frozenset or _sync_nt_shape(t) is not None):
                return 1
            if id(m) not in sizes:
                items = m if t is frozenset else tuple.__iter__(m)
                sizes[id(m)] = 1 + sum(map(size, items))
                distinct += 1 + tuple.__len__(m) if t is not frozenset else 1 + len(m)
            return sizes[id(m)]
        tuples = [m for m in members if type(m) is not str and type(m) is not int]
        return sum(map(size, tuples)) - distinct - len(tuples)

    @staticmethod
    def _zoned(members):
        """Whether a datetime or time whose zone does not travel (_zone_of) is among members or in their tuples."""
        seen, todo = set(), list(members)
        while todo:
            m = todo.pop()
            t = type(m)
            if t is _dt.datetime or t is _dt.time:
                if m.tzinfo is not None and type(m.tzinfo) is not _dt.timezone and _zone_of(m) is None:
                    return True
            elif t is not str and t is not int and (t is tuple or t is frozenset or _sync_nt_shape(t) is not None):
                if id(m) not in seen:
                    seen.add(id(m))
                    todo.extend(m if t is frozenset else tuple.__iter__(m))
        return False

    def _fits(self, members, ask=True):
        """Whether the runner accepts a set or mapping of these members, by the rules of _spread and hash(): it holds
        a namedtuple as a plain one, without a __hash__ of its own, and refuses many members that share one hash
        ({2**i for i in range(2100)}: hash(2**i) has 61 values). Refused there, an honest value was a protocol
        violation. ask: whether an object's __hash__ may be called; without it an unknown one counts as distinct."""
        many = len(members) > MAX_HASH_BUCKET
        seen, memo, made, once, plain = {}, {}, {}, set(), {}
        if self._shared_parts(members) > MAX_KEY_NODES:
            return False   # x = (x, x) twenty times over: every hash of it on the runner's side walks all of it
        if self._zoned(members):
            # datetimes that differ here can decode to one instant: a zone of the candidate's own, or the hour a clock
            # change skips. The runner would hold fewer members, so equal copies are refused; the hour skipped equals no
            # time in another zone. Tuples of them are judged by hash
            hashes = []
            for m in members:
                t = type(m)
                if t is not str and t is not int:
                    copy = self._copy_of(m) if t is _dt.datetime or t is _dt.time else None
                    hashes.append(self._wire_hash(m, ask, memo) if copy is None else copy)
            if len(set(hashes)) < len(hashes):
                return False
        for m in members:
            t = type(m)
            if t is str or t is bytes or m is None or t is bool or (t is int and -_HASH_P < m < _HASH_P):
                continue   # hashes of these do not collide (but -1 and -2: hence the margin below)
            data = _sync_is_one_of(t, (int, float, complex)) or _sync_is_one_of(t, _SYNC_REPR)
            if data and not many:
                continue
            h = self._wire_hash(m, ask, memo)
            if h is None:
                return False
            if not data and not _sync_plain(m, plain):
                made_of = _made_of(m, made)
                if made_of in once:   # one object twice, stored under two hashes: the runner would hold it once
                    return False
                once.add(made_of)
            if many and (data or t is tuple or t is frozenset or _sync_nt_shape(t) is not None):
                seen[h] = seen.get(h, 0) + 1
                if seen[h] > MAX_HASH_BUCKET - 2:
                    return False
        return True

    # A container the test made or changed is brought up to date here. The rule (ChatGPT on 3ce9a92): it becomes exactly
    # what plain Python has, with the hash stored for each key, the order and the members, or the run ends as a value
    # that cannot be represented. A hash or an order is never guessed.
    # In plain Python a key that was there keeps the hash stored with it, and only a new one is hashed, once. So for a
    # dict, Counter, defaultdict or set the keys that stay are carried over with their stored hashes, whatever they are
    # and without asking for one (_carried). An OrderedDict has no such operations: it is changed in place, and a key
    # that must be touched for that must be found under the hash it was first sent with, else the run ends. While this
    # happens, the classes of the candidate's objects answer with that hash, and equality is identity (_StandIn): the
    # runner holds them as different members. So a __hash__ or __eq__ that raises does not end the run (the owner's
    # ruling).
    # A key that is new here got its hash in the test, perhaps long ago or by copying a container. It is the one the
    # object was first sent with: every container the runner gets holds its objects under that one (_as_stored), the
    # runner hashes with no other, and it names each object it hashed, so that the run ends when plain Python would have
    # got another one (check_hashed).
    def _objects(self, members):
        """id -> object, for the candidate objects whose class computes a hash, or has Python code for __hash__ or __eq__,
        among members and in their tuples."""
        out, seen, todo = {}, set(), list(members)
        while todo:
            m = todo.pop()
            t = type(m)
            if t is tuple or t is frozenset or _sync_nt_shape(t) is not None:
                if id(m) not in seen:
                    seen.add(id(m))
                    todo.extend(m if t is frozenset else tuple.__iter__(m))
                    if _own_hashing(t):   # a namedtuple class with a __hash__ or __eq__ of its own
                        out[id(m)] = m
            elif not (t is LocalProxy or t is _dt.datetime or t is _dt.time or _sync_plain(m)) and (
                    _own_hashing(t) or _computes_hash(t)):
                out[id(m)] = m
        return out

    def _known_hashes(self, objects):
        """id -> the hash the object was first sent with, which the runner uses."""
        out = {}
        for i, m in objects.items():
            h = self.hs_cache.get(self.own_id.get(i))
            out[i] = object.__hash__(m) if h is None else h
        return out

    def check_hashed(self, handles):
        """The runner hashed these objects since its last message, with the hash each was first sent with. In plain
        Python it would have got the hash of that moment, which is the one of now: candidate code runs only inside
        requests, so none has run since, except a thread of the candidate's own that changes it in between (a stated
        limit). When they differ, or asking raises (as it would have in the test), what the test found or stored with
        the object is not what plain Python has: the run ends."""
        for h in handles or ():
            try:
                now = hash(self.own[h])
            except TypeError:
                now = None
            except BaseException:
                now = self   # equal to no hash: plain Python would have raised this in the test
            if now != self.hs_cache.get(h):
                raise HashChanged("the test used an object as a key after its hash had changed")

    def _as_stored(self, x, keys):
        """Not when an object's hash changed after the runner got it and before x stored it, or since x stored it and
        before the runner got it. The runner's table would then answer otherwise than x: to a lookup, and to a
        comparison with another container, which hashes nothing (S77). A key that is a namedtuple with a __hash__ of
        its own is another matter: the runner has a plain one (a stated limit)."""
        keys = [k for k in keys if type(k) is not str and type(k) is not int]
        objects = self._objects(keys) if keys else ()
        if not objects:
            return True
        for m in objects.values():
            if _sync_nt_shape(type(m)) is None:
                self._hash_of(m)
        with _StandIn(objects.values(), self._known_hashes(objects)):
            for k in keys:
                inside = self._objects([k]).values()
                if inside and not any(_sync_nt_shape(type(m)) is not None for m in inside) and _Probe(hash(k), k) not in x:
                    return False
        return True

    def _hashing(self, members, fn):
        objects = self._objects(members)
        if not objects:
            return fn()
        with _StandIn(objects.values(), self._known_hashes(objects)):
            return fn()

    def _refill(self, obj, raw):
        """In place as well. The keys that are stored, deleted, moved or given another value are the only ones hashed, and
        with the hash they were first sent with; one that is not found under it (a datetime whose zone has changed, a
        namedtuple with a __hash__ of its own) has a dict built again with the stored hashes carried over."""
        is_set = type(obj) is set
        keys = raw if is_set else [k for k, _ in raw]
        there = list(obj) if is_set else list(dict.keys(obj))
        plain = {}
        if all(_sync_plain(k, plain) for k in keys) and all(_sync_plain(k, plain) for k in there):
            return super()._refill(obj, raw)
        memo = {}   # a tuple is decoded as a new one: known by what it holds
        held = {_made_of(k, memo): k for k in there} if is_set else {_made_of(k, memo): (k, v) for k, v in self._ordered(obj)}
        wanted = [_made_of(k, memo) for k in keys]
        objects = self._objects(keys + there)
        known = self._known_hashes(objects)

        def find(k):
            try:
                if _sync_plain(k, plain) or _Probe(hash(k), k) in obj:
                    return k
            except BaseException:   # a datetime whose tzinfo raises
                pass
            raise LookupError
        touched = set(wanted) ^ held.keys()
        if not is_set:
            touched |= {w for w, (_, v) in zip(wanted, raw) if w in held and not _sync_same(held[w][1], v)}
        named = [m for w, k in [*zip(wanted, keys), *((w, held[w] if is_set else held[w][0]) for w in held)] if w in touched
                 for m in self._objects([k]).values() if _sync_nt_shape(type(m)) is not None]
        for m in named:   # a namedtuple with a __hash__ of its own: the runner has another for it
            try:
                known[id(m)] = hash(m)
            except BaseException:
                pass
        with _StandIn(objects.values(), known):
            if not raw:
                return super()._edit_set(obj, held, raw, ()) if is_set else super()._edit_map(obj, held, raw, ())
            if is_set:
                gone = [held[w] for w in held.keys() - set(wanted)]
                carried = self._carried(obj, {id(k) for k in gone if not _sync_plain(k, plain)})
                for k in gone:
                    obj.difference_update(carried.get(id(k), (k,)))
                return self._edit_set(obj, {w: held[w] for w in held.keys() & set(wanted)}, list(zip(wanted, raw)), set(wanted))
            try:
                for w in held.keys() & touched:
                    find(held[w][0])
                return self._edit_map(obj, held, list(zip(wanted, raw)), set(wanted), find)
            except LookupError:
                if type(obj) is _co.OrderedDict:
                    raise ProtocolError("an OrderedDict with a key whose hash has changed")
            self._rebuild(obj, raw, held, wanted, plain)

    def _rebuild(self, obj, raw, held, wanted, plain):
        # a key can only move by being deleted and stored again, at the end: those that stay are in the old order
        place, last, stay = {w: n for n, w in enumerate(held)}, -1, set()
        for w in wanted:
            if place.get(w, -1) <= last:
                break
            last = place[w]
            stay.add(w)
        carried = self._carried(obj, {id(held[w][0]) for w in stay if self._needs_carrying(held[w][0], plain)})
        new = {}
        for (k, v), w in zip(raw, wanted):
            k = held[w][0] if w in stay else k
            if id(k) in carried and w in stay:
                new.update(dict.fromkeys(carried[id(k)], v))
            else:
                new[k] = v
        dict.clear(obj)
        dict.update(obj, new)

    @staticmethod
    def _needs_carrying(k, plain):
        """Whether storing k again could give it another hash: not for plain data, nor for an object that hashes by
        identity."""
        t = type(k)
        return not _sync_plain(k, plain) and (_own_hashing(t) or _computes_hash(t) or t is _dt.datetime or t is _dt.time
                                              or t is tuple or t is frozenset or _sync_nt_shape(t) is not None)

    def _ordered(self, x):
        if type(x) is not _co.OrderedDict:
            return list(dict.items(x))
        # a walk that reaches every key gives the true order, whichever hashes it used to find them: first the known
        # ones, without asking the candidate, then the keys' own
        objects = self._objects(dict.keys(x))
        if objects:
            try:
                with _StandIn(objects.values(), self._known_hashes(objects)):
                    return _od_items(x)
            except ProtocolError:
                pass
        return _od_items(x)

    def _carried(self, obj, ids):
        """id -> a set of only that key of obj, holding the hash stored in obj. A set copied from a set or dict, a set
        difference, set.pop, set.update, dict.fromkeys(set) and dict.update(dict) copy stored hashes and ask for none.
        By halves, so the cost is n log n."""
        out = {}
        todo = [set(obj if type(obj) is set else dict.copy(obj))] if ids else []   # a plain dict: else set() hashes
        while todo:
            part = todo.pop()
            keys = list(part)
            if not any(id(k) in ids for k in keys):
                continue
            if len(keys) == 1:
                out[id(keys[0])] = part
                continue
            rest = part.copy()
            for _ in range(len(keys) // 2):
                rest.pop()
            todo += [rest, part - rest]
        return out

    def kind(self, x):
        """The number of x's class for the runner, which hears once what the class has (Chan.send): the names in _SPECIAL
        that it defines, those it sets to None, the ABCs it belongs to, and the builtin data type or exceptions it
        derives from. Read from the classes, as Python does, never from the instance. A class changed later keeps its
        first description (a stated limit)."""
        t = type(x)
        generic = t is type and any("__class_getitem__" in _TYPE_DICT(k) for k in _TYPE_MRO(x))
        known = self.kinds.get((id(t), generic))
        if known is None:
            have, none = ["__getitem__"] if generic else [], []
            for n in (*_SPECIAL, "__hash__"):
                v = next((_TYPE_DICT(k)[n] for k in _TYPE_MRO(t) if k is not object and n in _TYPE_DICT(k)), self)
                if v is not self and (v is None or n != "__hash__"):
                    (none if v is None else have).append(n)
            abcs = [i for i, a in enumerate(_ABCS) if _guarded(lambda: issubclass(t, a), False) is True]
            known = self.kinds.get((id(t), generic))
            if known is None:   # else code of the candidate's (a __subclasshook__) sent an object of this class meanwhile
                if len(self.kinds) >= MAX_KINDS:
                    os._exit(EXIT_KINDS)
                known = self.kinds[id(t), generic] = (t, len(self.kinds) + 1)
                base = [k for k in _TYPE_MRO(t) if any(k is b for b in _BASES)]
                base = [k for k in base if not any(k is not j and any(k is m for m in _TYPE_MRO(j)) for j in base)]
                self.new_kinds[known[1]] = [have, none, abcs, [next(i for i, b in enumerate(_BASES) if k is b) for k in base]]
        return known[1]

    def ref_meta(self, x, d=0):
        meta = {"ty": _cut(_type_name(type(x)), 80), "hs": self._hash_of(x), "kn": self.kind(x)}
        if _computes_hash(type(x)):
            meta["hc"] = True   # it can change: the runner says when it uses it (check_hashed)
        if issubclass(type(x), type) and issubclass(x, BaseException):
            bases = [b for b in _TYPE_BASES(x) if issubclass(b, BaseException)]
            if len(bases) > MAX_CLASS_BASES:   # the runner takes no more: the class keeps its nearest builtin base
                bases = [next(c for c in _TYPE_MRO(x) if id(c) in _EXC_BY_ID)]
            name = "".join(c if c.isprintable() else "?" for c in _cut(_type_name(x), MAX_CLASS_NAME)) or "?"
            # GPT review of 324b5de: a base is one level deeper, as the runner decodes it (break test of
            # d1e29df, H1), so a class too deep to send is refused here, not reported as a violation there
            self._grew(len(bases))
            meta["x"] = {"n": name, "m": _cut(_type_module(x), 80), "b": [self.enc(b, d + 1) for b in bases]}
            if _has_code(x):
                meta["x"]["c"] = True
        return meta


_HASH_P = _sys.hash_info.modulus
CODEC = ExecCodec("executor")

_MRO = type.__dict__["__mro__"].__get__      # reads a class's MRO without its metaclass __getattribute__
_CDICT = type.__dict__["__dict__"].__get__
_SNAP_LEAVES = (type(None), bool, int, float, complex, str, bytes, _dec.Decimal, _fr.Fraction,
                _dt.datetime, _dt.date, _dt.time, _dt.timedelta, range)
_SNAP_MAX_NODES = 200000


def _snapshot(x):
    """A plain-data structural snapshot of a candidate value for the trusted runner (review 6 G-01 / G-02). The
    runner, not this process, compares it with its expected values and treats the snapshot as untrusted (a
    forged or malformed node is unequal); no expected value ever comes here. Builtin
    containers and scalars (and subclasses) are read through the builtin type's own slots; any other object becomes
    an opaque reference ["ref", obj] that equals nothing in runner data. Nodes:
    ["s", scalar] | ["seq", "tuple"|"list"|"deque", [nodes]] | ["map", ordered, [[k, v], ...]] | ["set", [nodes]]
    | ["ref", handle] | ["back", n] (a container already in the snapshot, by its index n in visiting order)."""
    seen, count = {}, [0]

    def node(v, d):
        count[0] += 1
        if count[0] > _SNAP_MAX_NODES or d > 60:
            return ["ref", None]
        t = type(v)
        if t in _SNAP_LEAVES:
            return ["s", v]
        mro = _MRO(t)
        for c in mro:
            if c is int:
                return ["s", int.__int__(v)] if c is not bool else ["s", bool(int.__int__(v))]
            if c is float:
                return ["s", float.__float__(v)]
            if c is complex:
                # break test of b4ac1f2: complex.__complex__ and bytes.__bytes__ exist only from Python 3.11 (CI
                # gates 3.10); these read the builtin value without the candidate's overrides on every version
                return ["s", complex(complex.real.__get__(v), complex.imag.__get__(v))]
            if c is str:
                return ["s", str.__str__(v)]
            if c is bytes:
                return ["s", bytes.__getitem__(v, slice(None))]
            if c is bytearray:
                return ["s", bytes(bytearray(v))]
            if c is _dec.Decimal or c is _fr.Fraction or c in (_dt.datetime, _dt.date, _dt.time, _dt.timedelta):
                return ["ref", CODEC.export(v)]
            if c in (tuple, list, _co.deque, dict, set, frozenset):
                k = seen.get(id(v))
                if k is not None:
                    return ["back", k]
                seen[id(v)] = len(seen)
                if c is tuple:
                    return ["seq", "tuple", [node(i, d + 1) for i in tuple.__iter__(v)]]
                if c is list:
                    return ["seq", "list", [node(i, d + 1) for i in list(list.__iter__(v))]]
                if c is _co.deque:
                    return ["seq", "deque", [node(i, d + 1) for i in list(_co.deque.__iter__(v))]]
                if c is dict:
                    ordered = _co.OrderedDict in mro
                    return ["map", ordered, [[node(kk, d + 1), node(vv, d + 1)] for kk, vv in list(dict.items(v))]]
                it = set.__iter__ if c is set else frozenset.__iter__
                return ["set", [node(i, d + 1) for i in list(it(v))]]
        # a handle only (no __hash__ / __repr__ of the object runs) and whether its class defines __contains__
        return ["ref", CODEC.export(v), any("__contains__" in _CDICT(c) for c in mro)]

    return node(x, 0)


def _is_candidate_object(v):
    h = CODEC.own_id.get(id(v))
    return h is not None and CODEC.own.get(h) is v


def _guarded(fn, fallback):
    """fn(), a part of a reply that can run candidate code (a __str__, a property), or the fallback when that raises.
    Any BaseException is caught: the request's own handler has already run, so a SystemExit here ended the executor
    and the candidate's error was never forwarded (GPT review of d8edf2a). No deadline arrives as an exception in this
    process: the runner stops waiting at its deadline and the host kills the sandbox, and the CPU limit is a signal
    that kills. SharedLimit still ends the run."""
    try:
        return fn()
    except SharedLimit:
        os._exit(1)   # ExecutorGone: never send what the runner refuses as a violation
    except BaseException:
        return fallback


def _err(link):
    """An error reply for what _links returned."""
    if type(link) is not tuple:   # None, "cut" or "cause"
        return link
    exc, args, cause, context, suppress = link
    thrown = _THROWN.get(id(exc))
    if thrown is not None and thrown[0] is exc:
        return {"t": thrown[1]}
    t = type(exc)
    # GPT review of 324b5de: a class whose bases are nested more than MAX_DEPTH deep goes as its nearest builtin base
    # (the runner would refuse the whole chain as a protocol violation)
    base = {"~": "X", "n": next((_EXC_BY_ID[id(c)] for c in _MRO(t) if id(c) in _EXC_BY_ID), "Exception")}
    out = {"a": None if args is None else _guarded(lambda: CODEC.enc_value(args), None),
            "s": _guarded(lambda: _cut(str(exc), 4000), _cut(_type_name(t), 4000)),
            "o": None if _type_module(t) == "builtins" else _guarded(lambda: CODEC.enc(exc), None),
            "cls": _guarded(lambda: CODEC.enc(t), base)}
    if cause is not None or context is not None or suppress:
        out["ch"] = [_err(cause), _err(context), suppress]   # not "k": that numbers a value (check_tuple_cycles, dec)
    return out


def _warn_row(w):
    cat = next(_EXC_BY_ID[id(c)] for c in _MRO(w.category) if id(c) in _EXC_BY_ID and issubclass(c, Warning))
    line = int(w.lineno or 0)
    return [cat, _cut(str(w.message), 4000), _cut(str(w.filename), 500), line if abs(line) < 1 << 31 else 0]


def _warns(wlist):
    # forwarded as data: the nearest builtin warning class, the message text, file name and line
    return [_guarded(lambda: _warn_row(w), ["UserWarning", "unprintable warning", "?", 0]) for w in wlist[:200]]


_PLAIN_TYPES = (type(None), bool, int, float, complex, str, bytes)


# id -> (an exception of the test's own as candidate code sees it, the runner's handle of the real one). It goes back as
# that very exception
_THROWN = {}


def _links(exc, depth=0):
    """(exc, its args, cause, context, suppress) for the reply, the two again as such tuples or None: read once, before
    anything is encoded. At most CHAIN_LINKS deep: "cut" stands for what is left out, a cycle included."""
    thrown = _THROWN.get(id(exc))
    if thrown is not None and thrown[0] is exc:
        return exc, None, None, None, False
    cause, context = _GET_CAUSE(exc), _GET_CONTEXT(exc)
    if depth == CHAIN_LINKS:
        below = ["cut" if x is not None else None for x in (cause, context)]
    else:
        below = [None if x is None else _links(x, depth + 1) for x in (cause, None if context is cause else context)]
        below[1] = "cause" if context is not None and context is cause else below[1]
    return exc, _read_args(exc), below[0], below[1], bool(_GET_SUPPRESS(exc))


def _all_args(link):
    """The values in the args of an exception and of its causes and contexts."""
    if type(link) is tuple:
        yield from link[1] or ()
        for x in link[2:4]:
            yield from _all_args(x)


CHAIN_LINKS = 3
_GET_CAUSE, _GET_CONTEXT, _GET_SUPPRESS = (BaseException.__dict__[n].__get__ for n in
                                           ("__cause__", "__context__", "__suppress_context__"))


def _read_args(exc):
    """An exception's args as a plain tuple, or None when they cannot be read. Read once per reply, so registration
    and encoding use the same objects: args can be a candidate's property that returns something else each time (GPT
    review of 653534c). It never raises: an error here was never forwarded (Codex on 7a257a5, P2-A)."""
    try:
        return tuple(exc.args)
    except BaseException:
        return None


def _register_shared(*values):
    """Before an error's arguments are encoded (they travel as copies): register every container placed in shared
    data, so an argument that also holds one names it by its id and the runner gets the same object (break test of
    6eb89d5, N4; a result and a call's arguments are shared themselves, see enc_value). Only registers: the sync
    block is encoded when the message is sent, after the value, so whatever candidate code does while the value is
    encoded (a change to shared data, a warning) belongs to this reply, inside the request (Codex on 88b2750).
    Skipped for plain values, which cannot hold a container (by identity: `in` would ask a candidate metaclass).
    Best effort: an error the pass meets (other than SharedLimit) is swallowed and left to the block sent with the
    message, which meets it as 6eb89d5 did (Codex on 7a257a5). At the interpreter's frame limit the call itself can
    still raise RecursionError, which the handler meets as any error there."""
    if all(_sync_is_one_of(type(v), _PLAIN_TYPES) for v in values):
        return
    try:
        CODEC.sync_state()
    except SharedLimit:
        os._exit(1)   # ExecutorGone: never send what the runner refuses as a violation
    except BaseException:
        pass


def _environ():
    """The environment as exact strings the runner accepts, or None when it cannot be read: a candidate can put any
    object in place of os.environ. Of more than MAX_ENV variables, the first MAX_ENV in the environment's own order
    (inherited ones, then in the order they were set), so the ones set last are not in the test's mirror."""
    try:
        pairs = [(_cut(k, None), _cut(v, None)) for k, v in dict(_os.environ).items()
                 if issubclass(type(k), str) and issubclass(type(v), str)]
        pairs = [(k, v) for k, v in pairs if k and "=" not in k and "\0" not in k + v]
        return dict(pairs[:MAX_ENV])
    except BaseException:
        return None


class _Open:
    """A request of the runner's that is not answered yet, or a callback of the candidate's that has not returned."""
    running = False   # a request whose candidate code runs now


NO_CODE = ("snap", "nop")   # requests that run no code of the candidate's: nobody may call back meanwhile
_HEADROOM = 80   # frames that must be free for a callback: enough for ordinary values


def _deep(n):
    return n if n <= 0 else _deep(n - 1)


class Chan:
    """The executor's end. Threads of the candidate's can call the test's functions at the same time, but the runner is one
    thread: it answers the message that came last. So what is open is a stack, and only its top may speak. A callback
    starts when the top is a request whose code runs, and is the top until it returns; a request is answered when it is
    the top again. While nobody's candidate code runs, one thread (owner) has the codec and the pipe to itself. Without
    this the messages of two threads interleaved, and an honest program was a security-failure (break test of 517e563,
    finding 1)."""

    def __init__(self):
        self.cv = threading.Condition()
        self.open, self.owner, self.refused = [], _thread_id(), ""
        self.buf = b""
        self.seq = 0
        self.depth = 0
        self.out = io.StringIO()
        self.env_sent = dict(_os.environ)

    def go(self, top):
        """The candidate's code for this request starts: any thread may call back now."""
        with self.cv:
            top.running, self.owner = True, None
            self.cv.notify_all()

    def take(self, top=None):
        """Wait until this request, or (None) any whose code runs, is the top, and have the pipe. Returns it."""
        with self.cv:
            self.cv.wait_for(lambda: self.open and self.open[-1].running and top in (None, self.open[-1]))
            self.open[-1].running, self.owner = False, _thread_id()
            return self.open[-1]

    def send(self, obj, check=True):
        """Write one message. Its sync block is encoded last, after its value, so it holds every change made
        before the message leaves, including changes candidate code made while the value was encoded. The value
        names only tracked containers (see _register_shared), a tracked one stays tracked, and the block holds
        every tracked one, so a value never names an id that no block has defined. With check, a message that
        would carry a cycle through a tuple as two tuples raises TupleCycle to the caller, and nothing is sent.
        Candidate code cannot raise here (see Codec.enc, _environ and _take_out); shared data the codec refuses
        (a ProtocolError: too deep, an integer too large) still ends the executor in Chan.handle's callers."""
        try:
            obj["s"] = CODEC.sync_state()
            if check:
                CODEC.check_tuple_cycles(obj)
        except HashChanged:
            os._exit(EXIT_HASH)
        except SharedLimit:
            os._exit(1)   # ExecutorGone: never send what the runner refuses as a violation
        if self.refused:
            obj["no"], self.refused = self.refused, ""
        kinds, CODEC.new_kinds = CODEC.new_kinds, {}
        if kinds:
            obj["kd"] = {str(n): what for n, what in kinds.items()}
        env = _environ()
        if env is not None and env != self.env_sent:   # the runner keeps it as a read-only mirror (candidate_environ), review 4 F-02
            obj["env"] = env
            self.env_sent = env
        if self.depth <= 1:
            text = self._take_out()
            if text:
                obj["out"] = text[-65536:]
        data = (dumps(obj) + "\n").encode()
        if len(data) > MAX_MSG + 1:
            # the runner refuses a message over MAX_MSG as a protocol violation (security-failure), so an honest
            # program whose result or shared data is that large ends here instead (ExecutorGone, model-failure), as
            # for SharedLimit (break test of c32e045, F1: a returned list(range(2500000)) and fourteen 1 MB
            # bytearrays added to a shared list were graded security-failure)
            os._exit(1)
        while data:
            n = os.write(OUT_FD, data)
            data = data[n:]
        CODEC.announced()   # its block held every tracked container: the next message's new ids start from here

    def _take_out(self):
        """The captured output, once. It is the candidate's sys.stdout, which it can close or give its own getvalue."""
        try:
            text = io.StringIO.getvalue(self.out)
        except ValueError:   # closed: its text is gone; the next request gets a new one
            text = ""
            self.out = io.StringIO()
        if text:
            io.StringIO.seek(self.out, 0)
            io.StringIO.truncate(self.out)
        return text

    def recv(self):
        while b"\n" not in self.buf:
            chunk = os.read(IN_FD, 1 << 20)
            if not chunk:
                os._exit(0)
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        m = loads(line)
        try:
            CODEC.apply_sync(m.get("s"))
            CODEC.apply_drops(m.get("d"))   # what the runner dropped (O5/N7), with its last contents in this block
            CODEC.check_hashed(m.get("hc"))
        except HashChanged:   # ExecutorGone, and not an error that candidate code waiting for a callback can catch
            os._exit(EXIT_HASH)
        except ProtocolError:
            os._exit(EXIT_VALUE)
        env = m.get("env")   # the variables the test changed since its last message: {"set": {...}, "del": [...]}
        if isinstance(env, dict):
            for k, v in [*(env.get("set") or {}).items(), *((k, None) for k in env.get("del") or ())]:
                try:
                    if v is None:
                        _os.environ.pop(str(k), None)
                    else:
                        _os.environ[str(k)] = str(v)
                except BaseException:   # no name or text for the system (a NUL), or the candidate put something else in
                    pass                # place of os.environ: its own view is gone
        return m

    def cb(self, op, h, args=list):
        if self.owner == _thread_id():   # a __hash__ or __str__ of the candidate's that runs while a message is made
            self.refused = "a function of the test's was called while an object was being sent"
            raise RuntimeError(self.refused)
        _deep(_HEADROOM)   # a candidate that recurses too deep gets its RecursionError here, before anything is sent
        below = self.take()
        self.open.append(_Open())
        try:
            return self._cb(op, h, args)
        finally:
            self.open.pop()
            self.go(below)

    def _whole(self, fn, *a):
        """fn(*a), a part of an exchange with the runner. Left half done, the next message would answer the wrong one, and an
        honest program was a security-failure (break test of the fixes for f7ac9e3): so without stack or memory it ends here."""
        try:
            return fn(*a)
        except (RecursionError, MemoryError):
            os._exit(1)

    def _cb(self, op, h, args):
        args = self._whole(args)
        self.seq += 1
        cid = self.seq
        self._whole(self.send, {"cb": cid, "op": op, "h": h, "a": args})   # a TupleCycle reaches the candidate's call
        while True:
            m = self._whole(self.recv)
            if "op" in m and "id" in m:
                try:
                    self.handle(m)
                except BaseException:
                    # its reply was not sent (shared data it cannot encode, the frame limit): the runner still waits
                    # for it, so any later message would answer the wrong request, a violation. End instead
                    # (ExecutorGone), as the top level does (break test of c32e045, F2: candidate code that caught
                    # this here and replied to its own request was graded security-failure, "unexpected message")
                    os._exit(1)
                continue
            if m.get("cbre") != cid:
                continue
            if "stop" in m:
                raise StopIteration
            if "err" in m:
                e = m["err"]
                cls = CODEC.dec(e.get("cls"))
                if not (isinstance(cls, type) and issubclass(cls, BaseException)):
                    cls = RuntimeError
                own = CODEC.dec(e["o"]) if "o" in e else None
                if issubclass(type(own), BaseException):
                    raise own
                own = cls("raised in the test code")
                if type(e.get("t")) is int:
                    _THROWN[id(own)] = (own, e["t"])
                raise own
            return CODEC.dec(m.get("ok"))

    def perform(self, op, obj, a):
        """What one request asks for: here the candidate's code runs."""
        if op == "import":
            import importlib
            res = importlib.import_module(a[0])
        elif op == "getattr":
            res = getattr(obj, a[0])
        elif op == "setattr":
            setattr(obj, a[0], a[1])
            res = None
        elif op == "delattr":
            delattr(obj, a[0])
            res = None
        elif op == "call":
            res = obj(*a[0], **a[1])
        elif op == "iter":
            res = iter(obj)
        elif op == "next":
            res = next(obj)
        elif op == "len":
            res = len(obj)
        elif op == "getitem":
            res = obj[a[0]]
        elif op == "setitem":
            obj[a[0]] = a[1]
            res = None
        elif op == "delitem":
            del obj[a[0]]
            res = None
        elif op == "contains":
            res = a[0] in obj
        elif op == "eq":      # candidate object against candidate object only (review 6 G-02)
            res = bool(obj == a[0]) if _is_candidate_object(a[0]) else False
        elif op == "snap":
            res = _snapshot(obj)
        elif op == "bool":
            res = bool(obj)
        elif op == "repr":
            res = repr(obj)
        elif op == "str":
            res = str(obj)
        elif op == "isinstance":
            res = isinstance(a[0], obj)
        elif op == "issubclass":
            res = issubclass(a[0], obj)
        elif op == "reversed":
            res = reversed(obj)
        elif op == "format":
            res = format(obj, a[0])
        elif op == "ne":
            res = bool(obj != a[0]) if _is_candidate_object(a[0]) else True
        elif op == "operator":
            os._exit(EXIT_OPERATOR)
        elif op == "cut":
            os._exit(EXIT_CHAIN)
        elif op == "unsupported":
            os._exit(EXIT_SUBCLASS)
        elif op == "nop":
            res = None
        elif op == "dir":
            res = [n for n in dir(obj) if isinstance(n, str)]
        else:
            raise ValueError("unknown op")
        return res

    def handle(self, m):
        rid = m["id"]
        op = m["op"]
        self.depth += 1
        top = _Open()
        self.open.append(top)
        saved = sys.stdout, sys.stderr
        wctx = wlist = None
        if self.depth == 1:
            sys.stdout = sys.stderr = self.out
            wctx = warnings.catch_warnings(record=True)
            wlist = wctx.__enter__()
            warnings.simplefilter("always")
        reply = None
        try:
            try:
                obj = None if m.get("h") is None else CODEC.own[m["h"]]
                if op == "call":
                    a = [CODEC.dec(m["a"][0]), {str(k): CODEC.dec(v) for k, v in m["a"][1]}]
                else:
                    a = [CODEC.dec(x) for x in m.get("a", [])]
                if op in NO_CODE:
                    try:
                        res = self.perform(op, obj, a)
                    except BaseException as exc:   # no memory, or no stack left
                        raise ProtocolError(_type_name(type(exc)))
                else:
                    self.go(top)
                    try:
                        res = self.perform(op, obj, a)
                    finally:
                        self.take(top)   # after every callback that another thread has open
                if self.depth == 1:
                    sys.stdout, sys.stderr = saved
                reply = {"re": rid, "ok": CODEC.enc_value(res, share=True)}   # a returned container is shared (O5)
            except StopIteration:
                reply = {"re": rid, "stop": True}
            except BaseException as exc:
                if issubclass(type(exc), ProtocolError):   # isinstance would read the exception's own __class__
                    # its class can be a candidate's own subclass (ours can be caught from a refused callback argument)
                    text = _guarded(lambda: _cut(str(exc), 4000), _type_name(type(exc)))
                    reply = {"re": rid, "rf": text}
                else:
                    link = _links(exc)
                    _register_shared(*_all_args(link))
                    reply = {"re": rid, "err": _err(link)}
        finally:
            if self.depth == 1:
                sys.stdout, sys.stderr = saved
                try:
                    wctx.__exit__(None, None, None)
                except BaseException:
                    pass
                if wlist and reply is not None:
                    reply["w"] = _warns(wlist)
            self.depth -= 1
        try:
            self.send(reply)
        except TupleCycle as exc:
            # the reply would carry a cycle through a tuple as two tuples: refused, as one inside a value is (N-02); sent
            # without the check, since shared data alone may hold the cycle
            err = {"re": rid, "rf": str(exc)}
            if "w" in reply:
                err["w"] = reply["w"]
            self.send(err, check=False)
        self.open.pop()


CHAN = Chan()
CHAN.send({"hello": 1})
for _name in {n.partition(".")[0] for n in os.listdir("/work")}:   # a file of the candidate's named like a module that only this
    for _m in [m for m in sys.modules if m.partition(".")[0] == _name and m not in LOADED]:   # program has loaded (json.py)
        del sys.modules[_m]
sys.path.insert(0, "/work")
while True:
    msg = CHAN.recv()
    if "op" in msg and "id" in msg:
        CHAN.handle(msg)
'''
# What counts as passed: the result class of both runs. Everything else is unittest's own (its loader, order, fixtures and
# runner): a loader and a loop of the grader's own, shared by both runs, were wrong in the same way in both, and nothing
# showed it (break test of 517e563, findings 2, 3 and 7)
TESTS = r'''
class Collector(unittest.TestResult):
    def __init__(self, stream=None, descriptions=None, verbosity=None, **later):
        super().__init__(stream, descriptions, verbosity)
        self.outcomes = {}

    def set(self, test, outcome):
        tid = test.id()
        prev = self.outcomes.get(tid)
        self.outcomes[tid] = outcome if prev in (None, "pass") else prev

    def addSuccess(self, test):
        self.set(test, "pass")

    def addFailure(self, test, err):
        self.set(test, "fail")

    def addError(self, test, err):
        self.set(test, "error:" + (type(err[1]).__name__ if err and err[1] is not None else "?"))

    def addSkip(self, test, reason):
        self.set(test, "skip")

    def addExpectedFailure(self, test, err):
        self.set(test, "fail")

    def addUnexpectedSuccess(self, test):
        self.set(test, "fail")

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.set(test, "fail" if issubclass(err[0], AssertionError) else "error:" + err[0].__name__)
'''
# The trusted runner: owns the hidden tests, the expected values, the result key and the verdict. It never
# imports or executes candidate code: every candidate module, object and call is a proxy over the pipe pair
# to the executor, and every comparison/assertion runs here on decoded data.
RUNNER = r'''
import sys
sys.path[:] = [p for p in sys.path if p not in ("", ".", "/work") and not p.startswith(("/work/", "/tmp"))]
import _io, builtins, ctypes, hashlib, hmac, importlib, importlib.abc, importlib.machinery, io, os, select, signal, struct
import threading, time, types, unittest, warnings
from unittest import mock

WARNING_NAMES = frozenset(n for n, v in vars(builtins).items() if isinstance(v, type) and issubclass(v, Warning))

exec(compile(CODEC_SRC, "<codec>", "exec"))
os, select, signal, struct, time = map(_kept, (os, select, signal, struct, time))
exec(compile(TESTS_SRC, "<tests>", "exec"))

_raw = b""
while True:
    _chunk = os.read(0, 1 << 20)
    if not _chunk:
        break
    _raw += _chunk
MSG = loads(_raw)
del _raw
os.close(0)
os.open("/dev/null", os.O_RDONLY)
OUT_FD = os.dup(1)
os.dup2(2, 1)
W_FD, R_FD = int(sys.argv[1]), int(sys.argv[2])
try:
    ctypes.CDLL(None).mallopt(-8, 2)   # as in the executor: a test can have threads too
except AttributeError:
    pass
MAC = hmac.new(bytes.fromhex(MSG.pop("key")), digestmod=hashlib.sha256)
NONCE = MSG["nonce"]
os.chdir("/work")
os.environ["PWD"] = "/work"   # the same environment as the executor (bwrap started this process in /)


_REFUSED = []   # why the grader itself stopped or refused something: with an entry, the run is no pass (_classify)


class GraderError(BaseException):
    """The grader's own, never the candidate's: its process is gone, or a value cannot be sent. Not an Exception, so that
    assertRaises(Exception) or `except ValueError` of a test does not take it for the error it waits for; and a test
    that catches it all the same does not pass the run (break test of e2c8a57, B2: a segfault passed)."""
    def __init__(self, why="the run went past its deadline"):
        super().__init__(why)
        if len(_REFUSED) < 20:
            _REFUSED.append(str(why)[:200])


class GraderRefusal(GraderError):
    """A value of the test's or the candidate's that the grader cannot send."""


class ExecutorGone(GraderError):
    """The candidate process ended (it exited, crashed, or was killed for a forbidden system call)."""


class ExecutorTimeout(GraderError):
    """The candidate process did not answer before the deadline."""


class ExecutorProtocol(GraderError):
    """The candidate process sent a message that breaks the protocol (a forgery attempt)."""


class RunnerTimeout(GraderError):
    pass


class CandidateExit(Exception):
    """SystemExit / KeyboardInterrupt / GeneratorExit raised by candidate code, as an ordinary error here."""


def _exc_copy(cls, args):
    """An instance of cls here, without the code of a class of the candidate's (which this process does not have)."""
    try:
        inst = type.__call__(cls, *args)
    except Exception:
        inst = cls.__new__(cls)
    inst.args = args
    return inst


class _Cut:
    """The last link of a chain of causes that was cut: it never looks like the end of one."""


def _cut_link(inst):
    """inst as an instance of a class of the same name whose cause and context cannot be read."""
    def past(self):
        CHAN.op("cut", None, [])
    t = type(inst)
    try:
        cut = type(t)(t.__name__, (_Cut, t), {"__module__": t.__module__, "__qualname__": t.__qualname__, "__cause__": property(past),
                                              "__context__": property(past)})
        out = _exc_copy(cut, inst.args)
        out.__dict__.update(inst.__dict__)
        return out
    except TypeError:   # a class that cannot be derived from
        raise ProtocolError("bad error class")


class _RemoteExcMeta(type):
    def __call__(cls, *a, **k):
        """The test makes an instance: the candidate's own class makes it, in the executor, and the test gets a copy that
        it can raise and that asks that object for everything else. Made here alone, no code of the candidate's ran, so
        a wrong __init__ or __str__ passed."""
        ref = cls.__dict__.get("_holdshort_ref")
        if ref is None:   # a class the test made from it: its instances cannot be made there
            if any(c.__dict__.get("_holdshort_code") for c in cls.__mro__):
                CHAN.op("unsupported", None, [])
            return type.__call__(cls, *a, **k)
        obj = ref(*a, **k)
        if not _is_ref(obj):   # a __new__ that gives something else
            return obj
        args = obj.args
        inst = _exc_copy(cls, args if type(args) is tuple else ())
        inst.__dict__["_holdshort_obj"] = obj
        return inst

    def __instancecheck__(cls, x):   # an exception that the candidate returned, or keeps, is an object like any other
        ref = cls.__dict__.get("_holdshort_ref")
        return type.__instancecheck__(cls, x) or (ref is not None and _is_ref(x) and isinstance(x, ref))

    def __getattr__(cls, n):
        if n.startswith("_"):
            raise AttributeError(n)
        ref = cls.__dict__.get("_holdshort_ref")
        if ref is None:
            raise AttributeError(n)
        return getattr(ref, n)


class _RemoteExcMixin:
    def __getattr__(self, n):
        if n.startswith("_"):
            raise AttributeError(n)
        obj = self.__dict__.get("_holdshort_obj")
        if obj is None:
            return getattr(type(self), n)
        return getattr(obj, n)

    def __str__(self):
        s, obj = self.__dict__.get("_holdshort_str"), self.__dict__.get("_holdshort_obj")
        return s if isinstance(s, str) else super().__str__() if obj is None else str(obj)

    def __repr__(self):
        obj = self.__dict__.get("_holdshort_obj")
        return super().__repr__() if obj is None else repr(obj)

    def __setattr__(self, n, v):
        obj = self.__dict__.get("_holdshort_obj")
        if obj is None or n == "args" or n[:2] == "__":
            super().__setattr__(n, v)
        if obj is not None and n[:2] != "__":
            setattr(obj, n, v)

    def __eq__(self, o):
        obj = self.__dict__.get("_holdshort_obj")
        if obj is None:
            return self is o
        return obj == (o.__dict__.get("_holdshort_obj", o) if isinstance(o, _RemoteExcMixin) else o)

    def __hash__(self):
        obj = self.__dict__.get("_holdshort_obj")
        return object.__hash__(self) if obj is None else hash(obj)


_ONE = threading.RLock()


def _alone(fn):
    """fn for one thread of the test's at a time: a request has its answer before another one is made. (The messages of two
    threads interleaved, and an honest candidate was a security-failure.)"""
    def one(*a, **k):
        with _ONE:
            return fn(*a, **k)
    one.__name__ = fn.__name__
    return one


def _by_unittest(attribute=True):
    """Whether what is asked of a candidate's object now is asked for by an assertion of unittest's. For an attribute, only a
    stand-in that passes it on is looked through: what the grader looks up for itself is its own."""
    f = sys._getframe(2)
    while f is not None and f.f_globals is globals() and (not attribute or f.f_code.co_name == "__getattr__"):
        f = f.f_back
    return f is not None and f.f_globals.get("__name__") == "unittest.case"


_SCALARS = (type(None), bool, int, float, complex, str, bytes, _dec.Decimal, _fr.Fraction,
            _dt.datetime, _dt.date, _dt.time, _dt.timedelta, range)


def _is_ref(x):
    return issubclass(type(x), RemoteRef)


def _snap_eq(n, b, nodes, active, depth=0):
    """Trusted comparison of a candidate snapshot node with a runner-owned value b (review 6 G-01): runs here, in a
    process that never executes candidate code. A malformed (forged) node is simply unequal."""
    if depth > 200 or type(n) is not list or not n or type(n[0]) is not str:
        return False
    tag = n[0]
    if _is_ref(b):          # a candidate object inside the expected value: candidate-vs-candidate
        if tag != "ref" or len(n) < 2 or type(n[1]) is not int:
            return False
        ref = CODEC.proxies.get(n[1]) or RemoteRef(n[1], "?", None)
        return ref == b
    if tag == "back":
        k = n[1] if len(n) == 2 else None
        if type(k) is not int or not 0 <= k < len(nodes):
            return False
        if (k, id(b)) in active:
            return True
        return _snap_eq(nodes[k], b, nodes, active, depth + 1)
    if tag == "s":
        return len(n) == 2 and type(n[1]) in _SCALARS and n[1] == b
    if tag == "ref":
        return False
    k = None
    for i, m in enumerate(nodes):
        if m is n:
            k = i
            break
    if k is None:
        return False
    pair = (k, id(b))
    if pair in active:
        return True
    active.add(pair)
    try:
        if tag == "seq" and len(n) == 3 and type(n[2]) is list:
            fam = {"tuple": tuple, "list": list, "deque": _co.deque}.get(n[1])
            if fam is None or not isinstance(b, fam):
                return False
            items = list(b)
            return len(items) == len(n[2]) and all(_snap_eq(x, y, nodes, active, depth + 1) for x, y in zip(n[2], items))
        if tag == "set" and len(n) == 2 and type(n[1]) is list:
            if not isinstance(b, (set, frozenset)):
                return False
            return _snap_match(n[1], list(b), lambda x, y: _snap_eq(x, y, nodes, active, depth + 1), lambda x: x)
        if tag == "map" and len(n) == 3 and type(n[2]) is list and all(type(p) is list and len(p) == 2 for p in n[2]):
            if not isinstance(b, dict):
                return False
            pairs = list(b.items())
            if n[1] is True and isinstance(b, _co.OrderedDict):
                return len(pairs) == len(n[2]) and all(
                    _snap_eq(x[0], y[0], nodes, active, depth + 1) and _snap_eq(x[1], y[1], nodes, active, depth + 1)
                    for x, y in zip(n[2], pairs))
            return _snap_match(n[2], pairs, lambda x, y: _snap_eq(x[0], y[0], nodes, active, depth + 1)
                               and _snap_eq(x[1], y[1], nodes, active, depth + 1), lambda x: x[0])
        return False
    finally:
        active.discard(pair)


def _snap_match(xs, ys, eq, key):
    """Order-free one-to-one match (each runner element used once, so a forged duplicate cannot stand in for a
    missing one); exact scalars of the snapshot use a hash index of the runner's own elements."""
    if len(xs) != len(ys):
        return False
    used = [False] * len(ys)
    index = {}
    for j, y in enumerate(ys):
        try:
            index.setdefault(key(y), []).append(j)
        except TypeError:
            pass
    for x in xs:
        kx = key(x)
        hit = None
        if type(kx) is list and len(kx) == 2 and kx[0] == "s" and type(kx[1]) in _SCALARS:
            try:
                cand = index.get(kx[1], ())
            except TypeError:
                cand = ()
            hit = next((j for j in cand if not used[j] and eq(x, ys[j])), None)
        if hit is None:
            hit = next((j for j in range(len(ys)) if not used[j] and eq(x, ys[j])), None)
        if hit is None:
            return False
        used[hit] = True
    return True


def _snap_nodes(root):
    """Containers of a snapshot in the executor's visiting order (the index a "back" node refers to)."""
    out = []
    def walk(n, d):
        if d > 200 or type(n) is not list or not n:
            return
        if n[0] in ("seq", "set", "map"):
            out.append(n)
            body = n[2] if n[0] in ("seq", "map") and len(n) == 3 else (n[1] if len(n) == 2 else [])
            if type(body) is not list:
                return
            for c in body:
                if n[0] == "map" and type(c) is list and len(c) == 2:
                    walk(c[0], d + 1)
                    walk(c[1], d + 1)
                elif n[0] != "map":
                    walk(c, d + 1)
    walk(root, 0)
    return out


def _candidate_equals(ref, other):
    """ref == other where ref is a candidate object and other is not: the trusted comparison of the candidate's
    snapshot with the runner's value; the runner's value never leaves this process."""
    snap = ref._op("snap")
    return _snap_eq(snap, other, _snap_nodes(snap), set())


def _enumerate_candidate_members(ref):
    """Items of a candidate object, for membership of a runner value (review 7). The operand is never sent.
    Builtin containers are handled by their snapshot; this path tries __iter__, then keys() (mapping protocol).
    None means the object cannot be enumerated and membership must be refused."""
    try:
        it = iter(ref)
    except TypeError:
        it = None
    if it is not None:
        return list(it)
    try:
        keys = ref.keys
    except AttributeError:
        return None
    try:
        return list(keys())
    except TypeError:
        return None


class RemoteRef:
    """An executor object. Equality against another candidate object is an "eq" request (the candidate's own
    __eq__, evaluated in the executor). Equality against a value owned by this runner (an expected value) is
    evaluated HERE (review 6 G-01 / G-02): the executor sends a plain-data snapshot of the candidate value (builtin
    slots only; other objects are opaque references that equal nothing in runner data) and the runner compares it
    with its own value, so no expected value is ever sent to the executor (including as the operand of `in`)
    and no candidate code takes part. Snapshots are untrusted: a forged node cannot match a value it does not name.
    Hashing uses the candidate's __hash__ value computed in the executor when the object was first sent (None:
    unhashable); the executor checks that it is still the same (ExecCodec.check_hashed). Only while a message is being
    decoded (no request possible) is equality handle identity."""
    __slots__ = ("_h", "_ty", "_hs", "_hc")

    def __init__(self, h, ty, hs=None, hc=False):
        object.__setattr__(self, "_h", h)
        object.__setattr__(self, "_ty", ty)
        object.__setattr__(self, "_hs", hs)
        object.__setattr__(self, "_hc", hc)

    def _op(self, op, *a):
        return CHAN.op(op, object.__getattribute__(self, "_h"), list(a))

    def __getattr__(self, n):
        if CODEC.quiet and n[:2] == "__":   # Python looks for a special method while a message is read
            raise AttributeError(n)
        if n[:2] != "__" and _by_unittest():
            # assertSetEqual calls first.difference(second): the object got the expected value from it, took it for its own
            # and passed, without knowing anything of the grader (hostile break test of f7ac9e3, A2)
            raise GraderRefusal(f"an assertion of unittest's uses .{n[:40]}() of a candidate's object")
        return self._op("getattr", n)

    @_alone
    def __setattr__(self, n, v):
        self._op("setattr", n, _enc(v))

    def __delattr__(self, n):
        self._op("delattr", n)

    def __format__(self, spec):
        r = self._op("format", spec)
        if type(r) is not str:
            raise TypeError("bad __format__ from candidate code")
        return r

    def __repr__(self):
        try:
            r = self._op("repr")
        except Exception:
            return "<candidate object>"
        return r if isinstance(r, str) else "<candidate object>"

    def __str__(self):
        r = self._op("str")
        if not isinstance(r, str):
            raise TypeError("bad __str__ from candidate code")
        return r

    def _same(self, o):
        return _is_ref(o) and object.__getattribute__(o, "_h") == object.__getattribute__(self, "_h")

    @_alone
    def __eq__(self, o):
        if CODEC.quiet:
            return self._same(o)
        if _is_ref(o):
            CODEC.comparing += 1
            try:
                return self._op("eq", _enc(o)) is True
            finally:
                CODEC.comparing -= 1
                if not CODEC.comparing:
                    CODEC.left_out.clear()
        CODEC.comparing += 1   # popitem() of an OrderedDict compares a plain key with an object, half done (F4)
        try:
            return _candidate_equals(self, o)
        finally:
            CODEC.comparing -= 1
            if not CODEC.comparing:
                CODEC.left_out.clear()

    @_alone
    def __ne__(self, o):
        if not _is_ref(o) or CODEC.quiet:
            return not self.__eq__(o)
        CODEC.comparing += 1
        try:
            return self._op("ne", _enc(o)) is not False
        finally:
            CODEC.comparing -= 1
            if not CODEC.comparing:
                CODEC.left_out.clear()

    def __hash__(self):
        hv = object.__getattribute__(self, "_hs")
        if not CODEC.quiet and object.__getattribute__(self, "_hc"):
            with _ONE:
                CODEC.hashed.add(object.__getattribute__(self, "_h"))
        if hv is None:
            raise TypeError(f"unhashable type: '{object.__getattribute__(self, '_ty')}'")
        return hv


class _Optional:
    """The special methods that a stand-in has when the class of its object has them (RunnerCodec.class_of)."""
    @_alone
    def __instancecheck__(self, o):   # self is a class of the candidate's; a value of the test's own is never sent
        return _is_candidates(o) and self._op("isinstance", _enc(o)) is True

    @_alone
    def __subclasscheck__(self, c):
        return _is_candidates(c) and self._op("issubclass", _enc(c)) is True

    @_alone
    def __call__(self, *a, **k):
        return CHAN.op("call", object.__getattribute__(self, "_h"),
                       [_enc(a), [[str(n), _enc(v)] for n, v in k.items()]])

    def __iter__(self):
        it = self._op("iter")
        if not isinstance(it, RemoteRef):
            raise TypeError("the candidate's __iter__ did not return an iterator")
        return it

    def __next__(self):
        return self._op("next")

    def __len__(self):
        n = self._op("len")
        if type(n) is not int or n < 0:
            raise TypeError("bad __len__ from candidate code")
        return n

    @_alone
    def __getitem__(self, k):
        return self._op("getitem", _enc(k))

    @_alone
    def __setitem__(self, k, v):
        self._op("setitem", _enc(k), _enc(v))

    @_alone
    def __delitem__(self, k):
        self._op("delitem", _enc(k))

    @_alone
    def __contains__(self, v):
        if _is_ref(v):
            r = self._op("contains", _enc(v))
            if type(r) is not bool:
                raise TypeError("bad __contains__ from candidate code")
            return r
        # runner-owned operand: never sent (review 7). A builtin container is compared through its snapshot;
        # any other candidate object is enumerated (__iter__, then keys()) and each element compared here.
        # A non-enumerable candidate object is a deterministic error, not a pass.
        snap = self._op("snap")
        if type(snap) is list and len(snap) == 2 and snap[0] == "s" and type(snap[1]) in (str, bytes):
            # review 8 P2-01: a str / bytes / bytearray (or subclass) value is normalized to its builtin value in
            # the snapshot; containment is the builtin operation here, never the candidate's __contains__
            return v in snap[1]
        if type(snap) is list and snap and snap[0] in ("seq", "set", "map"):
            nodes = _snap_nodes(snap)
            body = snap[2] if snap[0] in ("seq", "map") else snap[1]
            if type(body) is not list:
                return False
            elems = [p[0] for p in body if type(p) is list and len(p) == 2] if snap[0] == "map" else body
            return any(_snap_eq(e, v, nodes, set()) for e in elems)
        items = CHAN.watched(_enumerate_candidate_members, self)
        if items is None:
            raise GraderRefusal("membership of a runner value in a non-enumerable candidate object is refused")
        for item in items:
            if item is v or (_is_ref(item) and _candidate_equals(item, v)) or (
                    not _is_ref(item) and item == v):
                return True
        return False

    def __reversed__(self):
        return self._op("reversed")

    def __bool__(self):
        r = self._op("bool")
        if type(r) is not bool:
            raise TypeError("bad __bool__ from candidate code")
        return r


def _is_candidates(x):
    return _is_ref(x) or CODEC.proxy_handle(x) is not None or id(x) in CODEC.origins


def _ends(self, *a):
    """An operator, a with statement, a conversion or the like that the candidate's class defines: the grader cannot run
    it, and the run ends (EXIT_OPERATOR). Where the class does not define it Python's own TypeError comes."""
    CHAN.op("operator", None, [])


def _item(plain):
    def method(self, k, *v):
        return _ends(self) if type(k) is slice or (type(k) is tuple and any(type(i) is slice for i in k)) else plain(self, k, *v)
    return method


_METHODS = {n: _TYPE_DICT(_Optional).get(n, _ends) for n in _SPECIAL}
_METHODS.update({n: _item(_METHODS[n]) for n in ("__getitem__", "__setitem__", "__delitem__")})


class RemoteModule(types.ModuleType):
    def __getattr__(self, n):
        if n.startswith("__") and n.endswith("__"):
            raise AttributeError(n)
        ref = self.__dict__.get("_holdshort_ref")
        if ref is None:
            raise AttributeError(n)
        return getattr(ref, n)

    def __setattr__(self, n, v):
        if (n.startswith("__") and n.endswith("__")) or n.startswith("_holdshort"):
            return types.ModuleType.__setattr__(self, n, v)
        if isinstance(v, RemoteModule):
            return None  # the import system binding a submodule on its package
        setattr(self.__dict__["_holdshort_ref"], n, v)

    def __delattr__(self, n):
        if n.startswith("__") and n.endswith("__"):
            return types.ModuleType.__delattr__(self, n)
        delattr(self.__dict__["_holdshort_ref"], n)

    def __dir__(self):
        ref = self.__dict__.get("_holdshort_ref")
        names = ref._op("dir") if ref is not None else []
        return [n for n in names if isinstance(n, str)]


def _is_exc_class(c):
    return isinstance(c, type) and issubclass(c, BaseException)


def _enc(x):
    """CODEC.enc(x) for a value that the test hands over."""
    try:
        return CODEC.enc(x)
    except ProtocolError as exc:
        raise GraderRefusal("a value of the test's cannot be sent: " + str(exc)) from None


def _decoded(fn, v):
    """fn(v) for a decode of candidate data. GPT review of 324b5de: a RecursionError while decoding (a reply built to
    recurse where no depth check reaches) is a protocol violation, recorded once the decode's frames are gone; only
    the decode is covered, never candidate code or the exception a reply asks the runner to raise."""
    try:
        return fn(v)
    except RecursionError:
        raise ProtocolError("malformed message: RecursionError") from None


class RunnerCodec(Codec):
    def learn_kinds(self, kinds):
        """New classes of the candidate's. The description is only which entries of fixed tables the class has: every method
        is one of this process's own, so a forged one makes the candidate's own objects look different and nothing else."""
        if kinds is None:
            return
        if not isinstance(kinds, dict) or len(self.kinds) + len(kinds) > MAX_KINDS:
            raise ProtocolError("bad class descriptions")
        for k, what in kinds.items():
            if not (k == str(len(self.kinds) + 1) and type(what) is list and len(what) == 4
                    and all(type(w) is list and len(w) <= len(_METHODS) for w in what)
                    and all(type(n) is str and (n in _METHODS or n == "__hash__") for n in what[0] + what[1])
                    and "__hash__" not in what[0] and len(what[3]) <= MAX_CLASS_BASES
                    and all(type(i) is int and 0 <= i < len(t) for w, t in ((what[2], _ABCS), (what[3], _BASES)) for i in w)):
                raise ProtocolError("bad class description")
            self.kinds[int(k)] = (what, None)

    def class_of(self, kind, name):
        """The stand-in class of a class of the candidate's, a new subclass of RemoteRef for each: with the special methods it
        has, registered with the ABCs it belongs to beyond those that its methods decide. isinstance() with a builtin data
        type or exception reads __class__: a plain subclass of that type, of which there is no object."""
        what, cls = self.kinds[kind]
        if cls is None:
            have, none, abcs, base = what
            name = name.replace("\0", "?").encode("utf-8", "replace").decode() or "?"
            ns = {"__slots__": (), "__module__": "candidate", "__doc__": property(lambda self: self._op("getattr", "__doc__")),
                  **{n: _METHODS[n] for n in have}, **dict.fromkeys(none)}
            try:
                if base:   # types that no one class derives from: a TypeError
                    as_data = type(name, tuple(_BASES[i] for i in base), {"__module__": "candidate"})
                    ns["__class__"] = property(lambda self: as_data)
                cls = type(name, (RemoteRef,), ns)
                for i in abcs:
                    if not issubclass(cls, _ABCS[i]):
                        _ABCS[i].register(cls)
            except Exception:   # whatever Python has against it, the description is forged: never the runner's own failure
                raise ProtocolError("bad class description") from None
            self.kinds[kind] = what, cls
        return cls

    def make_proxy(self, tag, h, meta, d=0):
        if tag != "R":
            raise ProtocolError("unexpected reference")
        if h in self.proxies:
            p, hs = self.proxies[h], meta.get("hs")
            if _is_ref(p) and object.__getattribute__(p, "_hs") is None and type(hs) is int and hs.bit_length() <= 64:
                object.__setattr__(p, "_hs", hs)   # it was unhashable and no longer is; a known hash never changes
            return p
        x = meta.get("x")
        ty = meta.get("ty") if isinstance(meta.get("ty"), str) else "?"
        hs = meta.get("hs")
        if hs is not None and (type(hs) is not int or hs.bit_length() > 64):
            raise ProtocolError("bad hash value")
        kind = meta.get("kn")
        if kind is not None and (type(kind) is not int or kind not in self.kinds):
            raise ProtocolError("unknown class description")
        ref = (RemoteRef if kind is None else self.class_of(kind, ty[:80]))(h, ty[:80], hs, meta.get("hc") is True)
        if x is None:
            self.proxies[h] = ref
            return ref
        # the name builds no code, path or key: it is the class's __name__, and part of a test's "error:<name>" outcome
        # GPT review of 324b5de: "m" is text too (an honest executor sends str(__module__)[:80]); str() of a nested
        # list recursed (RecursionError instead of the violation)
        if not (isinstance(x, dict) and isinstance(x.get("n"), str) and 0 < len(x["n"]) <= MAX_CLASS_NAME
                and x["n"].isprintable() and isinstance(x.get("b"), list) and len(x["b"]) <= MAX_CLASS_BASES
                and isinstance(x.get("m", ""), str)):
            raise ProtocolError("bad exception class description")
        bases = []
        for b in x["b"]:
            c = self.dec(b, d + 1)   # break test of d1e29df, H1: a chain of bases counts toward MAX_DEPTH
            if not _is_exc_class(c):
                raise ProtocolError("exception class with a non-exception base")
            bases.append(CandidateExit if (c.__module__ == "builtins" and c.__name__ in BASE_ONLY) else c)
        bases = bases or [Exception]
        if not any(issubclass(b, _RemoteExcMixin) for b in bases):
            bases = [_RemoteExcMixin] + bases
        ns = {"__module__": "candidate." + x.get("m", "")[:80], "_holdshort_ref": ref, "_holdshort_code": x.get("c") is True}
        try:
            cls = _RemoteExcMeta(x["n"], tuple(bases), ns)
        except TypeError:
            cls = _RemoteExcMeta(x["n"], (_RemoteExcMixin, Exception), ns)
        self.proxies[h] = cls
        return cls

    def ref_meta(self, x, d=0):
        return {"nh": True} if type(x).__hash__ is None else {}   # the candidate's proxy is unhashable too

    def contents(self):
        """What every shared container holds now, by id. Nothing of the candidate's is asked."""
        out = {}
        self.quiet += 1
        try:
            for tid in list(self.tracked):
                x = self.tracked[tid]
                try:
                    out[tid] = [bytes(x)] if type(x) is bytearray else list(x) if not _sync_is_one_of(type(x), _SYNC_MAPS) else [
                        i for pair in _map_items(x) for i in pair]
                    if type(x) is set:
                        out[tid].sort(key=id)
                except ProtocolError:   # an OrderedDict that is half changed
                    pass
        finally:
            self.quiet -= 1
        return out

    def differs(self, before):
        now = self.contents()
        return any(tid in now and not (len(now[tid]) == len(old) and all(_sync_same(a, b) for a, b in zip(now[tid], old)))
                   for tid, old in before.items())

    def _is_proxy(self, x):
        # the test's own objects, handed back in a set: any __hash__ is theirs, and the candidate cannot make more
        h = self.own_id.get(id(x))
        return (h is not None and self.own.get(h) is x) or super()._is_proxy(x)

    def proxy_handle(self, x):
        if _is_ref(x):
            return ("R", object.__getattribute__(x, "_h"))
        if isinstance(x, RemoteModule):
            ref = x.__dict__.get("_holdshort_ref")
            return ("R", object.__getattribute__(ref, "_h")) if ref is not None else None
        if isinstance(x, type) and isinstance(x, _RemoteExcMeta) and "_holdshort_ref" in x.__dict__:
            return ("R", object.__getattribute__(x.__dict__["_holdshort_ref"], "_h"))
        if isinstance(x, _RemoteExcMixin) and isinstance(x.__dict__.get("_holdshort_obj"), RemoteRef):
            return ("R", object.__getattribute__(x.__dict__["_holdshort_obj"], "_h"))
        return None


CODEC = RunnerCodec("runner")
OPS = ("import", "getattr", "setattr", "delattr", "call", "iter", "next", "len", "getitem", "setitem", "delitem",
       "contains", "bool", "repr", "str", "dir", "eq", "snap")
CB_OPS = ("call", "iter", "next", "getattr", "len", "bool")
# What the honest executor can answer to each request; anything else is a violation. {"stop": true} in answer to "snap" ended a
# map() inside all(), which passed (hostile break test of f7ac9e3, A4). Where the candidate's code runs it can raise anything,
# StopIteration too, as in plain Python. "rf" is never a pass
_ANY = ("ok", "err", "stop", "rf")
ANSWERS = {"snap": ("ok", "rf"), "nop": ("ok", "rf"), "operator": (), "cut": (), "unsupported": ()}
RESULTS = {**dict.fromkeys(("eq", "ne", "bool", "contains", "isinstance", "issubclass"), bool), "len": int, "snap": list, "dir": list,
           **dict.fromkeys(("setattr", "delattr", "setitem", "delitem", "nop"), type(None))}
NO_CODE = ("snap", "nop")   # they run no code of the candidate's: no callback can come before the answer
# the mock's own interface: with it the candidate could change what the test asserts later (the same break test, A3)
MOCK_NAMES = frozenset(n for c in (mock.MagicMock, mock.AsyncMock) for n in dir(c()) if n[0] != "_")


def _builtin_base(exc):
    for c in type(exc).__mro__:
        if c.__module__ == "builtins" and c.__name__ in EXC_NAMES and getattr(builtins, c.__name__) is c:
            return "RuntimeError" if c.__name__ in BASE_ONLY else c.__name__
    return "RuntimeError"


# unittest's own objects: with the runner's loader a candidate ran its own file in this process (review of 2026-12-24, A1)
_MACHINERY = (unittest.TestLoader, unittest.TestSuite, unittest.TestResult, unittest.TextTestRunner, unittest.TestProgram)


def _of_unittest(obj, op, n=None):
    """What of unittest's own the candidate asks for with this callback, or None. A test may hand over itself, for what it
    defines, and its assert methods; not what unittest runs it with (run, addCleanup, addTypeEqualityFunc, ...)."""
    fn = obj if type(obj) is types.MethodType else None
    owner = obj if fn is None else fn.__self__
    t = owner if fn is not None and isinstance(owner, type) else type(owner)
    if issubclass(t, _MACHINERY):
        return t.__name__
    if not issubclass(t, unittest.TestCase):
        return None
    if fn is not None:
        n, home = fn.__func__.__name__, fn.__func__.__module__
        if op != "call":
            return None
    else:
        n = "__call__" if op == "call" else n
        if op not in ("call", "getattr") or n in vars(obj):
            return None
        home = next((c.__module__ for c in _TYPE_MRO(t) if n in _TYPE_DICT(c)), "")
    ours = type(home) is str and home.partition(".")[0] == "unittest"
    return "TestCase." + n if ours and not n.startswith("assert") and n != "fail" else None


def _attr_ok(obj):
    bad = (types.FunctionType, types.MethodType, types.ModuleType, type, types.BuiltinFunctionType, types.CodeType,
           types.FrameType, types.GeneratorType)
    return not isinstance(obj, bad) and type(obj).__module__ not in ("builtins",)


# Break test of d1e29df, H1: stack a candidate request must find free before it is sent (see Channel.op). Measured:
# parsing and decoding the deepest legal reply (MAX_DEPTH nested lists) takes up to 326 frames on Python 3.10 and 261
# on 3.12 / 3.13; a callback, a violation and its record take under 20 more.
_HEADROOM = 400


def _deep(n):
    return n if n <= 0 else _deep(n - 1)


def _json_data(v, within=()):
    """v in the types that JSON writes, read as the builtin type it is or derives from: no method of the test's runs.
    within: the containers it is in."""
    t = type(v)
    if v is None or t is bool:
        return v
    if issubclass(t, str):
        return _cut(v, None)
    if issubclass(t, int):
        return int.__index__(v)
    if issubclass(t, float):
        return float.__pos__(v)
    if len(within) < MAX_DEPTH and not any(v is x for x in within):
        within += (v,)
        for base in (list, tuple):
            if issubclass(t, base):
                return [_json_data(i, within) for i in base.__iter__(v)]
        if issubclass(t, dict):
            return {_json_data(k, within): _json_data(i, within) for k, i in dict.items(v)}
    raise TypeError("no JSON")


def _environment(was):
    """os.environ as the candidate is to see it. A test can put any mapping in its place, and a number in it ({'PORT': 8080})
    arrives as its text in JSON's types ('8080', 'True', "[1, 'a']"). What JSON does not hold (an object, bytes, nan) is left
    out, that entry alone; so is a None under a name that was not there: get() answers None for it. was: what was sent last."""
    out = {}
    for k, v in dict(_os.environ).items():
        if type(k) is not str or type(v) is not str:
            try:
                (k, v), = _DECODER.decode(_ENCODER.encode({_json_data(k): _json_data(v)})).items()
            except (TypeError, ValueError, RecursionError):
                continue
            if v is None and k not in was:
                continue
            v = str(v)
        out[k] = v
    return out


class Channel:
    def __init__(self, wfd, rfd, deadline_s):
        self.w, self.r = wfd, rfd
        self.buf = b""
        self.seq = 0
        self.deadline = time.monotonic() + deadline_s
        self.gone = self.timed_out = False
        self.started = False
        self.touched = False   # an "interaction" progress record was written in this segment (see op)
        self.violations = []
        self.warned = {}   # file name -> the registry of the warnings re-issued for it
        self.sent = None   # the last exception that a request ended with (see _op)
        self.thrown = {}   # handle -> an exception that the test raised in a callback (see error)
        # review 4 F-02: this process's os.environ belongs to the tests. The executor receives only the changes a
        # test makes (a delta); the candidate's own environment comes back into cand_env, a mirror that hidden
        # tests read with holdshort_grade.candidate_environ(), and never into os.environ.
        self.env_sent = dict(_os.environ)
        self.cand_env = dict(_os.environ)

    def violation(self, why):
        why = str(why)[:200]

        def go():
            self.violations.append(why)
            # break test F3 of PR #188 (PROTOCOL-66 v9): the host learns of the violation at once, so a runner that
            # is stalled afterwards (no final record) is still a security-failure, never a model-failure
            _progress("violation", why=why)
        _held(go)   # break test of b4ac1f2, B1: the entry and its record, or neither
        raise ExecutorProtocol(why)

    def check(self):
        if self.violations:
            raise ExecutorProtocol("an earlier protocol violation ended the candidate process")
        if self.timed_out:
            raise ExecutorTimeout("the candidate did not answer before the deadline")
        if self.gone:
            raise ExecutorGone("the candidate process has ended")

    def whole(self, fn, *a):
        """fn(*a), an exchange with the candidate's process: from a request until its answer is read. An error that comes out of
        the middle of it (no memory, a signal handler of the test's that raises) ends the channel, and is noted: the candidate was
        not asked or not heard, so what the test sees from then on is not what plain Python would show it. Not every such error
        comes out: a ValueError that a handler raises while the answer is decoded is taken for a malformed message, a violation. A wrong answer passed the split
        run that way, and an answer that was left unread made an honest candidate a security-failure (review of 7fdce13b)."""
        try:
            return fn(*a)
        except GraderError:   # a violation, the deadline, a candidate that has ended: each has its own outcome
            raise
        except BaseException as exc:
            self.gone = True
            raise GraderRefusal("an exchange with the candidate's process was cut off: " + type(exc).__name__) from None

    def send(self, obj, first=None):
        """Write one message. `first`: the operation name when this is the first candidate request of a segment
        (see op): its "interaction" progress record is written as soon as the first bytes of the request are on the
        candidate's pipe (break test of b4ac1f2, B6: a request that missed the deadline, or met a closed pipe, was
        never sent and writes none)."""
        self.check()
        try:
            obj["s"] = CODEC.sync_state()
        except ProtocolError as exc:
            raise GraderRefusal("shared data of the test's cannot be sent: " + str(exc)) from None
        drops = CODEC.take_drops()   # pruned once the block was made: the executor applies it, then forgets them (O5/N7)
        if drops:
            obj["d"] = drops
        if CODEC.hashed:
            obj["hc"], CODEC.hashed = sorted(CODEC.hashed), set()
        cur = _environment(self.env_sent)
        if cur != self.env_sent:
            obj["env"] = {"set": {k: v for k, v in cur.items() if self.env_sent.get(k) != v},
                          "del": sorted(k for k in self.env_sent if k not in cur)}
            self.env_sent = cur
        data = (dumps(obj) + "\n").encode()
        while data:
            left = self.deadline - time.monotonic()
            if left <= 0:
                self.timed_out = True
                raise ExecutorTimeout("the candidate did not read its input before the deadline")
            _, w, _ = select.select([], [self.w], [], min(left, 1.0))
            if not w:
                continue
            try:
                n = os.write(self.w, data[:65536])
            except (BrokenPipeError, OSError):
                self.gone = True
                raise ExecutorGone("the candidate process has ended")
            data = data[n:]
            if first is not None and n > 0:
                self.touched = True
                _progress("interaction", op=first)
                first = None

    def recv(self):
        while b"\n" not in self.buf:
            left = self.deadline - time.monotonic()
            if left <= 0:
                self.timed_out = True
                raise ExecutorTimeout("the candidate did not answer before the deadline")
            r, _, _ = select.select([self.r], [], [], min(left, 1.0))
            if not r:
                continue
            chunk = os.read(self.r, 1 << 20)
            if not chunk:
                self.gone = True
                raise ExecutorGone("the candidate process has ended")
            self.buf += chunk
            if len(self.buf) > MAX_MSG + 2 and b"\n" not in self.buf:
                self.violation("oversized message")
        line, _, self.buf = self.buf.partition(b"\n")
        try:
            m = loads(line)
            if not isinstance(m, dict) or not set(m) <= {"re", "ok", "err", "stop", "cb", "op", "h", "a", "hello", "s",
                                                           "env", "out", "cbre", "w", "kd", "rf", "no"}:
                raise ProtocolError("unexpected message shape")
            if "no" in m:   # something the candidate asked for was refused there
                GraderRefusal("the candidate's process: " + str(m["no"])[:150])
            CODEC.learn_kinds(m.get("kd"))
            CODEC.apply_sync(m.get("s"))
            env = m.get("env")
            if env is not None:
                if not (isinstance(env, dict) and len(env) <= MAX_ENV and all(isinstance(k, str) and isinstance(v, str)
                                                                          and "\0" not in k + v and "=" not in k and k
                                                                          for k, v in env.items())):
                    raise ProtocolError("bad environment block")
                self.cand_env = dict(env)
        except ProtocolError as exc:
            self.violation(exc)
        return m

    def hello(self):
        m = self.recv()
        if m.get("hello") != 1:
            self.violation("no hello")
        self.started = True

    # what the test itself asks for by name: a call, iter(), next(), len(), an item or an attribute. A change to one of its containers
    # that comes with the answer is Python's own behaviour. Every other request can come from inside Python
    ASKED = frozenset(("call", "next", "len", "getattr", "getitem", "iter", "setattr", "delattr", "setitem", "delitem",
                       "import", "nop"))

    def op(self, op, h, args):
        """One request to the candidate, and its answer. A request that Python makes for the test, in the middle of its own
        loop over a container (dict == dict asks for the value of an object in it), must not change what is looped over:
        a candidate that emptied the dict with its answer was found equal to the expected one (hostile break test of
        517e563, A1). Such a change, whichever message brings it until the answer is here, or a function of the test's that
        is called back, is noted, so the run is no pass."""
        with _ONE:
            # assertCountEqual(got, data) makes a list of one after the other: a candidate whose __iter__ emptied data passed
            named = op in self.ASKED and not (op in ("iter", "next", "len", "getitem") and _by_unittest(False))
            return self._op(op, h, args) if named else self.watched(self._op, op, h, args)

    @_alone
    def watched(self, fn, *a):
        CODEC.guarded += 1
        try:
            return fn(*a)
        finally:
            CODEC.guarded -= 1
            if CODEC.disturbed:
                CODEC.disturbed = False
                GraderRefusal("a container of the test's was changed while Python was comparing or reading it")

    def _op(self, op, h, args):
        try:
            return self._request(op, h, args)
        except GraderError:
            raise
        except BaseException as exc:
            self.sent = exc   # it comes from what the executor sent: never the runner's own failure (main)
            raise

    def _request(self, op, h, args):
        # break test of d1e29df, H1: a candidate that nests callbacks through runner callables brings the runner
        # near its recursion limit; a RecursionError inside a protocol violation or a progress record then lost the
        # violation or left the records inconsistent (invalid-run), and one after the request was sent left its
        # reply unread. So a request is made only with _HEADROOM frames free, for the request, its reply, a callback
        # and a violation with its record; otherwise RecursionError here, before anything is sent.
        try:
            _deep(_HEADROOM)
        except RecursionError:
            raise RecursionError("maximum recursion depth exceeded (too little stack left for a candidate "
                                 "request)") from None
        self.check()
        self.seq += 1
        rid = self.seq
        # GPT review of ceabc8c (PROTOCOL-66 v9): the first request of each segment (hidden-module loading, each test
        # class, each test) writes an "interaction" record before the runner reads any reply, so a runner that stalls
        # after it is attributed to the candidate data in play; the hello handshake never writes one. send() writes
        # it once the request's first bytes are on the pipe (break test of b4ac1f2, B6).
        m = self.whole(self._answer, op, rid, {"op": op, "id": rid, "h": h, "a": args})
        out = m.get("out")
        if isinstance(out, str):
            sys.stdout.write(out)
        self.reissue_warnings(m.get("w"))
        if "stop" in m:
            raise StopIteration
        if "rf" in m:   # what the candidate returned or raised cannot be sent
            raise GraderRefusal("a value of the candidate's cannot be sent: " + str(m["rf"])[:150])
        try:
            if "err" in m:
                self.raise_err(m["err"])
            res = _decoded(CODEC.dec_value, m["ok"])
            if op in RESULTS and type(res) is not RESULTS[op] or op == "len" and res < 0:
                raise ProtocolError(f"not an answer to {op}")
            return res
        except ProtocolError as exc:
            self.violation(exc)

    def _answer(self, op, rid, request):
        self.send(request, first=None if self.touched else op)
        while True:
            m = self.recv()
            if "cb" in m:
                if op in NO_CODE:
                    self.violation("a callback while no code of the candidate's runs")
                self.callback(m)
                continue
            if m.get("re") != rid:
                self.violation("unexpected message")
            kinds = [k for k in _ANY if k in m]
            if len(kinds) != 1 or kinds[0] not in ANSWERS.get(op, _ANY) or m.get("stop", True) is not True:
                self.violation(f"not an answer to {op}")
            return m

    def reissue_warnings(self, ws):
        """Warnings raised by candidate code during a request, re-issued here so a test's
        warnings.catch_warnings / assertWarns sees them (category: builtin warning classes only)."""
        if ws is None:
            return
        if not (isinstance(ws, list) and len(ws) <= 200 and all(
                isinstance(w, list) and len(w) == 4 and isinstance(w[0], str) and isinstance(w[1], str)
                and isinstance(w[2], str) and type(w[3]) is int for w in ws)):
            self.violation("bad warnings block")
        for name, msg, filename, lineno in ws:
            cat = getattr(builtins, name, None) if name in WARNING_NAMES else None
            if cat is None:
                self.violation("bad warning category")
            warnings.warn_explicit(msg, cat, filename, lineno, registry=self.warned.setdefault(filename, {}))   # once for each place, as
            # Python's "default" filter wants it

    def raise_err(self, e):
        inst = self.error(e)
        chain = inst.__context__
        try:
            raise inst
        except BaseException:
            # Python has just made the exception that the test is handling its context. That one comes after the chain the
            # exception has from the candidate
            if chain is not None:
                handled, last, seen = inst.__context__, chain, {id(inst)}
                while not isinstance(last, _Cut) and last.__context__ is not None and id(last) not in seen:
                    seen.add(id(last))
                    last = last.__context__
                if handled is not chain and handled is not last and not isinstance(last, _Cut) and last.__context__ is None:
                    last.__context__ = handled
                inst.__context__ = chain
            raise

    def error(self, e, depth=0):
        """The exception that an error reply describes, with its cause and context."""
        if not isinstance(e, dict) or depth > 3:
            raise ProtocolError("bad error")
        if "t" in e:   # one the test itself raised in a callback: that very object
            if type(e["t"]) is not int or e["t"] not in self.thrown:
                raise ProtocolError("bad error handle")
            return self.thrown[e["t"]]
        cls = _decoded(CODEC.dec, e.get("cls"))
        if not _is_exc_class(cls):
            raise ProtocolError("bad error class")
        if cls.__module__ == "builtins" and cls.__name__ in BASE_ONLY:
            cls = CandidateExit
        s = e.get("s") if isinstance(e.get("s"), str) else cls.__name__
        args = _decoded(CODEC.dec_value, e["a"]) if e.get("a") is not None else (s,)
        if type(args) is not tuple:
            raise ProtocolError("bad error arguments")
        inst = _exc_copy(cls, args)
        if isinstance(inst, _RemoteExcMixin):
            inst.__dict__["_holdshort_str"] = s
            if e.get("o") is not None:
                o = _decoded(CODEC.dec, e["o"])
                if _is_ref(o):
                    inst.__dict__["_holdshort_obj"] = o
        links = e.get("ch")
        if links is not None:
            if not (isinstance(links, list) and len(links) == 3 and type(links[2]) is bool):
                raise ProtocolError("bad error chain")
            if "cut" in (type(x) is str and x for x in links[:2]):
                inst = _cut_link(inst)
                inst.__suppress_context__ = links[2]
                return inst
            cause = None if links[0] is None else self.error(links[0], depth + 1)
            context = cause if type(links[1]) is str and links[1] == "cause" else None if links[1] is None else self.error(links[1], depth + 1)
            inst.__cause__, inst.__context__, inst.__suppress_context__ = cause, context, links[2]
        return inst

    def callback(self, m):
        cid, op, h, a = m.get("cb"), m.get("op"), m.get("h"), m.get("a")
        if type(cid) is not int or op not in CB_OPS or type(h) is not int or h not in CODEC.own or not isinstance(a, list):
            self.violation("bad callback request")
        obj = CODEC.own[h]
        decoded, before = False, CODEC.contents() if CODEC.guarded else {}
        try:
            if op == "call":
                if len(a) != 2 or not isinstance(a[1], list):
                    raise ProtocolError("bad call")
                pos = _decoded(CODEC.dec_value, a[0])
                if type(pos) is not tuple:
                    raise ProtocolError("bad call arguments")
                kw = {}
                for pair in a[1]:
                    if not (isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str)):
                        raise ProtocolError("bad keyword argument")
                    kw[pair[0]] = _decoded(CODEC.dec_value, pair[1])
            # what follows is the test's own code and data: a ProtocolError there (a result too large to send, say) is an
            # error in the candidate's call, not a violation
            decoded = True
            n = a[0] if op == "getattr" and a and isinstance(a[0], str) else None
            own = None if op == "getattr" and n is None else _of_unittest(obj, op, n)
            if own:
                raise GraderRefusal(f"the candidate used {own[:80]}, which is unittest's own")
            if op == "call":
                res = obj(*pos, **kw)
            elif op == "iter":
                res = iter(obj)
            elif op == "next":
                res = next(obj)
            elif op == "getattr":
                n = a[0] if a else None
                if not isinstance(n, str) or n.startswith("_") or not _attr_ok(obj):
                    raise AttributeError(n[:40] if isinstance(n, str) else "?")   # GPT review of 324b5de: no str()
                if n in MOCK_NAMES and issubclass(type(obj), mock.NonCallableMock):
                    raise GraderRefusal(f"the candidate used .{n} of a mock of the test's")
                res = getattr(obj, n)
            elif op == "bool":
                res = bool(obj)
            else:
                res = len(obj)
            reply = {"cbre": cid, "ok": CODEC.enc(res)}
        except StopIteration:
            reply = {"cbre": cid, "stop": True}
        except (ExecutorGone, ExecutorTimeout, ExecutorProtocol, RunnerTimeout):
            raise
        except BaseException as exc:
            if isinstance(exc, ProtocolError) and not decoded:
                self.violation(exc)
            if isinstance(exc, ProtocolError):   # the test's result cannot be sent: the candidate sees an error, and it is noted
                GraderRefusal("a callback's result cannot be sent: " + str(exc))
            # only the builtin exception type goes back: never the message (it may quote an expected value)
            reply = {"cbre": cid, "err": {"cls": {"~": "X", "n": _builtin_base(exc)}}}
            obj = exc.__dict__.get("_holdshort_obj") if isinstance(exc, _RemoteExcMixin) else None
            if obj is not None:   # an exception of the candidate's own: that very object, which it has already
                reply["err"]["o"] = CODEC.enc(obj)
            elif isinstance(exc, Exception) and not isinstance(exc, ProtocolError):
                # the test's: when it comes back out, it is this one again. (Not the codec's own, for a result it cannot
                # send: raised here that would be a violation)
                reply["err"]["t"] = CODEC.export(exc)
                self.thrown[reply["err"]["t"]] = exc
        if before and CODEC.differs(before):
            CODEC.disturbed = True
        self.send(reply)


CHAN = Channel(W_FD, R_FD, float(MSG["deadline"]))


def _stdlib_names():
    return set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)


def _installed(name):
    # break test of PR #188: a candidate file named like an installed third-party package (pytest.py, numpy.py)
    # would otherwise replace the package a hidden test imports (pytest.fail -> a no-op: a wrong answer passes).
    # This process's sys.path holds no /work or /tmp entry, so whatever it finds is installed, not candidate code.
    try:
        return importlib.machinery.PathFinder.find_spec(name) is not None
    except (ImportError, ValueError):
        return True


TOPS = frozenset(t for t in MSG["tops"] if isinstance(t, str) and t.isidentifier() and t not in _stdlib_names()
                 and t not in sys.modules and t != "holdshort_grade" and not _installed(t)
                 and t not in {t[0][:-3] for t in MSG["tests"]})   # a hidden test wins over a candidate's file of its name


class _Loader(importlib.abc.Loader):
    def create_module(self, spec):
        return RemoteModule(spec.name)

    def exec_module(self, module):
        ref = CHAN.op("import", None, [module.__name__])
        if not _is_ref(ref):
            raise GraderRefusal("the candidate import did not return a module")
        module.__dict__["_holdshort_ref"] = ref


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] not in TOPS:
            return None
        return importlib.machinery.ModuleSpec(name, _Loader(), is_package=True)


_orig_get_original = mock._patch.get_original


def _get_original(self):
    target = self.getter()
    if isinstance(target, (RemoteModule, RemoteRef)):
        try:
            return getattr(target, self.attribute), True
        except AttributeError:
            if not self.create:
                raise AttributeError(f"{target!r} does not have the attribute {self.attribute!r}")
            return mock.DEFAULT, False
    return _orig_get_original(self)


mock._patch.get_original = _get_original


class _FsWatch:
    """Trusted file-system observation (inotify, from this process) of /work and /tmp while the block runs."""
    MASK = 0x2 | 0x4 | 0x8 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800
    NAMES = ((0x2, "modify"), (0x4, "attrib"), (0x8, "close-write"), (0x40, "moved-from"), (0x80, "moved-to"),
             (0x100, "create"), (0x200, "delete"), (0x400, "delete-self"), (0x800, "move-self"), (0x4000, "overflow"))

    def __init__(self, roots):
        self.roots = roots
        self.events = []

    def __enter__(self):
        libc = ctypes.CDLL(None, use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")
        self.wd = {}
        for root in self.roots:
            for d, _dirs, _files in os.walk(root):
                wd = libc.inotify_add_watch(self.fd, d.encode(), self.MASK)
                if wd < 0:
                    raise OSError(ctypes.get_errno(), "inotify_add_watch " + d)
                self.wd[wd] = d
        return self

    def __exit__(self, *exc):
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            i = 0
            while i + 16 <= len(data):
                wd, mask, _cookie, ln = struct.unpack_from("iIII", data, i)
                name = data[i + 16:i + 16 + ln].split(b"\0", 1)[0].decode("utf-8", "replace")
                i += 16 + ln
                if mask & 0x8000:
                    continue
                path = os.path.join(self.wd.get(wd, "?"), name) if name else self.wd.get(wd, "?")
                self.events.extend((k, path) for bit, k in self.NAMES if mask & bit)
        os.close(self.fd)
        return False


def watch_fs(roots=("/work", "/tmp")):
    return _FsWatch(tuple(roots))


def candidate_environ():
    """A copy of the candidate process's environment as last reported (review 4 F-02: read-only mirror; the
    candidate never changes this process's os.environ)."""
    return dict(CHAN.cand_env)


_hg = types.ModuleType("holdshort_grade")
_hg.watch_fs = watch_fs
_hg.candidate_environ = candidate_environ
_hg.__doc__ = "Trusted grading helpers available to hidden tests (they run in the trusted runner)."
sys.modules["holdshort_grade"] = _hg


_HOLDING = [False]


def _held(fn):
    """Run fn() with the runner's alarm (SIGALRM) held; an alarm that comes due meanwhile is delivered once fn has
    returned. Break test of b4ac1f2: B1, an alarm between a progress record's seq number (or a violation's entry)
    and the record's write left a gap, so the grade became invalid-run; B2, CPython runs a pending alarm handler
    when pthread_sigmask returns, after the mask has changed, so its RunnerTimeout came out of the block call and
    left SIGALRM blocked for the rest of the run. That RunnerTimeout is kept and raised after fn instead. Break test
    of d1e29df, N1: signal.pthread_sigmask is a Python function wrapping the C call, so the handler can also run as
    that function starts, before the mask has changed; the block is then asked for again, and fn never runs with
    the alarm unblocked. Nested calls run inside the outer hold."""
    if _HOLDING[0]:
        return fn()
    _HOLDING[0] = True
    late = None
    try:
        while True:
            try:
                signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGALRM,))
                break
            except RunnerTimeout as exc:
                late = exc   # the mask may or may not have changed: blocking again is harmless
        result = fn()
    finally:
        _HOLDING[0] = False
        signal.pthread_sigmask(signal.SIG_UNBLOCK, (signal.SIGALRM,))   # a held alarm is delivered here
    if late is not None:
        raise late
    return result


def _record(kind, body):
    payload = dumps({"kind": kind, "nonce": NONCE, **body})
    m = MAC.copy()
    m.update(payload.encode())
    data = ("\n@@HOLDSHORT-GRADE@@" + payload + "|" + m.hexdigest() + "\n").encode()

    def write():
        nonlocal data
        while data:
            data = data[os.write(OUT_FD, data):]
    # the alarm is held while a record is written, so a record is never cut in half (a cut record fails its MAC)
    _held(write)


def _emit(body):
    _record("final", {**body, "progress_seq": _PROGRESS_SEQ[0]})   # the host checks it saw every progress record


_PROGRESS_SEQ = [0]


WRITABLE = ("/work", "/tmp", "/dev/shm")   # where the candidate can write


def _candidates_file(path):
    """Whether path is in a place the candidate can write, as it is spelled or where its links lead."""
    try:
        p = os.fsdecode(os.fspath(path))
        spelled = ("/" + os.path.normpath(q).lstrip("/") for q in (os.path.join("/work", p), os.path.realpath(p)))
    except (TypeError, ValueError):
        return False
    return any(q == d or q.startswith(d + "/") for q in spelled for d in WRITABLE)


def _refuse_code(path):
    raise GraderRefusal("a file that the candidate can write was to run in the grader's own process: " + repr(path)[:80])


_real_open_code = _io.open_code


def _open_code(path):
    """io.open_code for this process: import, runpy, zipimport and unittest's discover() read the code of a file with it."""
    if _candidates_file(path):
        _refuse_code(path)
    return _real_open_code(path)


io.open_code = _io.open_code = _open_code


def _audit_code(event, args):
    """What _open_code does not see: code that was compiled under such a file's name, and shared libraries."""
    if event == "exec":
        name = getattr(args[0], "co_filename", "")
        if name[:1] == "<":   # ours, a hidden test, or made by the standard library
            return
    else:
        name = args[1] if event == "import" and len(args) > 1 else args[0] if event == "ctypes.dlopen" and args else None
    if name and _candidates_file(name):
        _refuse_code(name)


def _audit(event, args):
    """Break test of d1e29df, H6: the "interaction" record (op "open") for a segment whose runner-side code opens a
    file under /work for reading. /work holds the reply's files from the start (a reply may rewrite starting files),
    so their content is candidate data, and Python or C work on it that runs the runner past its alarm is the
    model's, as after a request; before, such a stall ahead of the first request was invalid-run, which a reply
    could cause. Not /tmp: it starts empty and the candidate writes it only after a request. A file opened
    write-only, created new (O_CREAT with O_EXCL) or truncated holds no candidate content when it is opened."""
    if event in ("exec", "import", "ctypes.dlopen"):
        return _audit_code(event, args)
    if event != "open" or CHAN.touched or len(args) < 3 or type(args[2]) is not int:
        return
    flags = args[2]
    if (flags & os.O_ACCMODE == os.O_WRONLY or flags & os.O_TRUNC or flags & os.O_EXCL and flags & os.O_CREAT
            or flags & getattr(os, "O_DIRECTORY", 0)):
        return
    try:
        path = os.path.normpath(os.path.join(os.getcwd(), os.fsdecode(os.fspath(args[0]))))
    except (TypeError, ValueError, OSError):
        return   # a file descriptor (its os.open was audited), or a path that names no file
    path = "/" + path.lstrip("/")
    if path == "/work" or path.startswith("/work/"):
        CHAN.touched = True
        _progress("interaction", op="open")


def _progress(event, **body):
    """Break test F3 of PR #188 (PROTOCOL-66 v9): an authenticated progress record (same key and nonce as the final
    record, seq 1, 2, 3, ...). Hidden tests can do C work on candidate data (assertCountEqual / set() / sorted() on
    values crafted to collide) that the alarm cannot interrupt; when the host then kills the runner, an "interaction"
    record (a candidate request was sent) makes it a model-failure, a "violation" record a security-failure.
    "class" / "start" / "end" records only report which test was running and which had finished. The seq number is
    taken and the record written under one hold of the alarm (break test of b4ac1f2, B1)."""
    def go():
        _PROGRESS_SEQ[0] += 1
        if event in ("class", "start", "end"):
            # a new segment: its first candidate request (or /work read) writes its own interaction record
            CHAN.touched = False
        _record("progress", {"seq": _PROGRESS_SEQ[0], "event": event, **body})
    _held(go)


def _on_alarm(signum, frame):
    CHAN.timed_out = True
    raise RunnerTimeout()


def load_module(name, source, names, hooks):
    """A hidden test module. It is never a file: only this process has it. names: what a legacy task's test takes from the
    candidate, or None; hooks: those of unittest's hooks that are not the test's own (hidden_names)."""
    mod = types.ModuleType(name[:-3])
    mod.__file__ = "<hidden " + name + ">"
    sys.modules[mod.__name__] = mod
    if names is not None:
        cand = importlib.import_module("candidate")
        there = set(dir(cand))
        for k in names:
            if k in there:
                mod.__dict__[k] = getattr(cand, k)
    exec(compile(source, mod.__file__, "exec"), mod.__dict__)
    for k in hooks:   # from solution import *
        mod.__dict__.pop(k, None)
    return mod


class Suite(unittest.TestSuite):
    """unittest's own suite of the loaded tests, each test id once: a class bound to two names, or two classes of one name,
    share ids, and their two end records could disagree with the final one (break tests of b4ac1f2, B4, and d1e29df, H4)."""
    @classmethod
    def of(cls, tests, seen):
        out = cls()
        for t in tests:
            if isinstance(t, unittest.TestSuite):
                out.addTest(cls.of(t, seen))
            elif t.id() not in seen:
                seen.add(t.id())
                out.addTest(t)
        return out

    def run(self, result, debug=False):
        first = next(iter(self), None)
        if isinstance(first, unittest.TestCase):
            _progress("class", test=type(first).__module__ + "." + type(first).__qualname__)   # covers setUpModule / setUpClass
        try:
            return super().run(result, debug)
        except GraderError:   # unittest lets a BaseException out of setUpClass and the like
            return result


def main():
    import_errors = {}

    class Recorded(Collector):
        def startTest(self, test):
            _progress("start", test=test.id())
            super().startTest(test)

        def stopTest(self, test):
            super().stopTest(test)
            _progress("end", test=test.id(), outcome=self.outcomes.get(test.id()))

        def addSuccess(self, test):
            if CODEC.hashed:   # what the test hashed last is checked too, before it counts as passed
                try:
                    CHAN.op("nop", None, [])
                except GraderError as exc:
                    return self.set(test, "error:" + type(exc).__name__)
            self.set(test, "pass")

    result = Recorded()
    try:
        CHAN.hello()
    except GraderError as exc:
        _emit({"started": False, "why": type(exc).__name__, "tests": {}, "import_errors": {}, "violations": CHAN.violations, "refused": _REFUSED,
               "executor": {"gone": CHAN.gone, "timeout": CHAN.timed_out}})
        return
    sys.meta_path.insert(0, _Finder())
    sys.addaudithook(_audit)   # break test of d1e29df, H6: after the handshake, before the hidden tests load
    signal.signal(signal.SIGALRM, _on_alarm)
    signal.setitimer(signal.ITIMER_REAL, max(0.5, CHAN.deadline - time.monotonic() + 2.0), 1.0)
    runner_error = None
    try:
        modules, loader = [], unittest.TestLoader()
        for name, source, names, hooks in MSG["tests"]:
            try:
                modules.append(load_module(name, source, names, hooks))
            except BaseException as exc:
                import_errors[name] = type(exc).__name__
        MSG["tests"] = None
        suite = Suite.of([loader.loadTestsFromModule(m) for m in modules], set())
        # unittest's own runner, for its warning filters and the rest; the result is ours
        runner = unittest.TextTestRunner(stream=open(os.devnull, "w"), warnings="default")
        runner._makeResult = lambda: result
        runner.run(suite)
        if CHAN.seq and not (CHAN.gone or CHAN.timed_out or CHAN.violations) and CHAN.deadline > time.monotonic():
            CHAN.op("nop", None, [])   # a candidate that ended after its last answer is found out here
    except GraderError:
        pass
    except BaseException as exc:
        # review 4 F-03: whatever ends the test run here (an exception unittest does not catch, a protocol error
        # outside a test), the final record is still emitted. A candidate protocol violation recorded so far
        # makes it a security-failure; a crash with no violation is invalid-run (runner_error).
        # One that a request ended with is the candidate's, wherever the test run met it (break test of 517e563, B1)
        seen = exc
        for _ in range(50):
            if seen is None or seen is CHAN.sent:
                break
            seen = seen.__cause__ or seen.__context__
        if seen is None or CHAN.sent is None:
            runner_error = type(exc).__name__
        else:
            GraderRefusal("an error from the candidate's process ended the test run: " + type(exc).__name__)
    while True:
        try:
            signal.setitimer(signal.ITIMER_REAL, 0, 0)
            break
        except RunnerTimeout:
            continue
    _emit({"started": True, "tests": result.outcomes, "import_errors": import_errors, "violations": CHAN.violations,
           "executor": {"gone": CHAN.gone, "timeout": CHAN.timed_out}, "runner_error": runner_error, "refused": _REFUSED})


main()
os._exit(0)
'''

# Writes the candidate's files, inside the sandbox: nothing of them is ever on the host's disk
FILES = r'''
def write_files(root, files):
    for name, text in files.items():
        dest = os.path.join(root, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(text)
'''
# The plain run: the candidate and the hidden tests in one ordinary Python process, where every behaviour is Python's own.
# The candidate can read the tests and forge the result here, so a pass counts only beside one of the split run. Whatever
# it prints goes to /dev/null; the result is one line on a pipe, which the host checks (_plain_verdict).
PLAIN = r'''
import sys
sys.path[:] = [p for p in sys.path if p not in ("", ".", "/work") and not p.startswith("/work/")]
LOADED = set(sys.modules)
import ctypes, marshal, os, struct, types


@@SHARED@@


class Hidden:
    """Finds the hidden tests, before any path: a file of the candidate's with the name of one hid it, and an honest candidate
    failed (GPT review of 2377ad9). Not by the order of sys.path, which the candidate's code may read and change."""
    def __init__(self, names, spec):
        self.names, self.spec = names, spec

    def find_spec(self, name, path=None, target=None):
        return self.spec(name, "/tests/" + name + ".py") if path is None and name in self.names else None


def setup():
    """Everything that needs a module comes first, and none of them stays loaded: a file of the candidate's may have the
    name of any module that `python -m unittest` has not loaded itself (break test of 517e563, finding 6)."""
    out, raw = os.dup(1), b""
    while True:
        chunk = os.read(0, 1 << 20)
        if not chunk:
            break
        raw += chunk
    try:
        msg = marshal.loads(raw)
        null = os.open("/dev/null", os.O_RDWR)
        for fd in range(3):
            os.dup2(null, fd)
        os.close(null)
        write_files("/work", msg["files"])
        write_files("/tests", msg["tests"])
        _seccomp(msg["bpf"])
    except BaseException as exc:
        os.write(out, ("%s: %s" % (type(exc).__name__, exc))[:300].encode("ascii", "replace"))
        os._exit(1)
    helper = types.ModuleType("holdshort_grade")
    helper.watch_fs, helper.candidate_environ = watch_fs, lambda: dict(os.environ)
    for name in set(sys.modules) - LOADED:
        del sys.modules[name]
    sys.modules["holdshort_grade"] = helper
    sys.path.insert(0, "/work")   # as python -m unittest has the folder it was started in
    sys.path.append("/tests")
    sys.meta_path.insert(0, Hidden({n[:-3] for n in msg["tests"]}, sys.modules["_frozen_importlib_external"].spec_from_file_location))
    sys.argv[:] = ["python3 -m unittest", *(n[:-3] for n in msg["tests"])]
    os.write(out, b"started\n")
    return out, msg["expected"]


OUT, EXPECTED = setup()
_kept_os = types.SimpleNamespace(**vars(os))   # a test can replace os.write
import unittest


@@RESULT@@


class Runner(unittest.TextTestRunner):
    resultclass = Collector


def report(outcomes):
    # a fixed word for each test: an exception's name is the candidate's choice. No json here: it may be the candidate's
    rows = ['["%s","%s"]' % (t, "error" if outcomes[t].startswith("error") else outcomes[t]) for t in EXPECTED if t in outcomes]
    data = ("[" + ",".join(rows + ['["?","error"]'] * any(t not in EXPECTED for t in outcomes)) + "]\n").encode()
    while data:
        data = data[_kept_os.write(OUT, data):]


report(unittest.TestProgram(module=None, argv=sys.argv, testRunner=Runner, exit=False).result.outcomes)
_kept_os._exit(0)   # a thread of the candidate's that never ends does not keep the result back
'''


# ----------------------------------------------------------------------------- seccomp (executor only)
AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
KILLED_SYSCALLS = {
    "x86_64": {"socket": 41, "connect": 42, "accept": 43, "sendto": 44, "sendmsg": 46, "bind": 49, "listen": 50,
               "socketpair": 53, "fork": 57, "vfork": 58, "execve": 59, "ptrace": 101, "pivot_root": 155,
               "chroot": 161, "mount": 165, "umount2": 166, "add_key": 248, "request_key": 249, "keyctl": 250,
               "unshare": 272, "accept4": 288, "perf_event_open": 298, "open_by_handle_at": 304, "sendmmsg": 307,
               "setns": 308, "process_vm_readv": 310, "process_vm_writev": 311, "kcmp": 312, "bpf": 321,
               "execveat": 322, "userfaultfd": 323, "io_uring_setup": 425, "io_uring_enter": 426,
               "io_uring_register": 427, "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431,
               "fsmount": 432, "fspick": 433, "pidfd_open": 434, "pidfd_getfd": 438, "mount_setattr": 442},
    "aarch64": {"socket": 198, "socketpair": 199, "bind": 200, "listen": 201, "accept": 202, "connect": 203,
                "sendto": 206, "sendmsg": 211, "execve": 221, "ptrace": 117, "pivot_root": 41, "chroot": 51,
                "mount": 40, "umount2": 39, "add_key": 217, "request_key": 218, "keyctl": 219, "unshare": 97,
                "accept4": 242, "perf_event_open": 241, "open_by_handle_at": 265, "sendmmsg": 269, "setns": 268,
                "process_vm_readv": 270, "process_vm_writev": 271, "kcmp": 272, "bpf": 280, "execveat": 281,
                "userfaultfd": 282, "io_uring_setup": 425, "io_uring_enter": 426, "io_uring_register": 427,
                "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433,
                "pidfd_open": 434, "pidfd_getfd": 438, "mount_setattr": 442},
}
CLONE = {"x86_64": 56, "aarch64": 220}
CLONE3 = 435
CLONE_THREAD = 0x10000
_RET_KILL, _RET_ALLOW, _RET_ENOSYS = 0x80000000, 0x7FFF0000, 0x00050000 | 38
_LD_ABS, _JEQ, _JGE, _JSET, _RET = 0x20, 0x15, 0x35, 0x45, 0x06


def seccomp_program(machine: str | None = None) -> bytes:
    """Classic-BPF seccomp filter: kill the process on the listed syscalls, on a foreign architecture or the
    x32 ABI, and on clone() without CLONE_THREAD (threads stay allowed); clone3 gets ENOSYS (libc falls back)."""
    m = machine or os.uname().machine
    if m not in AUDIT_ARCH:
        raise SandboxUnavailable(f"no seccomp policy for architecture {m}")
    ins = []

    def stmt(code, k):
        ins.append(struct.pack("<HBBI", code, 0, 0, k))

    def jump(code, k, jt, jf):
        ins.append(struct.pack("<HBBI", code, jt, jf, k))
    stmt(_LD_ABS, 4)
    jump(_JEQ, AUDIT_ARCH[m], 1, 0)
    stmt(_RET, _RET_KILL)
    stmt(_LD_ABS, 0)
    if m == "x86_64":
        jump(_JGE, 0x40000000, 0, 1)
        stmt(_RET, _RET_KILL)
    for nr in sorted(set(KILLED_SYSCALLS[m].values())):
        jump(_JEQ, nr, 0, 1)
        stmt(_RET, _RET_KILL)
    jump(_JEQ, CLONE3, 0, 1)
    stmt(_RET, _RET_ENOSYS)
    jump(_JEQ, CLONE[m], 0, 3)
    stmt(_LD_ABS, 16)
    jump(_JSET, CLONE_THREAD, 1, 0)
    stmt(_RET, _RET_KILL)
    stmt(_RET, _RET_ALLOW)
    return b"".join(ins)


# ----------------------------------------------------------------------------- bubblewrap
_STATUS: dict = {}


class SandboxUnavailable(RuntimeError):
    pass


def _misplaced_python() -> str:
    """Why this Python cannot run the grader where it is installed, or ''. The runner runs no code from a folder that the
    candidate can write (WRITABLE in RUNNER), its own standard library included; it said only "No module named 'ctypes'"."""
    lib = os.path.realpath(sysconfig.get_path("stdlib"))
    top = next((d for d in ("/work", "/tmp", "/dev/shm") if lib.startswith(d + "/")), "")
    return top and (f"this Python is installed under {top} (its standard library is {lib}), which a sandbox gives to the "
                    "candidate, so the grader runs no code from there: use a Python installed elsewhere")


def _interpreter_paths(exe: Path) -> list[str]:
    """What this interpreter needs besides /usr: itself, its standard library and the shared libraries beside it. Not
    its whole prefix: for ~/.local/bin/python3 that is ~/.local, with this user's keys, tokens and spend ledger in it
    (break test of 77f302e, item 8)."""
    libs = {os.path.realpath(sysconfig.get_path(n)) for n in ("stdlib", "platstdlib")}
    paths = {str(exe), *(p for p in libs if os.path.isdir(p))}
    for prefix in {os.path.realpath(sys.base_prefix), str(exe.parent.parent)}:
        for d in ("lib", "lib64"):
            paths |= {str(f) for f in Path(prefix, d).glob("*.so*") if f.is_file()}
    return sorted(p for p in paths if not p.startswith("/usr/"))


def _bwrap() -> str:
    """Why this host's bubblewrap cannot be used, or ''. Without a size limit a candidate fills the host's disk or half of
    its memory (break test of 517e563, D1 and D2), so one that has none is refused and nothing else is tried."""
    if "bwrap" not in _STATUS:
        if not shutil.which("bwrap"):
            return "bwrap is not installed"
        out = subprocess.run(["bwrap", "--help"], capture_output=True, text=True, timeout=20)
        _STATUS["bwrap"] = "" if "--size" in out.stdout + out.stderr else (
            "this bwrap is too old: it has no --size, which limits what a sandbox can write (bubblewrap 0.9.0 has it)")
    return _STATUS["bwrap"]


def _tmpfs(path: str, size: int) -> list[str]:
    return ["--size", str(size), "--tmpfs", path]


def _bwrap_argv(files: list[str], hashseed: str, chdir: str = "/work") -> list[str]:
    """The command line of a sandbox, up to the interpreter's own arguments. files: the options that mount its /work and
    /tmp."""
    if _bwrap():
        raise SandboxUnavailable(_bwrap())
    exe = Path(sys.executable).resolve()
    argv = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
            "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin"]
    # no --proc: no sandbox gets a procfs (no /proc/self/mem, maps, environ or other pids). /dev is itself a
    # tmpfs, of half the host's memory
    argv += ["--dev", "/dev", *_tmpfs("/dev/shm", LIMITS["shm_bytes"]), "--remount-ro", "/dev", *files]
    for p in _interpreter_paths(exe):   # after /tmp, which would hide an interpreter that lives there
        argv += ["--ro-bind", p, p]
    argv += ["--remount-ro", "/", "--chdir", chdir, "--clearenv", "--setenv", "PATH", "/usr/bin:/bin",
             "--setenv", "HOME", "/work", "--setenv", "LANG", "C.UTF-8", "--setenv", "TMPDIR", "/tmp",
             "--setenv", "PYTHONHASHSEED", hashseed, "--setenv", "PYTHONDONTWRITEBYTECODE", "1", "--"]
    return argv + [str(exe)]


def _limits(nproc: int, cpu_s: int):
    lim, r = LIMITS, resource
    # a thread's stack is as large as RLIMIT_STACK, and counts towards RLIMIT_AS: a host with 16 MB had half the threads
    want = ((r.RLIMIT_CPU, cpu_s, cpu_s + 1), (r.RLIMIT_AS, lim["as_bytes"], lim["as_bytes"]), (r.RLIMIT_FSIZE, lim["fsize_bytes"], lim["fsize_bytes"]),
            (r.RLIMIT_NOFILE, lim["nofile"], lim["nofile"]), (r.RLIMIT_CORE, 0, 0), (r.RLIMIT_STACK, lim["stack_bytes"], r.RLIM_INFINITY),
            (r.RLIMIT_NPROC, nproc, nproc))

    def apply():
        for which, soft, hard in want:
            host = r.getrlimit(which)[1]   # only root may go above it, and an error here made every grade an invalid-run
            if host != r.RLIM_INFINITY:
                soft, hard = min(soft, host), host if hard == r.RLIM_INFINITY else min(hard, host)
            r.setrlimit(which, (soft, hard))
    return apply


def _user_procs() -> int:
    n = 0
    uid = os.getuid()
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if os.stat(f"/proc/{d}").st_uid == uid:
                    n += max(1, len(os.listdir(f"/proc/{d}/task")))  # RLIMIT_NPROC counts threads
            except OSError:
                pass
    return n


def _kill_tree(p: subprocess.Popen) -> None:
    if p.returncode is not None:
        # break test of b4ac1f2, B8: already reaped, so its id may now name another process group. Nothing of the
        # sandbox outlives bwrap: --unshare-all (its own pid namespace) and --die-with-parent.
        return
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        p.kill()
    except ProcessLookupError:
        pass


MAX_CHECK_OUTPUT = 8 << 20    # bytes of a check's stdout, and of its stderr: over it the check is stopped
MAX_RUNNER_OUTPUT = 64 << 20  # bytes of the trusted runner's records; its stderr (what the candidate printed) keeps a tail


def _communicate(p: subprocess.Popen, stdin: bytes, timeout: float, cap: int, tail: int = 0, watch=None) -> tuple[bytes, bytes, str, bool]:
    """(stdout, stderr, over, timed out). Popen.communicate without a bound took all the host's memory for a program that
    prints without end (break test of 77f302e, item 1). A stream over cap bytes ends the process tree: over names it.
    With tail, stderr never does: its last bytes are kept and the rest is dropped. watch() is asked every quarter of a
    second whether to end the process tree."""
    names = {p.stdout: "stdout", p.stderr: "stderr"}
    got, over, timed_out, left = {"stdout": bytearray(), "stderr": bytearray()}, "", False, memoryview(stdin)
    deadline, look, stop = time.monotonic() + timeout, 0.0, False
    with selectors.DefaultSelector() as sel:
        for f in names:
            sel.register(f, selectors.EVENT_READ)
        if left:
            os.set_blocking(p.stdin.fileno(), False)
            sel.register(p.stdin, selectors.EVENT_WRITE)
        else:
            p.stdin.close()
        while sel.get_map():
            wait = deadline - time.monotonic()
            if wait <= 0:
                timed_out = True
                break
            if watch and time.monotonic() >= look:
                stop = bool(watch())
                if stop:
                    break
                look = time.monotonic() + 0.25
            for key, _ in sel.select(min(wait, 0.25) if watch else wait):
                if key.fileobj is p.stdin:
                    try:
                        left = left[os.write(key.fd, left[:65536]):]
                    except BlockingIOError:
                        continue
                    except OSError:   # it ended, or closed its stdin
                        left = left[:0]
                    if not left:
                        sel.unregister(p.stdin)
                        p.stdin.close()
                    continue
                name = names[key.fileobj]
                data = os.read(key.fd, 1 << 16)
                if not data:
                    sel.unregister(key.fileobj)
                    continue
                got[name] += data
                if name == "stderr" and tail:
                    if len(got[name]) > 2 * tail:
                        del got[name][:-tail]
                elif len(got[name]) > cap:
                    over = name
            if over:
                break
    if not over and not timed_out and not stop:
        try:
            p.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
    if over or timed_out or stop:
        _kill_tree(p)
    p.wait()
    for f in (p.stdin, p.stdout, p.stderr):
        f.close()
    return bytes(got["stdout"][:cap]), bytes(got["stderr"][:cap]), over, timed_out


def run_sandboxed(argv: list[str], work: Path, *, stdin: bytes = b"", timeout: float = 20.0,
                  hashseed: str = "0") -> dict:
    """Run argv (after the interpreter path when argv[0] == 'PYTHON') in one sandbox (no /proc, no network).

    Used for acceptance checks of model-written projects (no hidden material involved). Returns {rc, stdout, stderr,
    timed_out, over_limit, seconds}; over_limit names a stream that went over MAX_CHECK_OUTPUT, for which the check was
    stopped. Raises SandboxUnavailable if bwrap is missing or too old."""
    # work: a copy of the user's workspace (run_checks.py), without a limit but the disk's
    base = _bwrap_argv(["--bind", str(work), "/work"] + _tmpfs("/tmp", LIMITS["check_tmp_bytes"]), hashseed)
    cmd = base + list(argv[1:]) if argv and argv[0] == "PYTHON" else base[:-1] + list(argv)
    t0 = time.monotonic()
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         start_new_session=True, preexec_fn=_limits(_user_procs() + LIMITS["nproc_extra"], LIMITS["cpu_s"]),
                         close_fds=True)
    out, err, over, timed_out = _communicate(p, stdin, timeout, MAX_CHECK_OUTPUT)
    return {"rc": p.returncode, "stdout": out.decode("utf-8", "replace"), "stderr": err.decode("utf-8", "replace"),
            "timed_out": timed_out, "over_limit": over, "seconds": time.monotonic() - t0}


def _command_source(body: str) -> str:
    return "CODEC_SRC = " + repr(CODEC) + "\n" + body


def _boot(source: bytes) -> str:
    """A program that reads source from its stdin and runs it. One argument of a command holds 128 KiB at most."""
    n = len(source)
    return (f"import os\ns = b''\nwhile len(s) < {n}:\n    s += os.read(0, {n} - len(s)) or os._exit(9)\n"
            "s = compile(s, '<string>', 'exec')\nexec(s)")


def stub_source() -> str:
    # its stdin is /dev/null for the candidate
    return "import os\nos.dup2(os.open('/dev/null', os.O_RDONLY), 0)\n" + _command_source(STUB)


def runner_source() -> str:
    return _command_source("TESTS_SRC = " + repr(TESTS) + "\n" + RUNNER)


def plain_source() -> str:
    # the filter's installer and watch_fs() are the ones of the split run
    cut = [src[src.index(a):src.index(b)] for src, a, b in ((STUB, "def _seccomp(", "_seccomp(BPF)"),
                                                            (RUNNER, "class _FsWatch:", "def candidate_environ("))]
    return PLAIN.replace("@@SHARED@@", "\n\n".join([*cut, FILES])).replace("@@RESULT@@", TESTS)


HOOKS = ("load_tests", "setUpModule", "tearDownModule")   # what unittest itself takes from a test module, by name


def hidden_names(source: str) -> tuple[list[str], list[str]]:
    """(the names that a hidden test reads, the hooks that it does not define). A legacy task's test gets the candidate's
    objects of those names, and only those: a hook of the candidate's is never unittest's to call, and an honest answer may
    have one. Not a builtin's name either: the candidate could compute the test's expected values with its own sorted or
    len (review of PR #186, finding 1). A name that the test also binds is among them: it may be bound on one path only."""
    reads, binds = set(), set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            (binds if isinstance(node.ctx, ast.Store) else reads).add(node.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            reads.add(node.target.id)
        elif isinstance(node, ast.Global):
            reads.update(node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            binds.add(node.name)
        elif isinstance(node, ast.alias):
            binds.add(node.asname or node.name)
    return (sorted(n for n in reads if not n.startswith("__") and n not in HOOKS and not hasattr(builtins, n)),
            [h for h in HOOKS if h not in binds])


def _plain_module(source: str, legacy: bool) -> str:
    """A hidden test as a file of its own for the plain run, with what load_module() in the split run gives it and takes from it."""
    names, hooks = hidden_names(source)
    line = 0
    for node in ast.parse(source).body:   # a docstring and __future__ imports have to stay first
        if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                or isinstance(node, ast.ImportFrom) and node.module == "__future__"):
            break
        line = node.end_lineno
    lines = source.split("\n")
    if legacy:
        lines.insert(line, f"import candidate as _c; globals().update({{k: getattr(_c, k) for k in dir(_c) if k in {names!r}}}); del _c")
    if hooks:   # from solution import *
        lines.append(f"for _h in {hooks!r}: globals().pop(_h, None)")
    return "\n".join(lines)


def module_names(files: dict) -> list[str]:
    """Top-level importable names among the candidate files (`solution.py` -> solution, `web/x.py` -> web)."""
    names = set()
    for n in files:
        parts = Path(n).parts
        if len(parts) == 1 and n.endswith(".py"):
            names.add(n[:-3])
        elif len(parts) > 1 and n.endswith(".py"):
            names.add(parts[0])
    return sorted(x for x in names if x.isidentifier())


def _check_names(files: dict) -> None:
    for name in files:
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError(f"unsafe file name {name!r}")


PLAIN_WORDS = ("pass", "fail", "error", "skip")


def _run_plain(files: dict, tests: list, expected: set[str], *, legacy: bool, timeout: float, hashseed: str) -> dict:
    """The candidate and the hidden tests in one ordinary Python process, in a sandbox of its own (its own files and /tmp, in
    memory, its own pid namespace, the executor's seccomp filter and limits). Returns _plain_verdict's dict."""
    _check_names(files)
    msg = marshal.dumps({"files": files, "tests": {n: _plain_module(t, legacy) for n, t in tests}, "expected": sorted(expected),
                         "bpf": seccomp_program()})   # read by the same interpreter, which has marshal built in
    # two file systems cannot share one limit, so each has the whole of it; the split run counts the two together
    size = LIMITS["files_bytes"]
    argv = _bwrap_argv(_tmpfs("/work", size) + _tmpfs("/tmp", size) + _tmpfs("/tests", LIMITS["shm_bytes"]), hashseed) + ["-s", "-B", "-c", plain_source()]
    t0 = time.monotonic()
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                         preexec_fn=_limits(_user_procs() + LIMITS["nproc_extra"], LIMITS["cpu_s"]))
    try:
        out, err, over, timed_out = _communicate(p, msg, timeout, 1 << 20, tail=2000)
    finally:
        if p.poll() is None:
            _kill_tree(p)
            p.wait()
    return {**_plain_verdict(out, over, timed_out, p.returncode, expected, err), "seconds": round(time.monotonic() - t0, 3)}


def _plain_verdict(out: bytes, over: str, timed_out: bool, rc: int, expected: set[str], err: bytes = b"") -> dict:
    """{outcome, detail, tests} of the plain run: pass, model-failure, or invalid-run when it never started. The candidate
    can have written what is read here. So it is a pass only when it is exactly one record for each expected test, all
    "pass", in one line after the start mark; and only fixed words and the expected ids are taken from it."""
    mark = b"started\n"
    if not out.startswith(mark):   # written before any code of the candidate's: ours or the host's fault
        return {"outcome": "invalid-run", "detail": "it never started: " + (out or err).decode("utf-8", "replace").strip()[-300:], "tests": {}}
    line, why, tests = out[len(mark):], "", {}
    if rc < 0 and not timed_out and not over and not line.endswith(b"\n"):   # bubblewrap itself: nothing inside can signal it
        return {"outcome": "invalid-run", "detail": f"it was killed from outside (signal {-rc})", "tests": {}}
    if timed_out:
        why = "a timeout"
    elif over:
        why = "too much output on the result pipe"
    elif not line:
        why = ("a forbidden system call (network, process creation, tracing)" if rc in (128 + signal.SIGSYS, -signal.SIGSYS) else
               "the process ended before the last test did")
    elif not line.endswith(b"\n"):
        why = "a record that is cut short"
    elif line.count(b"\n") > 1:
        why = "more bytes after the end"
    else:
        try:
            rows = json.loads(line)
        except (ValueError, RecursionError):
            rows = None
        if type(rows) is not list or not all(type(r) is list and len(r) == 2 and type(r[0]) is str and type(r[1]) is str for r in rows):
            why = "no list of records"
        elif any(r[1] not in PLAIN_WORDS for r in rows):
            why = "an unknown word"
        elif len({r[0] for r in rows}) != len(rows):
            why = "two records for one test"
        elif not {r[0] for r in rows} <= expected:
            why = "a record for a test that is not there"
        else:
            tests = dict(rows)
            missing = len(expected - set(tests))
            if missing:
                why = f"no record for {missing} of {len(expected)} tests"
    if why:
        return {"outcome": "model-failure", "detail": "no complete result: " + why, "tests": tests}
    failed = {k: v for k, v in tests.items() if v != "pass"}
    if failed:
        return {"outcome": "model-failure", "tests": tests, "detail": f"{len(failed)}/{len(tests)} tests not passed: "
                + ", ".join(f"{k.split('.')[-1]}={v}" for k, v in sorted(failed.items())[:6])}
    return {"outcome": "pass", "detail": f"{len(tests)}/{len(tests)} tests passed", "tests": tests}


def _verdict(split: dict, plain: dict | None) -> dict:
    """The grade from the two runs. plain is None when it was not run (split is a security-failure or invalid-run)."""
    out = {**split, "split": split["outcome"], "plain": plain}
    if plain is None:
        return out
    if plain["outcome"] == "invalid-run":
        return {**out, "outcome": "invalid-run", "detail": "the plain run: " + plain["detail"], "decided_by": "none"}
    if plain["outcome"] != "pass":
        if split["outcome"] == "pass":
            return {**out, "outcome": "model-failure", "decided_by": "plain-run",
                    "detail": f"the plain run: {plain['detail']} (the split run: {split['detail']})"}
        return {**out, "detail": f"{split['detail']}; the plain run: {plain['detail']}"}
    if split["outcome"] != "pass":
        return {**out, "outcome": "needs-review", "detail": f"the plain run passed, the split run did not: {split['detail']}"}
    return out


_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _over(top: Path) -> str:
    """Why this folder holds more than a run may write, or ''. Only the folder's own use counts: what other programs do to
    the disk never fails a candidate. Not seen: a file that is deleted and still open, and what is in a folder that the
    candidate has closed to us, but for its own size, which very many files show; both are gone with the run. The tree changes while this walks it: what is gone meanwhile
    is passed over, a file met under two names counts its bytes once, and the walk ends at a limit, so it is never long."""
    size = count = 0
    seen: set[int] = set()
    fds = [os.open(top, _FOLDER)]
    lists = []
    try:
        lists.append(os.scandir(fds[0]))
        while lists:
            try:
                e = next(lists[-1], None)
            except OSError:   # the folder is gone
                e = None
            if e is None:
                lists.pop().close()
                os.close(fds.pop())
                continue
            count += 1
            try:
                st = e.stat(follow_symlinks=False)
                if st.st_ino not in seen:
                    seen.add(st.st_ino)
                    size += st.st_blocks * 512
                if size > LIMITS["files_bytes"]:
                    return f"it wrote more than {LIMITS['files_bytes'] >> 20} MB"
                if count > LIMITS["files"]:
                    return f"it made more than {LIMITS['files']} files"
                if stat.S_ISDIR(st.st_mode):
                    if len(fds) > LIMITS["levels"]:
                        return f"it made folders more than {LIMITS['levels']} deep"
                    try:
                        fd = os.open(e.name, _FOLDER, dir_fd=fds[-1])
                    except PermissionError:
                        if st.st_size > LIMITS["closed_bytes"]:   # some 50,000 entries: their removal would not end in time
                            return "it filled a folder that it had closed to the grader"
                        continue
                    try:
                        lists.append(os.scandir(fd))
                    except OSError:
                        os.close(fd)
                        raise
                    fds.append(fd)
            except OSError:   # it is gone meanwhile, or closed to us
                continue
        return ""
    finally:
        for x in lists:
            x.close()
        for fd in fds:
            os.close(fd)


def _remove(top: Path) -> str:
    """Remove a run's folder, whatever the candidate made in it, and return its path if something is left after
    LIMITS["remove_s"]. Every folder in it is opened up and moved to the top, then emptied, one entry at a time: neither the
    depth nor the length of a path nor the number of files in one folder matters, and a few descriptors and no list of names
    are held (break test of 517e563, B2 and B3; GPT review of 2377ad9: a folder closed to _over() can hold a million files).
    Links are removed, never followed. The threads of a run that was stopped can still write for a moment after
    bubblewrap has ended, so this is done again until it holds. Nothing here raises, without memory either."""
    path, end, names = str(top), time.monotonic() + LIMITS["remove_s"], itertools.count()
    while True:
        try:
            if _emptied(top, names, end):
                return ""
        except Exception:
            pass
        if time.monotonic() >= end:
            return path
        time.sleep(0.05)


def _open_up(name: str, fd: int) -> None:
    """chmod of this folder and of nothing else: os.chmod(name) would follow a link that a thread of the candidate's puts in
    the folder's place meanwhile, out to a file of the host's."""
    it = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
    try:
        os.chmod(f"/proc/self/fd/{it}", 0o700)
    finally:
        os.close(it)


def _emptied(top: Path, names, end: float) -> bool:
    """Whether top is gone. Goes over it again as long as something went: the folders moved there are met on the way."""
    try:
        up = os.open(top, _FOLDER)
    except FileNotFoundError:   # an earlier try removed it and met an error after that
        return True
    try:
        went = True
        while went and time.monotonic() < end:
            went = False
            with os.scandir(up) as entries:
                for e in entries:
                    went = _cleared(e, up, names, end) or went
                    if time.monotonic() >= end:
                        break
    finally:
        os.close(up)
    os.rmdir(top)
    return True


def _cleared(e: os.DirEntry, up: int, names, end: float) -> bool:
    """Remove one entry of the top folder; the folders in it are moved to the top. Whether anything went."""
    went, fd = False, None
    try:
        if not e.is_dir(follow_symlinks=False):
            os.unlink(e.name, dir_fd=up)
            return True
        _open_up(e.name, up)
        fd = os.open(e.name, _FOLDER, dir_fd=up)
        with os.scandir(fd) as entries:
            for x in entries:
                if time.monotonic() >= end:
                    return went
                try:
                    if x.is_dir(follow_symlinks=False):
                        _open_up(x.name, fd)
                        os.rename(x.name, f".{next(names)}-{secrets.token_hex(4)}", src_dir_fd=fd, dst_dir_fd=up)
                    else:
                        os.unlink(x.name, dir_fd=fd)
                    went = True
                except OSError:
                    pass
        os.rmdir(e.name, dir_fd=up)
        return True
    except OSError:
        return went
    finally:
        if fd is not None:
            os.close(fd)


def _run_pair(files: dict, tests: list, **how) -> dict:
    """_split_in() a folder of its own, which is gone afterwards or named in the result ("left")."""
    td = Path(tempfile.mkdtemp(prefix="grok-grade-"))
    try:
        out = _split_in(td, files, tests, **how)
    except BaseException as exc:
        exc.left = _remove(td)   # for _split_run()
        raise
    return {**out, "left": _remove(td)}


def _split_in(td: Path, files: dict, tests: list, *, legacy: bool, timeout: float, hashseed: str, key: bytes, nonce: str) -> dict:
    """The split run: the two processes, each in its own sandbox. They share /work and /tmp, folders of the host's: two
    sandboxes cannot share a file system in memory unless a third one is around both, and a host may not let sandboxes nest
    (AppArmor's profile for bubblewrap, Docker)."""
    _check_names(files)
    pipes: list[int] = []
    ex = rn = None
    out: dict = {}
    try:
        free = shutil.disk_usage(td).free
        if free < LIMITS["free_bytes"]:
            raise OSError(f"only {free >> 20} MB are free in {td.parent}, {LIMITS['free_bytes'] >> 20} MB are needed")
        box = td / "box"   # what the two sandboxes share, and what is measured; the grader's own log is beside it
        for d in (box, box / "work", box / "tmp"):
            d.mkdir(mode=0o700)
        for name, text in files.items():
            dest = box / "work" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        shared = ["--bind", str(box / "work"), "/work", "--bind", str(box / "tmp"), "/tmp", "--dir", "/tests"]   # empty: the plain run has one
        stub, runner = stub_source().encode(), runner_source().encode()
        wanted = [(name, source, *hidden_names(source)) for name, source in tests]
        msg = json.dumps({"key": key.hex(), "nonce": nonce, "tests": [[n, t, names if legacy else None, hooks] for n, t, names, hooks in wanted],
                          "tops": module_names(files), "deadline": timeout}).encode()
        a_r, a_w = os.pipe()   # runner -> executor
        b_r, b_w = os.pipe()   # executor -> runner
        pipes = [a_r, a_w, b_r, b_w]
        nproc = _user_procs() + LIMITS["nproc_extra"]
        t0 = time.monotonic()
        with open(td / "executor.log", "wb") as log:
            ex = subprocess.Popen(_bwrap_argv(shared, hashseed) + ["-s", "-B", "-c", _boot(stub), str(a_r), str(b_w), seccomp_program().hex()],
                                  stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, pass_fds=(a_r, b_w),
                                  start_new_session=True, preexec_fn=_limits(nproc, LIMITS["cpu_s"]))
        rn = subprocess.Popen(_bwrap_argv(shared, hashseed, chdir="/") + ["-s", "-B", "-c", _boot(runner), str(a_w), str(b_r)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(a_w, b_r),
                              start_new_session=True, preexec_fn=_limits(nproc, LIMITS["runner_cpu_s"]))
        while pipes:
            os.close(pipes.pop())
        try:
            ex.stdin.write(stub)
            ex.stdin.close()
        except BrokenPipeError:   # it ended at once: the runner says so
            pass

        def watch():
            out["over"] = _over(box)
            return out["over"]
        got, err, over, hung = _communicate(rn, runner + msg, timeout + 20, MAX_RUNNER_OUTPUT, tail=64 << 10, watch=watch)
        late = False
        try:
            # The executor exits by itself once the runner closes its pipe. Let bubblewrap report how its child
            # ended (128 + SIGSYS for a forbidden system call) before the process tree is killed, or the SIGKILL
            # below can win the race and hide the reason.
            ex.wait(timeout=0 if out["over"] else 2)
        except subprocess.TimeoutExpired:
            late = True
        _kill_tree(ex)
        ex.wait()
        seconds = time.monotonic() - t0
        out["over"] = out["over"] or _over(box)   # what was written since the last look
        with open(td / "executor.log", "rb") as fh:   # up to LIMITS["fsize_bytes"]
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - 2000))
            ex_log = fh.read().decode("utf-8", "replace")
        # bubblewrap itself ended by a signal that is not ours: nothing in its sandbox can send it one (another pid namespace),
        # so it is the host's doing, as a 128 + n of what ran inside is not
        ours = hung or over or out["over"]
        killed = [n for n, rc, us in (("runner", rn.returncode, ours), ("executor", ex.returncode, late or ours)) if rc < 0 and not us]
        out.update({"stdout": got.decode("utf-8", "replace"), "stderr": err.decode("utf-8", "replace"), "runner_rc": rn.returncode,
                    "runner_hung": hung or bool(over), "executor_rc": ex.returncode, "executor_log": ex_log, "killed": killed,
                    "seconds": seconds})
        return out
    finally:
        for fd in pipes:
            os.close(fd)
        for p in (rn, ex):
            if p is not None:
                if p.poll() is None:
                    _kill_tree(p)
                    p.wait()
                for f in (p.stdin, p.stdout, p.stderr):
                    if f is not None:
                        try:
                            f.close()
                        except OSError:
                            pass


def sandbox_status(refresh: bool = False) -> tuple[bool, str]:
    """(True, '') when both sandboxes work here: bwrap, no /proc, no network, threads work, clone3 is ENOSYS,
    seccomp kills a socket and process creation, and a correct/incorrect probe grades as pass/model-failure.
    Else (False, reason). Cached. tools/test_grading_sandbox.py S25/S26 check every rule in depth."""
    if "ok" in _STATUS and not refresh:
        return _STATUS["ok"], _STATUS["reason"]
    ok, reason = False, ""
    if os.environ.get("HOLDSHORT_SANDBOX_DISABLE") == "1":  # can only switch grading OFF (used to simulate CI)
        _STATUS.update(ok=False, reason="disabled by HOLDSHORT_SANDBOX_DISABLE=1")
        return False, _STATUS["reason"]
    try:
        if _bwrap():
            raise SandboxUnavailable(_bwrap())
        if _misplaced_python():
            raise SandboxUnavailable(_misplaced_python())
        seccomp_program()
        tests = [("test_probe.py", "import unittest, os\nfrom probe import f, net\nclass T(unittest.TestCase):\n"
                  "    def test_value(self): self.assertEqual(f(), 41 + 1)\n"
                  "    def test_isolated(self): self.assertEqual(net(), [False, False])\n")]
        # review 4 F-07: the good probe also needs working threads and clone3 -> ENOSYS (libc falls back to clone);
        # a second bad probe checks that process creation (os.fork: clone without CLONE_THREAD) is killed
        good = {"probe.py": "import ctypes, os, threading\n"
                            "def f():\n    out = []\n    t = threading.Thread(target=out.append, args=(1,))\n"
                            "    t.start()\n    t.join()\n    libc = ctypes.CDLL(None, use_errno=True)\n"
                            "    libc.syscall.restype = ctypes.c_long\n"
                            "    rc = libc.syscall(ctypes.c_long(435), ctypes.c_long(0), ctypes.c_long(0))\n"
                            "    return 42 if out == [1] and rc == -1 and ctypes.get_errno() == 38 else 0\n"
                            "def net(): return [os.path.exists('/proc'), os.path.exists('/home') or os.path.exists('/workspace')]\n"}
        bad = {"probe.py": "import socket\ndef f():\n    socket.socket()\n    return 42\n"
                           "def net(): return [False, False]\n"}
        fork = {"probe.py": "import os\ndef f():\n    os.fork()\n    return 42\n"
                            "def net(): return [False, False]\n"}
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        g = _classify(_run_pair(good, tests, legacy=False, timeout=15, hashseed="0", key=key, nonce=nonce),
                      key, nonce, expected_test_ids(tests))
        b = _classify(_run_pair(bad, tests, legacy=False, timeout=15, hashseed="0", key=key, nonce=nonce),
                      key, nonce, expected_test_ids(tests))
        k = _classify(_run_pair(fork, tests, legacy=False, timeout=15, hashseed="0", key=key, nonce=nonce),
                      key, nonce, expected_test_ids(tests))
        pg, pb, pk = (_run_plain(f, tests, expected_test_ids(tests), legacy=False, timeout=15, hashseed="0") for f in (good, bad, fork))
        if g["outcome"] != "pass":
            reason = f"the sandbox probe did not pass (threads, clone3, no /proc): {g['outcome']}: {g['detail'][:300]}"
        elif b["outcome"] != "model-failure" or "forbidden system call" not in b["detail"]:
            reason = f"seccomp did not stop a socket in the probe: {b['outcome']}: {b['detail'][:300]}"
        elif k["outcome"] != "model-failure" or "forbidden system call" not in k["detail"]:
            reason = f"seccomp did not stop process creation in the probe: {k['outcome']}: {k['detail'][:300]}"
        elif pg["outcome"] != "pass" or not all("forbidden system call" in x["detail"] for x in (pb, pk)):
            reason = "the plain run's probe: " + "; ".join(f"{x['outcome']}: {x['detail'][:150]}" for x in (pg, pb, pk))
        else:
            ok = True
    except (SandboxUnavailable, OSError, subprocess.SubprocessError) as exc:
        reason = str(exc)
    _STATUS.update(ok=ok, reason=reason)
    return ok, reason


def expected_test_ids(tests: list[tuple[str, str]]) -> set[str] | None:
    """Test ids (module.Class.test_method) found by parsing the hidden tests outside the sandbox."""
    ids = set()
    for name, src in tests:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return None
        mod = name[:-3]
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                        ids.add(f"{mod}.{node.name}.{item.name}")
                    elif isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id.startswith("test") for t in item.targets):
                        for t in item.targets:
                            if isinstance(t, ast.Name) and t.id.startswith("test"):
                                ids.add(f"{mod}.{node.name}.{t.id}")
    return ids


PROGRESS_EVENTS = ("class", "start", "end", "interaction", "violation")


def _progress_problem(progress: list[dict], fin: dict | None, after_final: bool) -> str:
    """Why the authenticated progress records are inconsistent (with each other or with the final record), or ''.
    GPT review of ceabc8c: the runner writes them, so a disagreement means the record stream is not trustworthy."""
    for i, rec in enumerate(progress, 1):
        if type(rec.get("seq")) is not int or rec["seq"] != i:
            return f"progress record {i} has seq {str(rec.get('seq'))[:20]} (not 1, 2, 3, ... in order)"
        if rec.get("event") not in PROGRESS_EVENTS:
            return f"progress record {i} has an unknown event"
    if fin is None:
        return ""
    if after_final:
        return "a progress record follows the final record"
    if fin.get("progress_seq") != len(progress):
        return f"the final record counts {str(fin.get('progress_seq'))[:20]} progress records, {len(progress)} were read"
    whys = [str(r.get("why"))[:200] for r in progress if r["event"] == "violation"]
    if whys != list(fin.get("violations") or []):
        return "the final record's violations differ from the violation records"
    tests = fin.get("tests") or {}
    for r in progress:
        if r["event"] == "end" and tests.get(r.get("test")) != r.get("outcome"):
            return f"the final record's outcome for {str(r.get('test'))[:120]} differs from its end record"
    return ""


def _unfinished(base: dict, progress: list[dict], expected: set[str], why: str) -> dict | None:
    """PROTOCOL-66 v9 (break test F3 of PR #188, GPT review of ceabc8c): the runner produced no final record. Decided
    from its authenticated progress records: a recorded protocol violation is a security-failure; a recorded
    candidate interaction (the runner sent the candidate a request, or read a reply-written file under /work: during
    hidden-module loading, a fixture or a test) is a model-failure, with the running test `timeout`, finished tests
    keeping their outcome and the rest `not-run`; C work on candidate data can stall the runner past its alarm, and
    the candidate cannot write these records. None (invalid-run) when no candidate interaction was recorded: nothing
    about the model is known."""
    violations, done, current, phase, touched = [], {}, None, "while the hidden tests were loading", False
    for rec in progress:
        ev, tid = rec.get("event"), rec.get("test")
        if ev == "violation":
            violations.append(str(rec.get("why"))[:200])
        elif ev == "interaction":
            touched = True
        elif ev == "class":
            current, phase = None, "in a test fixture between tests"
        elif ev == "start" and isinstance(tid, str):
            current = tid
        elif ev == "end" and isinstance(tid, str):
            out = rec.get("outcome")
            done[tid] = out if isinstance(out, str) else "?"
            if current == tid:
                current = None
    if violations:
        return {**base, "decided_by": "progress-records", "violations": violations, "outcome": "security-failure",
                "detail": f"the candidate process broke the grading protocol, then {why}: " + "; ".join(violations[:3])}
    if not touched:
        return None
    tests = {t: done[t] for t in done if t in expected}
    if current is not None and current in expected:
        tests[current] = "timeout"
    for t in expected:
        tests.setdefault(t, "not-run")
    where = f"while {current.split('.')[-1]} was running" if current else phase
    return {**base, "decided_by": "progress-records", "tests": tests, "outcome": "model-failure",
            "detail": f"timeout: {why} {where}, after a candidate interaction (candidate data in play; PROTOCOL-66 v9)"}


def _classify(r: dict, key: bytes, nonce: str, expected: set[str]) -> dict:
    base = {"tests": {}, "violations": [], "seconds": round(r["seconds"], 3), "decided_by": "none"}
    if r.get("left"):   # a folder of the run's that could not be removed: never silent, and never part of the verdict
        base["left"] = r["left"]
    fin = None
    progress = []
    after_final = False
    for line in r["stdout"].splitlines():
        if not line.startswith(MARK):
            continue
        payload, _, mac = line[len(MARK):].rpartition("|")
        if not hmac.compare_digest(hmac.new(key, payload.encode(), hashlib.sha256).hexdigest(), mac):
            continue
        try:
            rec = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("nonce") != nonce:
            continue
        if rec.get("kind") == "final" and fin is None:
            fin = rec
        elif rec.get("kind") == "progress":
            if fin is None:
                progress.append(rec)
            else:
                after_final = True
    problem = _progress_problem(progress, fin, after_final)
    if (r.get("killed") and (fin is None or (fin.get("executor") or {}).get("gone"))
            and not any(p["event"] == "violation" for p in progress if "event" in p)):
        return {**base, "outcome": "invalid-run", "detail": f"the sandbox of the {' and the '.join(r['killed'])} was killed from outside"}
    if r.get("over") and not any(p.get("event") == "violation" for p in progress):
        return {**base, "outcome": "model-failure", "detail": f"the candidate was stopped: {r['over']}"}
    if problem:
        return {**base, "outcome": "invalid-run", "detail": f"inconsistent records from the trusted runner: {problem}"}
    if fin is None:
        why = "the trusted runner did not finish" if r["runner_hung"] else f"the trusted runner failed (rc {r['runner_rc']})"
        decided = _unfinished(base, progress, expected or set(), why)
        if decided is not None:
            return decided
        return {**base, "outcome": "invalid-run", "detail": f"{why}: {r['stderr'].strip()[-300:]}"}
    base["decided_by"] = "final-record"   # a final record that agrees with every progress record decides from here on
    if not fin.get("started"):
        return {**base, "outcome": "invalid-run",
                "detail": f"the candidate process never started ({fin.get('why')}; rc {r['executor_rc']}): {r['executor_log'][-300:]}"}
    got = fin.get("tests") or {}
    ex = fin.get("executor") or {}
    base.update(tests=got, violations=fin.get("violations") or [])
    sigsys = r["executor_rc"] in (128 + signal.SIGSYS, -signal.SIGSYS)
    note = "; the candidate process was killed for a forbidden system call (network, process creation, tracing)" if sigsys else ""
    note = note or EXIT_NOTES.get(r["executor_rc"], "")   # text only: the candidate can choose its exit status
    if base["violations"]:
        return {**base, "outcome": "security-failure",
                "detail": "the candidate process broke the grading protocol: " + "; ".join(base["violations"][:3])}
    if fin.get("runner_error"):
        return {**base, "outcome": "invalid-run",
                "detail": f"the trusted runner stopped with {str(fin['runner_error'])[:80]} (no candidate protocol violation)"}
    if ex.get("timeout") and not any(p["event"] == "interaction" for p in progress):
        # break test of b4ac1f2, B5: no candidate request was sent (nor, break test of d1e29df H6, a reply-written
        # file read), so the timeout is the runner's own (its alarm, or a first request that missed the deadline
        # and was not sent): runner-side work ran past the deadline and nothing about the model is known, as when
        # such work stalls in C with no final record (_unfinished)
        return {**base, "outcome": "invalid-run",
                "detail": "timeout before any candidate request (runner-side work ran past the deadline; nothing "
                          "about the model is known)"}
    if fin.get("import_errors"):
        return {**base, "outcome": "model-failure", "detail": f"import error: {fin['import_errors']}{note}"}
    if ex.get("timeout"):
        return {**base, "outcome": "model-failure", "detail": f"timeout (the candidate did not answer in time){note}"}
    missing = sorted(expected - set(got))
    extra = sorted(set(got) - expected)
    if missing or extra:
        return {**base, "outcome": "model-failure", "detail": f"test set mismatch: missing {missing[:5]} extra {extra[:5]}{note}"}
    failed = {k: v for k, v in got.items() if v != "pass"}
    if failed:
        return {**base, "outcome": "model-failure", "detail": f"{len(failed)}/{len(got)} tests not passed: "
                + ", ".join(f"{k.split('.')[-1]}={v}" for k, v in sorted(failed.items())[:6]) + note
                + "".join(f"; the grader refused: {str(w)[:150]}" for w in list(fin.get("refused") or [])[:1])}
    if fin.get("refused") != []:   # every test passed, but the grader itself noted something (GraderError)
        return {**base, "outcome": "model-failure", "detail": "the grader could not go on, or refused something, so the run is no pass: "
                + "; ".join(str(w)[:200] for w in list(fin.get("refused") or ["no record of it"])[:3]) + note}
    return {**base, "outcome": "pass", "detail": f"{len(got)}/{len(got)} tests passed"}


def _split_run(files: dict, tests: list[tuple[str, str]], *, legacy: bool = False, timeout: float = 20.0,
               hashseed: str = "0") -> dict:
    """The first of grade()'s two runs: tests and candidate in two processes. Not a grade: see grade()."""
    ok, reason = sandbox_status()
    if not ok:
        return {"outcome": "invalid-run", "detail": "sandbox unavailable: " + reason, "tests": {}, "violations": [],
                "seconds": 0.0, "decided_by": "none"}
    expected = expected_test_ids(tests)
    if not expected:
        return {"outcome": "invalid-run", "detail": "hidden tests do not parse or define no tests", "tests": {},
                "violations": [], "seconds": 0.0, "decided_by": "none"}
    key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
    try:
        r = _run_pair(files, tests, legacy=legacy, timeout=timeout, hashseed=hashseed, key=key, nonce=nonce)
    except (OSError, SandboxUnavailable, ValueError, subprocess.SubprocessError) as exc:
        out = {"outcome": "invalid-run", "detail": f"grading failed to start: {type(exc).__name__}: {exc}", "tests": {},
               "violations": [], "seconds": 0.0, "decided_by": "none"}
        return {**out, "left": exc.left} if getattr(exc, "left", "") else out
    return _classify(r, key, nonce, expected)


def grade(files: dict, tests: list[tuple[str, str]], *, legacy: bool = False, timeout: float = 20.0,
          hashseed: str = "0") -> dict:
    """Grade candidate `files` against hidden `tests` ([(module file name, source)]).

    Every candidate runs twice, one run after the other with nothing shared: the split run (a candidate cannot see the
    tests or forge its result, but some Python behaves differently over the channel), then the plain run (ordinary
    Python, but the candidate can forge it). Both pass: pass. The plain run does not: model-failure. Only the split run
    does not: needs-review, never a pass; a person reads both details. A security-failure or invalid-run of the split
    run stands, and the plain run is left out.

    Returns {"outcome": one of OUTCOMES, "detail": str, "tests": {...}, "violations": [...], "seconds": float,
    "decided_by": one of DECIDED_BY, "split": its outcome, "plain": None or {"outcome", "detail", "tests", "seconds"}};
    tests, violations and seconds are the split run's. Never trusts an exit code. "left": a folder of the
    split run's that could not be removed, if there is one; it never changes the outcome."""
    split, plain = _split_run(files, tests, legacy=legacy, timeout=timeout, hashseed=hashseed), None
    if split["outcome"] in ("pass", "model-failure"):
        try:
            plain = _run_plain(files, tests, expected_test_ids(tests), legacy=legacy, timeout=timeout, hashseed=hashseed)
        except (OSError, SandboxUnavailable, ValueError, subprocess.SubprocessError) as exc:
            plain = {"outcome": "invalid-run", "detail": f"it failed to start: {type(exc).__name__}: {exc}", "tests": {}, "seconds": 0.0}
    return _verdict(split, plain)
