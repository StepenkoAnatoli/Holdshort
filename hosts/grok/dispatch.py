#!/usr/bin/env python3
"""Bound dispatcher for the Grok host adapter: sends one request to a LOOPBACK MOCK only.

It refuses, before any request leaves and before any process starts, unless:
  * --base-url is plain http on 127.0.0.1 or [::1] (there is no default, and no real
    xAI or OpenRouter URL is ever accepted);
  * the brief and policy load (same bounds as route.py) and, decided again now, give a
    route other than blocked (gates.md binding item 3: recheck immediately before dispatch);
  * the decision file equals that fresh decision, including its decision-sha256 over
    brief + policy + decision (a changed brief, policy or decision is refused);
  * Gates 1-5 walked again at the real time (not the brief's "now") still pass and pick the
    same profile (a passed deadline or an expired fingerprint is refused);
  * the decision hash is not already in --ledger (replay is refused; the hash is
    recorded before the send, so a failed send still consumes it).

The send runs as a child under hosts/grok/route.py supervise() (tools/host_watchdog.py
--cleanup-on-exit) and ignores proxy settings. The child is an internal, single-use step,
the same design as the real-mode dispatcher of #187: after reserving the decision hash, the
parent writes the payload and an authorization (a random nonce, the decision hash, the
hashes of the brief, policy and payload) into a fresh private directory (0700; files
O_EXCL, 0600) and records it as issued in <ledger>.auth under a lock. The child accepts
exactly `--send-child <auth.json>`, opens everything without following symlinks, checks
ownership and modes, consumes the authorization atomically (single use, expiring), and
then decides again itself at the real time (Gates 1-5, same profile, the decision already
recorded as used), rebuilds the payload and requires it to equal the authorized one. Only
then does it send. Replay protection therefore holds at the child boundary: a child
started by hand, or a second child on the same authorization, sends nothing. What is left
between the child's recheck and the POST is local work only (hash comparisons and the
request object). Exit 0 sent, 3 refused, other non-zero the supervised send failed.
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import http.client
import importlib.util
import inspect
import ipaddress
import json
import os
import re
import secrets
import stat
import sys
import types
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REFUSED = 3
AUTH_SCHEMA = "holdshort-grok-dispatch-auth/1"
AUTH_TTL_S = 600
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
# Bounds on what dispatch reads back (GPT on 7e9564d): a ledger line is a 64-hex hash and its task id, or an
# "issued"/"consumed"/"outcome"/"committed" record, each at most 327 bytes. 16 MiB holds about 28,800 dispatches: each
# claims 582
# bytes of the auth ledger (and at most 194 of the ledger). Past either bound the ledger is refused, never read on.
# The child records at most RESPONSE_MAX_BYTES of reply (send_child) and a refusal of at most REFUSAL_REASON_MAX
# characters, so the parent reads both back within explicit limits.
LEDGER_MAX_BYTES = 16 * 1024 * 1024
LEDGER_LINE_MAX = 1024
LOCK_ATTEMPTS = 8
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")  # brief_route.TASK_ID, a decision's task-id (q26 pins it)
# Capacity (GPT on 8734a32 and eb817e9; break test of 46fa979): every reservation is a durable line in the ledger,
# and each later writes at most one "issued", one "consumed", one "outcome" (OUTCOME_LINE_BYTES at most) and one
# "committed" line to the
# auth ledger. _reserve() matches, under both writer locks, each reservation to its issued record and each issued nonce
# to its consumed and outcome records, counts the bytes still owed (reserved but not issued: all three; issued but
# neither consumed nor resolved: consumed + outcome; consumed but unresolved: outcome) and admits a new one only if the
# auth ledger plus all of that plus its own lines stays within LEDGER_MAX_BYTES. An auth ledger with a record that
# matches nothing in the ledger is refused. So a dispatch once reserved never fails for room. A reservation that never
# completes (refused or interrupted after the reservation) keeps its claim: capacity is lost, never overcommitted.
# The two files are one pair, bound by a generation (GPT on 26570ad and cf46401: rotating either file between a
# reservation and its issuance let a decision be issued twice, or the auth ledger be overbooked): a new pair's files
# both begin with the same "generation <32 hex>" record, written with the files and their directory flushed. A
# reservation is admitted under that generation, and its issuance and consumption require the pair to still hold it,
# under both locks. Files of two generations, or one file without its partner, are refused (nothing reserved, issued
# or sent): a ledger is started afresh by moving both files aside together.
GENERATION_LINE_BYTES = len("generation ") + 32 + 1
ISSUED_LINE_BYTES = len("issued ") + 32 + 1 + 64 + 1 + 64 + 1  # nonce, decision hash, auth hash, newline
CONSUMED_LINE_BYTES = len("consumed ") + 32 + 1
RESPONSE_MAX_BYTES = 1024 * 1024
# The terminal outcome of a dispatch: "outcome <nonce> <decision> <task id> <class> <http status> <response sha256>
# <response length> <request id> <cost>", one per nonce, appended under both locks and never removed. In mock mode the
# request id and cost are "-" (#187 adds them); a "closed" outcome has "-" for status, sha256 and length.
OUTCOME_CLASSES = ("closed", "completed", "unverified", "length")
OUTCOME_LINE_BYTES = (len("outcome ") + 32 + 1 + 64 + 1 + 128 + 1 + len("unverified") + 1 + 3 + 1 + 64 + 1
                      + len(str(RESPONSE_MAX_BYTES)) + 1 + 1 + 1 + 1 + 1)
# An outcome counts only with its commit marker, "committed <nonce>", appended under the same locks after the outcome's
# own flush succeeded (GPT on 31ce96a, F1): a line whose flush failed can stay visible, and a later flush that
# succeeds proves nothing about it (on Linux a failed fsync can drop the dirty pages and report a later fsync clean:
# "fsyncgate"). So an outcome without its marker never releases a task, and is never completed later: its dispatch
# stays unresolved for manual recovery. A marker whose own flush fails can only be lost by a crash, which fails closed.
COMMITTED_LINE_BYTES = len("committed ") + 32 + 1
REPAIR_ALLOWANCE = 1  # host_watchdog.REPAIR_ALLOWANCE_DEFAULT, the allowance route.supervise runs under (a test pins it)
# Job identity and resolution (owner decisions 2026-12-08, after the double-send check of c5e4566: a policy edit gave the
# same job a new decision hash, and after a lost response the watchdog's repair sent it again). A ledger reservation is
# the decision hash and the decision's task id, written together under both locks before anything is issued. Within a
# pair a task id has at most one unresolved dispatch: it is admitted again only when every earlier dispatch of it has a
# valid terminal outcome record, and with a fresh decision (a new hash; hashes and nonces stay used for good). The
# outcomes that resolve a dispatch, and release its task id: "closed" (the authorization closed for good before any
# request: by the child that consumed it and refused, or by the parent for one no child consumed), "completed" (HTTP
# 200, the whole body, a valid chat completion that passes local verification), "unverified" (the same, failing local
# verification) and "length" (a valid completion cut at its token limit). Anything else leaves the dispatch unresolved
# and its task id blocked: a lost connection, a timeout, a kill, a truncated or malformed body, a 200 carrying an error,
# any other status (502 and 504 included), an artifact that cannot be read, or a completion record that could not be
# written. Repairs: after "closed", "unverified" or "length" one more dispatch of the task may follow (REPAIR_ALLOWANCE,
# counted since the task's last "completed" outcome, whatever watchdog state directory asks); "completed" starts a new
# run. This guarantees client-side admission and replay safety within the authoritative ledger, not exactly-once
# execution at the provider.
REFUSAL_REASON_MAX = 4096
REFUSAL_MAX_BYTES = 64 * 1024


def _positive_int(value) -> bool:
    return type(value) is int and value > 0


def _exception_type(value) -> bool:
    return isinstance(value, type) and issubclass(value, Exception)


CALL_LAYERS_MAX = 64


def _call_layers(value):
    """Every object calling value goes through: value, then (in any order and nesting) a functools.partial's func,
    a __wrapped__ (functools.wraps), a bound method's __func__, a functools.partialmethod's func (also reached from
    the unbound method it creates, and from a __call__ that is one), and the __call__ its type defines in Python for any
    object that is not a class (a functools.partial subclass included: GPT on bde1039). A class is a layer but is
    not walked into. None for a cycle or more than CALL_LAYERS_MAX layers (GPT on 8734a32)."""
    # Depth-first with "active" (on the current path) and "done" (fully walked) sets (GPT on eb817e9): a layer
    # reached twice, such as a partial whose .func and .__wrapped__ are the same function, is walked once; only a
    # layer that reaches itself again while still active is a cycle. Every layer is kept alive in `layers`, so
    # its id() stays unique during the walk.
    layers, active, done = [], set(), set()

    def inner(v) -> list:
        found = []
        if isinstance(v, functools.partial):
            found.append(v.func)
        if inspect.ismethod(v):
            found.append(v.__func__)
        if inspect.getattr_static(v, "__wrapped__", None) is not None:
            found.append(getattr(v, "__wrapped__"))
        if isinstance(v, functools.partialmethod):
            found.append(v.func)
        # the unbound method functools makes for a partialmethod points back to it (named _partialmethod before 3.13,
        # __partialmethod__ from 3.13); before 3.13, inspect does not see through it (GPT on 6067c87)
        for marker in ("__partialmethod__", "_partialmethod"):
            pm = inspect.getattr_static(v, marker, None)
            if isinstance(pm, functools.partialmethod):
                found.append(pm.func)
        if not isinstance(v, type):
            call = inspect.getattr_static(type(v), "__call__", None)
            # a __call__ written in Python (or a class assigned as __call__); not a builtin slot such as
            # function.__call__ or functools.partial.__call__ (read statically, these are wrapper descriptors)
            if isinstance(call, functools.partialmethod):  # walk the function it invokes, not only its wrapper
                found.append(call.func)
            if call is not None and not isinstance(call, (types.WrapperDescriptorType, types.MethodWrapperType)):
                found.append(getattr(type(v), "__call__"))
        return [x for x in found if x is not None]

    def walk(v) -> bool:
        if id(v) in done:
            return True
        if id(v) in active or len(layers) >= CALL_LAYERS_MAX:  # a cycle, or too many layers
            return False
        active.add(id(v))
        layers.append(v)
        if not all(walk(x) for x in inner(v)):
            return False
        active.discard(id(v))
        done.add(id(v))
        return True
    return layers if walk(value) else None


def _synchronous(value) -> bool:
    """False unless calling value runs a synchronous function at every layer (GPT on 7e9564d, 8734a32 and bde1039):
    False for an async def, generator or async generator function at any layer _call_layers() finds, for a class at
    any layer (calling it constructs an instance: partial(cls), a wraps chain or a __call__ that reaches a class),
    and for layers that cycle or nest past CALL_LAYERS_MAX. A wrapper that hides an async function without
    __wrapped__ cannot be seen here; the siblings are trusted code of this checkout, and this check is for
    versions, not for disguise."""
    layers = _call_layers(value)
    if layers is None:
        return False
    return not any(isinstance(t, type) or inspect.iscoroutinefunction(t) or inspect.isgeneratorfunction(t)
                   or inspect.isasyncgenfunction(t) for t in layers)


def _accepts(*args, **kwargs):
    """A check that a value is a synchronous callable that takes the arguments dispatch.py passes it. A class is
    not accepted (GPT on eb817e9): calling it constructs an instance, and the helper contracts are functions whose
    results dispatch uses (a supervise class would make its "exit code" an object)."""
    def check(value) -> bool:
        if isinstance(value, type) or not callable(value) or not _synchronous(value):
            return False
        try:
            inspect.signature(value).bind(*args, **kwargs)
        except (TypeError, ValueError):  # ValueError: no signature to check
            return False
        return True
    return check


# What dispatch.py uses from each sibling, and how: a sibling of another version is refused at load, inside the
# refusal path, not met later as an AttributeError or a TypeError (H3 added br.DECISION_MAX_BYTES; GPT on bfd78ba
# and 9d89e01). This checks the interface, not the behaviour: a sibling is still trusted code of this checkout.
NEEDS = {
    "route.py": {"load_host_policy": ("a synchronous function of (path)", _accepts(None)),
                 "supervise": ("a synchronous function of (command, task_id, state, timeout, repair_exit_codes=)",
                               _accepts(None, None, None, None, repair_exit_codes=())),
                 "POLICY_MAX_BYTES": ("a positive int", _positive_int)},
    "brief_route.py": {"BriefError": ("an Exception subclass", _exception_type),
                       "BRIEF_MAX_BYTES": ("a positive int", _positive_int),
                       "DECISION_MAX_BYTES": ("a positive int", _positive_int),
                       "binding_hash": ("a synchronous function of (brief, policy, decision)", _accepts(None, None, None)),
                       "canonical": ("a synchronous function of (value)", _accepts(None)),
                       "decide": ("a synchronous function of (brief, policy) and of (brief, policy, now=)",
                                  lambda v: _accepts(None, None)(v) and _accepts(None, None, now=None)(v)),
                       "load_brief": ("a synchronous function of (path)", _accepts(None)),
                       "load_json_bounded": ("a synchronous function of (path, what, max_bytes)", _accepts(None, None, None))},
}


def _load(name: str, file: str):
    """Load a sibling module. Any failure (ImportError, SyntaxError, an error or SystemExit raised while it runs,
    a module without what NEEDS lists, or with it in another shape) is an OSError, so the parent and the child refuse through their existing
    OSError paths instead of a traceback or a silent exit. KeyboardInterrupt is not caught: an interrupt stays one."""
    try:
        spec = importlib.util.spec_from_file_location(name, HERE / file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        unusable = [f"it lacks {attr}" if not hasattr(module, attr) else f"{attr} is not {want}"
                    for attr, (want, ok) in NEEDS.get(file, {}).items()
                    if not hasattr(module, attr) or not ok(getattr(module, attr))]
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - re-raised as the one type both callers handle
        raise OSError(f"cannot load {file}: {type(exc).__name__}: {exc}") from exc
    if unusable:
        raise OSError(f"cannot load {file}: {'; '.join(unusable)} (a version this dispatcher cannot use)")
    return module


def shown(text) -> str:
    """brief-, policy- and reply-derived text printed on one line, controls escaped: the same escaping as
    brief_route.shown() and route.shown(), kept here so that printing a refusal never depends on loading a module
    (an error loading brief_route.py is itself what a refusal may have to report; break test of 993e637)."""
    return "".join("\\\\" if ch == "\\" else ch if ch.isprintable()
                   else ch.encode("unicode_escape", "backslashreplace").decode("ascii") for ch in str(text))


def loopback_problem(url: str):
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError as exc:
        return f"base URL is not a URL: {exc}"
    if u.scheme != "http":
        return "base URL must be plain http to a loopback mock (real endpoints are out of scope)"
    if u.username or u.password or u.query or u.fragment or u.path not in ("", "/"):
        return "base URL must be http://127.0.0.1:<port> with nothing else"
    try:
        ip = ipaddress.ip_address(u.hostname or "")
    except ValueError:
        return f"base URL host {u.hostname!r} is not a loopback IP literal (names are refused)"
    if not ip.is_loopback or str(ip) not in ("127.0.0.1", "::1"):
        return f"base URL host {u.hostname} is not 127.0.0.1 or ::1"
    if port is None:
        return "base URL needs an explicit port"
    return None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha(path: Path, what: str, limit: int) -> str:
    """sha256 of the regular file at path, read as brief_route and route.py read it: O_NONBLOCK (a FIFO swapped in
    does not block the open), the descriptor's own fstat(), and never more than limit + 1 bytes. Anything else is
    an OSError, which both callers turn into a refusal (GPT on 9d89e01: these reads were unbounded)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{what} is not a regular file: {path}")
        digest, left = hashlib.sha256(), limit + 1
        while left:
            chunk = os.read(fd, min(left, 1 << 16))
            if not chunk:
                break
            digest.update(chunk)
            left -= len(chunk)
        if not left:
            raise OSError(f"{what} exceeds {limit} bytes: {path}")
        return digest.hexdigest()
    finally:
        os.close(fd)


