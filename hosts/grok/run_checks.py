#!/usr/bin/env python3
"""Run a brief's acceptance checks on a copy of its workspace, each under supervise() (host_watchdog).

Each check's command is split with shlex (no shell) and run by a small child that writes its
output to <state-dir>/check-N.log, because the watchdog captures the command's own output.
The checks run model-written code, so each runs inside the grader's bubblewrap sandbox
(hosts/grok/sandbox_grade.py run_sandboxed): a copy of the workspace is the only writable directory
(/work), the system is read-only, there is no network, no /proc and no host home or key
folder, the environment is cleared (no API keys or proxies), and rlimits apply. Without a
working sandbox no check runs (each is reported NOT RUN and the exit is 1); there is no
unsandboxed fallback (review of PR #186, finding 2).
A check that writes more than 8 MB to stdout or stderr is stopped, and failed with that reason.
A check never writes the workspace: git on the host runs what a repository's config and hooks name, so the next
`git status` could run what a check wrote there, outside the sandbox. All checks of an invocation run on one private copy
in the state directory (_copy), which is removed at the end, also after ^C, SIGTERM, SIGHUP and SIGQUIT. What does not fit there is
refused (exit 2); what cannot be read is left out and named; if the copy cannot be written, no check runs.
Only commands starting with python3 are run; anything else is reported as not run, as is unittest in any spelling
but `python3 -m unittest ...` (it would skip the host runner).

Post-run check (gates.md Gate 3: after execution, missing or indeterminate evidence is unverified, an
observed violation is failed; fixture S10: a worker's "tests passed" is never evidence). A PASS IS ADVISORY,
NEVER VERIFIED (the owner's decision on GPT's F1 for 0bccd46): the tested code runs in the same interpreter as
whatever counts and reports its result, so it can forge a pass (reproduced: patch TestCase.run and restore it in
tearDownModule; walk the frames up to the runner and change its counts), and the tests are discovered in the
workspace, which the model writes. A human approves the work. Independent verification (an executor/runner
split with host-owned tests, as sandbox_grade.py does for grading) is a separate follow-up.
Each check's verdict is read only from a header the host writes for this run (exit code, timed-out, for
unittest the runner's record, and the evidence line EVIDENCE); the run's own output is kept in the log but never
judged. A python3 -m unittest check runs through a host-supplied runner (RUNNER, given to the sandboxed
interpreter with -c): it receives a per-run nonce on stdin before any test module loads, discovers the suite
exactly as python3 -m unittest <args> but runs it itself with a result class that lives only inside the runner
(honouring -f, -b, --locals, -c and the warnings setting), and counts a test as passed only when its body
succeeded. Defence in depth, not a boundary: it snapshots the unittest machinery (every attribute and function
code object of its case, suite, result, loader, runner and main modules and classes) before discovery, and a
change still present at the end is "tampered" (a violation; a change undone in time is not seen). It reports on a
private duplicate of stdout framed with the nonce and leaves with os._exit, so atexit handlers or printed lines
cannot forge a pass. A pass needs at least one test that passed: zero tests, or only skips and expected failures,
is no-tests; a timeout is timed-out (indeterminate, not failed); a suite stopped before its end with no failure
(-c and ^C) is incomplete (a -f stop after a failure is failed). Per check: advisory-pass, failed, tampered,
no-tests, incomplete, timed-out, not-run (not python3, or no sandbox), no-log, or watchdog-failed (the log says
advisory-pass but host_watchdog did not exit 0; the record keeps watchdog-exit and log-status). Tampering is
classified before a runner error. The child exits 0 once its log is written, so a verdict never spends a
host_watchdog repair. Each invocation draws a run id: its logs (check-N-<run id>.log) and watchdog state
(check-N-<run id>-watchdog.json) are its own, and judge() reads a log only when its header names that run id, so
runs sharing a state directory never read each other's evidence. For the whole invocation it holds an exclusive
flock on the workspace directory itself, whatever the state directory: a second invocation on the same workspace is
refused (exit 2) before any check runs. Each check's host_watchdog and its keeper hold the same locked descriptor
(--hold-fd) until the check's tree has ended, so the lock outlives this process if it dies mid-check; the check never
gets it. The copy is made from the locked directory (its descriptor); the child checks that the path it binds is that copy
(st_dev, st_ino); GUARD, run first inside the sandbox, checks /work is that
copy before the check runs, since bubblewrap mounts the path it read at start. Quarantine: a check counts only once
host_watchdog's per-run state shows a kernel-confirmed cleanup (none-left, verified; a missing state is not one); a
marker keyed to the locked directory's identity (<st_dev>-<st_ino>.json in this user's one quarantine directory,
walked from / without following symlinks, no component changeable by another user; no flag or variable, and no
run without a password-database home) exists from before each check until
then, and one left behind (a cleanup not confirmed: cleanup-unverified, never a pass; or a front end that died
mid-check) refuses every later invocation on that directory, renamed or not (exit 2), until a human clears it with
--clear-quarantine, after checking nothing from that run still runs. The state directory and outcome file may not
overlap the quarantine directory. Logs are created O_EXCL|O_NOFOLLOW, and the state directory and outcome file must
be outside the workspace (exit 2).
--outcome-out writes a spec-v2 §10.3 outcome record. It is never "accepted": "partial" with the additive
"verification" field "advisory" when every check passed, "verification-failed" ("failed") when any failed or was
tampered with, otherwise "partial" ("unverified"). It needs --actual-spend, the dispatch's settled cost (§10.3
allows a null spend only with an estimate-only basis). --decision binds it to the dispatched decision
(decision-sha256, brief-fingerprint, owner profile).
Exit 0 = every check ran and passed; the record says partial / advisory; a human approves the work. Otherwise 1.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import importlib.util
import json
import math
import os
import re
import secrets
import shlex
import signal
import stat
import sys
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # no flock (Windows): no bubblewrap there either, so no check ever runs
    fcntl = None

HERE = Path(__file__).resolve().parent
VERIFIED_CLEANUP = ("none-left", "verified")  # host_execution: NONE_LEFT, VERIFIED (kernel-confirmed, nothing left)
CHECK_TIMEOUT_S = 110      # wall clock per check inside the sandbox (the watchdog's own timeout is the outer bound)
COPY_TRIES = 3             # copies of a file that changes while it is copied, before the last is kept and named
COPY_TICK_NS = 20_000_000  # two writes closer than the kernel's clock tick (up to 10 ms) leave the same time on a file
COPY_ROOM = 512 << 20      # bytes that stay free beside the copy of the workspace, for what the checks write
NO_SANDBOX = 97            # the child's exit when the sandbox cannot start: reported as NOT RUN, never as a result
# What a pass is worth (the owner's decision on GPT's F1 for 0bccd46: "Advisory for part C, make it honest"). The check
# runs workspace code in the same interpreter as whatever counts and reports its result, and the tests themselves are
# discovered in the model-writable workspace, so a pass is advisory: a human approves the work. Written into every log
# header and every outcome record.
EVIDENCE = ("advisory (in-process: workspace code runs in the same interpreter as the runner and can forge the result; "
            "the integrity snapshot detects only simple tampering; tests found in the workspace are model-writable)")


def _sandbox():
    spec = importlib.util.spec_from_file_location("grok_sandbox_grade_checks", HERE / "sandbox_grade.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The unittest runner the host hands to the sandboxed interpreter with -c (trusted source, not the workspace's).
# It reads a per-run nonce from stdin before any test module is imported, keeps a private duplicate of stdout,
# runs unittest exactly as `python3 -m unittest <args>`, writes one framed result line carrying the nonce to that
# duplicate, and leaves with os._exit: atexit handlers and anything else registered by the tested code never run
# afterwards. A line the tested code prints cannot carry the nonce unless that code deliberately digs it out of
# the runner's frame (residual risk; see the README).
RUNNER = """
def _holdshort_run():
    import json, os, sys, types, unittest, warnings
    import unittest.case, unittest.loader, unittest.result, unittest.runner, unittest.suite
    um = sys.modules["unittest.main"]  # the module (the attribute unittest.main is the TestProgram class)
    nonce = sys.stdin.readline().strip()
    sys.stdin = open(os.devnull)
    out = os.dup(1)
    # Snapshot, before any workspace module is imported, every attribute of the unittest machinery the run relies on
    # (and each function's code object). Workspace code that replaces any of it during discovery or the run is
    # "tampered", never a pass (GPT on 966b74c: TestProgram.runTests replaced with a fabricated result).
    watched = [unittest, unittest.case, unittest.loader, unittest.result, unittest.runner, unittest.suite, um,
               unittest.case.TestCase, unittest.case._Outcome, unittest.suite.BaseTestSuite, unittest.suite.TestSuite,
               unittest.result.TestResult, unittest.loader.TestLoader, um.TestProgram, unittest.runner.TextTestResult,
               unittest.runner.TextTestRunner]
    def snap():
        return {(i, k): (id(v), id(getattr(v, "__code__", None)), isinstance(v, types.ModuleType))
                for i, o in enumerate(watched) for k, v in vars(o).items()}
    getattr(unittest, "IsolatedAsyncioTestCase", None)  # resolve unittest's lazy attribute before the snapshot
    modules = {k: id(v) for k, v in sys.modules.items() if k == "unittest" or k.startswith("unittest.")}
    before = snap()
    counts = {"tests-run": 0, "passed": 0, "failures": 0, "errors": 0, "skipped": 0, "expected-failures": 0,
              "unexpected-successes": 0}
    base = unittest.result.TestResult

    class Counted(base):  # lives only in this function: workspace code cannot reach it by name
        def startTest(self, test):
            counts["tests-run"] += 1
            base.startTest(self, test)
        def addSuccess(self, test):
            counts["passed"] += 1
            base.addSuccess(self, test)
        def addFailure(self, test, err):
            counts["failures"] += 1
            base.addFailure(self, test, err)
        def addError(self, test, err):
            counts["errors"] += 1
            base.addError(self, test, err)
        def addSkip(self, test, reason):
            counts["skipped"] += 1
            base.addSkip(self, test, reason)
        def addExpectedFailure(self, test, err):
            counts["expected-failures"] += 1
            base.addExpectedFailure(self, test, err)
        def addUnexpectedSuccess(self, test):
            counts["unexpected-successes"] += 1
            base.addUnexpectedSuccess(self, test)
        def addSubTest(self, test, subtest, err):
            if err is not None:
                counts["failures" if issubclass(err[0], test.failureException) else "errors"] += 1
            base.addSubTest(self, test, subtest, err)

    class Collect(um.TestProgram):  # discovers exactly as python3 -m unittest <args>, runs nothing itself
        def runTests(self):
            pass
    try:
        prog = Collect(module=None, argv=["python3 -m unittest", *sys.argv[1:]], exit=False)
        result = Counted()
        # the options TestProgram.runTests would hand to its runner (-f, -b, --locals, -c, warnings; GPT on 0bccd46)
        result.failfast, result.buffer = bool(prog.failfast), bool(prog.buffer)
        result.tb_locals = bool(getattr(prog, "tb_locals", False))
        if prog.catchbreak:
            unittest.signals.installHandler()
            unittest.signals.registerResult(result)
        with warnings.catch_warnings():
            if prog.warnings:
                warnings.simplefilter(prog.warnings)
            prog.test.run(result)
        for kind, items in (("FAIL", result.failures), ("ERROR", result.errors)):
            for test, tb in items:
                sys.stderr.write(kind + ": " + str(test) + "\\n" + tb + "\\n")
        sys.stderr.write("Ran %d tests (%d passed)\\n" % (counts["tests-run"], counts["passed"]))
        # a stopped suite (-c turns ^C into result.stop(); failfast stops after a failure) did not run to the end: with no
        # failure it is incomplete, never a pass (GPT on c6aa77d)
        rec = dict(counts, stopped=bool(result.shouldStop))
    except BaseException as exc:
        rec = {"error": type(exc).__name__}
    after = snap()
    # changed or removed: tampering. Added: tampering unless it is a submodule imported in the normal way
    # (from unittest import mock adds unittest.mock; assertLogs imports unittest._log)
    tampered = sorted({str(k[1]) for k in set(before) | set(after)
                       if before.get(k) != after.get(k) and not (k not in before and after[k][2])})
    tampered += sorted(k for k in modules if modules[k] != id(sys.modules.get(k)))
    rec["tampered"] = tampered[:20]
    rec["successful"] = ("error" not in rec and not tampered and rec["failures"] == 0 and rec["errors"] == 0
                         and rec["unexpected-successes"] == 0 and rec["passed"] >= 1 and not rec["stopped"])
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except BaseException:
            pass
    os.write(out, ("\\nHOLDSHORT-UNITTEST " + nonce + " " + json.dumps(rec) + "\\n").encode())
    os._exit(0 if rec["successful"] else 1)
