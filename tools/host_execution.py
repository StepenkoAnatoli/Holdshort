#!/usr/bin/env python3
"""Run one command with a hard deadline, bounded output and whole-tree termination (host_watchdog's executor).

host_watchdog decides whether a command runs and under which limits; this module only runs it and contains it.
What it guarantees, by platform (proved on CI by tools/test_watchdog_containment.py, and the supervisor's own death by
tools/test_watchdog_crash.py):

- POSIX, both: a keeper process (tools/host_keeper.py, ADR-0005) starts the command and stays its parent until this
  process tells it the run is over. The command leads its own session and process group, as if this process had
  started it, so a signal the command sends to its own group reaches only its own tree. The keeper reports on a private
  socket whether the command started (a missing executable is still FileNotFoundError here) and its exit status, holds
  none of the command's output pipes, and runs the timeout cleanup below when this process asks. When this process
  dies, even by SIGKILL, the keeper's control pipe reaches end of file without "done", and the keeper kills the tree:
  also after the command exited while a descendant still holds the output pipes.
- Linux: the keeper is a child subreaper (prctl PR_SET_CHILD_SUBREAPER), so a descendant that leaves the group (setsid,
  a double fork) is re-parented to it when its parent dies. On timeout: SIGTERM to every live descendant of the keeper
  (read from /proc), a grace period, SIGKILL, and the sweep repeats, reaping the keeper's zombie children by pid.
  No process group id is signalled on Linux, since once the command is reaped and its group is empty its id may belong
  to another group (ADR-0006, GPT review of #175). Each process is signalled through a pidfd shown, from the keeper
  down, to name a descendant: its pidfd still names an unreaped process after its /proc entry named as its parent the
  keeper, or a descendant already shown whose pidfd still names an unreaped process after that read (an unreaped
  process keeps its pid). Start times are not used: they count clock ticks, and a reused pid can show the same one.
  Without pidfds, only the keeper's own children are signalled, by pid (a child's pid is not reused before the keeper
  reaps it), and a deeper descendant once its parent's end makes it the keeper's child.
  Cleanup is verified only when the kernel reports that the keeper has no child at all (waitid with WNOWAIT), never on
  an empty /proc scan, which is not atomic: as a subreaper, no child means no descendant. The keeper has no child but
  the command's tree, so the check holds whatever other children this process has.
  All of this needs /proc to number processes as the keeper's own pid namespace does. A /proc mounted in an ancestor
  namespace numbers them otherwise, and its parent links would prove nothing (GPT's fourth review of #175). So the
  keeper reads NSpid in /proc/self/status first (_proc_is_ours). Where /proc is another namespace's, no scan is read,
  and the keeper takes the next path, as when it cannot become a subreaper.
- macOS, or Linux when the keeper cannot become a subreaper: the command's group gets SIGTERM, then SIGKILL, only while
  the keeper has not reaped the command. Until then the command's pid, which is the group id, cannot be given to another
  process, so the id is still its group's, whether the command runs or is a zombie; a group seen to have a member
  proves nothing once the id is free, since another group's members answer too. The keeper learns the command's exit
  without reaping it (waitid's WNOWAIT on Linux; on macOS, whose Python has no waitid, kqueue's NOTE_EXIT with
  NOTE_EXITSTATUS) and reaps it only after its cleanup; a command it had to reap first (no exit watch, or one begun as
  the command was exiting) has no group signalled, and the cleanup fails, saying so. There is no subreaper, so a
  descendant that left the group cannot be found: cleanup is reported as not verified, and such a descendant also
  outlives the supervisor's death. Where /proc is another pid namespace's, whether a member is left cannot be checked
  either: the group gets SIGTERM, the grace period and SIGKILL, and the result says nothing was checked.
- POSIX, this process: when the keeper cannot clean up, the command's group is signalled only in a way that cannot
  reach another group (the keeper reaps the command, and may die before reporting it, so no report proves nothing):
  through the command's pidfd, which the keeper opens while the command is its unreaped child and sends with the pid
  (SCM_RIGHTS on the report socket); this process never opens one by pid. On Linux 6.9 or later the signal goes to the
  pidfd's own process group (PIDFD_SIGNAL_PROCESS_GROUP), which reaches its members also after the command was reaped,
  and never a group that took its id. An older kernel refuses that flag, and then no group id is signalled: SIGKILL
  goes to the command itself through its pidfd, and the result says that members of its group may still run. On macOS
  there is no pidfd and nothing is sent, and the result says what may still run. A signal through the pidfd is sent,
  not confirmed: the result says that every member's death was not checked.
  The keeper's own group (_kill_keeper_group) is signalled in one of these ways, and keeper_kill says which:
  - Linux 6.9 or later: through the keeper's own pidfd. The keeper opens it for itself and sends it before anything
    else (its first report); this process never opens a pidfd by pid, which a reaped keeper's successor could have
    taken (GPT's fifth review of #175).
  - Otherwise: by the id, only while this process has held the keeper unreaped since it started (_owns_unreaped).
    Popen's returncode alone does not show that (GPT's fourth review): with SIGCHLD set to SIG_IGN, or SA_NOCLDWAIT, the
    kernel reaps children at their exit, and another reaper may take one. The disposition read at the time of the
    signal does not show what happened before it (GPT's fifth review), and a later child of this process may have
    taken a reaped keeper's pid. So the hold begins only if the kernel was not reaping this process's children when
    the keeper started (_Child), and ends for good when any check finds them reaped at exit now (read from the kernel
    where the struct's layout is verified, else taken as yes), waitid answers ECHILD (Python's on Linux; libc's on
    macOS, whose Python has none), or the keeper's own pidfd shows it reaped.
  - Else, before 6.9, SIGKILL to the keeper alone through its pidfd; or nothing.
  Every group signal says what it did ("sent", "empty", "denied", or "not-held" and nothing sent), and a refusal
  (EPERM) is reported, never taken for success. On Linux EPERM means that a member this process may not signal is
  there, and the cleanup fails. XNU answers EPERM when it finds no member it may signal, which a group with only
  zombies left also gives, and its membership probe answers the same: on macOS the cleanup then says that no member
  the keeper can signal is left (not verified).
  This process waits for the keeper without reaping it, as the keeper waits for the command. The contract with the
  caller (run's docstring): from before the keeper starts until run returns, this process holds its children without
  a break. No code in it reaps a child it did not start, and none sets SIGCHLD to SIG_IGN or SA_NOCLDWAIT. A reaped
  child stays unlisted, so waitid catches a breach that reaped the keeper at any time before the last check. Not seen:
  a reap between the last check and the signal, and, without a pidfd (macOS), a later child of this process that took
  the reaped keeper's pid.
- POSIX: if the keeper ends, or does not answer, before it says whether the command started, or while the command
  runs, the command may have run: OutcomeUnknown, never "nothing ran", after killing what can be found.
- Windows: the command is created suspended, assigned to a Job Object before its first instruction runs, then
  resumed, so every descendant is in the job (no breakaway is allowed). On timeout the job is terminated and checked
  empty. The job is created with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, and this process holds its only handle, so when
  this process dies, even by TerminateProcess, Windows closes the handle and kills every process in the job; after a
  normal exit the limit is cleared before the handle is closed, so a detached background child keeps running. If the
  job cannot be set up, or the command cannot be resumed, the command is not run: it is terminated (through the job,
  else the process itself) within a bounded wait, and there is no fallback to an uncontained run.

Output: each stream is read in chunks and only its last TAIL_BYTES are kept, so memory stays bounded whatever the
command writes. The kept bytes are decoded as subprocess's text mode decodes them (the default text encoding, errors
replaced, universal newlines), with one exception: where that encoding is ASCII (the C locale with Python's UTF-8 mode
off) they are decoded as UTF-8, so a non-ASCII character the command wrote is kept instead of becoming U+FFFD. Nothing
waits without a limit: a run returns at most six grace periods after its
deadline on POSIX (one for a late first report from the keeper, four for its SIGTERM, SIGKILL, sweep and cleanup
report, and one in all for the keeper and the readers to finish, the keeper's own group killed after three quarters of
it) and four on Windows (the job, the process, the readers), and a descendant that still holds a pipe after a failed
cleanup is reported, not waited for.

After a command that exits normally, descendants it left running are not killed (as before this module): only a
timeout, or the death of this process, terminates the tree. A caller may ask for more with cleanup_on_exit=True
(ADR-0006, off by default): after a normal exit, whatever the command left running is ended as a timeout ends it, and
the result says what was found and what could be verified (exit_cleanup):
- NONE_LEFT: nothing was left, and that is verified (Linux: the keeper, a subreaper, has no child; Windows: the job is
  empty);
- VERIFIED: something was left; it was killed, and the tree is verified empty;
- NOT_VERIFIED: macOS (or Linux without a subreaper): the command's group was checked, and killed if anything in it was
  left, but a descendant that left the group cannot be seen. Where /proc is another pid namespace's, nothing is
  checked: the group gets SIGTERM, then SIGKILL, and the detail says so;
- FAILED: the cleanup failed or its outcome is not known (a process is seen after SIGKILL, the keeper did not report,
  the keeper had to reap the command before it could signal its group, or the Job Object cannot be queried): processes
  may still be running.
The cleanup runs after the command exited and both output pipes closed, before the deadline: a run that ends normally
returns at most five grace periods after its deadline with it (four for the keeper's cleanup and report, one for the
keeper and the readers to finish), within the six above.
"""
from __future__ import annotations