def _file_shas(args) -> tuple[str, str]:
    """The brief's and the policy's file hashes, each within its loader's bound."""
    route, br = _load("grok_route", "route.py"), _load("grok_brief_route", "brief_route.py")
    return (_file_sha(args.brief, "brief", br.BRIEF_MAX_BYTES),
            _file_sha(args.policy, "policy", route.POLICY_MAX_BYTES))


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _names_locked(path: Path, st) -> bool:
    try:
        now = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino)


@contextlib.contextmanager
def _flocked(*paths: Path, create: bool = True):
    """Lock each ledger file and yield its verified descriptor (one path: the descriptor; several: a tuple in the order
    of paths). Scan and append through it, never by name (GPT on 8a875d0). create=False is the read-only mode: a missing
    file is an OSError, on every attempt, and no name is ever created (GPT on 5a92f77, F1: a read-only report recreated
    a pair moved aside for recovery)."""
    try:
        import fcntl
    except ImportError as exc:  # Windows: refused here, before the reservation and before the supervisor runs
        raise OSError("cross-process locking (fcntl.flock) is unavailable; refusing") from exc
    # So on Windows this dispatcher never reaches the supervisor's report or state writes; its preflight only takes
    # and releases the supervisor's lock (README, "Known limits on Windows"; owner decision, 2026-12-08).
    # The lock is on the ledger file itself, not on a separate "<ledger>.lock" (break test of 46fa979): a lock file
    # holds no data, so removing a "stale" one while it is held let a second dispatch lock a new file and reserve
    # the same hash. After the locks each path must still name its locked file (it may have been rotated between
    # the open and the flock); otherwise the locks are dropped and taken again on the files the paths now name.
    # Several files are locked in one order for every caller, by (device, inode), never by role: two dispatches whose
    # ledger and auth ledger are the same two files with the roles reversed (hard links) would otherwise each hold one
    # and wait forever for the other (GPT on 26570ad, 3). The same file under two of the names is refused before any
    # flock: a second open file description would wait forever for this process's own lock (GPT on 1d5ac28, F2).
    # A missing file is created only for a new pair: when every file that exists is empty. Beside a file that holds
    # records it is refused and left missing, before anything is created or validated (GPT on bd4bff0, F8): the pair
    # is incomplete, whatever its format.
    flags = os.O_RDWR | os.O_APPEND | O_NOFOLLOW | O_NONBLOCK
    for _ in range(LOCK_ATTEMPTS):
        fds, sts, locked, held = [], [], [], False
        try:
            slots, missing = [], []
            for path in paths:
                try:
                    fd = os.open(path, flags)
                except FileNotFoundError:
                    slots.append(None)
                    missing.append(path)
                    continue
                fds.append(fd)
                slots.append(fd)
                # each opened file is checked by its descriptor before any lock: a blocking flock on an unsafe file
                # another process holds would otherwise wait before the refusal (GPT on 2a5f51f, 1)
                prob = _ledger_file_problem(os.fstat(fd), path)
                if prob:
                    raise OSError(prob)
            if missing and not create:
                raise OSError(f"ledger files {', '.join(map(str, missing))} do not exist; the read-only snapshot creates "
                              "nothing; refusing")
            if missing:
                held_records = [(path, fd) for path, fd in zip(paths, slots)
                                if fd is not None and os.fstat(fd).st_size]
                if held_records:
                    # the "missing" observation may predate another dispatch creating the whole pair (GPT on ee48513,
                    # F3): it is confirmed only under the populated files' locks (a writer holds them, and creates both
                    # names before it writes), with their names still theirs and the missing path still missing;
                    # otherwise this is a new snapshot, nothing created
                    for i in sorted((fds.index(fd) for _, fd in held_records),
                                    key=lambda i: (os.fstat(fds[i]).st_dev, os.fstat(fds[i]).st_ino)):
                        fcntl.flock(fds[i], fcntl.LOCK_EX)
                        locked.append(i)
                    if (not all(_names_locked(path, os.fstat(fd)) for path, fd in held_records)
                            or any(os.path.lexists(m) for m in missing)):
                        snapshot, snapshot_locked = fds[:], locked[:]
                        fds.clear()  # released here, so an error from it never releases them twice
                        locked.clear()
                        _release(fcntl, snapshot, snapshot_locked)
                        continue
                    raise OSError(f"ledger files {', '.join(map(str, paths))} are not a complete pair: "
                                  f"{', '.join(map(str, missing))} does not exist beside "
                                  f"{', '.join(str(path) for path, _ in held_records)}, which holds records (the two "
                                  "files are created, kept and moved aside together); nothing created; refusing")
                for i, path in enumerate(paths):
                    if slots[i] is None:
                        slots[i] = os.open(path, flags | os.O_CREAT, 0o600)
                        fds.append(slots[i])
            fds[:] = slots
            for path, fd in zip(paths, fds):
                st = os.fstat(fd)
                prob = _ledger_file_problem(st, path)
                if prob:
                    raise OSError(prob)
                if any((s.st_dev, s.st_ino) == (st.st_dev, st.st_ino) for s in sts):
                    raise OSError(f"ledger {path.name} is the same file as the ledger locked with it (another name for "
                                  "it); refusing")
                sts.append(st)
            for i in sorted(range(len(fds)), key=lambda i: (sts[i].st_dev, sts[i].st_ino)):
                fcntl.flock(fds[i], fcntl.LOCK_EX)
                locked.append(i)
            held = all(_names_locked(path, st) for path, st in zip(paths, sts))
            if held:
                yield fds[0] if len(fds) == 1 else tuple(fds)
        except BaseException:
            _release(fcntl, fds, locked, quiet=True)  # an error in flight is the one reported
            raise
        _release(fcntl, fds, locked)
        if held:
            return
    raise OSError(f"ledger {paths[0].name} kept being replaced while it was locked; refusing")


def _release(fcntl, fds: list, locked: list, quiet: bool = False) -> None:
    """Unlock and close every descriptor, each attempted whatever the others did, and never one twice: after a close
    error the number may already belong to another file (GPT on cf46401, 7: an EIO from the first close left the
    second open). The first error is raised afterwards, unless quiet (another error is already being reported). An
    interruption (any exception that is not an OSError) does not stop the others either: the first one is raised after
    every step was attempted, quiet or not (GPT on 2a5f51f, 3: one in the first unlock skipped every close, so a
    caller that caught it kept a locked descriptor)."""
    first, interrupted = None, None
    for i in reversed(locked):
        try:
            fcntl.flock(fds[i], fcntl.LOCK_UN)
        except OSError as exc:
            first = first or exc
        except BaseException as exc:
            interrupted = interrupted or exc
    for fd in fds:
        try:
            os.close(fd)
        except OSError as exc:
            first = first or exc
        except BaseException as exc:
            interrupted = interrupted or exc
    if interrupted is not None:
        raise interrupted
    if first is not None and not quiet:
        raise first


def _ledger_file_problem(st, path: Path):
    """Why a ledger (or auth ledger) file is not trusted, or None (break test of 46fa979, H5): it must be a regular
    file of this user that group and others cannot write, the same rule _read_private applies to the hand-off
    files. Another user who owns or can write it could truncate it (a replay) or plant records."""
    if not stat.S_ISREG(st.st_mode):
        return f"ledger {path.name} is not a regular file; refusing"
    if (hasattr(os, "getuid") and st.st_uid != os.getuid()) or st.st_mode & 0o022:
        return (f"ledger {path.name} is not this user's own file, or group or others can write it (owner uid "
                f"{st.st_uid}, mode {stat.S_IMODE(st.st_mode):o}); refusing")
    return None