_holdshort_run()
"""


# Run first inside the sandbox, before any workspace code: the child has checked the copy's path, and bubblewrap mounts what
# is there later, so a folder put in its place in between would be mounted (break test of 1e4bd27, H1). Once the
# sandbox runs, /work no longer changes, so its identity is checked here against the copy's (the first
# argument); only then is the start marker written, as the first line of stderr, and the check run.
GUARD = """
import os, sys
_want = sys.argv.pop(1)
_st = os.stat("/work")
if "%d:%d" % (_st.st_dev, _st.st_ino) != _want:
    os.write(2, b"HOLDSHORT-WORK-MISMATCH\\n")
    os._exit(96)
os.write(2, b"HOLDSHORT-WORK-OK\\n")
del _want, _st
"""
GUARD_OK = "HOLDSHORT-WORK-OK\n"
PLAIN = GUARD + "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"


def _write_new(path: Path, text: str) -> None:
    """Create path for this run only: never through a symlink, never over an existing file (O_EXCL)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def _is_unittest(argv: list[str]) -> bool:
    return argv[1:3] == ["-m", "unittest"]


def _module_of(argv: list[str]) -> str | None:
    """The module a python3 command line runs with -m, read as the interpreter reads its options (-munittest, -Bm
    unittest, -I -m unittest), or None (a script, -c code, or no module)."""
    rest = list(argv[1:])
    while rest:
        tok = rest.pop(0)
        if tok == "--" or not tok.startswith("-") or tok == "-":
            return None
        if tok.startswith("--"):
            continue
        flags = tok[1:]
        for j, ch in enumerate(flags):
            if ch == "c":
                return None
            if ch in "mXW":
                value = flags[j + 1:] or (rest.pop(0) if rest else "")
                if ch == "m":
                    return value
                break
    return None


