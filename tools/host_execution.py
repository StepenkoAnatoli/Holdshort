#!/usr/bin/env python3
"""Run one command with a hard deadline, bounded output and whole-tree termination (host_watchdog's executor).

host_watchdog decides whether a command runs and under which limits; this module only runs it and contains it.
What it guarantees, by platform (proved on CI by tools/test_watchdog_containment.py, and the supervisor's own death by
tools/test_watchdog_crash.py):

- POSIX, both: a keeper process (tools/host_keeper.py, ADR-0005) starts the command and stays its parent until this
  process tells it the run is over. The command leads its own session and process group, as if this process had
  started it, so a signal the command sends to its own group reaches only its own tree. The keeper reports on a private
  pipe whether the command started (a missing executable is still FileNotFoundError here) and its exit status, holds
  none of the command's output pipes, and runs the timeout cleanup below when this process asks. When this process
  dies, even by SIGKILL, the keeper's control pipe reaches end of file without "done", and the keeper kills the tree:
  also after the command exited while a descendant still holds the output pipes.
- Linux: the keeper is a child subreaper (prctl PR_SET_CHILD_SUBREAPER), so a descendant that leaves the group (setsid,
  a double fork) is re-parented to it when its parent dies. On timeout: SIGTERM to every live descendant of the keeper
  (read from /proc), a grace period, SIGKILL, and the sweep repeats, reaping the keeper's zombie children by pid.
  Each process is signalled by its identity: through a pidfd, after a check that it still has the start time the scan
  read, so a pid reused by another process is never signalled; without a pidfd, only the keeper's own children are
  signalled by pid (a child's pid is not reused before the keeper reaps it) and deeper descendants once their parents'
  end makes them its children. No process group id is signalled on Linux, since once
  the command is reaped and its group is empty its id may belong to another group (ADR-0006, GPT review of #175).
  Cleanup is verified only when the kernel reports that the keeper has no child at all (waitid with WNOWAIT), never on
  an empty /proc scan, which is not atomic: as a subreaper, no child means no descendant. The keeper has no child but
  the command's tree, so the check holds whatever other children this process has.
- macOS: the group gets SIGTERM, then SIGKILL, each only right after a check that it still has a member (a group id is
  not reused while it has one; the moment between the check and the signal is not covered). macOS has no subreaper, so
  a descendant that left the group cannot be found: cleanup is reported as not verified, and such a descendant also
  outlives the supervisor's death.
- POSIX, this process: when the keeper cannot clean up, the command's group is signalled only in a way that cannot
  reach another group (the keeper reaps the command, and may die before reporting it, so no report proves nothing):
  through a pidfd for the command, shown to be the command's by the start time the keeper reports (Linux 6.9 or later:
  PIDFD_SIGNAL_PROCESS_GROUP, exact; an older Linux: only while the pidfd shows the command has not exited). On macOS
  nothing is sent, and the result says what may still run. The keeper's own group is signalled only while the keeper is
  not yet reaped (Linux: it is waited for with waitid's WNOWAIT first), or, where Python has no waitid (macOS), only
  right after a check that the group still has a member.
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
replaced, universal newlines). Nothing waits without a limit: a run returns at most six grace periods after its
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
  left, but a descendant that left the group cannot be seen;
- FAILED: the cleanup failed or its outcome is not known (a process is seen after SIGKILL, the keeper did not report,
  or the Job Object cannot be queried): processes may still be running.
The cleanup runs after the command exited and both output pipes closed, before the deadline: a run that ends normally
returns at most five grace periods after its deadline with it (four for the keeper's cleanup and report, one for the
keeper and the readers to finish), within the six above.
"""
from __future__ import annotations

import errno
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
PIDFD_SIGNAL_PROCESS_GROUP = 1 << 2  # include/uapi/linux/pidfd.h, Linux 6.9; Python's signal module does not name it
TAIL_BYTES = 1 << 20  # per stream; the watchdog keeps at most the last 2000 characters
CHUNK = 64 * 1024
GRACE_S = 2.0  # SIGTERM -> SIGKILL, and each later wait for the tree to be gone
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
# The keeper (tools/host_keeper.py) runs the functions from _become_subreaper to _terminate_posix in its own process;
# this process only starts the keeper and talks to it (_run_posix).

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


def _proc_table() -> dict[int, tuple[str, int, int, int]]:
    """Linux: pid -> (state, ppid, pgrp, start time) for every visible process. The start time (/proc/<pid>/stat field
    22, clock ticks since boot) and the pid together name one process: a pid reused later has another start time."""
    table = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        row = _proc_stat(int(name))
        if row is not None:
            table[int(name)] = row
    return table


