#!/usr/bin/env python3
"""Run one command with a hard deadline, bounded output and whole-tree termination (host_watchdog's executor).

host_watchdog decides whether a command runs and under which limits; this module only runs it and contains it.
What it guarantees, by platform (each proved on CI by tools/test_watchdog_containment.py):

- POSIX, both: a keeper process (tools/host_keeper.py, ADR-0005) leads a new session and starts the command in it, so
  the keeper, the command and their descendants share one process group. The keeper's one extra job is the supervisor's
  own death: when this process dies, even by SIGKILL, the keeper kills the command tree (below) and exits. While this
  process lives, the keeper only waits, mirrors the command's exit status or signal, and reports on a private pipe
  whether the command started (a missing executable is still FileNotFoundError here).
- Linux: this process becomes a child subreaper (prctl PR_SET_CHILD_SUBREAPER), and so does the keeper, so a
  descendant that leaves the group (setsid, a double fork) stays a descendant of both: it is re-parented to the keeper
  when its parent dies, and here when the keeper dies. On timeout: SIGTERM to the group, a grace period, SIGKILL, then every
  remaining descendant of this process (read from /proc) is killed, and this process's zombie children are reaped by
  pid (never waitpid(-1), which could take another child's status from its Popen). Cleanup is verified only when the
  kernel reports that this process has no child at all (waitid with WNOWAIT), never on an empty /proc scan, which is
  not atomic: as a subreaper, no child means no descendant. The subreaper setting is process-wide: run the watchdog as
  its own process, as every host does; a process that already had a child before the command cannot ask "no child
  left", and reports cleanup as not verified.
- macOS: the same group kill, checked for the group. macOS has no subreaper, so a descendant that left the group
  cannot be found: cleanup is reported as not verified. When this process dies, the keeper notices within 0.1 s (no
  parent-death signal there) and kills the group; a descendant that left it survives, the same limit.
- Windows: the command is created suspended, assigned to a Job Object before its first instruction runs, then
  resumed, so every descendant is in the job (no breakaway is allowed). On timeout the job is terminated and checked
  empty. The job is created with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, and this process holds its only handle, so when
  this process dies, even by TerminateProcess, Windows closes the handle and kills every process in the job; after a
  normal exit the limit is cleared before the handle is closed, so a detached background child keeps running. If the job cannot be set up, or the command cannot be resumed, the command is not run: it is terminated
  (through the job, else the process itself) within a bounded wait, and there is no fallback to an uncontained run.

Output: each stream is read in chunks and only its last TAIL_BYTES are kept, so memory stays bounded whatever the
command writes. The kept bytes are decoded as subprocess's text mode decodes them (the default text encoding, errors
replaced, universal newlines). Nothing waits without a limit: a run returns at most five grace periods after its
deadline on POSIX (SIGTERM, SIGKILL, the sweep, one join per reader) and four on Windows (the job, the process, the
readers), and a descendant that still holds a pipe after a failed cleanup is reported, not waited for.

After a command that exits normally, descendants it left running are not killed (as before this module): only a
timeout, or the death of this process, terminates the tree.
"""
from __future__ import annotations

import json
import locale
import os
import select
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
TAIL_BYTES = 1 << 20  # per stream; the watchdog keeps at most the last 2000 characters
CHUNK = 64 * 1024
GRACE_S = 2.0  # SIGTERM -> SIGKILL, and each later wait for the tree to be gone
KEEPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "host_keeper.py")
KEEPER_START_S = 10.0  # the longest wait for the keeper's report, when that is longer than the command's own deadline

# the reason suffixes host_watchdog writes after "wall-clock timeout: ...s >= ...s — "
VERIFIED = "verified"
NOT_VERIFIED = "not-verified"
FAILED = "failed"


class LaunchError(OSError):
    """The command was not run: it could not be launched, or it could not be contained."""