def _unittest_elsewise(argv: list[str]) -> bool:
    """unittest run in any spelling but `python3 -m unittest ...`: never run as a plain script judged on its exit code,
    which would skip the host runner (and on Python 3.10 zero tests exit 0) (break test of 1e4bd27)."""
    module = _module_of(argv)
    return module is not None and (module == "unittest" or module.startswith("unittest.")) and not _is_unittest(argv)


class _Stopped(BaseException):
    """^C, SIGTERM, SIGHUP or SIGQUIT: the copy of the workspace is removed before this process ends (_run)."""


class _Signals:
    """Within it, the first of these signals raises _Stopped; after that, and after ignore(), they do nothing, so nothing
    cuts the removal of the copy short (it has a deadline of its own). A signal that was ignored stays ignored (nohup)."""

    def __enter__(self):
        self.old = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (getattr(signal, name, None) for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT")):
                if sig is not None and signal.getsignal(sig) not in (signal.SIG_IGN, None):
                    self.old[sig] = signal.signal(sig, self._stop)
        return self

    def _stop(self, sig, frame):
        self.ignore()
        raise _Stopped(sig)

    def ignore(self) -> None:
        for sig in self.old:
            signal.signal(sig, signal.SIG_IGN)

    def __exit__(self, *exc) -> None:
        for sig, old in self.old.items():
            signal.signal(sig, old)


_FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_CHANGED = "it changed while it was copied"


def _down(root: int, parts: tuple[str, ...]) -> int:
    """A descriptor of a folder below root. Each name is opened from the one before and a link is refused, so a folder of
    the workspace that is swapped for a link meanwhile does not lead out of it."""
    fd = os.open(".", _FOLDER, dir_fd=root)
    for name in parts:
        try:
            below = os.open(name, _FOLDER, dir_fd=fd)
        finally:
            os.close(fd)
        fd = below
    return fd


def _entries(fd: int):
    """(name, its lstat or the error) for all in an open folder; what vanished meanwhile is left out."""
    with os.scandir(fd) as found:
        names = [e.name for e in found]
    for name in names:
        try:
            yield name, os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError as exc:
            yield name, exc


def _no_room(src: int, state: Path) -> str:
    """Why a copy of the workspace does not fit into the state directory's file system, or ''."""
    need = count = 0
    todo: list[tuple[str, ...]] = [()]
    while todo:
        parts, fd = todo.pop(), None
        try:
            fd = _down(src, parts)
            for name, st in _entries(fd):
                if isinstance(st, OSError):
                    continue
                count += 1
                # what it takes there: whole blocks, and none for the holes of a sparse file
                need += max(4096, (min(st.st_size, st.st_blocks * 512) + 4095) & ~4095) if stat.S_ISREG(st.st_mode) else 4096
                if stat.S_ISDIR(st.st_mode):
                    todo.append((*parts, name))
        except OSError:   # _copy() names it
            pass
        finally:
            if fd is not None:
                os.close(fd)
    there = os.statvfs(state)
    free = there.f_bavail * there.f_frsize
    if need + COPY_ROOM > free:
        return (f"a copy of it takes {need / 1e6:,.0f} MB and {COPY_ROOM / 1e6:,.0f} MB have to stay free; {state} has "
                f"{free / 1e6:,.0f} MB")
    if there.f_files and count + 1000 > there.f_favail:
        return f"it has {count:,} files and folders; {state} has room for {there.f_favail:,}"
    return ""


def _mode(st: os.stat_result) -> int:
    """The mode of the copy. The copy is this user's: of another user's file, the owner may do what group and others may."""
    mode = stat.S_IMODE(st.st_mode)
    return mode if st.st_uid == os.getuid() else mode & ~0o6000 | ((mode | mode >> 3) & 7) << 6


def _copy_file(name: str, fd: int, into: int) -> tuple[str, str]:
    """Copy one regular file: ("copied", ""); ("gone", ""); ("left", why it could not be read), and then nothing of it is
    there; or ("changed", ""): it was another one after each of COPY_TRIES copies, and the last is kept as it was read (a log
    that a program writes all the time). Else the copy is the file as it was at one time (GPT review of 969ef2b): no mix of
    two, and no zeros where the file was cut. An error on the copy's side is raised."""
    for more in range(COPY_TRIES - 1, -1, -1):
        try:   # O_NONBLOCK: a pipe in its place would wait for a writer
            src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
        except FileNotFoundError:
            return "gone", ""
        except OSError as exc:
            return "left", _CHANGED if exc.errno == errno.ELOOP else exc.strerror
        try:
            st = os.fstat(src)
            if not stat.S_ISREG(st.st_mode):
                return "left", _CHANGED
            if 0 <= time.time_ns() - max(st.st_mtime_ns, st.st_ctime_ns) < COPY_TICK_NS:
                time.sleep(COPY_TICK_NS / 1e9)
                st = os.fstat(src)
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=into)
            try:
                try:
                    size = _copy_data(src, out, st)
                    now = os.fstat(src)
                except OSError as exc:
                    os.unlink(name, dir_fd=into)
                    return "left", exc.strerror
                same = size == st.st_size and _state(now) == _state(st)
                if same or not more:
                    os.ftruncate(out, size if same else max(os.lseek(out, 0, os.SEEK_END), min(size, now.st_size)))
                    os.fchmod(out, _mode(now))
                    os.utime(out, ns=(now.st_atime_ns, now.st_mtime_ns))
                    return "copied" if same else "changed", ""
            finally:
                os.close(out)
            os.unlink(name, dir_fd=into)
        finally:
            os.close(src)


def _state(st: os.stat_result) -> tuple[int, int, int]:
    return st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _copy_data(src: int, out: int, st: os.stat_result) -> int:
    """Copy what the file has up to the size in st, but no holes, and return how far it went: that size, or less if it was
    cut short meanwhile. OSError: it cannot be read; _CopyError: the copy cannot be written."""
    at, holes = 0, st.st_blocks * 512 < st.st_size
    while at < st.st_size:   # not to the end of a file that grows meanwhile
        end = st.st_size
        if holes:
            try:
                data = os.lseek(src, at, os.SEEK_DATA)
            except OSError as exc:
                if exc.errno == errno.ENXIO:   # only a hole is left
                    return st.st_size
                holes = False   # this file system cannot tell
            else:
                if data >= end:
                    return end
                at, end = data, min(end, os.lseek(src, data, os.SEEK_HOLE))
            os.lseek(src, at, os.SEEK_SET)
            os.lseek(out, at, os.SEEK_SET)
        while at < end:
            block = os.read(src, min(end - at, 1 << 20))
            if not block:   # cut short meanwhile
                return at
            at += len(block)
            view = memoryview(block)
            while view:
                try:
                    view = view[os.write(out, view):]
                except OSError as exc:
                    raise _CopyError(exc) from exc
    return at