def _proc_stat(pid: int) -> tuple[str, int, int, int] | None:
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            stat = f.read().decode("ascii", "replace")
        rest = stat[stat.rindex(")") + 2:].split()
        return rest[0], int(rest[1]), int(rest[2]), int(rest[19])
    except (OSError, ValueError, IndexError):
        return None


def _descendants(table, root: int, exclude: set[int]) -> list[int]:
    """Live (non-zombie) descendants of `root`, skipping the subtrees of `exclude`."""
    children: dict[int, list[int]] = {}
    for pid, row in table.items():
        children.setdefault(row[1], []).append(pid)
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
    """Linux: reap the zombie children of this process (the keeper), by pid, except `exclude` (the command, whose
    status its Popen collects)."""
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


def _signal_process(pid: int, start: int, sig: int) -> bool:
    """Linux, run by the keeper: signal one process a /proc scan found, only while it is still that process (the same
    start time), so the signal cannot reach a process that took the pid (GPT review of #175). Whether it was sent.
    - With a pidfd: it is opened before the check, so if the start time still matches after it, the process held the
      pid throughout and the pidfd names it; the signal goes through the pidfd.
    - Without one (no pidfd_open, or it failed, for whatever reason): a pid checked and then signalled may have been
      reused in between, unless the process is this process's own child, whose pid is not given to another process
      before this process reaps it (and the keeper reaps only in its one thread). So only a child of this process is
      signalled by pid; a deeper descendant is reached once its parent's end makes it this process's child, which a
      subreaper's sweep, repeated, sees (GPT review of #175, round 2)."""
    pidfd = None
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            pidfd = os.pidfd_open(pid)
        except OSError:
            pidfd = None
    try:
        row = _proc_stat(pid)
        if row is None or row[3] != start:
            return False
        if pidfd is not None:
            signal.pidfd_send_signal(pidfd, sig)
            return True
        if row[1] != os.getpid():
            return False
        os.kill(pid, sig)
        return True
    except OSError:
        return False
    finally:
        if pidfd is not None:
            os.close(pidfd)


def _signal_descendants(sig: int, command: subprocess.Popen) -> list[int]:
    """Linux, the keeper a subreaper: signal every live descendant, each by its own identity (_signal_process), and
    reap this process's zombie children but the command, whose status its Popen collects. Every member of the
    command's group is such a descendant, so no process group id is signalled: after the command is reaped, its id may
    belong to another group (GPT review of #175)."""
    table = _proc_table()
    live = _descendants(table, os.getpid(), set())
    for pid in live:
        _signal_process(pid, table[pid][3], sig)
    _reap_children(table, {command.pid})
    return live


def _group_alive(proc: subprocess.Popen, pgid: int) -> bool:
    proc.poll()
    if LINUX:
        table = _proc_table()
        if _subreaper:
            _reap_children(table, {proc.pid})
        return any(row[2] == pgid and row[0] != "Z" for row in table.values())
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