@dataclass
class Result:
    returncode: int | None
    stdout: str
    stderr: str
    elapsed: float
    timed_out: bool
    cleanup: str = ""  # "" when nothing had to be terminated; else VERIFIED, NOT_VERIFIED or FAILED
    cleanup_detail: str = ""

    def cleanup_summary(self) -> str:
        if self.cleanup == VERIFIED:
            return "process tree killed, cleanup verified"
        if self.cleanup == NOT_VERIFIED:
            return f"process group killed, cleanup not verified ({self.cleanup_detail})"
        return f"cleanup FAILED ({self.cleanup_detail})"


def _text_encoding() -> str:
    """The encoding subprocess's text mode uses (Popen(text=True) with no encoding)."""
    if sys.flags.utf8_mode:
        return "utf-8"
    return locale.getencoding() if hasattr(locale, "getencoding") else locale.getpreferredencoding(False)


def _decode(data: bytes) -> str:
    return data.decode(_text_encoding(), errors="replace").replace("\r\n", "\n").replace("\r", "\n")


class _Tail:
    """Reads one pipe to EOF in a daemon thread, keeping only its last `cap` bytes."""

    def __init__(self, fd: int, cap: int):
        self._buf = bytearray()
        self._cap = cap
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, args=(fd,), daemon=True)
        self.thread.start()

    def _run(self, fd: int) -> None:
        try:
            while True:
                chunk = os.read(fd, CHUNK)
                if not chunk:
                    return
                with self._lock:
                    self._buf += chunk
                    if len(self._buf) > 2 * self._cap:
                        del self._buf[:-self._cap]
        except OSError:
            return

    def join(self, seconds: float) -> bool:
        self.thread.join(max(0.0, seconds))
        return not self.thread.is_alive()

    def text(self) -> str:
        with self._lock:
            return _decode(bytes(self._buf[-self._cap:]))


# ------------------------------------------------------------------------------------------------- POSIX

_subreaper = False


def _become_subreaper() -> bool:
    global _subreaper
    if LINUX and not _subreaper:
        try:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            _subreaper = libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
        except (OSError, AttributeError):
            _subreaper = False
    return _subreaper


def _proc_table() -> dict[int, tuple[str, int, int]]:
    """Linux: pid -> (state, ppid, pgrp) for every visible process."""
    table = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                stat = f.read().decode("ascii", "replace")
            rest = stat[stat.rindex(")") + 2:].split()
            table[int(name)] = (rest[0], int(rest[1]), int(rest[2]))
        except (OSError, ValueError, IndexError):
            continue
    return table


def _descendants(table, root: int, exclude: set[int]) -> list[int]:
    """Live (non-zombie) descendants of `root`, skipping the subtrees of `exclude`."""
    children: dict[int, list[int]] = {}
    for pid, (_, ppid, _) in table.items():
        children.setdefault(ppid, []).append(pid)
    found, stack = [], [root]
    while stack:
        for child in children.get(stack.pop(), []):
            if child in exclude:
                continue
            stack.append(child)
            if table[child][0] != "Z":
                found.append(child)
    return found


def _reap_children(table, exclude: set[int]) -> None:
    """Linux: reap the zombie children of this process, by pid, except `exclude` (the command, whose status its Popen
    collects, and any child this process had before the command). Never waitpid(-1): that could take another
    child's exit status from its own Popen."""
    me = os.getpid()
    for pid, (state, ppid, _) in table.items():
        if ppid == me and state == "Z" and pid not in exclude:
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass


def _has_children() -> bool:
    """Linux: whether this process has any child, live or zombie, as the kernel answers it at once (waitid with WNOWAIT
    reaps nothing). With this process a subreaper, every orphaned descendant becomes its child, so no child means no
    descendant: the one test of an empty tree that a /proc scan, which is not atomic, cannot give."""
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return False
    return True