import codecs
import errno
import json
import locale
import math
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
PIDFD_SIGNAL_PROCESS_GROUP = 1 << 2  # include/uapi/linux/pidfd.h, Linux 6.9; Python's signal module does not name it
NOTE_EXITSTATUS = 0x04000000  # macOS sys/event.h: with NOTE_EXIT, the exit status in the event's data; not in select
TAIL_BYTES = 1 << 20  # per stream; the watchdog keeps at most the last 2000 characters
CHUNK = 64 * 1024
GRACE_S = 2.0  # SIGTERM -> SIGKILL, and each later wait for the tree to be gone
# The longest timeout this executor can wait out on every platform it supports (GPT on d081534: 10**300 passed the
# watchdog's check, and the wait for it failed after the keeper started). Its waits for a timeout T: on POSIX,
# select.select on the keeper's reports for at most T plus one grace period (_supervise), and the output threads' join
# for at most T; on Windows, Popen.wait and the threads' join for at most T, both through WaitForSingleObject, which
# takes 0 to 0xFFFFFFFE milliseconds (0xFFFFFFFF is INFINITE; CPython's PY_TIMEOUT_MAX for a lock there says the
# same). Linux's and macOS's waits accept longer ones (tools/test_host_watchdog.py checks each wait at this bound on
# every platform CI runs). Windows' limit in whole seconds, less a whole grace period so the POSIX wait stays under it
# too: 4294965 s, about 49.7 days.
TIMEOUT_MAX_S = 0xFFFFFFFE // 1000 - math.ceil(GRACE_S)
KEEPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "host_keeper.py")

# the reason suffixes host_watchdog writes after "wall-clock timeout: ...s >= ...s — "
VERIFIED = "verified"
NOT_VERIFIED = "not-verified"
FAILED = "failed"
NONE_LEFT = "none-left"  # cleanup_on_exit only: nothing was left running after a normal exit, verified


class LaunchError(OSError):
    """The command was not run: it could not be launched, or it could not be contained."""


class OutcomeUnknown(Exception):
    """The command may have run, and its outcome is not known: the keeper ended, or stopped answering, before it
    reported. What could be found was killed; the message says what. Not an OSError, so that no caller takes it for
    "nothing ran"."""


@dataclass
class Result:
    returncode: int | None
    stdout: str
    stderr: str
    elapsed: float
    timed_out: bool
    cleanup: str = ""  # "" when nothing had to be terminated; else VERIFIED, NOT_VERIFIED or FAILED
    cleanup_detail: str = ""
    note: str = ""  # something the caller should report beside the outcome (Windows: kill-on-close could not be cleared)
    exit_cleanup: str = ""  # cleanup_on_exit after a normal exit: NONE_LEFT, VERIFIED, NOT_VERIFIED or FAILED; else ""
    exit_cleanup_detail: str = ""

    def exit_cleanup_summary(self) -> str:
        if self.exit_cleanup == NONE_LEFT:
            return "nothing was left running, verified"
        if self.exit_cleanup == VERIFIED:
            return f"processes left running were killed, cleanup verified ({self.exit_cleanup_detail})"
        if self.exit_cleanup == NOT_VERIFIED:
            return f"cleanup not verified ({self.exit_cleanup_detail})"
        return f"cleanup FAILED ({self.exit_cleanup_detail})"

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


def _output_encoding() -> str:
    """The encoding the kept output is decoded with: subprocess's text mode's, except UTF-8 where that is ASCII.

    Under the C locale with Python's UTF-8 mode off (LC_ALL=C LANG=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0) the text
    encoding is ASCII, and decoding with it and errors="replace" turned every non-ASCII character a command wrote into
    U+FFFD in .stdout, .stderr and every log tail. UTF-8 decodes every ASCII byte as ASCII does, so a result that was
    whole stays the same, and the bytes ASCII could only replace are kept when they are UTF-8 (what Python itself
    chooses for the C locale unless told not to, PEP 538/540). Bytes that are not UTF-8 are still replaced, one U+FFFD
    for each invalid sequence. Every other encoding, UTF-8 and the Windows code pages included, is used as before."""
    encoding = _text_encoding()
    try:
        ascii_only = codecs.lookup(encoding).name == "ascii"
    except LookupError:
        ascii_only = False
    return "utf-8" if ascii_only else encoding


def _decode(data: bytes) -> str:
    return data.decode(_output_encoding(), errors="replace").replace("\r\n", "\n").replace("\r", "\n")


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
# The keeper (tools/host_keeper.py) runs the functions from _become_subreaper to _terminate_posix in its own process;
# this process only starts the keeper and talks to it (_run_posix).

_subreaper = False
_proc_ours: bool | None = None
_proc_why = ""  # why /proc is not taken for this namespace's, once _proc_is_ours has answered no


def _proc_is_ours() -> bool:
    """Linux: whether /proc numbers processes as this process's own pid namespace does, so that a pid read from it is
    the pid that pidfd_open, kill and waitpid take here. A /proc mounted in an ancestor namespace (a process started in a
    new pid namespace without a /proc of its own) numbers them differently: its pid 21 may be another process than this
    namespace's 21, and its parent links would then prove nothing (GPT's fourth review of #175). /proc/self/status's
    NSpid lists this process's pid in each namespace from the one that /proc belongs to down to its own (Linux 4.1): one
    entry, equal to getpid(), means the same namespace. Anything else, or no NSpid, counts as not ours, and nothing a
    /proc scan finds is then signalled (_proc_table is empty, and the keeper does not become a subreaper)."""
    global _proc_ours, _proc_why
    if _proc_ours is None:
        _proc_ours, _proc_why = False, "/proc does not show this process's pid namespace (no NSpid in /proc/self/status)"
        try:
            with open("/proc/self/status", encoding="ascii", errors="replace") as f:
                for line in f:
                    if line.startswith("NSpid:"):
                        _proc_ours = line.split()[1:] == [str(os.getpid())]
                        _proc_why = "/proc shows another pid namespace's processes"
                        break
        except OSError:
            _proc_why = "/proc/self/status cannot be read"
    return _proc_ours


def _become_subreaper() -> bool:
    """Linux: make this process (the keeper) a child subreaper, so that its scans and its "no child left" check cover
    every descendant. Not when /proc is another pid namespace's (_proc_is_ours): the keeper then takes the path that
    needs no scan, as on macOS."""
    global _subreaper
    if LINUX and not _subreaper and _proc_is_ours():
        try:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            _subreaper = libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
        except (OSError, AttributeError):
            _subreaper = False
    return _subreaper


def _proc_table() -> dict[int, tuple[str, int, int]]:
    """Linux: pid -> (state, ppid, pgrp) for every visible process. A snapshot, not atomic, whose pids name nothing on
    their own: by the time one is used it may be another process's (_signal_descendants shows each one again). Empty
    when /proc is another pid namespace's, whose pids are not this one's (_proc_is_ours)."""
    table = {}
    if not _proc_is_ours():
        return table
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        row = _proc_stat(int(name))
        if row is not None:
            table[int(name)] = row
    return table


def _proc_stat(pid: int) -> tuple[str, int, int] | None:
    """(state, ppid, pgrp) of one process. /proc/<pid>/stat gives the state of its main thread: a process whose main
    thread has ended while another of its threads runs (pthread_exit in main) shows Z there, yet runs on, and cannot be
    reaped until its last thread ends, so its pid is still its own. Such a process is given the state of a thread
    that still runs, and counts as live everywhere a Z is skipped (the contract-probe pilot of 2026-12-03)."""
    if not _proc_is_ours():
        return None
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            stat = f.read().decode("ascii", "replace")
        rest = stat[stat.rindex(")") + 2:].split()
        state = rest[0]
        if state == "Z":
            state = _live_thread_state(pid) or state
        return state, int(rest[1]), int(rest[2])
    except (OSError, ValueError, IndexError):
        return None


def _live_thread_state(pid: int) -> str | None:
    """The state of a thread of `pid` that has not ended (neither Z nor X), or None: none is left, or the threads cannot
    be read (the process ended meanwhile)."""
    try:
        tids = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return None
    for tid in tids:
        try:
            with open(f"/proc/{pid}/task/{tid}/stat", "rb") as f:
                stat = f.read().decode("ascii", "replace")
            state = stat[stat.rindex(")") + 2:].split()[0]
        except (OSError, ValueError, IndexError):
            continue
        if state not in ("Z", "X"):
            return state
    return None


def _children(table) -> dict[int, list[int]]:
    """ppid -> the pids the scan found with that parent."""
    children: dict[int, list[int]] = {}
    for pid, row in table.items():
        children.setdefault(row[1], []).append(pid)
    return children


def _descendants(table, root: int, exclude: set[int]) -> list[int]:
    """Live (non-zombie) descendants of `root`, skipping the subtrees of `exclude`."""
    children = _children(table)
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
    """Linux: reap the zombie children of this process (the keeper), by pid, except `exclude` (the command while its
    Popen has not collected its status: _left_to_popen)."""
    me = os.getpid()
    for pid, row in table.items():
        if row[1] == me and row[0] == "Z" and pid not in exclude:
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