def _command_pidfd(pid: int, start) -> int | None:
    """Linux: a pidfd for the command, opened when the keeper reports the command's pid and its start time, or None when
    it cannot be shown to be the command's. The keeper reads the start time before it can reap the command, so a pidfd
    opened here, then found with that start time, names the command whatever happens to its pid later."""
    if not (LINUX and type(start) is int and hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
        return None
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return None
    row = _proc_stat(pid)
    if row is None or row[3] != start:
        os.close(fd)
        return None
    return fd


GROUP_SIGNAL_TEXT = {
    "sent": "the command's process group {pgid} was killed, and a descendant that left it may still run",
    "empty": "the command's process group {pgid} had no member left, and a descendant that left it may still run",
    "exited": ("nothing was signalled: the command had exited, and on this kernel its process group id may by then be "
               "another group's, so what it left may still run"),
    "unavailable": ("nothing was signalled: without a pidfd shown to be the command's (macOS, or Linux unable to "
                    "confirm it) its process group cannot be told from another group that took its id, so what it "
                    "started may still run"),
}


def _signal_command_group(run, sig: int) -> str:
    """The supervisor's last resort when the keeper cannot clean up (it ended, crashed or does not report): signal the
    command's process group only in a way that cannot reach another group. The keeper reaps the command and may die
    before it reports the exit, so the absence of an exit report proves nothing about the group id (GPT review of #175,
    round 2). Returns "sent", or why nothing was sent (GROUP_SIGNAL_TEXT):
    - Linux 6.9 or later: through the command's pidfd (run.pidfd, _command_pidfd) with PIDFD_SIGNAL_PROCESS_GROUP,
      which reaches the members of the command's own group only, also after the command was reaped, and never a group
      that later took its id; "empty" when that group has no member left;
    - an older Linux kernel (the flag is refused with EINVAL): only while the pidfd shows that the command has not
      exited, since a process not yet reaped keeps its pid, which is its group's id. The moment between that check and
      the signal is not covered, as for macOS's member check in the keeper; "exited" when it had exited;
    - no pidfd shown to be the command's (macOS; Linux without pidfds, or unable to confirm the start time):
      "unavailable", and nothing is sent."""
    fd = run.pidfd
    if fd is None:
        return "unavailable"
    try:
        signal.pidfd_send_signal(fd, sig, None, PIDFD_SIGNAL_PROCESS_GROUP)
        return "sent"
    except ProcessLookupError:
        return "empty"
    except OSError as e:
        if e.errno != errno.EINVAL:
            return "unavailable"
    if select.select([fd], [], [], 0)[0]:  # a pidfd is readable once its process has exited
        return "exited"
    try:
        os.killpg(run.pgid, sig)
    except ProcessLookupError:
        return "empty"
    except PermissionError:
        return "unavailable"
    return "sent"


def _signal_group_while_alive(proc: subprocess.Popen, pgid: int, sig: int) -> bool:
    """macOS, or Linux without a subreaper: signal the command's group only right after a check that it still has a
    member. A group id is not reused while the group has a member, so the only window left is between that check and
    the signal; nothing is sent to a group already seen empty, whose id may have been reused (GPT review of #175)."""
    if not _group_alive(proc, pgid):
        return False
    _signal_group(pgid, sig)
    return True


def _terminate_posix(proc: subprocess.Popen, grace_s: float) -> tuple[str, str]:
    """The keeper's cleanup of the command's tree (a timeout, and cleanup_on_exit after a normal exit). `proc` is the
    command, the keeper's child, which leads its own session and group.
    - Linux, the keeper a subreaper: every live descendant gets SIGTERM, each by its identity (_signal_descendants),
      then after the grace period SIGKILL, and the sweep repeats until the kernel says the keeper has no child left:
      the keeper has no other child than the command's tree, so no child proves an empty tree. No process group id is
      signalled, since the command may already be reaped and its id reused.
    - Otherwise (macOS): the group gets SIGTERM, then SIGKILL, each only while it still has a member; a descendant that
      left the group cannot be seen, so the result is NOT_VERIFIED at best."""
    if LINUX and _subreaper:
        me = os.getpid()

        def none_left() -> bool:
            proc.poll()
            table = _proc_table()
            _reap_children(table, {proc.pid})
            return not _descendants(table, me, set())

        _signal_descendants(signal.SIGTERM, proc)
        if not _until(none_left, grace_s):
            _signal_descendants(signal.SIGKILL, proc)
        # verified only on the kernel's answer that the keeper has no child at all, never on an empty scan alone
        if _until(lambda: (proc.poll(), _signal_descendants(signal.SIGKILL, proc), not _has_children())[2], grace_s):
            return VERIFIED, ""
        left = _descendants(_proc_table(), me, set())
        return FAILED, (f"the keeper still has children after SIGKILL; the scan sees {len(left)} live: "
                        f"{', '.join(map(str, left[:10])) or 'none (one it cannot see)'}")
    pgid = proc.pid
    gone = lambda: not _group_alive(proc, pgid)  # noqa: E731
    _signal_group_while_alive(proc, pgid, signal.SIGTERM)
    if not _until(gone, grace_s):
        _signal_group_while_alive(proc, pgid, signal.SIGKILL)
        _until(gone, grace_s)
    if not gone():
        return FAILED, f"process group {pgid} still has live members after SIGKILL"
    why = ("macOS has no subreaper" if sys.platform == "darwin" else "the keeper could not become a subreaper")
    return NOT_VERIFIED, f"the group is gone; a descendant that left it cannot be seen: {why}"


def _cleanup_after_exit(proc: subprocess.Popen, grace_s: float) -> tuple[str, str]:
    """cleanup_on_exit, run by the keeper after the command exited normally and both output pipes closed: anything
    still running is a background descendant the command left. It is ended as a timeout ends the tree
    (_terminate_posix, which signals no process group id once the command is gone), and the result says whether
    anything was found."""
    proc.poll()
    if LINUX and _subreaper:
        me = os.getpid()
        table = _proc_table()
        _reap_children(table, {proc.pid})
        live = _descendants(table, me, set())
        if not live and not _has_children():
            return NONE_LEFT, ""
        cleanup, detail = _terminate_posix(proc, grace_s)
        if cleanup == VERIFIED:
            detail = f"{len(live)} descendant(s) were left running" if live else "a descendant was ending as the check ran"
        return cleanup, detail
    why = "macOS has no subreaper" if sys.platform == "darwin" else "the keeper could not become a subreaper"
    if not _group_alive(proc, proc.pid):
        return NOT_VERIFIED, ("no member of the command's process group was left; a descendant that left the group "
                              f"cannot be seen: {why}")
    cleanup, detail = _terminate_posix(proc, grace_s)
    if cleanup == NOT_VERIFIED:
        detail = f"members of the command's process group were left and killed; a descendant that left it cannot be seen: {why}"
    return cleanup, detail


class _Reports:
    """The keeper's report pipe: one JSON object per line."""

    def __init__(self, fd: int):
        self.fd = fd
        self._buf = b""
        self._eof = False

    def next(self, until: float) -> dict | None:
        """The next report; {} once the keeper has closed the pipe (it ended) or wrote something unreadable; None when
        nothing came by `until`."""
        while b"\n" not in self._buf:
            if self._eof:
                return {}
            left = until - time.monotonic()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                return None
            chunk = os.read(self.fd, 4096)
            if chunk:
                self._buf += chunk
            else:
                self._eof = True
        line, _, self._buf = self._buf.partition(b"\n")
        try:
            report = json.loads(line.decode("utf-8"))
        except ValueError:
            return {}
        return report if isinstance(report, dict) and report else {}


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


def _may_signal_group_of(proc: subprocess.Popen) -> bool:
    """Whether the group `proc` leads can be signalled without reaching another group (GPT review of #175):
    - while this process has not reaped `proc` (it runs, or is a zombie; waitid with WNOWAIT reaps nothing), its pid,
      which is the group id, cannot be given to another process;
    - otherwise, as on macOS, where Python has no waitid and `proc` may already be reaped: only while the group still
      has a member, since a group id is not reused while it has one. The moment between that check and the signal is
      not covered, as for the command's group there."""
    if proc.returncode is None:
        try:
            os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            return True
        except (ChildProcessError, AttributeError, OSError):
            pass  # reaped already, or no waitid: the member check
    try:
        os.killpg(proc.pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _wait_unreaped(proc: subprocess.Popen, seconds: float) -> bool:
    """Wait up to `seconds` for `proc` to exit without reaping it (waitid with WNOWAIT), so that its group id stays
    reserved for a signal after; True once it has exited. Without waitid, Popen.wait, which reaps."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            if os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                return True
        except ChildProcessError:
            return True
        except (AttributeError, OSError):
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                return True
            except subprocess.TimeoutExpired:
                return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


class _KeeperRun:
    """One run through the keeper: its two pipes, its output readers, and the one way the run ends (finish)."""

    def __init__(self, keeper: subprocess.Popen, control: int, reports: _Reports, out: _Tail, err: _Tail, grace_s: float):
        self.keeper, self.control, self.reports, self.out, self.err, self.grace_s = keeper, control, reports, out, err, grace_s
        self.pgid: int | None = None  # the command's process group, once the keeper reports it
        self.pidfd: int | None = None  # Linux: a pidfd shown to be the command's (_command_pidfd), closed by finish
        self.group_signal = ""  # the last outcome of _signal_command_group, for the caller's message
        self.finished = False
        self.nothing_ran = False  # set only on the keeper's explicit report that the command could not start

    def finish(self, *, done: bool) -> None:
        """End the run with the keeper, in one grace period at most. done=True: the run is over, and "done" lets the
        keeper exit and leave alone whatever still runs. done=False: the control pipe closes without "done", and the
        keeper kills what it started, as it would if this process died. The keeper gets three quarters of the grace
        period to exit; then its own process group is killed (the command, in a session of its own, is not in it) and
        the rest of the period goes to the keeper's exit and the readers."""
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
        exited = _wait_unreaped(self.keeper, max(0.0, end - self.grace_s / 4 - time.monotonic()))
        if (not done or not exited) and _may_signal_group_of(self.keeper):
            _signal_group(self.keeper.pid, signal.SIGKILL)
        try:
            self.keeper.wait(timeout=max(0.0, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        self.out.join(end - time.monotonic())
        self.err.join(end - time.monotonic())
        _close(self.reports.fd)
        if self.pidfd is not None:
            _close(self.pidfd)
            self.pidfd = None
        for stream, tail in ((self.keeper.stdout, self.out), (self.keeper.stderr, self.err)):
            if not tail.thread.is_alive():
                stream.close()  # a reader still blocked on a held pipe keeps its fd until this process exits

    def abort(self) -> None:
        """Containment after an unexpected failure: kill the command's group if it is known, and end the run without
        "done", so the keeper kills the tree; if the run had already begun to finish, kill the keeper's group too."""
        if self.pgid is not None:
            self.group_signal = _signal_command_group(self, signal.SIGKILL)
        if self.finished:
            if _may_signal_group_of(self.keeper):
                _signal_group(self.keeper.pid, signal.SIGKILL)
            return
        try:
            self.finish(done=False)
        except Exception:  # noqa: BLE001 - containment is best effort here; the caller reports the outcome unknown
            if _may_signal_group_of(self.keeper):
                _signal_group(self.keeper.pid, signal.SIGKILL)


def _run_posix(cmd: list[str], timeout_s: float, tail_bytes: int, grace_s: float, cleanup_on_exit: bool = False) -> Result:
    if not os.access(KEEPER, os.R_OK):
        raise LaunchError(f"the keeper {KEEPER} is missing or unreadable (an incomplete copy of tools/?); the command "
                          "was not run")
    started = time.monotonic()
    deadline = started + timeout_s
    made: list[int] = []
    try:
        report_r, report_w = os.pipe()
        made += [report_r, report_w]
        control_r, control_w = os.pipe()
    except OSError as e:  # before the keeper exists: nothing ran (GPT review of #164)
        for fd in made:
            _close(fd)
        raise LaunchError(f"cannot create the keeper's pipes ({e}); the command was not run") from e
    # Python may set LC_CTYPE while the keeper starts (PEP 538 locale coercion, which -E stops PYTHONCOERCECLOCALE from
    # turning off): the keeper restores this process's value for the command, so the command sees the same environment
    lc_ctype = json.dumps(os.environ.get("LC_CTYPE"))
    try:
        keeper = subprocess.Popen([sys.executable, "-E", "-s", KEEPER, str(report_w), str(control_r), lc_ctype, "--",
                                   *cmd],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                  pass_fds=(report_w, control_r))
    except OSError as e:
        os.close(report_r)
        os.close(control_w)
        raise LaunchError(f"cannot start the keeper ({e}); the command was not run") from e
    finally:
        os.close(report_w)
        os.close(control_r)
    # From here the keeper runs, and the command may: an unexpected failure is never "nothing ran" (GPT review of #164)
    run = _KeeperRun(keeper, control_w, _Reports(report_r), None, None, grace_s)
    try:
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
                                if run.group_signal else "")) from e


def _keeper_cleanup(run: _KeeperRun, request: str, pgid: int, returncode: int | None) -> tuple[str, str, int | None]:
    """Ask the keeper to clean up the command's tree ("terminate" on a timeout, "reap" after a normal exit with
    cleanup_on_exit) and wait four grace periods at most for its report: its SIGTERM, SIGKILL and sweep, and the report.
    Returns (cleanup, detail, returncode); a keeper that does not report is a failed cleanup, after its group is killed."""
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
                             "started and its own process group was killed, but a command it started may still run"
                             + (f"; the keeper's stderr: {said}" if said else ""))
    run.pgid = pgid = first["pid"]
    run.pidfd = _command_pidfd(pgid, first.get("start"))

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
                             + GROUP_SIGNAL_TEXT[run.group_signal].format(pgid=pgid))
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
        cleanup_on_exit: bool = False) -> Result:
    """Run `cmd` (an argument list, never a shell string) until it exits or `timeout_s` passes (equality expires).
    With cleanup_on_exit (ADR-0006), whatever the command leaves running after a normal exit is ended too, and
    Result.exit_cleanup says what was found and verified; without it, as before, such processes are left alone.

    Raises FileNotFoundError when the command does not exist, and LaunchError when it cannot be launched or contained;
    in both cases nothing ran, and these are the only OSErrors it raises. Raises OutcomeUnknown when the command may
    have run and its outcome is not known: the keeper ended or stopped answering, or any unexpected error came after
    the keeper started (POSIX) or the command was resumed (Windows); what could be found was killed first. Never returns
    before the readers are done or the bounded waits have passed.
    """
    if not WINDOWS:
        return _run_posix(cmd, timeout_s, tail_bytes, grace_s, cleanup_on_exit)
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