def _group_alive(proc: subprocess.Popen, pgid: int, before: set[int]) -> bool:
    proc.poll()
    if LINUX:
        table = _proc_table()
        if _subreaper:
            _reap_children(table, before | {proc.pid})
        return any(pgrp == pgid and state != "Z" for state, _, pgrp in table.values())
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _until(predicate, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _read_report(fd: int, until: float) -> dict | None:
    """The keeper's one JSON line; {} when it ended without one; None when none came by `until`. Closes `fd`."""
    data = b""
    try:
        while True:
            left = until - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                return None
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    try:
        report = json.loads(data.decode("utf-8"))
    except ValueError:
        return {}
    return report if isinstance(report, dict) else {}


def _spawn_posix(cmd: list[str], before: set[int], deadline: float, grace_s: float) -> subprocess.Popen:
    """Start the keeper, which starts the command; return the keeper's Popen once the command started. Raises
    FileNotFoundError or LaunchError, as starting the command directly did, when it did not start."""
    r, w = os.pipe()
    try:
        proc = subprocess.Popen([sys.executable, "-E", "-s", KEEPER, str(w), str(os.getpid()), "--", *cmd],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, pass_fds=(w,))
    except OSError as e:
        os.close(r)
        raise LaunchError(f"cannot start the keeper ({e}); the command was not run") from e
    finally:
        os.close(w)
    report = _read_report(r, max(deadline, time.monotonic() + KEEPER_START_S))
    if report and isinstance(report.get("pid"), int):
        return proc
    if report and report.get("error"):  # the keeper could not start the command; it exits on its own
        _close_after(proc, grace_s)
        e = OSError(report.get("errno"), report.get("strerror"), report.get("filename"))
        if report["error"] == "FileNotFoundError":
            raise FileNotFoundError(e.errno, e.strerror, e.filename)
        raise LaunchError(str(e))
    # no report: the keeper died, or hung, before it said whether the command started. Kill its whole group (the
    # command with it, if it started), then refuse.
    cleanup, detail = _terminate_posix(proc, before, grace_s)
    _close_after(proc, grace_s)
    why = "the keeper ended without reporting" if report == {} else "the keeper did not report in time"
    raise LaunchError(f"{why} whether the command started; its process group was killed "
                      f"({cleanup}{': ' + detail if detail else ''}) and no attempt ran to completion")


def _close_after(proc: subprocess.Popen, grace_s: float) -> None:
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        _signal_group(proc.pid, signal.SIGKILL)
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            pass
    for stream in (proc.stdout, proc.stderr):
        stream.close()


def _terminate_posix(proc: subprocess.Popen, before: set[int], grace_s: float) -> tuple[str, str]:
    pgid = proc.pid  # start_new_session: the keeper leads its own session and group, the command in it
    gone = lambda: not _group_alive(proc, pgid, before)  # noqa: E731
    _signal_group(pgid, signal.SIGTERM)
    if not _until(gone, grace_s):
        _signal_group(pgid, signal.SIGKILL)
        _until(gone, grace_s)
    if not gone():
        return FAILED, f"process group {pgid} still has live members after SIGKILL"
    if not (LINUX and _subreaper):
        why = ("macOS has no subreaper" if sys.platform == "darwin" else "this process could not become a subreaper")
        return NOT_VERIFIED, f"the group is gone; a descendant that left it cannot be seen: {why}"
    me = os.getpid()
    exclude = before | {proc.pid}

    def sweep() -> list[int]:
        """Kill every live descendant the scan finds, reap this process's zombie children; the live ones it found."""
        proc.poll()
        table = _proc_table()
        live = _descendants(table, me, before)
        for pid in live:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        _reap_children(table, exclude)
        return live

    if before:
        # another child of this process was there before the command, so "no child left" cannot be asked: kill what
        # the scan finds, and claim nothing (run the watchdog as its own process, as hosts do)
        _until(lambda: not sweep(), grace_s)
        return NOT_VERIFIED, (f"this process had other children before the command ({len(before)}), so an empty tree "
                              "cannot be checked; run the supervisor as its own process")
    # verified only on the kernel's answer that this process has no child at all, never on an empty scan alone
    if _until(lambda: (sweep(), not _has_children())[1], grace_s):
        return VERIFIED, ""
    left = _descendants(_proc_table(), me, before)
    return FAILED, (f"this process still has children after SIGKILL; the scan sees {len(left)} live: "
                    f"{', '.join(map(str, left[:10])) or 'none (one it cannot see)'}")


# ------------------------------------------------------------------------------------------------- Windows

def _win32():
    import ctypes
    from ctypes import wintypes as w
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = w.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k32.AssignProcessToJobObject.restype = w.BOOL
    k32.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k32.TerminateJobObject.restype = w.BOOL
    k32.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    k32.QueryInformationJobObject.restype = w.BOOL
    k32.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    k32.CreateToolhelp32Snapshot.restype = w.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k32.OpenThread.restype = w.HANDLE
    k32.OpenThread.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k32.ResumeThread.restype = w.DWORD
    k32.ResumeThread.argtypes = [w.HANDLE]
    k32.CloseHandle.restype = w.BOOL
    k32.CloseHandle.argtypes = [w.HANDLE]
    k32.SetInformationJobObject.restype = w.BOOL
    k32.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ThreadID", w.DWORD),
                    ("th32OwnerProcessID", w.DWORD), ("tpBasePri", w.LONG), ("tpDeltaPri", w.LONG), ("dwFlags", w.DWORD)]

    class ACCOUNTING(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", w.DWORD), ("TotalProcesses", w.DWORD), ("ActiveProcesses", w.DWORD),
                    ("TotalTerminatedProcesses", w.DWORD)]

    k32.Thread32First.restype = w.BOOL
    k32.Thread32First.argtypes = [w.HANDLE, ctypes.POINTER(THREADENTRY32)]
    k32.Thread32Next.restype = w.BOOL
    k32.Thread32Next.argtypes = [w.HANDLE, ctypes.POINTER(THREADENTRY32)]
    return ctypes, k32, THREADENTRY32, ACCOUNTING