class _CopyError(Exception):
    """The copy cannot be written: no check runs."""


def _copy(src: int, top: Path) -> tuple[list[str], list[str]]:
    """Copy the workspace open as src to top/work, as it is: links stay links, modes and times are kept, a pipe is made anew.
    Sockets, devices and what cannot be read are left out: the first list returned names them and why. The second names the
    files that changed all the time (_copy_file). Each file is as it was at one time, not all of them at the same time. What
    vanishes meanwhile is skipped, what cannot be written raises. top is private (0700), so the modes in it open nothing to anyone."""
    os.mkdir(top, 0o700)
    own = os.stat(top)
    os.mkdir(top / "work", 0o700)
    dst = os.open(top / "work", _FOLDER)
    left: list[str] = []
    changed: list[str] = []

    def leave(parts, why) -> None:
        left.append(f"{ascii('/'.join(parts) or '.')} ({why})")
    todo: list[tuple[tuple[str, ...], os.stat_result]] = [((), os.fstat(src))]
    try:
        while todo:
            parts, st = todo.pop()
            into = _down(dst, parts)
            fd = None
            try:
                try:
                    fd = _down(src, parts)
                    found = list(_entries(fd))
                except FileNotFoundError:
                    found = []
                except OSError as exc:
                    leave(parts, "a folder: " + (_CHANGED if exc.errno in (errno.ELOOP, errno.ENOTDIR) else exc.strerror))
                    found = []
                for name, it in found:
                    path = (*parts, name)
                    if isinstance(it, OSError):
                        leave(path, it.strerror)
                    elif stat.S_ISREG(it.st_mode):
                        what, why = _copy_file(name, fd, into)
                        if what == "left":
                            leave(path, why)
                        elif what == "changed":
                            changed.append(ascii("/".join(path)))
                    elif stat.S_ISDIR(it.st_mode):
                        if (it.st_dev, it.st_ino) == (own.st_dev, own.st_ino):
                            leave(path, "the copy itself, mounted there")
                            continue
                        os.mkdir(name, 0o700, dir_fd=into)
                        todo.append((path, it))
                    elif stat.S_ISLNK(it.st_mode):
                        try:
                            target = os.readlink(name, dir_fd=fd)
                        except FileNotFoundError:
                            continue
                        except OSError as exc:
                            leave(path, _CHANGED if exc.errno == errno.EINVAL else exc.strerror)
                            continue
                        os.symlink(target, name, dir_fd=into)
                        os.utime(name, ns=(it.st_atime_ns, it.st_mtime_ns), dir_fd=into, follow_symlinks=False)
                    elif stat.S_ISFIFO(it.st_mode):
                        os.mkfifo(name, 0o600, dir_fd=into)
                        os.chmod(name, _mode(it), dir_fd=into)
                        os.utime(name, ns=(it.st_atime_ns, it.st_mtime_ns), dir_fd=into)
                    else:
                        leave(path, "a socket" if stat.S_ISSOCK(it.st_mode) else "a device")
                os.fchmod(into, _mode(st))   # all that is made in it is there: neither changes any more
                os.utime(into, ns=(st.st_atime_ns, st.st_mtime_ns))
            finally:
                os.close(into)
                if fd is not None:
                    os.close(fd)
    finally:
        os.close(dst)
    return left, changed


def child(argv) -> int:
    # argv: log, timeout, run id, the copy's "st_dev:st_ino", its path, "--", command (cmd[0] is the interpreter)
    log, timeout, run_id, identity, work, cmd = Path(argv[0]), float(argv[1]), argv[2], argv[3], Path(argv[4]), argv[6:]
    try:
        st = os.stat(work, follow_symlinks=False)
    except OSError:
        st = None
    if st is None or f"{st.st_dev}:{st.st_ino}" != identity:
        print(f"run_checks child: refusing: {work} is not the copy of the workspace ({identity})", file=sys.stderr)
        return 1  # no log: no evidence
    SG = _sandbox()
    unit = _is_unittest(cmd)
    nonce = secrets.token_hex(16)
    run_argv = ["PYTHON", "-c", GUARD + RUNNER, identity, *cmd[3:]] if unit else ["PYTHON", "-c", PLAIN, identity, *cmd[1:]]
    try:
        r = SG.run_sandboxed(run_argv, work, stdin=(nonce + "\n").encode() if unit else b"", timeout=timeout)
    except SG.SandboxUnavailable as exc:
        _write_new(log, f"$ {shlex.join(cmd)}\nrun: {run_id}\nNOT RUN: no sandbox ({exc})\n")
        return 0  # recorded: judge() reads not-run from the log; the watchdog spends no repair on it
    if not r["timed_out"] and not r["stderr"].startswith(GUARD_OK):
        # the guard did not confirm /work is the copy of the workspace (or the sandbox never started the check): no evidence
        why = ("the sandbox's /work is not the copy of the workspace" if r["stderr"].startswith("HOLDSHORT-WORK-MISMATCH")
               else "the check did not start in the sandbox")
        print(f"run_checks child: {why}; no evidence ({r['stderr'][:200]!r})", file=sys.stderr)
        return 1
    rc = 124 if r["timed_out"] else r["rc"]
    refused = ""
    if r.get("over_limit"):
        refused = f"the check wrote more than {SG.MAX_CHECK_OUTPUT >> 20} MB to {r['over_limit']} and was stopped"
    result = "not-applicable"
    if unit:  # the verdict comes from the runner's framed line, never from text the tested code printed
        tag = f"HOLDSHORT-UNITTEST {nonce} "
        found = [line[len(tag):] for line in r["stdout"].splitlines() if line.startswith(tag)]
        result = "none" if not found else "ambiguous" if len(found) > 1 else found[0]
    # the header is written by the host from what it observed; the run's own output comes after "--- stdout"
    _write_new(log, f"$ {shlex.join(cmd)}  (sandboxed; /work is a copy of the workspace)\nrun: {run_id}\nexit {rc}\n"
                    f"timed-out: {'yes' if r['timed_out'] else 'no'}\n{'refused: ' + refused + chr(10) if refused else ''}"
                    f"unittest: {result}\nevidence: {EVIDENCE}\n"
                    f"--- stdout\n{r['stdout']}\n--- stderr\n{r['stderr']}")
    # recorded: the verdict (failed, timed-out, ...) is in the log; a non-zero exit here would make host_watchdog count
    # a failed attempt and spend a repair on a verification result (GPT on 966b74c)
    return 0