def _ledger_entry(raw: bytes, path: Path) -> list[str]:
    if len(raw) > LEDGER_LINE_MAX:
        raise OSError(f"ledger {path.name} has a line longer than {LEDGER_LINE_MAX} bytes; refusing")
    try:
        return raw.decode("utf-8").split()
    except UnicodeDecodeError:
        raise OSError(f"ledger {path.name} is not valid UTF-8; refusing") from None


def _ledger_scan(path: Path, visit=None, terminated: bool = False, fd: int | None = None, exact: bool = False) -> int:
    """Read the whole ledger in chunks and call visit(parts) for each non-blank entry; return its size in bytes
    (0 if it does not exist). Nothing is kept per line, so memory is bounded by the chunk and LEDGER_LINE_MAX, not
    by the ledger (GPT on 8734a32: blank lines were kept as empty entries). A regular file only (never through a
    symlink, O_NONBLOCK so a FIFO does not block the open), never past LEDGER_MAX_BYTES, no line over
    LEDGER_LINE_MAX, valid UTF-8 throughout. Anything else is an OSError, which every caller turns into a refusal.
    terminated=True also refuses a last line without its newline (GPT on eb817e9): an interrupted write leaves one,
    and the next append would join it to the new record.
    fd: a descriptor _flocked() verified and holds; the scan then reads it (from offset 0, os.pread) instead of
    opening the path, so it reads the locked file even if the path is renamed or replaced meanwhile (GPT on
    8a875d0). Without fd (verify()'s advisory check, outside the lock) the path is opened and read.
    exact=True (the pair's strict read, _read_pair) also refuses any line that is not exactly a record as this
    dispatcher writes it, its fields joined by single spaces: a blank line, spaces around or inside, a carriage return
    (GPT on cf46401, 8: blank lines were skipped before the validators saw them, so an extra one was admitted)."""
    own = fd is None
    if own:
        try:
            fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_NONBLOCK)  # never through a symlink (OSError)
        except FileNotFoundError:
            return 0
    pending, total = b"", 0

    def entry(raw: bytes) -> None:
        parts = _ledger_entry(raw, path)
        if exact and (not parts or raw != " ".join(parts).encode("utf-8")):
            raise OSError(f"ledger {path.name} has a line this dispatcher did not write: {raw[:80]!r}; refusing")
        if parts and visit is not None:
            visit(parts)
    try:
        prob = _ledger_file_problem(os.fstat(fd), path)
        if prob:
            raise OSError(prob)
        while True:
            chunk = os.read(fd, 1 << 16) if own else os.pread(fd, 1 << 16, total)
            if not chunk:
                break
            total += len(chunk)
            if total > LEDGER_MAX_BYTES:
                raise OSError(f"ledger {path.name} exceeds {LEDGER_MAX_BYTES} bytes; refusing")
            start, data = 0, pending + chunk
            while True:
                end = data.find(b"\n", start)
                if end < 0:
                    break
                entry(data[start:end])
                start = end + 1
            pending = data[start:]
            if len(pending) > LEDGER_LINE_MAX:  # a line still growing past the bound: stop reading
                raise OSError(f"ledger {path.name} has a line longer than {LEDGER_LINE_MAX} bytes; refusing")
        if terminated and pending:
            raise OSError(f"ledger {path.name} ends without a newline (an interrupted write?); refusing")
        if pending:  # the end of the file is not a line of its own
            entry(pending)
    finally:
        if own:
            os.close(fd)
    return total


def _ledger_has(path: Path, h: str) -> bool:
    found = []
    _ledger_scan(path, lambda parts: found or (parts[:1] == [h] and found.append(True)))
    return bool(found)


def _append_line(path: Path, line: str, fd: int) -> None:
    """Append one line through fd, the descriptor _flocked() verified and holds (opened O_APPEND), never by name: the
    record goes to the locked file even if the path is renamed or replaced meanwhile (GPT on 8a875d0). Never takes
    the ledger past LEDGER_MAX_BYTES (it is then refused, not written), so a later read is never refused for an
    append this process made. A ledger whose last line has no newline is refused, not appended to: the new record
    would be joined to it (GPT on eb817e9)."""
    data = (line + "\n").encode("utf-8")
    st = os.fstat(fd)
    prob = _ledger_file_problem(st, path)
    if prob:
        raise OSError(prob)
    if st.st_size + len(data) > LEDGER_MAX_BYTES:
        raise OSError(f"ledger {path.name} is full ({st.st_size} bytes; the bound is {LEDGER_MAX_BYTES}); refusing")
    if st.st_size and os.pread(fd, 1, st.st_size - 1) != b"\n":
        raise OSError(f"ledger {path.name} ends without a newline (an interrupted write?); refusing")
    view = memoryview(data)
    while view:  # O_APPEND: each write goes to the end of the locked file
        view = view[os.write(fd, view):]
    os.fsync(fd)


def _auth_ledger(ledger: Path) -> Path:
    return ledger.with_name(ledger.name + ".auth")


def _attempt(step):
    """Run one cleanup step once: what it raised (an interruption too), or None; the caller raises what must not be
    swallowed after every cleanup was attempted (GPT on c5e4566, F6)."""
    try:
        step()
    except BaseException as exc:
        return exc
    return None


def _sync_dir(d: Path) -> None:
    """Flush a directory, so names created in it survive a lost machine (POSIX; Windows refuses earlier, at the
    lock)."""
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync_dir_chain(d: Path) -> None:
    """Flush d, then publish each component of its real path in the directory holding it (GPT on bd4bff0, F3: with
    --state-dir run/new --ledger run/new/ledger.txt the dispatcher creates new, and a flush of new alone leaves the name
    new in run unpublished). Upward until a mount point, or a directory this process cannot write: no component in
    it, nor above it, was created by this dispatcher (it creates directories top-down, writable by their owner)."""
    cur = Path(os.path.realpath(d))
    _sync_dir(cur)
    while True:
        parent = cur.parent
        if parent == cur or os.path.ismount(cur) or not os.access(parent, os.W_OK):
            return
        _sync_dir(parent)
        cur = parent


def _read_pair(path: Path, ledger_fd: int, auth_fd: int):
    """Read the ledger pair through the descriptors _flocked() holds, strictly: None for a new pair (both files empty),
    else a namespace (generation, reserved, jobs, issued, consumed, outcomes, ledger_size, auth_size). Both files must
    begin with the same "generation <32 hex>" record (see Capacity); after it the ledger holds one reservation per line,
    "<64-hex decision hash> <task id>" (see Job identity), each decision reserved once, and the auth ledger only the
    records this dispatcher writes, in order: "issued <32 hex nonce> <64 hex decision> <64 hex auth.json sha256>" (a new
    nonce, a decision not issued before), "consumed <nonce>" (an issued nonce, neither consumed nor resolved) and
    "outcome ..." (see Job identity: an issued nonce not resolved before, its decision and task id as issued and
    reserved, a "closed" one before or without its consumption, any other only after it) and "committed <nonce>" (its
    outcome's commit marker, once, as the very next record after that outcome). Every issued decision must be
    reserved in the ledger. Anything else
    is an OSError: the pair is not one this dispatcher wrote, and nothing below could hold. Memory: one set entry per
    line of the 16 MiB files."""
    auth_path = _auth_ledger(path)
    issued, consumed, outcomes, issued_decisions, reserved, jobs, task_of = {}, set(), {}, set(), set(), {}, {}
    committed, previous = set(), []  # previous: the auth record read last
    agen, lgen = [], []

    def generation(name, parts, box):
        if box:
            return False
        if len(parts) == 2 and parts[0] == "generation" and HEX32.fullmatch(parts[1]):
            box.append(parts[1])
            return True
        raise OSError(f"ledger {name} does not begin with its pair's generation record: {' '.join(parts)[:80]!r}; "
                      "refusing")

    def auth_entry(parts):
        last = previous[0] if previous else None
        previous[:] = [parts]
        if generation(auth_path.name, parts, agen):
            return
        if (len(parts) == 4 and parts[0] == "issued" and HEX32.fullmatch(parts[1]) and HEX64.fullmatch(parts[2])
                and HEX64.fullmatch(parts[3]) and parts[1] not in issued and parts[2] not in issued_decisions):
            issued[parts[1]] = (parts[2], parts[3])
            issued_decisions.add(parts[2])
        elif (len(parts) == 2 and parts[0] == "consumed" and parts[1] in issued and parts[1] not in consumed
              and parts[1] not in outcomes):
            consumed.add(parts[1])
        elif _outcome_ok(parts, issued, consumed, outcomes):
            outcomes[parts[1]] = types.SimpleNamespace(decision=parts[2], task=parts[3], cls=parts[4], status=parts[5],
                                                       sha256=parts[6], length=parts[7])
        elif (len(parts) == 2 and parts[0] == "committed" and parts[1] in outcomes and parts[1] not in committed
              and last is not None and last[:2] == ["outcome", parts[1]]):
            # the writer holds both locks across an outcome and its marker: a marker follows its own outcome at once,
            # never after another record (GPT on bd4bff0, F5)
            committed.add(parts[1])
        else:
            raise OSError(f"auth ledger {auth_path.name} has a record this dispatcher did not write (or wrote twice): "
                          f"{' '.join(parts)[:80]!r}; refusing")

    def ledger_entry(parts):
        # one reservation per line, a decision hash and its task id, each decision reserved once (GPT on 26570ad, 7)
        if generation(path.name, parts, lgen):
            return
        if len(parts) != 2 or not HEX64.fullmatch(parts[0]) or not TASK_ID.fullmatch(parts[1]) or parts[0] in reserved:
            raise OSError(f"ledger {path.name} has a record this dispatcher did not write (or wrote twice): "
                          f"{' '.join(parts)[:80]!r}; refusing")
        reserved.add(parts[0])
        jobs.setdefault(parts[1], []).append(parts[0])
        task_of[parts[0]] = parts[1]
    if _legacy_pair(path, ledger_fd, auth_fd):
        raise OSError(f"ledger pair {path} and {auth_path} is in the format written before ledger generations "
                      "(legacy), which this dispatcher does not migrate: stop every dispatcher using it, then follow "
                      "\"Legacy and full ledgers\" in hosts/grok/README.md (offline); nothing reserved, issued or "
                      "sent; refusing")
    auth_size = _ledger_scan(auth_path, auth_entry, terminated=True, fd=auth_fd, exact=True)
    ledger_size = _ledger_scan(path, ledger_entry, terminated=True, fd=ledger_fd, exact=True)
    if not ledger_size and not auth_size:
        return None
    if not lgen or not agen:
        lone = (agen and not ledger_size and auth_size == GENERATION_LINE_BYTES) or \
               (lgen and not auth_size and ledger_size == GENERATION_LINE_BYTES)
        raise OSError(f"ledger {path.name} and {auth_path.name} are not a complete pair (one has no generation "
                      "record): the two files are created, kept and moved aside together"
                      + ("; one holds nothing but its generation record and the other is empty, which an interrupted "
                         "start of a new pair also leaves (see hosts/grok/README.md)" if lone else "") + "; refusing")
    if lgen[0] != agen[0]:
        raise OSError(f"ledger {path.name} and {auth_path.name} are not one pair (their generations differ): the two "
                      "files are created, kept and moved aside together; refusing")
    for o in outcomes.values():  # an outcome names the task its decision was reserved for, or the pair is contradictory
        if task_of.get(o.decision) != o.task:
            raise OSError(f"auth ledger {auth_path.name} records an outcome for task {o.task} whose decision "
                          f"{o.decision} is not reserved for it in {path.name}; refusing")
    if not issued_decisions <= reserved:
        raise OSError(f"auth ledger {auth_path.name} records issues for decisions that are not reserved in {path.name} "
                      "(was the ledger replaced without its .auth?); refusing")
    return types.SimpleNamespace(generation=lgen[0], reserved=reserved, jobs=jobs, issued=issued, consumed=consumed,
                                 outcomes=outcomes, committed=committed, ledger_size=ledger_size, auth_size=auth_size)