def _resume_threads(pid: int) -> int:
    ctypes, k32, THREADENTRY32, _ = _win32()
    invalid = ctypes.c_void_p(-1).value
    snap = k32.CreateToolhelp32Snapshot(0x4, 0)  # TH32CS_SNAPTHREAD
    if not snap or snap == invalid:
        return 0
    resumed = 0
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(THREADENTRY32)
        ok = k32.Thread32First(snap, ctypes.byref(entry))
        while ok:
            if entry.th32OwnerProcessID == pid:
                h = k32.OpenThread(0x2, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                if h:
                    if k32.ResumeThread(h) != 0xFFFFFFFF:
                        resumed += 1
                    k32.CloseHandle(h)
            ok = k32.Thread32Next(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return resumed


def _active_processes(job) -> int:
    ctypes, k32, _, ACCOUNTING = _win32()
    info = ACCOUNTING()
    if not k32.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
        return -1
    return info.ActiveProcesses


def _kill_on_close(job, on: bool) -> bool:
    """Set (or clear) JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, the job's only limit: with it, closing the last handle to the
    job, as Windows does when this process dies, terminates every process in it."""
    ctypes, k32, _, _ = _win32()
    from ctypes import wintypes as w

    class BASIC(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class IO(ctypes.Structure):  # IO_COUNTERS
        _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                          "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class EXTENDED(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = 0x2000 if on else 0  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    return bool(k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)))  # ExtendedLimitInformation


def _spawn_windows(cmd: list[str]):
    ctypes, k32, _, _ = _win32()
    job = k32.CreateJobObjectW(None, None)  # no security attributes: the handle is not inheritable
    if not job:
        raise LaunchError(f"cannot create a Job Object (error {ctypes.get_last_error()})")
    if not _kill_on_close(job, True):
        error = ctypes.get_last_error()
        k32.CloseHandle(job)
        raise LaunchError(f"cannot make the Job Object kill its processes when this process dies (error {error}); not run")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x4)  # CREATE_SUSPENDED
    except BaseException:
        k32.CloseHandle(job)
        raise
    if not k32.AssignProcessToJobObject(job, int(proc._handle)):
        _abandon(proc, job, k32, f"cannot assign the command to a Job Object (error {ctypes.get_last_error()}); not run uncontained",
                 in_job=False)
    if _resume_threads(proc.pid) == 0:
        _abandon(proc, job, k32, "cannot resume the suspended command; not run", in_job=True)
    return proc, job


def _abandon(proc: subprocess.Popen, job, k32, why: str, *, in_job: bool, grace_s: float = GRACE_S):
    """The command never ran (it is still suspended): terminate it, through the job when it is in one, and the process
    itself when that fails; wait a bounded time; then refuse. Never waits without a limit, and says so when the suspended
    process could not be terminated."""
    if not (in_job and k32.TerminateJobObject(job, 1)):
        try:
            proc.kill()  # TerminateProcess: it works on a suspended process
        except OSError:
            pass
    try:
        proc.wait(timeout=grace_s)
        left = ""
    except subprocess.TimeoutExpired:
        left = f"; the suspended process {proc.pid} could not be terminated"
    for stream in (proc.stdout, proc.stderr):
        stream.close()
    k32.CloseHandle(job)
    raise LaunchError(why + left)


def _terminate_windows(proc: subprocess.Popen, job, grace_s: float) -> tuple[str, str]:
    _, k32, _, _ = _win32()
    k32.TerminateJobObject(job, 1)
    if _until(lambda: _active_processes(job) == 0, grace_s):
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            pass
        return VERIFIED, ""
    n = _active_processes(job)
    return FAILED, ("the Job Object cannot be queried" if n < 0 else f"{n} process(es) still in the Job Object after TerminateJobObject")


# ------------------------------------------------------------------------------------------------- run

def run(cmd: list[str], timeout_s: float, *, tail_bytes: int = TAIL_BYTES, grace_s: float = GRACE_S) -> Result:
    """Run `cmd` (an argument list, never a shell string) until it exits or `timeout_s` passes (equality expires).

    Raises FileNotFoundError when the command does not exist, and LaunchError when it cannot be launched or contained;
    in both cases nothing ran. Never returns before the readers are done or the bounded waits have passed.
    """
    job = None
    before: set[int] = set()
    started = time.monotonic()
    deadline = started + timeout_s
    if WINDOWS:
        proc, job = _spawn_windows(cmd)
    else:
        if _become_subreaper():
            before = set(_descendants(_proc_table(), os.getpid(), set()))
        proc = _spawn_posix(cmd, before, deadline, grace_s)
    out, err = _Tail(proc.stdout.fileno(), tail_bytes), _Tail(proc.stderr.fileno(), tail_bytes)
    timed_out = False
    try:
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        timed_out = True
    # the command is done when it has exited and both pipes reached EOF: a descendant still holding a pipe at the
    # deadline makes it a timeout, as subprocess.run's communicate(timeout) did
    if not timed_out and not (out.join(deadline - time.monotonic()) and err.join(deadline - time.monotonic())):
        timed_out = True
    elapsed = time.monotonic() - started
    if elapsed >= timeout_s:
        timed_out = True
    cleanup, detail = "", ""
    try:
        if timed_out:
            cleanup, detail = (_terminate_windows(proc, job, grace_s) if WINDOWS else _terminate_posix(proc, before, grace_s))
            out.join(grace_s)
            err.join(grace_s)
    finally:
        if job is not None:
            if not timed_out:
                _kill_on_close(job, False)  # a normal end leaves detached children running, as before
            _win32()[1].CloseHandle(job)
    for stream, tail in ((proc.stdout, out), (proc.stderr, err)):
        if not tail.thread.is_alive():
            stream.close()  # a reader still blocked on a held pipe keeps its fd until this process exits
    return Result(proc.poll(), out.text(), err.text(), elapsed, timed_out, cleanup, detail)