def judge(argv: list[str], run_id: str, log: Path) -> dict:
    """What this run observed for one check, read only from the header the host wrote (never the run's output). The
    header must name this invocation's run id: a log another run wrote is not this run's evidence (GPT on c6aa77d)."""
    try:
        text = log.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {"exit-code": None, "tests-ran": None, "status": "no-log", "output-sha256": None}
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    header = text.split("\n--- stdout\n", 1)[0]
    run = r"\nrun: " + re.escape(run_id)
    if re.fullmatch(r"\$ [^\n]*" + run + r"\nNOT RUN: no sandbox[^\n]*\n?", header):
        return {"exit-code": None, "tests-ran": None, "status": "not-run", "output-sha256": sha}
    m = re.fullmatch(r"\$ [^\n]*" + run + r"\nexit (-?\d+)\ntimed-out: (yes|no)\n(?:refused: ([^\n]*)\n)?unittest: ([^\n]*)\nevidence: " + re.escape(EVIDENCE),
                     header)
    if not m:
        return {"exit-code": None, "tests-ran": None, "status": "no-log", "output-sha256": sha}
    code, timed_out, refused, unit = int(m.group(1)), m.group(2) == "yes", m.group(3), m.group(4)
    ev = {"exit-code": code, "tests-ran": None, "output-sha256": sha}
    if refused:  # too much output: a failure with its reason
        return {**ev, "status": "failed", "reason": refused}
    if timed_out:
        return {**ev, "status": "timed-out"}  # no observed violation: indeterminate, not failed
    if not _is_unittest(argv):
        return {**ev, "status": "advisory-pass" if code == 0 else "failed"}
    try:
        rec = json.loads(unit)
    except ValueError:
        rec = None
    if not isinstance(rec, dict):
        return {**ev, "status": "no-log"}  # the runner reported nothing, or twice: indeterminate
    counted = all(isinstance(rec.get(k), int) for k in ("tests-run", "passed", "failures", "errors",
                                                         "unexpected-successes")) and isinstance(rec.get("stopped"), bool)
    if counted:
        ev["tests-ran"], ev["tests-passed"] = rec["tests-run"], rec["passed"]
    tampered = rec.get("tampered")
    if isinstance(tampered, list) and tampered and all(isinstance(t, str) for t in tampered):
        # the harness was changed: a violation, even when the run also broke (GPT on 0bccd46: classify it before
        # a runner error, which alone is only missing evidence)
        return {**ev, "status": "tampered", "tampered": tampered}
    if "error" in rec or not counted or tampered not in (None, []):
        return {**ev, "status": "no-log"}  # the runner broke, or its record is malformed: indeterminate
    if rec["failures"] or rec["errors"] or rec["unexpected-successes"]:
        return {**ev, "status": "failed"}  # including a failfast stop after the failure
    if rec["stopped"]:
        return {**ev, "status": "incomplete"}  # stopped before the end with no failure (-c and ^C): indeterminate
    if rec["passed"] == 0:
        return {**ev, "status": "no-tests"}  # nothing ran, or only skips and expected failures: indeterminate
    if rec.get("successful") is not True:
        return {**ev, "status": "no-log"}
    return {**ev, "status": "advisory-pass" if code == 0 else "no-log"}


def outcome_of(statuses: list[str]) -> tuple[str, str]:
    """Never accepted / verified: a pass observed in process is advisory (EVIDENCE); a human approves the work."""
    if statuses and all(s == "advisory-pass" for s in statuses):
        return "partial", "advisory"
    if any(s in ("failed", "tampered") for s in statuses):
        return "verification-failed", "failed"
    return "partial", "unverified"


def _not_run(c: dict) -> dict:
    return {"command": c["command"], "exit-code": None, "output-ref": None, "output-sha256": None,
            "tests-ran": None, "watchdog-exit": None, "status": "not-run"}


def _lock_workspace(ws: Path) -> int | str | None:
    """Hold an exclusive flock on the workspace directory itself for the whole invocation; None when another invocation
    holds it. The lock does not depend on the state directory, the run id or host_watchdog's run-specific state, so two
    invocations on one workspace never run checks in it at the same time (GPT on 7eea0ea). Non-blocking: the second is
    refused (exit 2) rather than queued, so nothing waits without a bound. -1: no flock on this platform.
    The same open descriptor goes to each check's host_watchdog (--hold-fd) and on to its keeper, which keeps it until
    the check's tree has ended: if this process dies mid-check, the lock lasts until the check is gone (GPT on 81c10aa).
    The check itself never gets it (the keeper starts it with close_fds), so workspace code cannot unlock it."""
    if fcntl is None:
        return -1
    try:
        # not inheritable (the checks never hold it); ws is already resolved, so a symlink here was put there since
        # the checks and is refused (break test, H8)
        fd = os.open(ws, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:  # missing, not a directory, not readable: a refusal, never a traceback (break test, H7)
        return f"the workspace {ws} cannot be opened ({exc.strerror})"
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError as exc:  # no lock support (ENOLCK), or a filesystem that refuses it
        os.close(fd)
        return f"the workspace {ws} cannot be locked ({exc.strerror})"
    if fd < 3:  # started with a standard descriptor closed: never hand the lock on as a child's stdin/out/err (H6)
        high = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3)  # the same open file description, so the same lock
        os.close(fd)
        fd = high
    return fd


TEST_QUARANTINE_ROOT = None  # tests only (in-process): replaces <home>/.local/state, as openrouter.TEST_STATE_ROOT
QUARANTINE_PARTS = ("holdshort", "grok", "quarantine")


def _quarantine_location() -> tuple[Path, tuple[str, ...]] | str:
    """(trusted base, components below it) of this user's one quarantine directory: <home>/.local/state/holdshort/grok/
    quarantine, with <home> from the password database (as openrouter.state_dir), or a problem. There is no flag or
    variable for it: one namespace per user, so every invocation on a workspace sees the same markers (GPT on d4af6e7).
    Without a password-database entry there is no trusted home and nothing runs: $HOME is never used (GPT on 2ba4bd1).
    The home is used exactly as the password database gives it, never resolved: _open_quarantine walks that path, so a
    home reached through a symlink (for example /home -> /var/home) is refused, as is a path with "..", rather than
    trusting where the link points today (GPT on 6ff831d)."""
    if TEST_QUARANTINE_ROOT is not None:
        base, why = str(TEST_QUARANTINE_ROOT), "the test root"
        parts = QUARANTINE_PARTS
    else:
        try:
            import pwd
            base = pwd.getpwuid(os.getuid()).pw_dir
        except (ImportError, KeyError):
            return f"user {os.getuid()} has no home in the password database"
        why, parts = f"user {os.getuid()}'s home in the password database", (".local", "state", *QUARANTINE_PARTS)
    # exactly one root: pathlib keeps a leading "//" as its own anchor while the walk opens "/", and the overlap checks
    # and the walk must name the same directories (GPT on 7519b31)
    if not base or Path(base).anchor != "/" or ".." in Path(base).parts:
        return f"{why} ({base!r}) is not an absolute path from '/' without '..'"
    return Path(base), parts