def _left_to_popen(command: subprocess.Popen) -> set[int]:
    """The pid _reap_children leaves alone: the command's, until its status has been collected and recorded in its Popen
    (by the Popen itself, or by the keeper's own reaper, host_keeper._reap, which records it only while returncode is
    None). After that the pid is free, and a child of the keeper that takes it (one the keeper adopted, or its own) is
    another process, reaped like any other; left unreaped, it kept the kernel's answer at "a child is left", and the
    cleanup reported FAILED for a tree that was gone (the break-test skill's seven-head benchmark, 2026-12-03)."""
    return {command.pid} if command.returncode is None else set()


def _pidfds() -> bool:
    """Whether this process can use pidfds: Linux 5.3 or later, Python 3.9 or later, and no sandbox refusing either call
    outright. Both calls the cleanup needs are tried, on this process's own pidfd with signal 0: a sandbox may allow
    pidfd_open and refuse every pidfd_send_signal (ENOSYS or EPERM), and then every signal through a pidfd fails, while
    signals by pid to this process's own children still work (the break-test skill's seven-head benchmark, 2026-12-03).
    It is a probe of availability, not of authority: a selective policy may pass it while refusing other signals,
    targets or flags. A signal refused later is not retried by pid; the cleanup's result still comes from its checks
    of what is left, so a descendant that ended by itself is reported as killed. A policy that traps the call
    (SIGSYS) instead of failing it ends this process at the probe. The probe runs only when a sweep's scan finds a
    live descendant, so a sweep with nothing left makes no pidfd call; that is all it restores. A descendant that ends
    between the scan and the probe, or a policy that traps only signal 0, can still end this process here."""
    if not (LINUX and hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
        return False
    try:
        fd = os.pidfd_open(os.getpid())
    except OSError:
        return False
    try:
        signal.pidfd_send_signal(fd, 0)
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


def _unreaped(pidfd: int) -> bool | None:
    """Whether the process a pidfd names is not yet reaped, running or a zombie: signal 0 through a pidfd reaches a
    zombie, and fails with ESRCH once the process is reaped. An unreaped process keeps its pid, so while this holds,
    its pid names it and no other process.

    EPERM proves nothing alone: the kernel gives it for a process that is there and that this one may not signal, and a
    seccomp filter gives it without looking for the process, a reaped one too. The kernel's own record of the pidfd
    decides then (_pidfd_shows_unreaped). None: it cannot be shown either way (any other error too), and nothing may be
    signalled on it."""
    try:
        signal.pidfd_send_signal(pidfd, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return _pidfd_shows_unreaped(pidfd)
    except OSError:
        return None
    return True


def _pidfd_shows_unreaped(pidfd: int) -> bool | None:
    """_unreaped's answer without a signal: /proc/self/fdinfo/<pidfd> gives "Pid:" as -1 once the process is reaped, and
    as its pid until then, a zombie's too. Read only where "NSpid:" is there as well (Linux 5.5): Linux 5.3 went on
    giving a reaped process's pid. None where it cannot be read, or gives neither (0: a process outside /proc's pid
    namespace)."""
    try:
        with open(f"/proc/self/fdinfo/{pidfd}", encoding="ascii", errors="replace") as f:
            fields = dict(line.split(":", 1) for line in f if ":" in line)
        pid = int(fields["Pid"]) if "NSpid" in fields else 0
    except (OSError, ValueError, KeyError):
        return None
    return True if pid > 0 else False if pid == -1 else None


_unproven: set[int] = set()  # the pids the last sweep signalled nothing to, nor to their descendants: _unreaped said None


def _signal_descendants(sig: int, command: subprocess.Popen) -> list[int]:
    """Linux, the keeper a subreaper: signal every live descendant, each by its identity, then reap this process's
    zombie children but the command while its Popen has not collected its status. Every member of the command's group
    is such a descendant, so no process group id is signalled: after the command is reaped, its id may belong to another
    group (GPT review of #175). Returns the live descendants the scan found.

    Identity is shown from this process down, through pidfds (_signal_shown). Start times are not used: they count
    clock ticks, so a reused pid can show the same one (GPT's third review).

    Without pidfds, a pid checked and then signalled may be reused in between, unless the process is this process's
    own child, whose pid is not given to another process before this process reaps it (and the keeper reaps only in its
    one thread). So only this process's children are signalled, by pid; a deeper descendant is reached once its
    parent's end makes it this process's child, which a subreaper's sweep, repeated, sees (GPT's second review)."""
    _unproven.clear()
    table = _proc_table()
    me = os.getpid()
    live = _descendants(table, me, set())
    children = _children(table)
    if not live:  # the scan found nothing to signal: no pidfd call at all (a sweep with nothing left costs nothing,
        pass      # also under a policy that traps pidfd_send_signal; the #179 break test, H6)
    elif _pidfds():
        _signal_shown(sig, children, me)
    else:
        for pid in children.get(me, []):
            if table[pid][0] != "Z":
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
    _reap_children(table, _left_to_popen(command))
    return live


def _signal_shown(sig: int, children: dict[int, list[int]], me: int) -> None:
    """_signal_descendants with pidfds: walk the scan's tree from this process down. The scan only proposes pids. A
    process is signalled when a pidfd opened for its pid still names an unreaped process after its /proc entry, read
    again, named as its parent this process or a descendant already shown whose pidfd also still names an unreaped
    process after that read. An unreaped process keeps its pid, so each pid read in between named the process its
    pidfd holds: the entry was that process's, and its parent was that descendant. A process whose entry no longer fits
    is left for the next sweep, which a newly orphaned one reaches as this process's child. One that cannot be shown
    unreaped (_unreaped's None) is signalled by pid where it is this process's own child, whose pid is not given away
    before this process reaps it (_signal_descendants), and what is below it is left for the sweep after its end. Any
    other is not signalled, nor is anything below it, and _unproven names it for the cleanup's result. Only
    the pidfds of the current path are held, one per level of the tree."""
    stack: list[tuple[int, int | None, object]] = [(me, None, iter(children.get(me, [])))]
    try:
        while stack:
            parent, parent_fd, rest = stack[-1]
            pid = next(rest, None)
            if pid is None:
                stack.pop()
                if parent_fd is not None:
                    os.close(parent_fd)
                continue
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                continue  # gone already, or no descriptor left: the next sweep
            row = _proc_stat(pid)
            shown = (row is not None and row[1] == parent and (parent_fd is None or _unreaped(parent_fd))
                     and _unreaped(fd))
            if not shown:
                if shown is None and parent_fd is not None:
                    _unproven.add(pid)
                elif shown is None and row[0] != "Z":
                    try:
                        os.kill(pid, sig)
                    except OSError:
                        pass
                os.close(fd)
                continue
            if row[0] != "Z":
                try:
                    signal.pidfd_send_signal(fd, sig)
                except OSError:
                    pass
            stack.append((pid, fd, iter(children.get(pid, []))))
    finally:
        for _, fd, _ in stack:
            if fd is not None:
                os.close(fd)


def _group_has_members(pgid: int) -> bool | None:
    """macOS, or Linux without a subreaper: whether the process group has a live member, reaping nothing (the keeper
    keeps the command unreaped while it may signal its group, _signal_group_unreaped). It only decides whether a signal
    is still needed; it never allows one. Linux: from /proc, zombies not counted; None (not known) when /proc is another
    pid namespace's, since kill(2) counts the command's own zombie as a member there. macOS: killpg(pgid, 0). XNU skips
    zombies there and answers EPERM when it finds no member it may signal (bsd/kern/kern_sig.c, killpg1), which a group
    left with only the command's zombie gives; so EPERM counts as no member. A member this process may not signal could
    not be killed by it either, and the cleanup's detail says only that no member it can signal is left."""
    if LINUX:
        if not _proc_is_ours():
            return None
        return any(row[2] == pgid and row[0] != "Z" for row in _proc_table().values())
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _until(predicate, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _signal_group(pgid: int, sig: int) -> str:
    """killpg, with what happened (GPT's fifth review of #175): "sent"; "empty" (ESRCH: no process in the group);
    "denied" (EPERM). On Linux EPERM means that a member this process may not signal is there. XNU answers EPERM when it
    finds no member it may signal, which is also what a group with only zombies left gives (bsd/kern/kern_sig.c,
    killpg1), so on macOS it does not show that a member still runs: the callers that check membership after decide."""
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return "empty"
    except PermissionError:
        return "denied"
    return "sent"


GROUP_SIGNAL_TEXT = {
    "sent": ("SIGKILL was sent to the command's process group {pgid} through the command's pidfd; that every member "
             "died was not checked, and a descendant that left the group may still run"),
    "empty": "the command's process group {pgid} had no member left, and a descendant that left it may still run",
    "command": ("SIGKILL was sent to the command itself through its pidfd: this kernel (before Linux 6.9) cannot signal "
                "its process group that way, and its group id cannot be told from another group's, so a member of its "
                "group, or a descendant that left it, may still run"),
    "exited": ("nothing was signalled: the command had been reaped, and this kernel (before Linux 6.9) cannot signal its "
               "process group through its pidfd, so what it left may still run"),
    "unavailable": ("nothing was signalled: without a pidfd for the command, which the keeper sends with its pid where "
                    "the system has pidfds (macOS has none), its process group cannot be told from another group that "
                    "took its id, so what it started may still run"),
    "denied": ("the kernel refused SIGKILL through the command's pidfd (EPERM), so the command or a member of its process "
               "group {pgid} may still run"),
    "error": "SIGKILL through the command's pidfd failed, so the command or a member of its process group {pgid} may still run",
}


def _signal_command_group(run, sig: int) -> str:
    """The supervisor's last resort when the keeper cannot clean up (it ended, crashed or does not report): signal the
    command's process group only in a way that cannot reach another group. The keeper reaps the command and may die
    before it reports the exit, so no report proves nothing about the group id (GPT's second review of #175). The pidfd
    is the keeper's (run.pidfd, from _Reports.take_fd): it opened it while the command was its unreaped child, so
    it names the command. This process never opens one by pid, which another process may have taken by then (GPT's
    third review). Returns "sent", or what was done instead (GROUP_SIGNAL_TEXT):
    - Linux 6.9 or later: PIDFD_SIGNAL_PROCESS_GROUP, which reaches the members of the command's own group only, also
      after the command was reaped, and never a group that later took its id; "empty" when no member is left;
    - an older kernel refuses the flag with EINVAL. A check that the command still runs followed by a signal to its
      group id would leave a moment in which the command can exit, be reaped and have its id taken (GPT's third
      review), so no group id is signalled: SIGKILL goes to the command itself through its pidfd ("command"), or
      nowhere once it is reaped ("exited"), and the reason says that its group's members may still run;
    - no pidfd (macOS; Linux without pidfds): "unavailable", and nothing is sent;
    - the kernel refuses the signal: "denied" (EPERM), or "error" (any other failure), and the reason says what may
      still run."""
    fd = run.pidfd
    if fd is None:
        return "unavailable"
    try:
        signal.pidfd_send_signal(fd, sig, None, PIDFD_SIGNAL_PROCESS_GROUP)
        return "sent"
    except ProcessLookupError:
        return "empty"
    except PermissionError:
        return "denied"
    except OSError as e:
        if e.errno != errno.EINVAL:
            return "error"
    try:
        signal.pidfd_send_signal(fd, sig)
        return "command"
    except ProcessLookupError:
        return "exited"
    except PermissionError:
        return "denied"
    except OSError:
        return "error"


_SIGACTION = None  # (libc's sigaction, its struct, SA_NOCLDWAIT) once loaded; False where the layout is not verified
_WAITID = None  # (libc's waitid, ctypes, P_PID, WEXITED | WNOHANG | WNOWAIT) once loaded; False where not verified
SIGACTION_ABIS = {"linux": ("x86_64", "aarch64"), "darwin": ("x86_64", "arm64")}  # where the layouts below are verified
WAITID_ABIS = {"linux": (1, 0x4 | 0x1 | 0x01000000), "darwin": (1, 0x4 | 0x1 | 0x20)}  # P_PID, WEXITED|WNOHANG|WNOWAIT


def _verified_system() -> str | None:
    """"linux" or "darwin" on the ABIs in SIGACTION_ABIS with 64-bit pointers, else None."""
    import platform
    import struct
    system = "linux" if LINUX else sys.platform
    if struct.calcsize("P") == 8 and platform.machine() in SIGACTION_ABIS.get(system, ()):
        return system
    return None


def _sigaction():
    """libc's sigaction(2), with its argument types and struct declared, for the ABIs whose layout is verified, else
    False (GPT's fifth review of #175: the layout and SA_NOCLDWAIT differ elsewhere, as on MIPS, SPARC and Alpha):
    - Linux on x86_64 and aarch64 (glibc and musl: the handler, a 128-byte mask, int flags, the restorer;
      SA_NOCLDWAIT 2);
    - macOS on x86_64 and arm64 (the handler, a 32-bit mask, int flags; SA_NOCLDWAIT 0x20).
    Both with 64-bit pointers, as a 32-bit build's would differ."""
    global _SIGACTION
    if _SIGACTION is None:
        _SIGACTION = False
        if _verified_system():
            try:
                import ctypes

                class Sigaction(ctypes.Structure):
                    _fields_ = ([("handler", ctypes.c_void_p), ("mask", ctypes.c_ubyte * 128), ("flags", ctypes.c_int),
                                 ("restorer", ctypes.c_void_p)] if LINUX else
                                [("handler", ctypes.c_void_p), ("mask", ctypes.c_uint32), ("flags", ctypes.c_int)])

                call = ctypes.CDLL(None, use_errno=True).sigaction
                call.argtypes = [ctypes.c_int, ctypes.POINTER(Sigaction), ctypes.POINTER(Sigaction)]
                call.restype = ctypes.c_int
                _SIGACTION = (call, Sigaction, 0x2 if LINUX else 0x20)
            except (OSError, AttributeError, ImportError):
                pass
    return _SIGACTION


def _libc_waitid():
    """libc's waitid(2) on the systems _verified_system names, the only ones where a child is ever held (_Child), with
    P_PID and WEXITED | WNOHANG | WNOWAIT as each defines them (Linux: include/uapi/linux/wait.h; macOS: sys/wait.h).
    macOS's Python has no os.waitid; XNU's waitid answers ECHILD when no child of the caller has the pid
    (bsd/kern/kern_exit.c, waitid_nocancel), as Linux does (the fresh-context review of GPT's fifth-round fixes)."""
    global _WAITID
    if _WAITID is None:
        _WAITID = False
        system = _verified_system()
        if system:
            try:
                import ctypes
                call = ctypes.CDLL(None, use_errno=True).waitid
                call.argtypes = [ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
                call.restype = ctypes.c_int
                _WAITID = (call, ctypes, *WAITID_ABIS[system])
            except (OSError, AttributeError, ImportError):
                pass
    return _WAITID


def _waitid_finds(pid: int) -> bool:
    """Whether the kernel still lists `pid` as a child of this process, unreaped: waitid(P_PID, pid, WEXITED | WNOHANG
    | WNOWAIT), which reaps nothing. ECHILD shows it reaped by something else, also long before the check: a reaped
    child stays unlisted. Python's os.waitid where it has one (Linux), else libc's (macOS, _libc_waitid). Any other
    failure, or no waitid to call, is taken as not listed: a hold is never taken on the contract alone."""
    if hasattr(os, "waitid"):
        try:
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except OSError:
            return False
        return True
    abi = _libc_waitid()
    if not abi:
        return False
    call, ctypes, p_pid, options = abi
    info = ctypes.create_string_buffer(256)  # siginfo_t: 128 bytes on Linux, 104 on macOS; not read
    while True:
        if call(p_pid, pid, info, options) == 0:
            return True
        if ctypes.get_errno() != errno.EINTR:
            return False


def _children_auto_reaped() -> bool:
    """Whether the kernel reaps this process's children at their exit, so that none is held unreaped and Popen's
    returncode proves nothing: SIGCHLD set to SIG_IGN, or SA_NOCLDWAIT. signal.getsignal shows a SIG_IGN set from
    Python or inherited at start, but not one native code set later, nor SA_NOCLDWAIT (the fresh-context review of
    GPT's fourth-round fixes), so the kernel's own disposition is read too, with sigaction(2) (_sigaction). Where it
    cannot be read, on an ABI whose layout is not verified among them, the answer is yes: no group id is signalled on
    Popen's word alone."""
    if signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN:
        return True
    abi = _sigaction()
    if not abi:
        return True
    call, struct_type, nocldwait = abi
    old = struct_type()
    try:
        if call(signal.SIGCHLD, None, old) != 0:
            return True
    except OSError:
        return True
    return old.handler == 1 or bool(old.flags & nocldwait)  # SIG_IGN is (void (*)(int))1 on both


class _Child(subprocess.Popen):
    """A child that this process starts, and holds unreaped until it reaps it through this object: until then its pid,
    which is the id of the process group it leads, cannot be given to another process (GPT's fifth review of #175).
    `held` is decided before the child exists: only when the kernel does not reap this process's children at their
    exit (_children_auto_reaped). A child started while SIGCHLD is ignored, or SA_NOCLDWAIT is set, may be reaped at its
    exit whatever the disposition is by the time it is checked, and its pid then given to another process, so it is
    never held: its group is never signalled by the id. `held` turns False for good once anything shows the child
    reaped by something else (_owns_unreaped)."""

    def __init__(self, *args, **kwargs):
        self.held = not _children_auto_reaped()
        super().__init__(*args, **kwargs)


def _owns_unreaped(proc: subprocess.Popen, watch: "_ExitWatch | None" = None, pidfd: int | None = None) -> bool:
    """Whether `proc`, a child of this process, is still held unreaped, and so still holds its pid, which is the id of
    the group it leads. Ownership has to run without a break from before the child starts to the signal (GPT's fifth
    review of #175); a check at the time of the signal alone cannot show what happened before it. So:
    - `proc` is a _Child that was held when it started (the kernel did not reap children at exit then), and nothing has
      shown it lost since; a plain Popen never counts;
    - Popen's returncode is unset: this process has not reaped it;
    - the kernel does not reap this process's children at their exit now (_children_auto_reaped): a child it may have
      reaped while that lasted is never held again;
    - the exit watch has not found the child gone (_ExitWatch.lost, from ECHILD);
    - where a pidfd for it is known (the keeper's own, which it sends; Linux): it still names an unreaped process, which
      shows its pid to be its own whatever happened before (where that cannot be shown, it is not held now);
    - the kernel still lists it as a child of this process (_waitid_finds: waitid with WNOWAIT, which reaps nothing;
      libc's on macOS, whose Python has none). A reaped child stays unlisted, so this also catches a reap long before
      the check, by any waiter, once SIGCHLD's disposition has been restored.
    Any sign of a reap elsewhere ends the hold for good. The checks cannot see a reap between the last of them and the
    signal, nor, without a pidfd (macOS), a child this process started after the reap that took the same pid, which
    waitid lists in its place: that is the contract of host_execution.run, under which this process holds its children
    without a break during a run, as subprocess requires. No code in it reaps a child it did not start (os.wait(),
    waitpid(-1), waitid(P_ALL)), and none sets SIGCHLD to SIG_IGN or SA_NOCLDWAIT."""
    if not getattr(proc, "held", False) or proc.returncode is not None:
        return False
    if watch is not None and watch.lost:
        proc.held = False
        return False
    if _children_auto_reaped():  # it may exit and be reaped while that lasts, and its pid be taken after: for good
        proc.held = False
        return False
    unreaped = True if pidfd is None else _unreaped(pidfd)
    if unreaped is None:  # not shown to be held now, nor lost: nothing is signalled by its id
        return False
    lost = not unreaped or not _waitid_finds(proc.pid)
    if lost:
        proc.held = False
        if watch is not None:
            watch.lost = True
        return False
    return True


def _signal_group_unreaped(proc: subprocess.Popen, sig: int, watch: "_ExitWatch | None" = None,
                           pidfd: int | None = None) -> str:
    """Signal the group that `proc` leads by its id only while this process holds `proc` unreaped (_owns_unreaped).
    Until it is reaped its pid, which is the group id, cannot be given to another process, so the id is its own group's
    whether it runs or is a zombie. A group seen to have a member proves nothing once it is reaped: another group may
    have taken the id, and it has members too (GPT's third review). Returns _signal_group's outcome ("sent", "empty",
    "denied"), or "not-held", and then nothing was sent."""
    if not _owns_unreaped(proc, watch, pidfd):
        return "not-held"
    return _signal_group(proc.pid, sig)


def _kill_keeper_group(keeper: subprocess.Popen, watch: "_ExitWatch | None", keeper_fd: int | None) -> str:
    """The supervisor kills the keeper's own process group: the keeper leads it, and the command, in a session of its
    own, is not in it unless a broken keeper left it there (F6). Only in a way that cannot reach another group (GPT's
    fourth and fifth reviews of #175). `keeper_fd` is the keeper's own pidfd, which the keeper sends before anything
    else (Linux; this process never opens one by pid). Returns what was done:
    - "pidfd-group": Linux 6.9 or later, through the keeper's pidfd, whatever has reaped the keeper since; "empty"
      (ESRCH) when its group has no member left;
    - "group": by the group id, only while this process holds the keeper unreaped (_owns_unreaped, with the keeper's
      pidfd where it has one); "empty" when the kernel found no process in the group;
    - "keeper": otherwise on Linux, SIGKILL to the keeper alone through its pidfd;
    - "denied": the kernel refused the signal (EPERM; on macOS also what a group with only zombies left gives);
    - "nothing": otherwise (no pidfd from the keeper, and it is not held)."""
    if keeper_fd is not None:
        try:
            signal.pidfd_send_signal(keeper_fd, signal.SIGKILL, None, PIDFD_SIGNAL_PROCESS_GROUP)
            return "pidfd-group"
        except ProcessLookupError:
            return "empty"
        except PermissionError:
            return "denied"
        except OSError:
            pass  # an older kernel (EINVAL): by the id while it is held, else the keeper alone
    sent = _signal_group_unreaped(keeper, signal.SIGKILL, watch, keeper_fd)
    if sent != "not-held":
        return "group" if sent == "sent" else sent
    if keeper_fd is not None:
        try:
            signal.pidfd_send_signal(keeper_fd, signal.SIGKILL)
            return "keeper"
        except PermissionError:
            return "denied"
        except OSError:
            pass
    return "nothing"


KEEPER_KILL_TEXT = {
    "pidfd-group": "SIGKILL was sent to its own process group through its pidfd",
    "empty": "its own process group had no member left",
    "group": "SIGKILL was sent to its own process group",
    "keeper": "SIGKILL was sent to the keeper alone, as its process group could not be signalled safely",
    "denied": ("the kernel refused SIGKILL to its own process group (EPERM), so a member may still run (macOS also "
               "answers so for a group with only zombies left)"),
    "nothing": "nothing was sent to its own process group, which could not be signalled safely",
    "": "it was not signalled",
}


def _keeper_kill_text(run) -> str:
    """What was done to the keeper's own process group (run.keeper_kill), for an OutcomeUnknown reason."""
    return "; the keeper: " + KEEPER_KILL_TEXT.get(run.keeper_kill, run.keeper_kill)


REAPED_TEXT = ("nothing was signalled: the keeper had to reap the command to learn its exit, so its process group id "
               "{pgid} may now be another group's, and what the command left may still run")
NOT_HELD_TEXT = ("nothing was signalled: the keeper cannot show that it has held the command unreaped since it started "
                 "(the kernel may reap its children at their exit, or its disposition cannot be read on this system), "
                 "so its process group id {pgid} may be another group's, and what the command left may still run")


LOST_BEFORE_SIGKILL_TEXT = ("SIGKILL was not sent: the keeper could no longer show that it held the command unreaped, "
                            "so its process group id {pgid} may now be another group's, and what the command left may "
                            "still run")
SIGTERM_TEXT = {  # what SIGTERM did, before a SIGKILL that was not sent
    "sent": "SIGTERM was sent to the command's process group {pgid}",
    "empty": "SIGTERM found no process in the command's process group {pgid} (ESRCH)",
    "denied": "the kernel refused SIGTERM to the command's process group {pgid} (EPERM)",
}


def _not_held_text(proc: subprocess.Popen) -> str:
    return (REAPED_TEXT if proc.returncode is not None else NOT_HELD_TEXT).format(pgid=proc.pid)


def _why_no_subreaper() -> str:
    if sys.platform == "darwin":
        return "macOS has no subreaper"
    if not LINUX:
        return "this system has no subreaper the keeper can use"
    if not _proc_is_ours():
        return f"{_proc_why}, so the keeper does not scan it"
    return "the keeper could not become a subreaper"


def _terminate_posix(proc: subprocess.Popen, grace_s: float) -> tuple[str, str]:
    """The keeper's cleanup of the command's tree (a timeout, and cleanup_on_exit after a normal exit). `proc` is the
    command, the keeper's child, which leads its own session and group.
    - Linux, the keeper a subreaper: every live descendant gets SIGTERM, each by its identity (_signal_descendants),
      then after the grace period SIGKILL, and the sweep repeats until the kernel says the keeper has no child left:
      the keeper has no other child than the command's tree, so no child proves an empty tree. No process group id is
      signalled, since the command may already be reaped and its id reused.
    - Otherwise (macOS): the group gets SIGTERM, then SIGKILL, only while the keeper holds the command unreaped
      (_signal_group_unreaped). The keeper set its own SIGCHLD handler before it started the command, which clears
      SA_NOCLDWAIT, and reaps it only after this cleanup, so it holds the command from its start. A descendant that left
      the group cannot be seen, so the result is NOT_VERIFIED at best. If the keeper had to reap the command to learn
      its exit (its exit watch was unavailable, or began as the command was exiting), or cannot show that it holds it
      (_Child.held), nothing is signalled: FAILED. Where /proc is another pid namespace's, whether a member is left
      cannot be checked: the group gets SIGTERM, the grace period and SIGKILL, and the result says that nothing was
      checked (NOT_VERIFIED). A hold lost before SIGKILL is a failure, and so is, on Linux, a signal the kernel
      refuses (EPERM): a member this process may not signal is there. The detail says which (GPT's fifth review of
      #175). XNU answers EPERM when it finds no member it may signal, and its membership probe (_group_has_members)
      answers the same, so on macOS a refusal ends as no member that the keeper can signal left (NOT_VERIFIED)."""
    if LINUX and _subreaper:
        me = os.getpid()

        def none_left() -> bool:
            proc.poll()
            table = _proc_table()
            _reap_children(table, _left_to_popen(proc))
            return not _descendants(table, me, set())

        _signal_descendants(signal.SIGTERM, proc)
        if not _until(none_left, grace_s):
            _signal_descendants(signal.SIGKILL, proc)
        # verified only on the kernel's answer that the keeper has no child at all, never on an empty scan alone
        if _until(lambda: (proc.poll(), _signal_descendants(signal.SIGKILL, proc), not _has_children())[2], grace_s):
            return VERIFIED, ""
        left = _descendants(_proc_table(), me, set())
        return FAILED, (f"the keeper still has children after SIGKILL; the scan sees {len(left)} live: "
                        f"{', '.join(map(str, left[:10])) or 'none (one it cannot see)'}"
                        + ("" if not _unproven else
                           f"; nothing was signalled to {', '.join(map(str, sorted(_unproven)[:10]))} or below, which "
                           "could not be shown to be the command's (signal 0 through its pidfd was refused)"))
    pgid = proc.pid
    if not _owns_unreaped(proc):
        return FAILED, _not_held_text(proc)
    if _group_has_members(pgid) is None:  # /proc is another pid namespace's: no member can be checked
        sent = _signal_group_unreaped(proc, signal.SIGTERM)
        if sent != "sent":
            return _unsent(sent, "SIGTERM", proc)
        time.sleep(grace_s)
        sent = _signal_group_unreaped(proc, signal.SIGKILL)
        if sent != "sent":
            cleanup, detail = _unsent(sent, "SIGKILL", proc)
            return cleanup, SIGTERM_TEXT["sent"].format(pgid=pgid) + ", then " + detail
        return NOT_VERIFIED, (f"SIGTERM, then SIGKILL, was sent to the command's process group {pgid}; whether a member "
                              f"is left cannot be checked, and a descendant that left the group cannot be seen: "
                              f"{_why_no_subreaper()}")
    gone = lambda: not _group_has_members(pgid)  # noqa: E731
    last = ""
    if not gone():
        last = _signal_group_unreaped(proc, signal.SIGTERM)
        if last != "not-held" and not _until(gone, grace_s):
            term, last = last, _signal_group_unreaped(proc, signal.SIGKILL)
            if last == "not-held":  # SIGTERM was tried: not "nothing was signalled"
                return FAILED, (SIGTERM_TEXT[term] + ", then " + LOST_BEFORE_SIGKILL_TEXT).format(pgid=pgid)
            _until(gone, grace_s)
    if last == "not-held":
        return FAILED, _not_held_text(proc)
    if not gone():
        return FAILED, (f"process group {pgid} still has live members after SIGKILL"
                        + ("; the kernel refused the signal to them (EPERM)" if last == "denied" else ""))
    return NOT_VERIFIED, ("no member of the command's process group that the keeper can signal is left; a descendant "
                          f"that left the group cannot be seen: {_why_no_subreaper()}")


def _unsent(outcome: str, sig_name: str, proc: subprocess.Popen) -> tuple[str, str]:
    """The cleanup's result when `sig_name` did not reach the command's group (_signal_group_unreaped's outcome), where
    no member can be checked (Linux, /proc another pid namespace's): EPERM and a lost hold are failures; ESRCH says
    that no process was left in the group. A hold lost before SIGKILL, after SIGTERM was sent, is not "nothing was
    signalled" (the fresh-context review of GPT's fifth-round fixes)."""
    if outcome == "empty":
        return NOT_VERIFIED, (f"{sig_name} found no process left in the command's process group {proc.pid} (ESRCH); a "
                              f"descendant that left the group cannot be seen: {_why_no_subreaper()}")
    if outcome == "denied":
        return FAILED, (f"the kernel refused {sig_name} to the command's process group {proc.pid} (EPERM), so a member "
                        "may still run")
    if sig_name == "SIGKILL":
        return FAILED, LOST_BEFORE_SIGKILL_TEXT.format(pgid=proc.pid)
    return FAILED, _not_held_text(proc)


def _cleanup_after_exit(proc: subprocess.Popen, grace_s: float) -> tuple[str, str]:
    """cleanup_on_exit, run by the keeper after the command exited normally and both output pipes closed: anything
    still running is a background descendant the command left. It is ended as a timeout ends the tree
    (_terminate_posix, which signals no process group id that may be another group's), and the result says whether
    anything was found. Without a subreaper (macOS) the keeper has not reaped the command (it learns the exit through an
    exit watch, _ExitWatch), so the command's group id is still its own."""
    if LINUX and _subreaper:
        proc.poll()
        me = os.getpid()
        table = _proc_table()
        _reap_children(table, _left_to_popen(proc))
        live = _descendants(table, me, set())
        if not live and not _has_children():
            return NONE_LEFT, ""
        cleanup, detail = _terminate_posix(proc, grace_s)
        if cleanup == VERIFIED:
            detail = f"{len(live)} descendant(s) were left running" if live else "a descendant was ending as the check ran"
        return cleanup, detail
    why = _why_no_subreaper()
    if not _owns_unreaped(proc):
        return FAILED, _not_held_text(proc)
    members = _group_has_members(proc.pid)
    if members is False:
        return NOT_VERIFIED, ("no member of the command's process group that the keeper can signal was left; a "
                              f"descendant that left the group cannot be seen: {why}")
    cleanup, detail = _terminate_posix(proc, grace_s)  # members is None: it signals, and says nothing was checked
    if cleanup == NOT_VERIFIED and members:
        detail = f"members of the command's process group were left and killed; a descendant that left it cannot be seen: {why}"
    return cleanup, detail


class _Reports:
    """The keeper's report socket (this process's end of a socketpair): one JSON object per line. A line that carries
    descriptors (SCM_RIGHTS, sent with its first byte) says how many ("fds": n): the keeper's first line, its own pidfd,
    and its report of the command's pid, the command's pidfd (Linux). The count, not the read that brought them, ties
    descriptors to their line: Linux may join a line without descriptors and the next one's in one read. take_fd gives
    the caller the last line's descriptor; one left untaken is closed when the next line is read."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self._buf = b""
        self._eof = False
        self._fds: list[int] = []  # received and not yet claimed by a line, in the order sent
        self._line_fds: list[int] = []  # the last line's, until take_fd or the next line

    def next(self, until: float) -> dict | None:
        """The next report; {} once the keeper has closed its end (it ended) or wrote something unreadable; None when
        nothing came by `until`."""
        while b"\n" not in self._buf:
            if self._eof:
                return {}
            left = until - time.monotonic()
            if left <= 0 or not select.select([self.sock], [], [], left)[0]:
                return None
            chunk, fds, _, _ = socket.recv_fds(self.sock, 4096, 4)
            for fd in fds:
                os.set_inheritable(fd, False)
            self._fds += fds
            if chunk:
                self._buf += chunk
            else:
                self._eof = True
        line, _, self._buf = self._buf.partition(b"\n")
        for fd in self._line_fds:
            _close(fd)
        self._line_fds = []
        try:
            report = json.loads(line.decode("utf-8"))
        except ValueError:
            return {}
        if not (isinstance(report, dict) and report):
            return {}
        n = report.pop("fds", 0)
        if type(n) is int and 0 < n <= len(self._fds):  # fewer than it says: they were lost (MSG_CTRUNC); none is its
            self._line_fds, self._fds = self._fds[:n], self._fds[n:]
        return report

    def take_fd(self) -> int | None:
        """The descriptor the last report carried, or None; any other it carried is closed."""
        fds, self._line_fds = self._line_fds, []
        for fd in fds[1:]:
            _close(fd)
        return fds[0] if fds else None

    def close(self) -> None:
        for fd in self._fds + self._line_fds:
            _close(fd)
        self._fds, self._line_fds = [], []
        self.sock.close()


def _tell(fd: int, line: str) -> None:
    try:
        os.write(fd, line.encode("ascii") + b"\n")
    except OSError:  # the keeper is gone; what follows finds that out
        pass


def _close(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


class _ExitWatch:
    """Learns that a child of this process exited, and its exit status, without reaping it, so that its pid, which is
    the id of the process group it leads, is not given to another process until this process reaps it (GPT's third
    review of #175):
    - Linux: waitid with WNOWAIT;
    - macOS, whose Python has no waitid: kqueue, EVFILT_PROC with NOTE_EXIT|NOTE_EXITSTATUS, registered while the child
      is this process's and unreaped. XNU marks an exiting process dead to proc_find, drains the references proc_find
      gave out, and only then posts NOTE_EXIT (bsd/kern/kern_exit.c, proc_exit); the registration holds such a reference
      until its note is attached (bsd/kern/kern_event.c, filt_procattach). So a registration that finds the child sees
      its exit, and one that does not (ESRCH) means it was exiting already: its status then needs a reap (status None).
    `available` is False where neither exists: the caller then reaps to learn the exit, and signals no group after."""

    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.exited = False
        self.lost = False  # the child was reaped by something else (ECHILD): its pid is no longer held
        self.status: int | None = None  # the exit status as Popen gives it, once known without a reap
        self._kq = None
        self.available = hasattr(os, "waitid")
        if self.available or not hasattr(select, "kqueue"):
            return
        try:
            self._kq = select.kqueue()
            self._kq.control([select.kevent(proc.pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD,
                                            select.KQ_NOTE_EXIT | NOTE_EXITSTATUS)], 0, 0)
            self.available = True
        except ProcessLookupError:
            self.close()
            self.available = self.exited = True
        except OSError:
            self.close()

    def poll(self) -> bool:
        """Whether the child has exited; nothing is reaped here."""
        if self.exited or self.proc.returncode is not None:
            return True
        if self._kq is not None:
            for event in self._kq.control(None, 4, 0):
                if event.fflags & select.KQ_NOTE_EXIT:
                    self.exited = True
                    if event.fflags & NOTE_EXITSTATUS:
                        try:
                            self.status = os.waitstatus_to_exitcode(event.data)
                        except ValueError:
                            self.status = None
            return self.exited
        if not self.available:
            return False
        try:
            info = os.waitid(os.P_PID, self.proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:  # reaped, and not through its Popen (SIGCHLD ignored, or another reaper)
            self.lost = self.exited = True
            return True
        if info is None:
            return False
        self.exited = True
        self.status = info.si_status if info.si_code == os.CLD_EXITED else -info.si_status
        return True

    def close(self) -> None:
        if self._kq is not None:
            self._kq.close()
            self._kq = None


def _wait_unreaped(proc: subprocess.Popen, watch: _ExitWatch | None, seconds: float) -> bool:
    """Wait up to `seconds` for `proc` to exit without reaping it (_ExitWatch), so that its group id stays reserved for
    a signal after; True once it has exited. Without an exit watch, Popen.wait, which reaps: its group is then not
    signalled (_KeeperRun.finish)."""
    deadline = time.monotonic() + seconds
    if watch is None or not watch.available:
        try:
            proc.wait(timeout=max(0.0, seconds))
            return True
        except subprocess.TimeoutExpired:
            return False
    while not watch.poll():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


class _KeeperRun:
    """One run through the keeper: its two pipes, its output readers, and the one way the run ends (finish)."""

    def __init__(self, keeper: subprocess.Popen, control: int, reports: _Reports, out: _Tail, err: _Tail, grace_s: float):
        self.keeper, self.control, self.reports, self.out, self.err, self.grace_s = keeper, control, reports, out, err, grace_s
        self.pgid: int | None = None  # the command's process group, once the keeper reports it
        self.pidfd: int | None = None  # Linux: the command's pidfd, which the keeper sent with its pid; closed by finish
        self.watch: _ExitWatch | None = None  # the keeper's exit, learned without reaping it (set by _run_posix)
        self.keeper_fd: int | None = None  # Linux: the keeper's own pidfd, from its first report; closed by finish
        self.keeper_kill = ""  # what _kill_keeper_group last did, for the caller's message ("" when it was not needed)
        self.group_signal = ""  # the last outcome of _signal_command_group, for the caller's message
        self.finished = False
        self.nothing_ran = False  # set only on the keeper's explicit report that the command could not start

    def finish(self, *, done: bool) -> None:
        """End the run with the keeper, in one grace period at most. done=True: the run is over, and "done" lets the
        keeper exit and leave alone whatever still runs. done=False: the control pipe closes without "done", and the
        keeper kills what it started, as it would if this process died. The keeper gets three quarters of the grace
        period to exit; then SIGKILL goes to its own process group (the command, in a session of its own, is not in it),
        only in a way that cannot reach another group (_kill_keeper_group: through the keeper's own pidfd, or by the id
        only while this process has held the keeper unreaped since it started; GPT's third, fourth and fifth reviews of
        #175), and keeper_kill says what was done. The rest of the period goes to the keeper's exit and the readers."""
        if self.finished:
            return
        self.finished = True
        end = time.monotonic() + self.grace_s
        try:
            if done:
                _tell(self.control, "done")
        finally:
            _close(self.control)
        # the keeper is waited for without being reaped: while it runs or is a zombie, its group id cannot be reused, so
        # its group can still be killed (a keeper that left a command in its own group took it along before #175)
        exited = _wait_unreaped(self.keeper, self.watch, max(0.0, end - self.grace_s / 4 - time.monotonic()))
        if not done or not exited:
            self.keeper_kill = _kill_keeper_group(self.keeper, self.watch, self.keeper_fd)
        try:
            self.keeper.wait(timeout=max(0.0, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        self.out.join(end - time.monotonic())
        self.err.join(end - time.monotonic())
        self.reports.close()
        for fd in (self.pidfd, self.keeper_fd):
            if fd is not None:
                _close(fd)
        self.pidfd = self.keeper_fd = None
        if self.watch is not None:
            self.watch.close()
        for stream, tail in ((self.keeper.stdout, self.out), (self.keeper.stderr, self.err)):
            if not tail.thread.is_alive():
                stream.close()  # a reader still blocked on a held pipe keeps its fd until this process exits

    def abort(self) -> None:
        """Containment after an unexpected failure: kill the command's group if it is known, and end the run without
        "done", so the keeper kills the tree; if the run had already begun to finish, kill the keeper's group too."""
        if self.pgid is not None:
            self.group_signal = _signal_command_group(self, signal.SIGKILL)
        if self.finished:
            self.keeper_kill = _kill_keeper_group(self.keeper, self.watch, self.keeper_fd)
            return
        try:
            self.finish(done=False)
        except Exception:  # noqa: BLE001 - containment is best effort here; the caller reports the outcome unknown
            self.keeper_kill = _kill_keeper_group(self.keeper, self.watch, self.keeper_fd)


def _run_posix(cmd: list[str], timeout_s: float, tail_bytes: int, grace_s: float, cleanup_on_exit: bool = False,
               hold_fds: tuple[int, ...] = ()) -> Result:
    if not os.access(KEEPER, os.R_OK):
        raise LaunchError(f"the keeper {KEEPER} is missing or unreadable (an incomplete copy of tools/?); the command "
                          "was not run")
    started = time.monotonic()
    deadline = started + timeout_s
    made: list[socket.socket] = []
    try:
        report_sock, report_keeper = socket.socketpair()  # a socket, so that the keeper can send the command's pidfd
        made += [report_sock, report_keeper]
        control_r, control_w = os.pipe()
    except OSError as e:  # before the keeper exists: nothing ran (GPT review of #164)
        for sock in made:
            sock.close()
        raise LaunchError(f"cannot create the keeper's pipes ({e}); the command was not run") from e
    # Python may set LC_CTYPE while the keeper starts (PEP 538 locale coercion, which -E stops PYTHONCOERCECLOCALE from
    # turning off): the keeper restores this process's value for the command, so the command sees the same environment
    lc_ctype = json.dumps(os.environ.get("LC_CTYPE"))
    try:
        # a _Child: whether this process may hold the keeper unreaped is decided before it exists (GPT's fifth review)
        keeper = _Child([sys.executable, "-E", "-s", KEEPER, str(report_keeper.fileno()), str(control_r),
                         lc_ctype, "--", *cmd],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                        pass_fds=(report_keeper.fileno(), control_r, *hold_fds))
    except OSError as e:
        report_sock.close()
        os.close(control_w)
        raise LaunchError(f"cannot start the keeper ({e}); the command was not run") from e
    finally:
        report_keeper.close()
        os.close(control_r)
    # From here the keeper runs, and the command may: an unexpected failure is never "nothing ran" (GPT review of #164)
    run = _KeeperRun(keeper, control_w, _Reports(report_sock), None, None, grace_s)
    try:
        run.watch = _ExitWatch(keeper)
        run.out, run.err = _Tail(keeper.stdout.fileno(), tail_bytes), _Tail(keeper.stderr.fileno(), tail_bytes)
        return _supervise(run, started, deadline, timeout_s, cleanup_on_exit)
    except OutcomeUnknown:
        raise
    except BaseException as e:
        if run.nothing_ran and isinstance(e, OSError):
            raise  # the keeper's own report: the command did not start
        run.abort()
        if not isinstance(e, Exception):
            raise  # KeyboardInterrupt and the like: the caller stops, and its in_flight mark says the run was cut
        raise OutcomeUnknown(f"an unexpected {type(e).__name__} after the keeper started ({e}); the command may have run: "
                             "the keeper was told to kill what it started"
                             + (f"; {GROUP_SIGNAL_TEXT[run.group_signal].format(pgid=run.pgid)}"
                                if run.group_signal else "") + _keeper_kill_text(run)) from e


def _keeper_cleanup(run: _KeeperRun, request: str, pgid: int, returncode: int | None) -> tuple[str, str, int | None]:
    """Ask the keeper to clean up the command's tree ("terminate" on a timeout, "reap" after a normal exit with
    cleanup_on_exit) and wait four grace periods at most for its report: its SIGTERM, SIGKILL and sweep, and the report.
    Returns (cleanup, detail, returncode). A keeper that does not report is a failed cleanup: the command's group is
    then signalled only through the command's pidfd (_signal_command_group), never by its id, and the detail says what
    was sent, and what may still run (GPT's fifth review of #175: this said that its group was killed)."""
    grace_s, reports = run.grace_s, run.reports
    _tell(run.control, f"{request} {grace_s!r}")
    until = time.monotonic() + 4 * grace_s
    while True:
        report = reports.next(until)
        if report and report.get("cleanup") in (VERIFIED, NOT_VERIFIED, FAILED, NONE_LEFT):
            if type(report.get("exit")) is int:
                returncode = report["exit"]
            return report["cleanup"], str(report.get("detail", "")), returncode
        if report and type(report.get("exit")) is int and "crash" not in report:  # it ended just before the request
            returncode = report["exit"]
            continue
        crash = f" ({report['crash']})" if report and isinstance(report.get("crash"), str) else ""
        run.group_signal = _signal_command_group(run, signal.SIGKILL)
        return FAILED, (f"the keeper did not report its cleanup{crash}; "
                        + GROUP_SIGNAL_TEXT[run.group_signal].format(pgid=pgid)), returncode


def _supervise(run: _KeeperRun, started: float, deadline: float, timeout_s: float, cleanup_on_exit: bool = False) -> Result:
    grace_s, reports, out, err = run.grace_s, run.reports, run.out, run.err
    first = reports.next(deadline + grace_s)
    if first and type(first.get("keeper")) is int:  # the keeper's first line: its pid, and its own pidfd (Linux)
        fd = reports.take_fd()
        if fd is not None and first["keeper"] == run.keeper.pid:
            run.keeper_fd = fd
        elif fd is not None:
            _close(fd)
        first = reports.next(deadline + grace_s)
    if first and first.get("error"):  # the keeper could not start the command: nothing ran
        run.nothing_ran = True
        run.finish(done=True)
        e = OSError(first.get("errno"), first.get("strerror"), first.get("filename"))
        if first["error"] == "FileNotFoundError":
            raise FileNotFoundError(e.errno, e.strerror, e.filename)
        raise LaunchError(str(e))
    if not (first and type(first.get("pid")) is int):
        run.finish(done=False)
        why = "ended" if first == {} else "did not answer within the deadline and one grace period"
        said = err.text().strip()[-500:]  # before the command starts, the keeper's stderr is its own
        raise OutcomeUnknown(f"the keeper {why} before saying whether the command started; it was told to kill what it "
                             f"started, and {KEEPER_KILL_TEXT.get(run.keeper_kill, run.keeper_kill)}, but a command it "
                             "started may still run"
                             + (f"; the keeper's stderr: {said}" if said else ""))
    run.pgid = pgid = first["pid"]
    run.pidfd = reports.take_fd()

    returncode, timed_out = None, False
    report = reports.next(deadline)
    if report is None:
        timed_out = True
    elif type(report.get("exit")) is int:
        returncode = report["exit"]
    else:  # the keeper failed or ended while the command ran: nothing will now kill the tree but this
        run.group_signal = _signal_command_group(run, signal.SIGKILL)
        run.finish(done=False)
        crash = f" ({report['crash']})" if isinstance(report.get("crash"), str) else ""
        raise OutcomeUnknown(f"the keeper ended while the command ran{crash}; "
                             + GROUP_SIGNAL_TEXT[run.group_signal].format(pgid=pgid) + _keeper_kill_text(run))
    # the command is done when it has exited and both pipes reached EOF: a descendant still holding a pipe at the
    # deadline makes it a timeout, as subprocess.run's communicate(timeout) did
    if not timed_out and not (out.join(deadline - time.monotonic()) and err.join(deadline - time.monotonic())):
        timed_out = True
    elapsed = time.monotonic() - started
    if elapsed >= timeout_s:
        timed_out = True
    cleanup, detail, exit_cleanup, exit_detail = "", "", "", ""
    if timed_out:
        cleanup, detail, returncode = _keeper_cleanup(run, "terminate", pgid, returncode)
    elif cleanup_on_exit:  # ADR-0006: what the command left running after a normal exit
        exit_cleanup, exit_detail, returncode = _keeper_cleanup(run, "reap", pgid, returncode)
    run.finish(done=True)
    return Result(returncode, out.text(), err.text(), elapsed, timed_out, cleanup, detail,
                  exit_cleanup=exit_cleanup, exit_cleanup_detail=exit_detail)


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
    except FileNotFoundError:
        k32.CloseHandle(job)
        raise  # the command does not exist: nothing ran
    except OSError as e:  # any other failure to create it (not executable, no resources): nothing ran (GPT review of #164)
        k32.CloseHandle(job)
        raise LaunchError(f"cannot create the command ({e}); not run") from e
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


def _cleanup_after_exit_windows(proc: subprocess.Popen, job, grace_s: float) -> tuple[str, str]:
    """cleanup_on_exit after a normal exit: an empty job is NONE_LEFT; otherwise the job is terminated and checked empty,
    as on a timeout. The kill-on-close limit stays set, so closing the handle also ends anything still in the job."""
    n = _active_processes(job)
    if n == 0:
        return NONE_LEFT, ""
    cleanup, detail = _terminate_windows(proc, job, grace_s)
    if cleanup == VERIFIED:
        detail = (f"{n} process(es) were left running in the Job Object" if n > 0
                  else "the Job Object could not be queried; it was terminated and is now empty")
    else:
        detail += "; the job is closed with kill-on-close still set"
    return cleanup, detail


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

def run(cmd: list[str], timeout_s: float, *, tail_bytes: int = TAIL_BYTES, grace_s: float = GRACE_S,
        cleanup_on_exit: bool = False, hold_fds: tuple[int, ...] = ()) -> Result:
    """Run `cmd` (an argument list, never a shell string) until it exits or `timeout_s` passes (equality expires).
    With cleanup_on_exit (ADR-0006), whatever the command leaves running after a normal exit is ended too, and
    Result.exit_cleanup says what was found and verified; without it, as before, such processes are left alone.

    Raises FileNotFoundError when the command does not exist, and LaunchError when it cannot be launched or contained;
    in both cases nothing ran, and these are the only OSErrors it raises. Raises OutcomeUnknown when the command may
    have run and its outcome is not known: the keeper ended or stopped answering, or any unexpected error came after
    the keeper started (POSIX) or the command was resumed (Windows); what could be found was killed first. Never returns
    before the readers are done or the bounded waits have passed.

    POSIX: from the call until it returns, the calling process must hold the children it starts unreaped, as subprocess
    requires: no code in it may reap a child it did not start (os.wait(), waitpid(-1), waitid(P_ALL)), and none may set
    SIGCHLD to SIG_IGN or SA_NOCLDWAIT. Where SIGCHLD is so set when the call starts the keeper, the keeper's process
    group is never signalled by its id in that run; where a check finds it so set later, or finds the keeper reaped by
    something else, from then on. A reaped keeper stays unlisted to waitid, so a breach that reaped it is caught at any
    later check; not seen are a reap between the last check and the signal and, without a pidfd (macOS), a later child
    of the calling process that took the reaped keeper's pid (GPT's fifth review of #175).

    hold_fds (POSIX): descriptors the keeper inherits and keeps open until it exits, which is after its cleanup of the
    command's tree has run; the command never inherits them (the keeper starts it with close_fds). A caller passes a
    descriptor holding a flock, so the lock lasts as long as the command's tree even if the caller dies (hosts/grok/
    run_checks.py, GPT on 81c10aa), unless that cleanup could not be verified (a bounded kill that timed out, a
    not-verified or failed reap): processes may then outlive the keeper and the lock, which the result's cleanup status
    says (run_checks.py quarantines the workspace then). Windows: ignored; the descriptor stays with the calling
    process.
    """
    if not WINDOWS:
        return _run_posix(cmd, timeout_s, tail_bytes, grace_s, cleanup_on_exit, hold_fds)
    started = time.monotonic()
    deadline = started + timeout_s
    proc, job = _spawn_windows(cmd)  # LaunchError before the command's first instruction: nothing ran
    try:
        result = _supervise_windows(proc, job, started, deadline, timeout_s, tail_bytes, grace_s, cleanup_on_exit)
    except BaseException as e:
        # the command was resumed, so it may have run: end the job (every process in it), close it, and never report
        # "nothing ran" (GPT review of #164)
        k32 = _win32()[1]
        k32.TerminateJobObject(job, 1)
        k32.CloseHandle(job)
        if not isinstance(e, Exception):
            raise
        raise OutcomeUnknown(f"an unexpected {type(e).__name__} after the command was resumed ({e}); the command may have "
                             "run: its Job Object was terminated and closed") from e
    _win32()[1].CloseHandle(job)  # this process's only handle; the limit was cleared above unless the result notes otherwise
    return result


def _supervise_windows(proc: subprocess.Popen, job, started: float, deadline: float, timeout_s: float, tail_bytes: int,
                       grace_s: float, cleanup_on_exit: bool = False) -> Result:
    out, err = _Tail(proc.stdout.fileno(), tail_bytes), _Tail(proc.stderr.fileno(), tail_bytes)
    timed_out = False
    try:
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        timed_out = True
    if not timed_out and not (out.join(deadline - time.monotonic()) and err.join(deadline - time.monotonic())):
        timed_out = True
    elapsed = time.monotonic() - started
    if elapsed >= timeout_s:
        timed_out = True
    cleanup, detail, note, exit_cleanup, exit_detail = "", "", "", "", ""
    if timed_out:
        cleanup, detail = _terminate_windows(proc, job, grace_s)
        out.join(grace_s)
        err.join(grace_s)
    elif cleanup_on_exit:  # ADR-0006: what the command left running after a normal exit is ended, and checked
        exit_cleanup, exit_detail = _cleanup_after_exit_windows(proc, job, grace_s)
    # a normal end leaves detached children running, as before: the kill-on-close limit is cleared before the job is
    # closed. When Windows refuses to clear it, closing the job ends them, and the result says so (GPT review of #164)
    if not timed_out and not cleanup_on_exit and not _kill_on_close(job, False):
        note = (f"the Job Object's kill-on-close limit could not be cleared (error {_win32()[0].get_last_error()}): closing "
                "it ended any process the command left running")
    for stream, tail in ((proc.stdout, out), (proc.stderr, err)):
        if not tail.thread.is_alive():
            stream.close()  # a reader still blocked on a held pipe keeps its fd until this process exits
    return Result(proc.poll(), out.text(), err.text(), elapsed, timed_out, cleanup, detail, note,
                  exit_cleanup=exit_cleanup, exit_cleanup_detail=exit_detail)