DECIMAL = re.compile(r"0|[1-9][0-9]{0,15}")
# The shortest body classify() accepts for each terminal class, so a recorded length below it cannot describe a real
# response (GPT on bd4bff0, F9: a "completed" record of 0 or 10 bytes was accepted). A test pins each to classify().
MIN_RESPONSE_BODIES = {
    "completed": {"mock": True, "choices": [{"message": {"content": ""}}]},
    "unverified": {"choices": [{"message": {"content": ""}}]},
    "length": {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
}
MIN_RESPONSE_BYTES = {cls: len(json.dumps(body, separators=(",", ":"))) for cls, body in MIN_RESPONSE_BODIES.items()}


def _outcome_ok(parts, issued, consumed, outcomes) -> bool:
    """Whether parts is an outcome record this dispatcher writes, for an issued nonce not resolved before (see Job
    identity and _outcome_line)."""
    if len(parts) != 10 or parts[0] != "outcome" or not HEX32.fullmatch(parts[1]) or parts[1] not in issued:
        return False
    nonce, decision, task, cls, status, digest, length, request_id, cost = parts[1:]
    if nonce in outcomes or issued[nonce][0] != decision or not TASK_ID.fullmatch(task) or cls not in OUTCOME_CLASSES:
        return False
    if (request_id, cost) != ("-", "-"):  # mock mode records neither (#187 adds them)
        return False
    if cls == "closed":
        return (status, digest, length) == ("-", "-", "-")
    return (nonce in consumed and status == "200" and HEX64.fullmatch(digest) is not None
            and DECIMAL.fullmatch(length) is not None and MIN_RESPONSE_BYTES[cls] <= int(length) <= RESPONSE_MAX_BYTES)


def _outcome_line(nonce: str, decision: str, task: str, cls: str, status: str = "-", digest: str = "-",
                  length: str = "-") -> str:
    return f"outcome {nonce} {decision} {task} {cls} {status} {digest} {length} - -"


def _job_problem(pair, job: str, path: Path):
    """Why the task id job may not be admitted again in this pair (see Job identity and resolution), or None: an earlier
    dispatch of it without a terminal outcome, or a repair allowance already used since its last "completed" outcome
    (counted from the ledger, so a new watchdog state directory never restores it)."""
    nonce_of = {d: n for n, (d, _) in pair.issued.items()}
    since_completed = 0
    for d in pair.jobs.get(job, []):
        n = nonce_of.get(d)
        o = pair.outcomes.get(n) if n is not None and n in pair.committed else None
        if o is None:
            unknown = n is not None and n in pair.consumed
            state = ("reserved and never issued (another dispatch may be issuing it, or stopped there)" if n is None else
                     "recorded with an outcome whose commit marker is missing (its flush failed or was interrupted, so "
                     "the record is not known to be durable)" if n in pair.outcomes else
                     "issued and not yet used (a child may still send it)" if not unknown else
                     "used by a child, with no terminal outcome recorded: its request may have been sent (the outcome "
                     "is unknown)")
            return (("outcome unknown — job blocked: " if unknown else "job blocked: ")
                    + f"task {job} has an unresolved dispatch in ledger {path.name}: decision {d}"
                    + (f" (nonce {n})" if n is not None else "") + f" is {state}; a task id has at most one unresolved "
                    "dispatch, and is admitted again only after a terminal outcome is recorded; there is no automatic "
                    'reconcile (see "Recovering an unresolved dispatch" in hosts/grok/README.md)')
        since_completed = 0 if o.cls == "completed" else since_completed + 1
    if since_completed > REPAIR_ALLOWANCE:
        return (f"task {job} has used its repair allowance in ledger {path.name}: {since_completed} dispatches since "
                f"its last completed one ended without a verified response (the first and {REPAIR_ALLOWANCE} repair); a "
                "new watchdog state directory does not restore it (see hosts/grok/README.md)")
    return None


class _NotLegacy(Exception):
    """A record that the format before generations would not hold (see _legacy_pair)."""


def _legacy_pair(path: Path, ledger_fd: int, auth_fd: int) -> bool:
    """Whether the pair is one this dispatcher wrote before ledger generations (owner decision 2026-12-08: refused, not
    migrated; hosts/grok/README.md), validated whole (GPT on 31ce96a, F4: a valid first line made a damaged pair look
    intact): neither file begins with a generation record, not both are empty, and every record is one that format
    writes, in order and consistent: the ledger one bare 64-hex decision hash per line, each once; the auth ledger
    "issued <32 hex> <64 hex> <64 hex>" (a new nonce, a decision not issued before and reserved in the ledger) and
    "consumed <nonce>" (an issued, unconsumed nonce); every line ends with its newline. Read through the locked
    descriptors within the same bounds as _read_pair. Anything else is damaged or incomplete, refused as such."""
    first = []
    for fd in (ledger_fd, auth_fd):
        head = os.pread(fd, LEDGER_LINE_MAX + 1, 0)
        first.append(head.split(b"\n", 1)[0].decode("utf-8", "replace") if head else None)
    if first == [None, None] or any(f is not None and f.startswith("generation ") for f in first):
        return False
    reserved, issued, consumed, issued_decisions = set(), set(), set(), set()

    def led(parts):
        if len(parts) != 1 or not HEX64.fullmatch(parts[0]) or parts[0] in reserved:
            raise _NotLegacy
        reserved.add(parts[0])

    def auth(parts):
        if (len(parts) == 4 and parts[0] == "issued" and HEX32.fullmatch(parts[1]) and HEX64.fullmatch(parts[2])
                and HEX64.fullmatch(parts[3]) and parts[1] not in issued and parts[2] not in issued_decisions):
            issued.add(parts[1])
            issued_decisions.add(parts[2])
        elif len(parts) == 2 and parts[0] == "consumed" and parts[1] in issued and parts[1] not in consumed:
            consumed.add(parts[1])
        else:
            raise _NotLegacy
    try:
        _ledger_scan(path, led, terminated=True, fd=ledger_fd, exact=True)
        _ledger_scan(_auth_ledger(path), auth, terminated=True, fd=auth_fd, exact=True)
    except (_NotLegacy, OSError):
        return False
    return issued_decisions <= reserved


def _reserve(path: Path, h: str, job: str):
    """Atomically check and record the decision hash: the pair's generation (a str), or None when the decision was
    already used. Under both writer locks (taken together by _flocked, in (device, inode) order) it reads the pair
    (_read_pair; a new pair is created: both files begin with one new generation record, flushed with their
    directory and each directory on the way to it, GPT on cf46401, 4 and on bd4bff0, F3; a pair holding nothing but
    those records is flushed again, files and directories, before its first reservation, so a retry after a failed
    flush never skips it, GPT on c5e4566, F2), counts what
    earlier reservations still owe the auth ledger (see Capacity) and
    refuses (OSError) before recording anything when this dispatch would not fit: a full ledger refuses here, never
    after the hash is reserved or the child started. The generation returned is the one the issuance must find.
    job, the decision's task id, is reserved with the hash in one line; a task id with an earlier dispatch not known to
    have stopped before its request is refused (OSError) before anything is recorded (see Job identity)."""
    auth_path = _auth_ledger(path)
    with _flocked(path, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(path, ledger_fd, auth_fd)
        if pair is None:
            gen = secrets.token_hex(16)
            _append_line(auth_path, f"generation {gen}", auth_fd)  # each flushed as it is written
            _append_line(path, f"generation {gen}", ledger_fd)
            _sync_dir_chain(path.parent)  # the pair's names, and the directories on the way to them
            pair = types.SimpleNamespace(generation=gen, reserved=set(), jobs={}, issued={}, consumed=set(),
                                         outcomes={}, committed=set(), ledger_size=GENERATION_LINE_BYTES,
                                         auth_size=GENERATION_LINE_BYTES)
        elif not pair.reserved:  # only the generation records: their flush may have failed (GPT on c5e4566, F2)
            os.fsync(auth_fd)
            os.fsync(ledger_fd)
            _sync_dir_chain(path.parent)
        if h in pair.reserved:
            return None
        if not TASK_ID.fullmatch(job):
            raise OSError(f"task id {job[:140]!r} is not a valid task id; refusing")
        blocked = _job_problem(pair, job, path)
        if blocked:
            raise OSError(blocked)
        line = f"{h} {job}"
        unissued = len(pair.reserved - {d for d, _ in pair.issued.values()})
        unconsumed = len([n for n in pair.issued if n not in pair.consumed and n not in pair.outcomes])
        unresolved = len([n for n in pair.consumed if n not in pair.outcomes])
        uncommitted = len([n for n in pair.outcomes if n not in pair.committed])
        resolution = OUTCOME_LINE_BYTES + COMMITTED_LINE_BYTES
        owed = (unissued * (ISSUED_LINE_BYTES + CONSUMED_LINE_BYTES + resolution)
                + unconsumed * (CONSUMED_LINE_BYTES + resolution) + unresolved * resolution
                + uncommitted * COMMITTED_LINE_BYTES)
        own = ISSUED_LINE_BYTES + CONSUMED_LINE_BYTES + resolution
        if pair.ledger_size + len(line) + 1 > LEDGER_MAX_BYTES or \
                pair.auth_size + owed + own > LEDGER_MAX_BYTES:
            raise OSError(f"ledger {path.name} is full for new dispatches (ledger {pair.ledger_size} bytes; auth "
                          f"ledger {pair.auth_size} bytes plus {owed} owed to earlier reservations; the bound is "
                          f"{LEDGER_MAX_BYTES}): start a new ledger pair (move both files aside together)")
        _append_line(path, line, ledger_fd)
    return pair.generation


WATCHDOG_STATE = "watchdog-state.json"


WATCHDOG_FILE = str(HERE.parents[1] / "tools" / "host_watchdog.py")
NEEDS[WATCHDOG_FILE] = {
    "_TaskLock": ("a class", lambda v: isinstance(v, type)),
    "load_state": ("a synchronous function of (path, task_id)", _accepts(None, None)),
    "timeout_problem": ("a synchronous function of (timeout)", _accepts(None)),
    "state_write_problem": ("a synchronous function of (path)", _accepts(None)),
    "supervisor_paths": ("a synchronous function of (state)", _accepts(None)),
    "state_name_problem": ("a synchronous function of (state)", _accepts(None)),
    "SIBLING_PREFIX": ("a str", lambda v: type(v) is str and v != ""),
    "SIBLING_SUFFIX": ("a str", lambda v: type(v) is str and v != ""),
    "SIBLING_HEX": ("an int", lambda v: type(v) is int and v > 0),
    "repair_exhausted": ("a synchronous function of (state, allowance)", _accepts(None, None)),
    "REPAIR_ALLOWANCE_DEFAULT": ("an int", lambda v: type(v) is int and v >= 0),
}


def _name_key(name: str) -> str:
    """A file name as a case-insensitive or normalising filesystem compares it: Unicode decomposition (NFD), then case
    folding."""
    return unicodedata.normalize("NFD", name).casefold()


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:  # one is absent: compare where they would be
        return _name_key(os.path.realpath(a)) == _name_key(os.path.realpath(b))


def _one_place(a: Path, b: Path) -> bool:
    """Whether a and b can name the same file: the same existing file (os.path.samefile, so another name for it, such
    as a hard link, counts) or, when either is absent, the same directory and the same name under _name_key (a
    case-insensitive or normalising filesystem would make them one). Conservative: on a case-sensitive filesystem two
    names that differ only in case count too while either is absent."""
    if os.path.lexists(a) and os.path.lexists(b):
        try:
            return os.path.samefile(a, b)
        except OSError:  # a dangling link: compare the names
            pass
    return _same_dir(a.parent, b.parent) and _name_key(a.name) == _name_key(b.name)


def _ledger_clash(wd, state: Path, ledger: Path):
    """Why the replay ledger (or its auth ledger) is one of the supervisor's files for this state, or None (GPT on
    a723774, F2: a ledger naming the absent watchdog-state.json was created there by the reservation, and the
    watchdog then refused a "state" holding a decision hash, after the decision was burned). Compared with every path
    the watchdog creates or replaces (wd.supervisor_paths: the state, its lock, the default escalation packages) by
    _one_place, and with the names of its temporary files in the state's directory (exactly wd.SIBLING_PREFIX,
    wd.SIBLING_HEX hex digits, wd.SIBLING_SUFFIX, under _name_key)."""
    sibling = re.compile(re.escape(_name_key(wd.SIBLING_PREFIX)) + f"[0-9a-f]{{{wd.SIBLING_HEX}}}"
                         + re.escape(_name_key(wd.SIBLING_SUFFIX)))
    for led in (ledger, _auth_ledger(ledger)):
        for own in wd.supervisor_paths(state):
            if _one_place(led, own):
                return (f"the ledger file {led} is the supervisor's {own.name} in {state.parent} (the same file or the "
                        "same name); keep the ledger apart from the --state-dir's supervisor files")
        # exactly the supervisor's pattern (GPT on 26570ad, 9: any ".hs-...tmp" was refused, ".hs-ledger.tmp" too)
        if sibling.fullmatch(_name_key(led.name)) and _same_dir(led.parent, state.parent):
            return (f"the ledger file {led} is named like the supervisor's temporary files in {state.parent}; keep the "
                    "ledger apart from the --state-dir's supervisor files")
    return None


def supervisor_problem(state_dir: Path, task_id: str, timeout, ledger: Path | None = None):
    """Why the supervisor (tools/host_watchdog.py) would not start the child for this task in this state directory,
    or None. Checked before the decision is reserved, with the watchdog's own lock and state validation, so that a
    busy lock (another dispatch on the same --state-dir), a directory it cannot write, a state of another task, a
    stopped task or an interrupted attempt refuses with exit 3 and starts no process (break test of 46fa979, H4: the
    watchdog's own exit 3 came after the reservation and the issued authorization, under the code that means
    "refused, no process started"). The watchdog's other refusals before it launches are covered too (GPT on
    8a875d0), through its own predicates: a --timeout that is not a finite positive number (timeout_problem, given
    the value as the watchdog parses it: route.supervise passes str(timeout), read with float(); GPT on 7da420c, F2;
    it also refuses a timeout longer than host_execution.TIMEOUT_MAX_S, the longest wait the executor can make on
    every platform; GPT on d081534, F1) and a spent repair allowance with no repair pending (repair_exhausted, at the
    default allowance route.supervise uses). Its remaining ones cannot arise from what route.supervise passes: an
    empty --task-id (always "grok-dispatch-<task>"), --allowance, call or cash limits, gate/non-goal/high-risk flags
    (none passed), no command (always the child).

    The paths the watchdog creates or replaces before it launches, each checked here (GPT on 7da420c, F1: a random
    sibling was probed while the watchdog writes a fixed one):
    - the state directory: created (parents too), as the lock and save_state would create it, and probed with an
      exclusively created, uniquely named file that is removed (this dispatcher's dispatch-<nonce> directories go
      there too);
    - <state>.lock: taken and released with the watchdog's own _TaskLock, which creates it if absent and opens it
      without blocking and never through a link, refusing anything but a regular file (GPT on 1d5ac28, F3: a FIFO
      there blocked the open; GPT on a723774, F4: a dangling link there had its target created); it stays, empty, as
      the watchdog leaves it;
    - <state>: read with the watchdog's load_state, opened without blocking and refused unless a regular file (F3);
      replaced by save_state's rename (checked by state_write_problem: not a directory; in a sticky directory, owned
      as rename requires);
    - save_state's temporary file: a new, uniquely and shortly named (".hs-<16 hex>.tmp") owner-only sibling created
      exclusively (GPT on 1d5ac28, F1: the fixed <state>.tmp was opened with truncation, so a hard link there was
      written through; GPT on a723774, F1 and F3: mode and name length); state_write_problem creates one with the same
      function, flushes it and removes it. No existing file is opened for it, so nothing already in the directory can
      block it or be written through;
    - the directory opened read-only and flushed, as save_state flushes it on POSIX (state_write_problem; GPT on
      d081534, F2: a directory that opens can still refuse an fsync).
    state_write_problem runs under the lock, as the watchdog saves under it. Not checked, and why: the rename itself
    (performing it would replace the state); the I/O limits of the write itself (a full disk or quota, or an I/O
    error while it writes or flushes, can still fail the watchdog's save); the escalation package
    <state stem>.<status>.json, which the watchdog writes only when it stops a task (the stops it would make before a
    launch are refused above, and after a launch the send has happened).
    The lock is released before the reservation: a dispatch that takes it in between still makes this one's watchdog
    stop, after the reservation, and the paths can change in between. That race remains, as #187's
    supervisor_problem() states for the same check.

    ledger: the replay ledger. It and its auth ledger must not be any of those files (_ledger_clash; GPT on a723774,
    F2): the reservation would write a decision hash into a file the watchdog then reads or replaces."""
    if os.path.lexists(state_dir) and not state_dir.is_dir():
        return f"--state-dir {state_dir} exists and is not a directory"
    tools = str(HERE.parents[1] / "tools")
    sys.path.insert(0, tools)  # the watchdog imports its sibling modules from its own directory, as when it runs
    try:
        wd = _load("host_watchdog", WATCHDOG_FILE)
    finally:
        sys.path.remove(tools)
    try:  # the value as the watchdog reads it: route.supervise passes str(timeout), and its --timeout is float()
        shown_timeout = str(timeout)
        seen = float(shown_timeout)
    except (TypeError, ValueError):  # ValueError also for an int too long for str()
        shown_timeout, seen = "a value that is not a number", None
    prob = wd.timeout_problem(seen)
    if prob:
        if len(shown_timeout) > 40:
            shown_timeout = f"a number of {len(shown_timeout)} characters"
        return f"{prob} (got --timeout {shown_timeout}); the supervisor would refuse to run the child"
    named = wd.state_name_problem(state_dir / WATCHDOG_STATE)  # before anything is made (GPT on c5e4566, F4)
    if named:
        return f"{named}; the supervisor would refuse to run the child"
    if ledger is not None:
        clash = _ledger_clash(wd, state_dir / WATCHDOG_STATE, ledger)
        if clash:
            return clash
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        probe = state_dir / f".dispatch-write-check-{secrets.token_hex(8)}"
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600)
    except OSError as exc:
        return f"--state-dir {state_dir} is not writable ({exc.strerror or exc}); the supervisor could not keep its state"
    # the close and the removal each attempted once, whatever the other raised; an interruption is raised after both
    # (GPT on c5e4566, F6: a close reporting EIO skipped the removal and left the probe behind)
    closed, removed = _attempt(lambda: os.close(fd)), _attempt(lambda: os.unlink(probe))
    for exc in (closed, removed):
        if exc is not None and not isinstance(exc, OSError):
            raise exc
    if removed is not None:
        return f"{probe} was created by this check and cannot be removed ({removed.strerror or removed})"
    if closed is not None:
        return (f"--state-dir {state_dir} is not writable ({closed.strerror or closed}); the supervisor could not keep "
                "its state")
    lock = wd._TaskLock(state_dir / WATCHDOG_STATE)
    got = lock.acquire()
    if got != lock.OK:
        return (f"the supervisor lock in {state_dir} is held by another dispatch; wait for it or use another --state-dir"
                if got == lock.BUSY else f"the supervisor lock in {state_dir} cannot be taken ({lock.error})")
    try:
        state = wd.load_state(state_dir / WATCHDOG_STATE, f"grok-dispatch-{task_id}")
        cannot_save = wd.state_write_problem(state_dir / WATCHDOG_STATE)  # under the lock, as the watchdog saves
    except SystemExit as exc:
        return f"{exc} (use a separate --state-dir for each task)"
    finally:
        lock.release()
    if cannot_save:
        return f"the supervisor could not save its state before it starts the child: {cannot_save}"
    if state.get("terminal_reason"):
        return (f"the supervisor has stopped task {task_id} in {state_dir} ({state['terminal_reason']}); "
                "use a new --state-dir")
    if "in_flight" in state:
        return f"an earlier attempt for {task_id} in {state_dir} was interrupted; reconcile it or use a new --state-dir"
    if wd.repair_exhausted(state, wd.REPAIR_ALLOWANCE_DEFAULT):
        return (f"the supervisor's repair allowance for {task_id} in {state_dir} is spent (R01/R02/R03); "
                "use a new --state-dir")
    return None


def verify(args, child: bool = False) -> tuple[dict | None, dict | None, str | None]:
    """Return (brief, decision, None) when dispatch may proceed, else (None, None, reason).

    The child runs the same checks; for it the decision must already be recorded as used (by
    the parent that issued its authorization) instead of being unused.
    """
    route, br = _load("grok_route", "route.py"), _load("grok_brief_route", "brief_route.py")
    prob = loopback_problem(args.base_url)
    if prob:
        return None, None, prob
    policy, err = route.load_host_policy(args.policy)  # the one policy loader (route.py)
    if policy is None:
        return None, None, err
    try:
        brief = br.load_brief(args.brief)
    except br.BriefError as exc:
        return None, None, f"brief unusable (Gate 1): {exc}"
    try:
        given = br.load_json_bounded(args.decision, "decision", br.DECISION_MAX_BYTES)
    except br.BriefError as exc:
        return None, None, f"no valid decision: {exc}"
    fresh = br.decide(brief, policy)  # blocks at Gate 1 (never raises) on a policy that cannot be hashed
    if fresh["route"] == "blocked":
        f = fresh["first-failing-gate"]
        return None, None, f"the current brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if given.get("route") == "blocked" or given.get("decision-sha256") != br.binding_hash(brief, policy, given):
        return None, None, "decision hash does not match the current brief, policy and decision (tampered, substituted or stale)"
    if br.canonical(given) != br.canonical(fresh):
        return None, None, "decision differs from a fresh decision on the current brief and policy (stale or tampered)"
    if given.get("human-gate") in ("review-before-dispatch", "approval-required"):
        return None, None, (f"HumanGate {given['human-gate']} was requested by the user: a human must approve "
                            "before dispatch, and this dispatcher has no approval step")
    # the brief's "now" keeps the decision deterministic; freshness and the deadline are judged at the real time
    real_now = datetime.now(timezone.utc)
    live = br.decide(brief, policy, now=real_now)
    stamp = real_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if live["route"] == "blocked":
        f = live["first-failing-gate"]
        return None, None, f"at the real time {stamp} the brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if live["profile"] != given["profile"]:
        return None, None, f"at the real time {stamp} the decision would pick {live['profile']}, not {given['profile']} (stale)"
    try:
        used = _ledger_has(args.ledger, given["decision-sha256"])
    except (OSError, UnicodeError) as exc:
        return None, None, f"ledger unusable: {args.ledger}: {exc}"
    if used and not child:
        return None, None, f"decision {given['decision-sha256']} was already used (replay refused)"
    if child and not used:
        return None, None, "decision was not recorded by an issuing parent"
    return brief, given, None


def payload_for(brief: dict, dec: dict) -> dict:
    checks = "\n".join(f"- {c['command']}  => {c['expect']}" for c in brief["acceptanceChecks"])
    return {
        "model": dec["profile-model"],
        "messages": [
            {"role": "system", "content": f"Holdshort-routed task {dec['task-id']} (decision {dec['decision-sha256']}). "
                                          "Work only inside the declared workspace."},
            {"role": "user", "content": f"{brief['objective']}\n\nAcceptance checks:\n{checks}"},
        ],
        "metadata": {"holdshort-decision-sha256": dec["decision-sha256"], "task-id": dec["task-id"]},
    }


# ---- private, single-use hand-off between parent and child (as #187's real-mode dispatcher) ----

def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _read_private(path: Path, limit: int = 4 * 1024 * 1024) -> bytes:
    fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
            raise OSError(f"{path.name} is not a private regular file (0600, owned by this user)")
        chunks, left = [], limit + 1  # a read loop: one os.read() may return less than asked
        while left:
            chunk = os.read(fd, left)
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        if len(data) > limit:
            raise OSError(f"{path.name} exceeds {limit} bytes")
        return data
    finally:
        os.close(fd)


def _private_dir_problem(d: Path):
    try:
        st = os.lstat(d)
    except OSError as exc:
        return f"authorization directory unusable: {exc}"
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        return "authorization directory is not a private directory (0700, owned by this user, not a symlink)"
    return None


def issue(args, dec: dict, body: dict, price=None, *, generation: str):
    """Create the private directory, the hashed hand-off files and an issued, single-use authorization.
    Called only after the decision hash was reserved in the ledger pair of this generation (_reserve's result).
    Returns the identity issued (auth: the auth.json path; ledger, generation, nonce, decision, auth_sha: exactly what
    _record_issued recorded), which the parent keeps for every later ledger lookup and write: it never reads that
    identity back from auth.json (GPT on 8a8320f, F2)."""
    brief_sha, policy_sha = _file_shas(args)  # first: a refused read leaves no private directory behind
    args.state_dir.mkdir(parents=True, exist_ok=True)
    nonce = secrets.token_hex(16)
    priv = args.state_dir / f"dispatch-{nonce}"
    os.mkdir(priv, 0o700)
    os.chmod(priv, 0o700)
    payload_bytes = _canon(body)
    _write_private(priv / "payload.json", payload_bytes)
    doc = {"schema": AUTH_SCHEMA, "nonce": nonce, "mode": "mock",
           "created-at": datetime.now(timezone.utc).timestamp(), "ttl-s": AUTH_TTL_S,
           "base-url": args.base_url, "brief": str(args.brief.resolve()), "policy": str(args.policy.resolve()),
           "decision": str(args.decision.resolve()), "ledger": str(args.ledger.resolve()),
           "brief-file-sha256": brief_sha, "policy-file-sha256": policy_sha,
           "decision-sha256": dec["decision-sha256"], "payload-sha256": _sha(payload_bytes),
           "ledger-generation": generation}
    auth_bytes = _canon(doc)
    _write_private(priv / "auth.json", auth_bytes)
    try:
        _record_issued(args.ledger, generation, nonce, dec["decision-sha256"], _sha(auth_bytes))
    except OSError:  # nothing was issued: leave no authorization files behind
        for name in ("auth.json", "payload.json"):
            with contextlib.suppress(OSError):
                (priv / name).unlink()
        with contextlib.suppress(OSError):
            priv.rmdir()
        raise
    return types.SimpleNamespace(auth=priv / "auth.json", ledger=args.ledger, generation=generation, nonce=nonce,
                                 decision=dec["decision-sha256"], auth_sha=_sha(auth_bytes))


def _record_issued(ledger: Path, generation: str, nonce: str, decision: str, auth_sha: str) -> None:
    """Append the issued record under both locks, only if the pair still has the generation the decision was reserved
    under, the decision is reserved in it, and no authorization was issued for it yet: one issued authorization per
    decision and pair (GPT on 26570ad, 1; GPT on cf46401, 1 and 3: either file rotated between the reservation and
    the issuance let a decision be issued again, or overbooked the auth ledger). Otherwise nothing is issued."""
    auth_path = _auth_ledger(ledger)
    with _flocked(ledger, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(ledger, ledger_fd, auth_fd)
        if pair is None or pair.generation != generation:
            raise OSError(f"ledger pair {ledger.name} changed since decision {decision} was reserved (another "
                          "generation); nothing issued; refusing")
        if decision not in pair.reserved:
            raise OSError(f"decision {decision} is not reserved in ledger {ledger.name}; nothing issued; refusing")
        if any(d == decision for d, _ in pair.issued.values()):
            raise OSError(f"decision {decision} already has an issued authorization (one per decision); refusing")
        _append_line(auth_path, f"issued {nonce} {decision} {auth_sha}", auth_fd)


def _consume(ledger: Path, generation: str, nonce: str, decision: str, auth_sha: str,
             appended: list | None = None):
    """Record the authorization as consumed, under both locks, in the pair of the generation it was issued in: why the
    child must not send, or None. appended: receives True as soon as the consumed record is written and flushed, so a
    caller still knows it consumed when releasing the locks then raises (GPT on cf46401, 5)."""
    auth_path = _auth_ledger(ledger)
    with _flocked(ledger, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(ledger, ledger_fd, auth_fd)
        if pair is None or pair.generation != generation:
            return "the ledger pair changed since this authorization was issued (another generation)"
        if pair.issued.get(nonce) != (decision, auth_sha):
            return "authorization was not issued by a dispatching parent"
        if nonce in pair.consumed:
            return "authorization already used (single use)"
        if nonce in pair.outcomes:
            return "authorization closed (its dispatch stopped before any request)"
        _append_line(auth_path, f"consumed {nonce}", auth_fd)
        if appended is not None:
            appended.append(True)
    return None


def _ledger_state(ledger: Path, generation: str, nonce: str, task: str):
    """What the pair now holds for nonce and its task, read in one snapshot under both locks: a namespace (cls: the
    nonce's outcome class or None; committed; consumed; blocked: why the job checks (_job_problem) would refuse a fresh
    decision for task, or None), or None when the pair cannot be read or is no longer this generation's. The job checks
    are not the whole admission: a fresh decision's reservation still checks its room and the rest (GPT on ee48513,
    F2: a committed outcome does not by itself admit the task; the repair allowance may be used)."""
    auth_path = _auth_ledger(ledger)
    try:
        with _flocked(ledger, auth_path, create=False) as (ledger_fd, auth_fd):  # read-only: never creates a name
            pair = _read_pair(ledger, ledger_fd, auth_fd)
            if pair is None or pair.generation != generation:
                return None
            o = pair.outcomes.get(nonce)
            return types.SimpleNamespace(cls=o.cls if o else None, committed=nonce in pair.committed,
                                         consumed=nonce in pair.consumed, blocked=_job_problem(pair, task, ledger))
    except OSError:
        return None


def _recorded_report(rc: int, task: str, what: str, exc: Exception, st) -> str | None:
    """The report after recording what (the dispatch's outcome) failed partway with exc, from st, a _ledger_state read
    after the failure: what the ledger holds and what its job checks say, never what it should hold. None when the
    pair holds no committed outcome for it (the caller reports the dispatch as unresolved)."""
    if st is None:
        return (f"Supervised send failed: rc={rc}; {what} could not be recorded ({exc}), and the ledger cannot be read "
                f"again: whether task {task} is resolved is not known; check the ledger before any retry (see "
                "hosts/grok/README.md)")
    if not st.committed:
        return None
    how = ("" if st.cls != "closed" else
           " (closed before any request by the child that used the authorization)" if st.consumed else
           " (closed: no child used the authorization, no request sent)")
    admission = ("passes the ledger's job checks for a fresh decision (its reservation still checks the rest)"
                 if st.blocked is None else f"is not admitted again: {st.blocked}")
    return (f"Supervised send failed: rc={rc}; {what} was written but a flush or the lock release failed ({exc}): the "
            f"ledger now records it as {st.cls}{how}; task {task} {admission}; a crash may still remove that record's "
            "commit marker, which would block the task (check the ledger)")


def _record_outcome(ledger: Path, generation: str, nonce: str, decision: str, auth_sha: str, cls: str,
                    status: str = "-", digest: str = "-", length: str = "-", consumed_here: bool = False) -> bool:
    """Append the dispatch's terminal outcome under both locks, flushed, then its commit marker once that flush
    succeeded (see Job identity and resolution, COMMITTED_LINE_BYTES): True when it is recorded and committed (now, or
    the same record before). An outcome found without its marker is never committed later: False. "closed" closes the
    authorization for good, so it can never be
    consumed: the child that consumed it (consumed_here) may close it when it refuses before sending; any other caller
    (the parent) only one that no child consumed, since a consuming child may have sent. Any other class needs the
    consumption. False when another outcome is recorded, a consuming child may have sent, or the pair no longer has the
    authorization; an OSError when the record cannot be written (the dispatch then stays unresolved)."""
    auth_path = _auth_ledger(ledger)
    with _flocked(ledger, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(ledger, ledger_fd, auth_fd)
        if pair is None or pair.generation != generation or pair.issued.get(nonce) != (decision, auth_sha):
            return False
        if nonce in pair.outcomes:  # recorded before: it counts only if committed, and is never committed later
            o = pair.outcomes[nonce]
            return (nonce in pair.committed
                    and (o.cls, o.status, o.sha256, o.length) == (cls, status, digest, length))
        if cls == "closed" and nonce in pair.consumed and not consumed_here:
            return False  # a child consumed it and may have sent
        if cls != "closed" and nonce not in pair.consumed:
            return False  # a response needs its consumption
        task = next(t for t, ds in pair.jobs.items() if decision in ds)  # the task it was reserved for
        _append_line(auth_path, _outcome_line(nonce, decision, task, cls, status, digest, length), auth_fd)
        # reached only when the outcome's own flush succeeded: its commit marker (see COMMITTED_LINE_BYTES)
        _append_line(auth_path, f"committed {nonce}", auth_fd)
    return True


def child_verify(auth_path: Path):
    """(args, brief, dec, body, None, consumed) when the child may send, else (None, None, None, None, reason,
    consumed). consumed is the identity of the authorization this child consumed (ledger, generation, nonce, decision,
    auth_sha: exactly what _consume recorded it under), or None when it consumed none. Only a child that did is the one
    that could have sent, so only its refusal may be reported as "no request sent" (break test of 46fa979: a second
    child refused at _consume wrote that record after the consuming child had sent), and every later step that names
    the authorization uses this identity, never a new read of auth.json (GPT on e7a606e, F1: a file replaced after the
    consumption named another dispatch's authorization, which the refusal then closed as its own)."""
    none = (None,) * 4
    consumed = None
    priv = auth_path.parent
    prob = _private_dir_problem(priv)
    if prob:
        return (*none, prob, consumed)
    try:
        auth_bytes = _read_private(auth_path, 64 * 1024)
        auth = json.loads(auth_bytes)
        if not isinstance(auth, dict) or auth.get("schema") != AUTH_SCHEMA or priv.name != f"dispatch-{auth.get('nonce')}":
            return (*none, "not a dispatch authorization for this directory", consumed)
        if auth.get("mode") != "mock":
            return (*none, "this dispatcher sends to the loopback mock only", consumed)
        ledger = Path(auth["ledger"])
        identity = types.SimpleNamespace(ledger=ledger, generation=auth["ledger-generation"], nonce=auth["nonce"],
                                         decision=auth["decision-sha256"], auth_sha=_sha(auth_bytes))
        appended = []
        try:
            prob = _consume(identity.ledger, identity.generation, identity.nonce, identity.decision, identity.auth_sha,
                            appended)
        except OSError as exc:
            if not appended:  # before the consumption: not this child's to report
                raise
            prob = f"the consumption was recorded, then releasing the ledger locks failed ({exc})"
        consumed = identity if appended else None
        if prob:
            return (*none, prob, consumed)
        age = datetime.now(timezone.utc).timestamp() - float(auth["created-at"])
        if not (0 <= age <= min(float(auth["ttl-s"]), AUTH_TTL_S)):
            return (*none, "authorization expired", consumed)
        args = argparse.Namespace(base_url=auth["base-url"], brief=Path(auth["brief"]), policy=Path(auth["policy"]),
                                  decision=Path(auth["decision"]), ledger=ledger)
        if _file_shas(args) != (auth["brief-file-sha256"], auth["policy-file-sha256"]):
            return (*none, "brief or policy changed after the parent verified them", consumed)
        # Gates 1-5 again at the real time, same profile, immediately before the send (gates.md binding item 3)
        brief, dec, why = verify(args, child=True)
        if why:
            return (*none, why, consumed)
        if dec["decision-sha256"] != auth["decision-sha256"]:
            return (*none, "decision differs from the authorized one", consumed)
        payload_bytes = _read_private(priv / "payload.json")
        if _sha(payload_bytes) != auth["payload-sha256"]:
            return (*none, "payload changed after authorization", consumed)
        body = payload_for(brief, dec)
        if _canon(body) != payload_bytes:
            return (*none, "payload differs from the one rebuilt from the verified brief, policy and decision", consumed)
        return args, brief, dec, body, None, consumed
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:  # nesting: GPT on 2a5f51f, 2
        return (*none, f"authorization unusable: {type(exc).__name__}: {exc}", consumed)


REFUSAL_FILE = "child-refusal.json"
# The child's exit when it consumed its authorization, refused before any request and closed the authorization for
# good, under the pair lock: the only result that proves nothing was sent. The supervisor is opted in to it
# (route.supervise repair_exit_code, host_watchdog --repair-exit-code): only it makes the attempt repairable, and any
# other failure (a lost response, a kill, a crash, a failed close) is terminal (owner decision 2026-12-08, option c).
CLOSED_BEFORE_SEND = 6
RESPONSE_UNVERIFIED = 7  # a complete response that fails local verification, or one cut at its token limit
SEND_UNRESOLVED = 5  # anything else after the consumption: the request may have reached the endpoint
META_FILE = "response-meta.json"
# The child's completion signal (GPT on 31ce96a, F2): written only after response.json, response-meta.json and their
# directory were all flushed, holding both files' sha256; the parent records an outcome only when it is there and
# matches. Files that look complete without it prove nothing about their publication.
EVIDENCE_FILE = "response-evidence.json"


def _strict_object(pairs):
    names = [k for k, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError("a JSON object with a member named twice")
    return dict(pairs)


def _strict_constant(name):
    raise ValueError(f"a bare {name}, which JSON does not have")


def _strict_json(text: str):
    """json.loads, refusing what the standard does not allow or leaves ambiguous (GPT on bd4bff0, F2): NaN, Infinity
    and -Infinity, and an object with two members of one name (Python keeps the last, so a duplicated finish_reason
    could hide an explicit null). A ValueError, as for any malformed body."""
    return json.loads(text, parse_constant=_strict_constant, object_pairs_hook=_strict_object)


def classify(meta: dict, data: bytes):
    """(class, reason): the terminal outcome class of a response (see Job identity and resolution), or None and why it
    leaves the dispatch unresolved. Mock mode recognises only a 200 chat completion; #187 classifies provider replies.
    Shared by the child (its exit code) and the parent (the outcome record), so both read the same evidence the same
    way."""
    if meta.get("error") is not None:
        return None, f"no complete response: {meta['error']}"
    status, declared = meta.get("status"), meta.get("content-length")
    if status != 200:
        return None, f"HTTP {status}: not a response this dispatcher can classify (mock mode recognises only 200)"
    if len(data) > RESPONSE_MAX_BYTES or meta.get("received") != len(data):
        return None, f"the response exceeds {RESPONSE_MAX_BYTES} bytes or was not read whole"
    lengths = meta.get("content-lengths", [declared] if declared is not None else [])
    if len(lengths) != 1 or lengths[0] != declared or meta.get("transfer-encoding"):
        return None, (f"an ambiguously framed response (Content-Length {lengths}, Transfer-Encoding "
                      f"{meta.get('transfer-encoding')}): exactly one length and no transfer coding are accepted")
    if declared is None or not DECIMAL.fullmatch(str(declared)) or int(declared) != len(data):
        return None, f"a truncated or unframed response ({len(data)} bytes of {declared})"
    try:
        reply = _strict_json(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # nesting past the decoder's limit is malformed too
        return None, "a malformed response body"
    if not isinstance(reply, dict) or "error" in reply:
        return None, "a 200 response carrying an error (its execution is not known to have ended)"
    choices = reply.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:  # exactly one choice (the coordinator on 31ce96a)
        return None, "not a chat completion with exactly one choice"
    choice = choices[0]
    if not isinstance(choice, dict) or "error" in choice:  # an error inside the choice is a provider error too
        return None, "a 200 response whose choice carries an error (its execution is not known to have ended)"
    message = choice.get("message")
    if not isinstance(message, dict) or "error" in message:  # an error in the message is a provider error too
        return None, "a choice whose message is missing or carries an error (GPT on bd4bff0, F1)"
    if message.get("role", "assistant") != "assistant":  # absent: the assistant's; any other role is not a reply
        return None, f"a message whose role is {str(message.get('role'))[:40]!r}, not the assistant's"
    try:
        content, finish = message["content"], choice.get("finish_reason", "stop")  # absent: as "stop"
    except (KeyError, TypeError, AttributeError):
        return None, "not a chat completion"
    if finish is None:  # an explicit null is not an absent field (GPT on 31ce96a, F3)
        return None, "a choice with an explicit null finish_reason"
    if not isinstance(content, str):
        return None, "not a chat completion"
    if finish == "error":
        return None, "a choice that ended in an error (finish_reason error)"
    if finish == "length":
        return "length", "a valid completion cut at its token limit"
    if finish != "stop":
        return None, f"an unrecognised finish_reason {str(finish)[:40]!r}"
    if reply.get("mock") is not True:
        return "unverified", "a complete response that fails local verification (not marked MOCK)"
    return "completed", "a complete response, marked MOCK"


def _report_refusal(priv: Path, why: str, consumed) -> None:
    """Tell the parent why the child refused: the supervisor passes on neither its exit code nor its output.
    Written only into a verified private directory, never over an existing file, and never as response.json:
    a concurrent child refused on the same authorization must not take the sending child's response file."""
    if _private_dir_problem(priv):
        return
    try:
        if len(why) > REFUSAL_REASON_MAX:  # the parent reads the record back within REFUSAL_MAX_BYTES
            why = why[:REFUSAL_REASON_MAX] + " [truncated]"
        # it names the authorization it is about (GPT on 8a8320f, F1: a note's meaning came only from where it sat)
        _write_private(priv / REFUSAL_FILE, json.dumps({"refused-in-child": why, "nonce": consumed.nonce,
                                                        "authorization-sha256": consumed.auth_sha}).encode("utf-8"))
    except OSError:
        pass


def _child_refusal(priv: Path, issued):
    """The child's refusal, only when no child sent (there is no response.json): (reason, bound), or None. bound: the
    note names this authorization (its nonce and digest, as issued), so it comes from the child that consumed it and
    refused before sending. A note naming another authorization is not this dispatch's and is ignored; one that cannot
    be read is reported, unbound (GPT on 8a8320f, F1: a note's meaning came only from where it sat)."""
    if (priv / "response.json").exists():
        return None
    if not os.path.lexists(priv / REFUSAL_FILE):
        return None
    try:
        r = json.loads(_read_private(priv / REFUSAL_FILE, REFUSAL_MAX_BYTES).decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:  # a refusal record that cannot be read is still reported
        return f"its refusal record is unreadable: {exc}", False
    if not isinstance(r, dict) or (r.get("nonce"), r.get("authorization-sha256")) != (issued.nonce, issued.auth_sha):
        return None
    why = r.get("refused-in-child")
    return (why, True) if isinstance(why, str) else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never follow a redirect: the next hop would bypass loopback_problem()


def send_child(argv) -> int:
    if len(argv) != 2 or argv[0] != "--send-child":
        print("REFUSED in child: the child accepts exactly --send-child <auth.json> from a dispatching parent; "
              "nothing sent", file=sys.stderr)
        return REFUSED
    auth_path = Path(argv[1])
    args, brief, dec, body, why, consumed = child_verify(auth_path)
    if why:
        closed = False
        if consumed is not None:  # a child that did not consume this authorization cannot speak for the one that did
            # the authorization it consumed, as consumed: never a new read of auth.json, which may since name another
            # dispatch (GPT on e7a606e, F1 and F2)
            with contextlib.suppress(OSError):  # unclosed: the task id stays blocked
                closed = _record_outcome(consumed.ledger, consumed.generation, consumed.nonce, consumed.decision,
                                         consumed.auth_sha, "closed", consumed_here=True)
            _report_refusal(auth_path.parent, why, consumed)  # first: the diagnostic below is best effort
        with contextlib.suppress(OSError, ValueError):  # a stderr that fails or is closed must not lose the record
            print(shown(f"REFUSED in child: {why}; nothing sent"), file=sys.stderr)
        return CLOSED_BEFORE_SEND if closed else REFUSED
    req = urllib.request.Request(args.base_url.rstrip("/") + "/v1/chat/completions", data=_canon(body),
                                 headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)  # never via a proxy
    meta = {"status": None, "content-length": None, "content-lengths": [], "transfer-encoding": [], "received": 0,
            "error": None}
    data = b""
    try:
        try:
            resp = opener.open(req, timeout=10)
        except urllib.error.HTTPError as exc:  # another status: its body is evidence too, never a known outcome
            resp = exc
        with resp:
            meta["status"], meta["content-length"] = resp.status, resp.headers.get("Content-Length")
            # every length and framing field, not one of them (GPT on bd4bff0, F7)
            meta["content-lengths"] = list(resp.headers.get_all("Content-Length") or [])
            meta["transfer-encoding"] = list(resp.headers.get_all("Transfer-Encoding") or [])
            data = resp.read(RESPONSE_MAX_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:  # a lost connection, a timeout, a body cut short
        meta["error"] = f"{type(exc).__name__}: {exc}"[:REFUSAL_REASON_MAX]
    meta["received"], meta["sha256"] = len(data), _sha(data)
    cls, _ = classify(meta, data)
    try:  # the evidence first, flushed with its directory, then its completion signal (Job identity, EVIDENCE_FILE)
        meta_bytes = json.dumps(meta).encode("utf-8")
        _write_private(auth_path.parent / "response.json", data)
        _write_private(auth_path.parent / META_FILE, meta_bytes)
        _sync_dir(auth_path.parent)
        _write_private(auth_path.parent / EVIDENCE_FILE, json.dumps(_evidence_signal(data, meta_bytes, consumed))
                       .encode("utf-8"))
        _sync_dir(auth_path.parent)
    except OSError:
        pass  # the completion point below decides, as it does for the parent
    # one completion point for the child and the parent (GPT on bd4bff0, F4): the completion signal is there and matches
    # both files, which were flushed with their directory before it was written; a failure after that point (the
    # signal's own flush, the final directory flush) does not undo it, and a failure before it, or a torn signal, never
    # reaches it. The exit follows the same evidence and classification the parent records.
    try:
        data, meta = _published_evidence(auth_path.parent, consumed)
        cls, _ = classify(meta, data)
    except (OSError, ValueError, TypeError, RecursionError):
        return SEND_UNRESOLVED
    return 0 if cls == "completed" else RESPONSE_UNVERIFIED if cls in ("unverified", "length") else SEND_UNRESOLVED


def _console_safe() -> None:
    """As route.py main(): a console that cannot encode a character (cp1252) gets its escape, never an error."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    _console_safe()
    if argv[:1] == ["--send-child"]:
        return send_child(argv)
    ap = argparse.ArgumentParser(description="Dispatch one bound decision to a loopback MOCK endpoint.")
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--policy", type=Path, required=True)
    ap.add_argument("--decision", type=Path, required=True)
    ap.add_argument("--base-url", required=True, help="http://127.0.0.1:<port> of hosts/grok/mock_xai.py (no default)")
    ap.add_argument("--ledger", type=Path, required=True, help="used decision hashes, one per line")
    ap.add_argument("--state-dir", type=Path, required=True, help="watchdog state and the private hand-off directories")
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args(argv)

    try:
        brief, dec, why = verify(args)
        if why is None:
            why = supervisor_problem(args.state_dir, dec["task-id"], args.timeout, ledger=args.ledger)
        generation = None
        if why is None:
            generation = _reserve(args.ledger, dec["decision-sha256"], dec["task-id"])
            if generation is None:
                why = f"decision {dec['decision-sha256']} was already used (replay refused)"
        if why is None:  # after the reservation: a failure here refuses and the hash stays used
            route = _load("grok_route", "route.py")
            issued = issue(args, dec, payload_for(brief, dec), generation=generation)
    except OSError as exc:
        why = f"{type(exc).__name__}: {exc}"
    if why is not None:
        print(shown(f"REFUSED: {why}"))
        print("No request sent; no process started.")
        return REFUSED

    print(shown(f"Dispatching decision {dec['decision-sha256']} for {dec['task-id']} to {args.base_url} (MOCK only)"),
          flush=True)
    rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--send-child", str(issued.auth)],
                         f"grok-dispatch-{dec['task-id']}", args.state_dir / WATCHDOG_STATE, args.timeout,
                         repair_exit_codes=(CLOSED_BEFORE_SEND, RESPONSE_UNVERIFIED))
    return _complete(args, dec, issued, rc)


def _evidence_signal(data: bytes, meta_bytes: bytes, identity) -> dict:
    """The completion signal: both response files' sha256 and the authorization they answer (its nonce and digest), so
    another dispatch's genuine publication never verifies here (GPT on 8a8320f, F1)."""
    return {"response-sha256": _sha(data), "meta-sha256": _sha(meta_bytes), "nonce": identity.nonce,
            "authorization-sha256": identity.auth_sha}


def _published_evidence(priv: Path, identity):
    """(response bytes, metadata) when the child's evidence reached the completion point, else a ValueError or OSError:
    response.json and response-meta.json, and the completion signal holding both files' sha256 and naming identity,
    the authorization the reader holds (the child's consumed one, the parent's issued one; EVIDENCE_FILE). The one
    check the child (its exit) and the parent (the outcome record) both apply (GPT on bd4bff0, F4); a torn or missing
    signal, or one for another authorization, fails it."""
    data = _read_private(priv / "response.json", RESPONSE_MAX_BYTES + 1)
    meta_bytes = _read_private(priv / META_FILE, 64 * 1024)
    if not os.path.lexists(priv / EVIDENCE_FILE):
        raise ValueError("the child did not finish publishing it (no completion signal)")
    signal = _strict_json(_read_private(priv / EVIDENCE_FILE, 64 * 1024).decode("utf-8"))
    if signal != _evidence_signal(data, meta_bytes, identity):
        raise ValueError("the response files do not match the child's completion signal for this authorization")
    meta = _strict_json(meta_bytes.decode("utf-8"))
    if not isinstance(meta, dict) or meta.get("sha256") != _sha(data):
        raise ValueError("the response does not match its metadata")
    return data, meta


def _changed_since_issue(issued):
    """Why the hand-off's auth.json is no longer the authorization issued (removed, unreadable or other bytes), or None.
    The parent uses this only to notice a change: every ledger lookup and write uses the identity issued."""
    try:
        if _sha(_read_private(issued.auth, 64 * 1024)) == issued.auth_sha:
            return None
        return "its bytes are not the ones issued"
    except (OSError, ValueError) as exc:
        return f"it cannot be read: {exc}"


def _report_changed(rc: int, task: str, issued, why: str) -> int:
    """The report when the hand-off's auth.json changed after issuance (GPT on 8a8320f, F2): the ledger is read, under
    both locks, for the identity issued, and nothing is written. A committed closure is reported as such, with the
    child's refusal reason when it closed it; anything else stays as the ledger has it, fail-closed (q57)."""
    st = _ledger_state(issued.ledger, issued.generation, issued.nonce, task)
    note = (f"its authorization file changed after issuance ({why}); the ledger was read for the authorization issued, "
            "and nothing was written")
    if st is None:
        print(shown(f"Supervised send failed: rc={rc}; the outcome is unknown (the authorization could not be read as "
                    f"issued: {why}), and the ledger cannot be read again: whether task {task} is resolved is not "
                    "known; check the ledger before any retry (see hosts/grok/README.md)"))
        return rc or SEND_UNRESOLVED
    if st.committed and st.cls == "closed" and st.consumed:
        refusal = _child_refusal(issued.auth.parent, issued)
        print(shown("REFUSED in the sending child, immediately before the send: "
                    + (refusal[0] if refusal is not None else "(it left no refusal note)")))
        print(shown(f"No request sent: the ledger records the authorization closed by the child that used it ({note})."))
        return REFUSED
    if st.committed:
        how = " (closed: no child used the authorization, no request sent)" if st.cls == "closed" else ""
        admission = ("passes the ledger's job checks for a fresh decision (its reservation still checks the rest)"
                     if st.blocked is None else f"is not admitted again: {st.blocked}")
        print(shown(f"Supervised send failed: rc={rc}; the ledger records this dispatch as {st.cls}{how} ({note}); "
                    f"task {task} {admission}"))
        return rc or SEND_UNRESOLVED
    # no committed outcome: none at all, or one written without its commit marker (its flush failed, so it is not
    # known to be durable and resolves nothing; GPT on 5a92f77, F3)
    held = ("the ledger holds no outcome for it" if st.cls is None else
            f"the ledger holds a {st.cls} outcome without its commit marker for it (its flush failed or was "
            "interrupted, so it is not known to be durable and resolves nothing)")
    print(shown(f"Supervised send failed: rc={rc}; the outcome is unknown (the authorization could not be read as "
                f"issued: {why}): {held}, and nothing was written from the changed file; task {task} stays "
                "unresolved in this ledger pair" + (f": {st.blocked}" if st.blocked else "")
                + "; check the ledger before any retry (see hosts/grok/README.md)"))
    return rc or SEND_UNRESOLVED


def _complete(args, dec: dict, issued, rc: int) -> int:
    """After the supervised child: record the dispatch's terminal outcome when the evidence shows one, and report it
    (see Job identity and resolution). An authorization no child consumed is closed for good (nothing was or can be
    sent). Otherwise the child's response artifact is read back, checked against its metadata and classified as the
    child classified it; only a terminal class is recorded, under both locks. Anything else leaves the dispatch
    unresolved, and it is reported as an unknown outcome, never as nothing sent."""
    task, h = dec["task-id"], issued.decision
    # the identity issued, never read back from auth.json (GPT on 8a8320f, F2; on 2a5f51f, 2): the file is only
    # compared with it, and a change makes this a read-only report of what the ledger holds
    ledger, generation, nonce, auth_sha, auth = (issued.ledger, issued.generation, issued.nonce,
                                                 issued.auth_sha, issued.auth)
    changed = _changed_since_issue(issued)
    if changed is not None:
        return _report_changed(rc, task, issued, changed)
    try:
        closed = _record_outcome(ledger, generation, nonce, h, auth_sha, "closed")
    except OSError as exc:
        # the closure failed partway (a write, a flush or the lock release): report what the ledger now holds, from
        # the same snapshot as the response path (GPT on ee48513, F1)
        st = _ledger_state(ledger, generation, nonce, task)
        report = _recorded_report(rc, task, "the authorization's closure", exc, st)
        if report is None:
            report = (f"Supervised send failed: rc={rc}; the authorization could not be closed ({exc}): "
                      + ("no child used it, so no request was sent" if not st.consumed else
                         "a child used it: its request may have reached the endpoint (the outcome is unknown)")
                      + f"; task {task} stays unresolved in this ledger pair"
                      + (f": {st.blocked}" if st.blocked else " (see hosts/grok/README.md)"))
        print(shown(report))
        return rc or SEND_UNRESOLVED
    refusal = _child_refusal(auth.parent, issued)
    if refusal is not None and (refusal[1] or closed):
        # "No request sent" rests on the note naming this authorization, or on the committed closure
        print(shown(f"REFUSED in the sending child, immediately before the send: {refusal[0]}"))
        print("No request sent (the decision hash stays recorded as used)." + (
            "" if closed else f" The authorization could not be closed, so task {task} stays unresolved in this "
                              "ledger pair."))
        return REFUSED
    if closed:
        # a closure is committed only before any request: by the parent for an unconsumed authorization, or by the
        # consuming child when it refused before sending. The consumption tells them apart, also when that child
        # stopped before its refusal note (GPT on bd4bff0, F10)
        held = _ledger_state(ledger, generation, nonce, task)
        if held is not None and held.consumed:
            print(f"Supervised send failed: rc={rc}; the child that used the authorization closed it before sending "
                  "(it left no refusal note): no request sent")
        elif held is not None:
            print(f"Supervised send failed: rc={rc}; no child used the authorization, now closed: no request sent")
        else:
            print(f"Supervised send failed: rc={rc}; the authorization is closed, so no request was sent, but the "
                  "ledger cannot be read again to say which process closed it")
        return rc or SEND_UNRESOLVED
    try:
        data, meta = _published_evidence(auth.parent, issued)
        cls, why = classify(meta, data)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        cls, why = None, f"no readable response artifact ({exc})"
    if cls is not None:
        try:
            if not _record_outcome(ledger, generation, nonce, h, auth_sha, cls, "200", _sha(data),
                                   str(len(data))):
                cls, why = None, "the ledger holds another outcome for this authorization"
        except OSError as exc:
            # a write, flush or lock release failed partway: say what the ledger now holds and what its job checks
            # say, from one snapshot read again under its locks (GPT on bd4bff0, F6; on ee48513, F2)
            report = _recorded_report(rc, task, "its outcome", exc, _ledger_state(ledger, generation, nonce, task))
            if report is not None:
                print(shown(report))
                return rc or SEND_UNRESOLVED
            cls, why = None, f"its outcome could not be recorded ({exc})"
    if cls is None:
        print(shown(f"Supervised send failed: rc={rc}; the outcome is unknown ({why}): the request may have reached "
                    f"the endpoint. Task {task} stays unresolved in this ledger pair: no retry or repair is admitted "
                    "until its outcome is resolved (see hosts/grok/README.md)"))
        return rc or SEND_UNRESOLVED
    reply = _strict_json(data.decode("utf-8"))  # as classify() read it
    content = reply["choices"][0]["message"]["content"]
    marked = "MOCK" if reply.get("mock") is True else "NOT marked MOCK"
    cut = ", cut at its token limit (finish_reason length)" if cls == "length" else ""
    print(f"Response ({marked}{cut}): {shown(content)}")
    return 0 if cls == "completed" else 4

if __name__ == "__main__":
    raise SystemExit(main())