def _open_quarantine(base: Path, parts: tuple[str, ...]) -> int | str:
    """A descriptor of the quarantine directory, or a problem. The walk starts at / and opens every component of the
    path as given with O_DIRECTORY|O_NOFOLLOW (a symlink anywhere on it, the home included, is refused) and fstat checks
    each,
    so no other principal can change where the walk leads (GPT on 2ba4bd1):
    - above the base: owned by root or this user, and not writable by group or others unless sticky (as /tmp is);
    - the base and below: owned by this user and not writable by group or others; the last also private (0700).
    Below the base, missing components are created 0700. Every marker operation goes through the returned descriptor,
    never through a path again (GPT on d4af6e7)."""
    uid = os.getuid()
    above, below = base.parts[1:], parts
    try:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        return f"/ cannot be opened ({exc.strerror})"
    where = Path("/")
    try:
        steps = [(name, False) for name in above] + [(name, True) for name in below]
        for index in range(-1, len(steps)):
            if index >= 0:
                name, create = steps[index]
                where = where / name
                if create:
                    try:
                        os.mkdir(name, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = nxt
            st = os.fstat(fd)
            mode = stat.S_IMODE(st.st_mode)
            ours = index >= len(above) - 1  # the base itself and everything below it
            if ours and (st.st_uid != uid or mode & 0o022):
                os.close(fd)
                return f"{where} must be owned by this user and not writable by group or others (mode {mode:o})"
            if not ours and (st.st_uid not in (0, uid) or (mode & 0o022 and not mode & stat.S_ISVTX)):
                os.close(fd)
                return f"{where} can be changed by another user (owner {st.st_uid}, mode {mode:o})"
        mode = stat.S_IMODE(os.fstat(fd).st_mode)
        if mode & 0o077:
            os.close(fd)
            return f"{where} is not private (mode {mode:o}; chmod 700 it)"
        return fd
    except OSError as exc:
        os.close(fd)
        return f"{where} is not a directory reached without a symlink ({exc.strerror})"


class _Marker:
    """The workspace's quarantine marker: <st_dev>-<st_ino>.json, keyed to the locked directory's identity like the lock
    and the sandbox bind, so a renamed or aliased workspace keeps it (GPT on e03f83a), in the quarantine directory held
    open as `dirfd`. It exists from before each check until host_watchdog's record shows a cleanup the kernel confirmed;
    one left behind (a cleanup not confirmed, or a front end that died mid-check) makes every later invocation refuse
    until a human clears it with --clear-quarantine (GPT on 2211eb2)."""

    def __init__(self, dirfd: int, where: Path, identity: str):
        self.dirfd, self.name = dirfd, identity.replace(":", "-") + ".json"
        self.path = where / self.name  # for messages only

    def exists(self) -> bool:
        try:
            os.stat(self.name, dir_fd=self.dirfd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def read(self) -> str:
        fd = os.open(self.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.dirfd)
        with os.fdopen(fd, "rb") as fh:
            return fh.read().decode("utf-8", "replace")

    def _create(self, name: str, text: str) -> None:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.dirfd)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)

    def write(self, content: dict, new: bool) -> None:
        text = json.dumps(content, indent=2) + "\n"
        if new:
            self._create(self.name, text)
            return
        tmp = self.name + ".tmp"
        try:
            os.unlink(tmp, dir_fd=self.dirfd)
        except FileNotFoundError:
            pass
        self._create(tmp, text)
        os.replace(tmp, self.name, src_dir_fd=self.dirfd, dst_dir_fd=self.dirfd)

    def remove(self) -> None:
        os.unlink(self.name, dir_fd=self.dirfd)


def _cleanup_of(state: Path) -> tuple[bool, str]:
    """(confirmed, status) of one check's process tree, from host_watchdog's per-run state: the attempt's recorded
    cleanup must be one the kernel confirmed. Anything else is not confirmed: not verified, failed, a missing field, no
    attempt recorded (an outcome the watchdog could not establish), an unreadable state, or no state at all (which
    does not show that nothing launched, so a launch failure quarantines too)."""
    try:
        raw = state.read_text(encoding="utf-8")
    except FileNotFoundError:  # not evidence that nothing launched: the state can be gone after a launch (GPT on e03f83a)
        return False, "no-watchdog-state"
    except (OSError, UnicodeError):  # including a state that is not UTF-8 (GPT on d4af6e7)
        return False, "unreadable"
    try:
        record = json.loads(raw)
    except RecursionError:  # nesting too deep to decode (GPT on 6ff831d)
        return False, "unreadable"
    except ValueError:
        return False, "unknown"
    history = record.get("history") if isinstance(record, dict) else None
    last = history[-1] if isinstance(history, list) and history else None  # its shape first (GPT on 2ba4bd1)
    # the cleanup field the producer writes for each outcome it writes (host_watchdog: success, failed, timeout); any
    # other or missing outcome is unknown, never read as an ordinary exit (GPT on 6ff831d)
    outcome = last.get("outcome") if isinstance(last, dict) else None
    field = {"success": "exit_cleanup", "failed": "exit_cleanup", "timeout": "cleanup"}.get(
        outcome) if isinstance(outcome, str) else None
    if field is None:
        return False, "unknown"
    status = last.get(field)
    return status in VERIFIED_CLEANUP, status if isinstance(status, str) and status else "unknown"


