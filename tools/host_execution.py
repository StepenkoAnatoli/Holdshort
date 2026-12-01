#!/usr/bin/env python3
"""Run one command with a hard deadline, bounded output and whole-tree termination (host_watchdog's executor).

host_watchdog decides whether a command runs and under which limits; this module only runs it and contains it.
What it guarantees, by platform (each proved on CI by tools/test_watchdog_containment.py):

- Linux: the command starts in a new session, so it and its descendants share one process group, and this process
  becomes a child subreaper (prctl PR_SET_CHILD_SUBREAPER), so a descendant that leaves the group (setsid, a double
  fork) is re-parented here when its parent dies. On timeout: SIGTERM to the group, a grace period, SIGKILL, then every
  remaining descendant of this process (read from /proc) is killed. Cleanup is verified when none remains. The
  subreaper setting is process-wide: run the watchdog as its own process, as every host does.
- macOS: the same group kill, checked for the group. macOS has no subreaper, so a descendant that left the group
  cannot be found: cleanup is reported as not verified.
- Windows: the command is created suspended, assigned to a Job Object before its first instruction runs, then
  resumed, so every descendant is in the job (no breakaway is allowed). On timeout the job is terminated and checked
  empty. If the job cannot be set up the command is not run: there is no fallback to an uncontained run.

Output: each stream is read in chunks and only its last TAIL_BYTES are kept, so memory stays bounded whatever the
command writes. The kept bytes are decoded as subprocess's text mode decodes them (the default text encoding, errors
replaced, universal newlines). Readers never block the caller past the deadline and the grace periods: a descendant
that still holds a pipe after a failed cleanup is reported, not waited for.

After a command that exits normally, descendants it left running are not killed (as before this module): only a
timeout terminates the tree.
"""
from __future__ import annotations

import locale
import os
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


def _reap_orphans(proc: subprocess.Popen) -> None:
    """Reap zombies re-parented to this subreaper; only once the command's own status is collected by Popen."""
    if proc.poll() is None:
        return
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def _group_alive(proc: subprocess.Popen, pgid: int) -> bool:
    proc.poll()
    if LINUX:
        if _subreaper:
            _reap_orphans(proc)
        return any(pgrp == pgid and state != "Z" for state, _, pgrp in _proc_table().values())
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


def _terminate_posix(proc: subprocess.Popen, before: set[int], grace_s: float) -> tuple[str, str]:
    pgid = proc.pid  # start_new_session: the command leads its own session and group
    _signal_group(pgid, signal.SIGTERM)
    if not _until(lambda: not _group_alive(proc, pgid), grace_s):
        _signal_group(pgid, signal.SIGKILL)
        _until(lambda: not _group_alive(proc, pgid), grace_s)
    if _group_alive(proc, pgid):
        return FAILED, f"process group {pgid} still has live members after SIGKILL"
    if not (LINUX and _subreaper):
        why = ("macOS has no subreaper" if sys.platform == "darwin" else "this process could not become a subreaper")
        return NOT_VERIFIED, f"the group is gone; a descendant that left it cannot be seen: {why}"
    me = os.getpid()

    def swept() -> bool:
        live = _descendants(_proc_table(), me, before)
        for pid in live:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        _reap_orphans(proc)
        return not _descendants(_proc_table(), me, before)

    if _until(swept, grace_s):
        return VERIFIED, ""
    left = _descendants(_proc_table(), me, before)
    return FAILED, f"{len(left)} descendant process(es) still alive after SIGKILL: {', '.join(map(str, left[:10]))}"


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


def _spawn_windows(cmd: list[str]):
    ctypes, k32, _, _ = _win32()
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise LaunchError(f"cannot create a Job Object (error {ctypes.get_last_error()})")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x4)  # CREATE_SUSPENDED
    except BaseException:
        k32.CloseHandle(job)
        raise
    if not k32.AssignProcessToJobObject(job, int(proc._handle)):
        err = ctypes.get_last_error()
        proc.kill()
        proc.wait()
        k32.CloseHandle(job)
        raise LaunchError(f"cannot assign the command to a Job Object (error {err}); not run uncontained")
    if _resume_threads(proc.pid) == 0:
        k32.TerminateJobObject(job, 1)
        proc.wait()
        k32.CloseHandle(job)
        raise LaunchError("cannot resume the suspended command; not run")
    return proc, job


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
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except FileNotFoundError:
            raise
        except OSError as e:
            raise LaunchError(str(e)) from e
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
            _win32()[1].CloseHandle(job)
    for stream, tail in ((proc.stdout, out), (proc.stderr, err)):
        if not tail.thread.is_alive():
            stream.close()  # a reader still blocked on a held pipe keeps its fd until this process exits
    return Result(proc.poll(), out.text(), err.text(), elapsed, timed_out, cleanup, detail)