def main() -> int:
    if sys.argv[1:2] == ["--child"]:
        return child(sys.argv[2:])
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--timeout", type=int, default=120,
                    help="seconds for the supervisor of each check. The check itself gets 10 s less, at least 1 s, and "
                         f"never more than {CHECK_TIMEOUT_S} s (default: 120)")
    ap.add_argument("--outcome-out", type=Path, help="write the spec-v2 §10.3 outcome record (JSON) here")
    ap.add_argument("--decision", type=Path, help="the dispatched decision JSON, to bind the outcome record to it")
    ap.add_argument("--clear-quarantine", action="store_true",
                    help="remove the workspace's quarantine marker and exit (no check runs). It does not look for "
                         "processes: use it only once you have checked that nothing from the run the marker names "
                         "still runs. Refused while a front end, watchdog or keeper still holds the workspace lock")
    ap.add_argument("--actual-spend", type=float,
                    help="with --outcome-out (required there): the dispatch's settled cost in USD, as dispatch.py "
                         "reported it (0 for the mock)")
    a = ap.parse_args()
    if a.timeout <= 0:  # the watchdog would refuse it after the quarantine marker exists (break test of 1e4bd27, H9)
        print("refusing: --timeout must be a positive number of seconds", file=sys.stderr)
        return 2
    if a.outcome_out is not None and not (a.actual_spend is not None and math.isfinite(a.actual_spend)
                                          and a.actual_spend >= 0):
        print("refusing: --outcome-out needs --actual-spend, the settled cost in USD (a finite number >= 0)",
              file=sys.stderr)
        return 2
    dec = {}
    if a.decision is not None:
        dec = json.loads(a.decision.read_text(encoding="utf-8"))
        dec = dec if isinstance(dec, dict) else {}
    out = a.outcome_out.resolve() if a.outcome_out is not None else None
    spec = importlib.util.spec_from_file_location("grok_route", HERE / "route.py")
    route = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(route)
    brief = json.loads(a.brief.read_text(encoding="utf-8"))
    a.state_dir = a.state_dir.resolve()
    # the checks run workspace code with /work writable: evidence the host writes (logs, watchdog state, the outcome)
    # must live outside it, or that code could plant a symlink the host then writes through (GPT P1)
    ws = Path(brief["workspace"]).resolve()
    try:
        checked = os.stat(ws)  # the directory the checks below are about; the lock must be this one (break test, H8)
    except OSError:
        checked = None  # the lock's open reports it
    location = _quarantine_location()
    if isinstance(location, str):
        print(f"refusing: no trusted quarantine directory: {location}", file=sys.stderr)
        return 2
    qbase, qparts = location
    qdir = qbase.joinpath(*qparts)
    for what, path in (("--state-dir", a.state_dir), ("--outcome-out", out), ("the quarantine directory", qdir)):
        if path is not None and (path == ws or path.is_relative_to(ws)):
            print(f"refusing: {what} {path} is inside the workspace {ws}; keep evidence outside it", file=sys.stderr)
            return 2
    for what, path in (("--state-dir", a.state_dir), ("--outcome-out", out)):
        # nothing the host writes may be, or replace, a quarantine marker or its temp file (GPT on e03f83a)
        if path is not None and (path == qdir or path.is_relative_to(qdir) or qdir.is_relative_to(path)):
            print(f"refusing: {what} {path} overlaps the quarantine directory {qdir}", file=sys.stderr)
            return 2
    qfd = _open_quarantine(qbase, qparts)
    if isinstance(qfd, str):
        print(f"refusing: the quarantine directory: {qfd}", file=sys.stderr)
        return 2
    lock = _lock_workspace(ws)
    if isinstance(lock, int) and lock >= 0:
        held = os.fstat(lock)
        if checked is None or (held.st_dev, held.st_ino) != (checked.st_dev, checked.st_ino):
            os.close(lock)
            lock = f"the workspace {ws} changed between its checks and its lock"
    if isinstance(lock, str):
        os.close(qfd)
        print(f"refusing: {lock}", file=sys.stderr)
        return 2
    if lock is None:
        os.close(qfd)
        print(f"refusing: another run_checks.py invocation is running checks in the workspace {ws}; run them one at a "
              f"time", file=sys.stderr)
        return 2
    try:
        st = os.fstat(lock) if lock >= 0 else os.stat(ws)
        marker = _Marker(qfd, qdir, f"{st.st_dev}:{st.st_ino}")
        if a.clear_quarantine:
            try:
                print(f"clearing the quarantine of {ws}: {marker.read().strip()}")
                marker.remove()
            except FileNotFoundError:
                print(f"{ws} is not quarantined")
            return 0
        try:
            quarantined = marker.exists()
        except OSError as exc:
            print(f"refusing: the quarantine marker {marker.path} cannot be looked at ({exc.strerror})", file=sys.stderr)
            return 2
        if quarantined:
            print(f"refusing: the workspace {ws} is quarantined ({marker.path}): a check's cleanup was never confirmed, so a "
                  f"process from it may still run. Check that nothing from that run still runs, then "
                  f"run this command again with --clear-quarantine.", file=sys.stderr)
            return 2
        try:
            return _run(a, brief, dec, out, route, ws, lock, marker)
        except _Stopped as exc:
            sig = signal.Signals(exc.args[0])
            held = (f"; a check was running and its cleanup is not confirmed, so the workspace is quarantined ({marker.path}): "
                    f"see --clear-quarantine" if marker.exists() else "")
            print(f"stopped by {sig.name}: no outcome{held}", file=sys.stderr)
            return 128 + sig
    finally:
        os.close(qfd)
        if lock >= 0:
            os.close(lock)


# Of Python's variables, what is started keeps these two if their path is a good one, and the four that cannot name code. The
# rest goes: PYTHONPATH and PYTHONUSERBASE name folders with code, and PYTHONSAFEPATH=1 hides tools/ from host_watchdog.py.
_PYTHON_PATHS = ("PYTHONHOME", "PYTHONPYCACHEPREFIX")
_PYTHON_KEPT = (*_PYTHON_PATHS, "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONCOERCECLOCALE", "PYTHONDONTWRITEBYTECODE")


def _leave_the_workspace(ws: Path) -> None:
    """No process that is started from here loads code from the workspace or its copy: Python and the dynamic linker take an
    empty or relative entry of these variables for the working directory, so a check's json.py or libutil.so.1 ran on the
    host, outside the sandbox (break test of bdfe0a9, F1). What runs here needs the standard library only."""
    real = Path(os.path.realpath(ws))

    def inside(path: str) -> bool:
        return Path(os.path.realpath(path)).is_relative_to(real)
    if sys.executable:   # relative if PATH has a relative entry: after the chdir it would be another Python (48ed913)
        sys.executable = os.path.abspath(sys.executable)
        if inside(sys.executable) or inside(os.path.dirname(sys.executable)) or inside(sys.prefix):
            print(f"note: the Python that runs this, {sys.executable}, lies in the workspace: code there runs on the host, "
                  f"outside the sandbox. Start run_checks.py with another one", file=sys.stderr)
            if not inside(sys.executable):   # a virtual environment: the Python it was made from
                sys.executable = os.path.realpath(sys.executable)
    os.chdir("/")
    for name in [n for n in os.environ if n.startswith("PYTHON") and n not in _PYTHON_KEPT]:
        del os.environ[name]
    os.environ["PYTHONNOUSERSITE"] = "1"   # its folder is in HOME, which may be the workspace
    for name, between in (("PATH", ":"), ("LD_LIBRARY_PATH", "[:;]"), ("LD_PRELOAD", "[: ]"), ("LD_AUDIT", ":"),
                          *((name, ":") for name in _PYTHON_PATHS)):
        if name in os.environ:
            kept = [p for p in re.split(between, os.environ[name]) if (os.path.isabs(p) and not inside(p))
                    or (p and "/" not in p and name in ("LD_PRELOAD", "LD_AUDIT"))]   # a library's plain name is looked up
            os.environ.pop(name)
            if kept:
                os.environ[name] = ":".join(kept)


def _run(a, brief: dict, dec: dict, out: Path | None, route, ws: Path, lock: int, marker: "_Marker") -> int:
    """Run every check of the brief on one copy of the workspace, with the workspace lock held (main). The copy is gone
    afterwards, whichever way this ends, or its path is printed."""
    try:
        a.state_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"refusing: the state directory {a.state_dir} cannot be made ({exc.strerror})", file=sys.stderr)
        return 2
    _leave_the_workspace(ws)
    SG = _sandbox()
    ready, why = SG.sandbox_status()
    # this invocation's own evidence paths: another run sharing the state directory never writes or reads them, and
    # each log's header names the run id, which judge() requires (GPT on c6aa77d)
    run_id = secrets.token_hex(8)
    if not ready:
        return _checked(a, brief, dec, out, route, ws, lock, marker, run_id, None, "", f"no sandbox: {why}", [], [])
    # the directory that was locked, by its descriptor, never by reopening a path that may since name another directory
    # (GPT on 81c10aa)
    try:
        src = os.open(".", _FOLDER, dir_fd=lock)
    except OSError as exc:
        print(f"refusing: the workspace {ws} cannot be opened ({exc.strerror})", file=sys.stderr)
        return 2
    try:
        try:
            why = _no_room(src, a.state_dir)
        except OSError as exc:   # the state directory is gone, or its disk
            print(f"refusing: the state directory {a.state_dir} cannot be used ({exc.strerror})", file=sys.stderr)
            return 2
        if why:
            print(f"refusing: the checks run on a copy of the workspace {ws}, and it does not fit: {why}", file=sys.stderr)
            return 2
        top = a.state_dir / f"copy-{run_id}"
        with _Signals() as signals:
            try:
                try:
                    left, changed, identity, cannot, start = [], [], "", "", time.monotonic()
                    try:
                        left, changed = _copy(src, top)
                        made = os.stat(top / "work")
                        identity = f"{made.st_dev}:{made.st_ino}"  # the child refuses a folder that is not this one
                    except Exception as exc:
                        cannot = "the workspace could not be copied: " + str(exc).encode("ascii", "backslashreplace").decode()
                    else:
                        print(f"the checks run on a copy of the workspace, made in {time.monotonic() - start:.1f} s")
                    for what, paths in (("not in the copy", left), ("changed while it was copied, and is there as it was last read", changed)):
                        for path in paths[:20]:
                            print(f"  {what}: {path}")
                        if paths[20:]:
                            print(f"  {what}: {len(paths) - 20} more")
                    return _checked(a, brief, dec, out, route, ws, lock, marker, run_id, top, identity, cannot, left, changed)
                finally:
                    signals.ignore()
            finally:   # twice: a signal can arrive as the first of these starts
                signals.ignore()
                rest = SG._remove(top)
                if rest:
                    print(f"the copy of the workspace could not be removed: {rest}. It holds files that a check wrote: do not "
                          f"run git there, delete it", file=sys.stderr)
    finally:
        os.close(src)


def _checked(a, brief: dict, dec: dict, out: Path | None, route, ws: Path, lock: int, marker: "_Marker", run_id: str,
             top: Path | None, identity: str, cannot: str, left: list[str],
             changed: list[str]) -> int:
    """Run the checks on the copy, top/work, or none of them if `cannot` says why, and write the outcome."""
    quarantined = None
    checks = []
    for i, c in enumerate(brief["acceptanceChecks"], 1):
        if quarantined is not None:  # a check's tree may still be running: run nothing more in this copy
            print(f"check {i}: NOT RUN (the workspace is quarantined after check {quarantined}): {c['command']}")
            checks.append(_not_run(c))
            continue
        if cannot:
            print(f"check {i}: NOT RUN ({cannot}): {c['command']}")
            checks.append(_not_run(c))
            continue
        try:
            argv = shlex.split(c["command"])
        except ValueError:
            argv = []
        if argv[:1] != ["python3"]:
            print(f"check {i}: NOT RUN (only python3 commands are run): {c['command']}")
            checks.append(_not_run(c))
            continue
        if _unittest_elsewise(argv):
            print(f"check {i}: NOT RUN (unittest runs only as `python3 -m unittest ...`): {c['command']}")
            checks.append(_not_run(c))
            continue
        log = a.state_dir / f"check-{i}-{run_id}.log"
        log.unlink(missing_ok=True)  # only a log this run writes is evidence (never an older or planted one)
        check_timeout = min(CHECK_TIMEOUT_S, max(1, a.timeout - 10))  # inside the watchdog's own bound
        state = a.state_dir / f"check-{i}-{run_id}-watchdog.json"
        info = {"workspace": str(ws), "copy": str(top), "run-id": run_id, "check": i, "command": c["command"],
                "state": str(state), "started": time.time(),
                "reason": "a check was started and its cleanup has not been confirmed (if this file is still here, "
                          "the run ended before it was)"}
        marker.write(info, new=True)
        rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--child", str(log), str(check_timeout), run_id,
                              identity, str(top / "work"), "--",
                              sys.executable, *argv[1:]],
                             f"grok-check-{brief['taskId']}-{i}", state, a.timeout,
                             **({"hold_fd": lock} if lock >= 0 else {}))
        confirmed, cleanup = _cleanup_of(state)
        ev = {**judge(argv, run_id, log), "watchdog-exit": rc, "cleanup": cleanup}
        if confirmed:
            marker.remove()
        else:
            marker.write({**info, "cleanup": cleanup, "reason": f"check {i}'s cleanup was not confirmed ({cleanup}): a "
                          f"process from it may still run"}, new=False)
            quarantined = i
            if ev["status"] == "advisory-pass":  # never a pass while a writer may be left (GPT on 2211eb2)
                ev = {**ev, "status": "cleanup-unverified", "log-status": "advisory-pass"}
        if ev["status"] == "advisory-pass" and rc != 0:
            # the log says passed but the supervision of the run did not end in success (an outer timeout, an outcome
            # the watchdog could not establish, an escalation): not a pass. Both pieces of evidence are kept (GPT on
            # 0bccd46). An observed failure or tampering stays what it is.
            ev = {**ev, "status": "watchdog-failed", "log-status": "advisory-pass"}
        if rc == NO_SANDBOX or ev["status"] == "not-run":
            print(f"check {i}: NOT RUN (no sandbox) {c['command']}  log: {log}")
            checks.append({"command": c["command"], "output-ref": str(log), **ev, "status": "not-run"})
            continue
        word = {"advisory-pass": "ADVISORY PASS", "failed": "FAIL", "no-tests": "NO TEST PASSED", "no-log": "NO EVIDENCE",
                "timed-out": "TIMED OUT", "tampered": "TAMPERED", "incomplete": "INCOMPLETE (suite stopped)",
                "watchdog-failed": "WATCHDOG DID NOT SUCCEED",
                "cleanup-unverified": "CLEANUP NOT CONFIRMED"}[ev["status"]]
        ran = f", {ev['tests-ran']} tests" if ev["tests-ran"] is not None else f": {ev['reason']}" if "reason" in ev else ""
        print(f"check {i}: {word} (rc {rc}, exit {ev['exit-code']}{ran}) {c['command']}  [expect: {c['expect']}]  log: {log}")
        checks.append({"command": c["command"], "output-ref": str(log), **ev})
    outcome, verification = outcome_of([c["status"] for c in checks])
    print(f"outcome: {outcome} ({verification})")
    if verification == "advisory":
        print("every check ran and passed; the pass is advisory, not verified: a human approves the work")
    if out is not None:
        record = {"task-id": brief.get("taskId"), "outcome": outcome, "verification": verification,
                  "evidence": {"checks": checks, "run-id": run_id, "actual-spend": a.actual_spend,
                               "files-touched": [], "not-in-the-copy": left, "changed-while-copied": changed,
                               "notes": "observed by hosts/grok/run_checks.py; no worker claim is evidence; a pass is "
                                        + EVIDENCE},
                  "original-brief-fingerprint": dec.get("brief-fingerprint"), "owner-profile": dec.get("profile"),
                  "decision-sha256": dec.get("decision-sha256")}
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)  # never via a symlink
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(record, indent=2) + "\n")
        except OSError as exc:
            print(f"the outcome could not be written, {out} is missing or incomplete ({exc.strerror})", file=sys.stderr)
            return 1
    # exit 0 = every check ran and passed; the record says partial / advisory; a human approves the work
    return 0 if verification == "advisory" else 1


if __name__ == "__main__":
    sys.exit(main())
