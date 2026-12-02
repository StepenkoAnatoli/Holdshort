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
  a double fork) is re-parented to it when its parent dies. On timeout: SIGTERM to the group, a grace period, SIGKILL,
  then every remaining descendant of the keeper (read from /proc) is killed and its zombie children are reaped by pid.
  Cleanup is verified only when the kernel reports that the keeper has no child at all (waitid with WNOWAIT), never on
  an empty /proc scan, which is not atomic: as a subreaper, no child means no descendant. The keeper has no child but
  the command's tree, so the check holds whatever other children this process has.
- macOS: the same group kill, checked for the group. macOS has no subreaper, so a descendant that left the group
  cannot be found: cleanup is reported as not verified, and such a descendant also outlives the supervisor's death.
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
- FAILED: something is still running after the cleanup.
The cleanup runs after the command exited and both output pipes closed, before the deadline: a run that ends normally
returns at most five grace periods after its deadline with it (four for the keeper's cleanup and report, one for the
keeper and the readers to finish), within the six above.

Resource limits (ADR-0007, LIMITS, off by default): process_* limits are POSIX rlimits the keeper sets in the command's
own process before exec, so they bind each process of the tree and never the keeper or this process; the Windows limits
are the command's Job Object's, process_* or task_* as their names say. check_limits refuses what this platform cannot
enforce before anything starts, and Result.limits calls a limit exceeded only on the platform's evidence (SIGXCPU, or
the job's limit message).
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
    limits: list = None  # ADR-0007: one record per configured limit (_limit_records); [] when none was asked

    def __post_init__(self):
        if self.limits is None:
            self.limits = []

    def limits_summary(self) -> str:
        parts = []
        for r in self.limits:
            state = "EXCEEDED" if r["exceeded"] else "not known to be exceeded"
            parts.append(f"{r['name']}={r['value']} ({r['mechanism']}): {state}, {r['evidence']}")
        return "; ".join(parts)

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


# ------------------------------------------------------------------------------------------------- resource limits
# ADR-0007 (decision E, 2026-12-02): opt-in, off by default. Each limit's name says its scope: process_* binds each
# process of the tree separately (a child inherits its own copy), task_* binds the whole tree together. A limit this
# platform cannot enforce is refused before anything starts, never ignored and never replaced by another.

LIMITS = {  # name: (platforms, mechanism, what it bounds)
    "process_cpu_seconds": ("posix", "RLIMIT_CPU", "CPU time (user and system) of each process, in seconds"),
    "process_open_files": ("posix", "RLIMIT_NOFILE", "open file descriptors of each process"),
    "process_address_space_bytes": ("linux", "RLIMIT_AS", "virtual address space of each process, in bytes; a runtime "
                                    "such as Node or a JVM may reserve far more than it uses"),
    "process_user_cpu_seconds": ("windows", "Job Object PerProcessUserTimeLimit",
                                 "user-mode CPU time of each process, in seconds"),
    "task_user_cpu_seconds": ("windows", "Job Object PerJobUserTimeLimit",
                              "user-mode CPU time of the whole tree, in seconds"),
    "task_processes": ("windows", "Job Object ActiveProcessLimit", "processes alive at once in the whole tree"),
    "task_commit_charge_bytes": ("windows", "Job Object JobMemoryLimit",
                                 "committed memory of the whole tree, in bytes (not resident memory)"),
}
_PLATFORM = "windows" if WINDOWS else "linux" if LINUX else "macos"


def check_limits(limits: dict | None) -> dict[str, int]:
    """The limits as {name: positive int}, or ValueError naming what this platform cannot enforce: an unknown name, a
    limit of another platform (RLIMIT_AS on macOS, whose kernel does not apply it as Linux does), a value that is not a
    positive integer, or a POSIX value above the current hard limit (an unprivileged process cannot raise it)."""
    checked: dict[str, int] = {}
    for name, value in (limits or {}).items():
        if name not in LIMITS:
            raise ValueError(f"unknown limit {name!r}; known: {', '.join(sorted(LIMITS))}")
        where = LIMITS[name][0]
        if not (where == _PLATFORM or (where == "posix" and not WINDOWS)):
            raise ValueError(f"{name} cannot be enforced on {_PLATFORM} (it is {where} only: {LIMITS[name][1]})")
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer, not {value!r}")
        if not WINDOWS:
            import resource
            hard = resource.getrlimit(getattr(resource, LIMITS[name][1]))[1]
            if hard != resource.RLIM_INFINITY and value > hard:
                raise ValueError(f"{name}={value} is above this process's hard limit {hard}, which it cannot raise")
        checked[name] = value
    return checked


def _rlimits(limits: dict[str, int]):
    """POSIX: the (resource, soft, hard) triples. RLIMIT_CPU's hard limit is one second above the soft one where the
    current hard limit allows it, so SIGXCPU comes first and SIGKILL only to a process that ignores it."""
    import resource
    out = []
    for name, value in limits.items():
        res = getattr(resource, LIMITS[name][1])
        hard = value
        if name == "process_cpu_seconds":
            current = resource.getrlimit(res)[1]
            hard = value + 1 if current == resource.RLIM_INFINITY or current > value else value
        out.append((res, value, hard))
    return out


def _apply_rlimits(triples) -> None:
    """Runs in the command's own process, after fork and before exec (the keeper's preexec_fn), so the keeper and the
    supervisor are never limited. A limit that does not read back as set stops the launch: nothing runs."""
    import resource
    for res, soft, hard in triples:
        resource.setrlimit(res, (soft, hard))
        if resource.getrlimit(res) != (soft, hard):
            raise OSError(f"resource limit {res} reads back as {resource.getrlimit(res)}, not {(soft, hard)}")


def _limit_records(limits: dict[str, int], returncode: int | None, messages: set[int] | None) -> list[dict]:
    """One record per configured limit: name, value, mechanism, scope, and `exceeded` (True only on evidence the
    platform gives: the command ended by SIGXCPU, or a Job Object limit message; else None, never False) with what that
    evidence is."""
    records = []
    for name, value in limits.items():
        rec = {"name": name, "value": value, "mechanism": LIMITS[name][1], "bounds": LIMITS[name][2],
               "exceeded": None, "evidence": ""}
        if WINDOWS:
            msg = _JOB_MESSAGES[name]
            if messages is None:
                rec["evidence"] = "the Job Object's messages could not be read"
            elif msg in messages:
                rec["exceeded"], rec["evidence"] = True, f"the Job Object posted its limit message ({msg})"
            else:
                rec["evidence"] = "the Job Object posted no limit message for it"
        elif name == "process_cpu_seconds" and returncode == -signal.SIGXCPU:
            rec["exceeded"], rec["evidence"] = True, "the command was ended by SIGXCPU"
        elif name == "process_cpu_seconds" and returncode == -signal.SIGKILL:
            rec["evidence"] = "the command was ended by SIGKILL, which the CPU hard limit also sends"
        elif name == "process_cpu_seconds":
            rec["evidence"] = "the command was not ended by SIGXCPU; a child that reached it is not seen"
        elif name == "process_open_files":
            rec["evidence"] = "a process that reaches it gets EMFILE, which the supervisor does not see"
        else:
            rec["evidence"] = "a process that reaches it gets ENOMEM (an allocation fails), which the supervisor does not see"
        records.append(rec)
    return records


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
    """Linux: reap the zombie children of this process (the keeper), by pid, except `exclude` (the command, whose
    status its Popen collects)."""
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


def _group_alive(proc: subprocess.Popen, pgid: int) -> bool:
    proc.poll()
    if LINUX:
        table = _proc_table()
        if _subreaper:
            _reap_children(table, {proc.pid})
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


def _terminate_posix(proc: subprocess.Popen, grace_s: float) -> tuple[str, str]:
    """The timeout cleanup, run by the keeper: `proc` is the command, the keeper's child, which leads its own session
    and group. The keeper has no other child than the command's tree, so "no child left" proves an empty tree."""
    pgid = proc.pid
    gone = lambda: not _group_alive(proc, pgid)  # noqa: E731
    _signal_group(pgid, signal.SIGTERM)
    if not _until(gone, grace_s):
        _signal_group(pgid, signal.SIGKILL)
        _until(gone, grace_s)
    if not gone():
        return FAILED, f"process group {pgid} still has live members after SIGKILL"
    if not (LINUX and _subreaper):
        why = ("macOS has no subreaper" if sys.platform == "darwin" else "the keeper could not become a subreaper")
        return NOT_VERIFIED, f"the group is gone; a descendant that left it cannot be seen: {why}"
    me = os.getpid()

    def sweep() -> list[int]:
        """Kill every live descendant the scan finds, reap this process's zombie children; the live ones it found."""
        proc.poll()
        table = _proc_table()
        live = _descendants(table, me, set())
        for pid in live:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        _reap_children(table, {proc.pid})
        return live

    # verified only on the kernel's answer that the keeper has no child at all, never on an empty scan alone
    if _until(lambda: (sweep(), not _has_children())[1], grace_s):
        return VERIFIED, ""
    left = _descendants(_proc_table(), me, set())
    return FAILED, (f"the keeper still has children after SIGKILL; the scan sees {len(left)} live: "
                    f"{', '.join(map(str, left[:10])) or 'none (one it cannot see)'}")


def _cleanup_after_exit(proc: subprocess.Popen, grace_s: float) -> tuple[str, str]:
    """cleanup_on_exit, run by the keeper after the command exited normally and both output pipes closed: anything
    still running is a background descendant the command left. It is ended as a timeout ends the tree
    (_terminate_posix), and the result says whether anything was found."""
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


class _KeeperRun:
    """One run through the keeper: its two pipes, its output readers, and the one way the run ends (finish)."""

    def __init__(self, keeper: subprocess.Popen, control: int, reports: _Reports, out: _Tail, err: _Tail, grace_s: float):
        self.keeper, self.control, self.reports, self.out, self.err, self.grace_s = keeper, control, reports, out, err, grace_s
        self.pgid: int | None = None  # the command's process group, once the keeper reports it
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
        try:
            self.keeper.wait(timeout=max(0.0, end - self.grace_s / 4 - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        if not done or self.keeper.poll() is None:
            _signal_group(self.keeper.pid, signal.SIGKILL)
            try:
                self.keeper.wait(timeout=max(0.0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        self.out.join(end - time.monotonic())
        self.err.join(end - time.monotonic())
        _close(self.reports.fd)
        for stream, tail in ((self.keeper.stdout, self.out), (self.keeper.stderr, self.err)):
            if not tail.thread.is_alive():
                stream.close()  # a reader still blocked on a held pipe keeps its fd until this process exits

    def abort(self) -> None:
        """Containment after an unexpected failure: kill the command's group if it is known, and end the run without
        "done", so the keeper kills the tree; if the run had already begun to finish, kill the keeper's group too."""
        if self.pgid is not None:
            _signal_group(self.pgid, signal.SIGKILL)
        if self.finished:
            _signal_group(self.keeper.pid, signal.SIGKILL)
            return
        try:
            self.finish(done=False)
        except Exception:  # noqa: BLE001 - containment is best effort here; the caller reports the outcome unknown
            _signal_group(self.keeper.pid, signal.SIGKILL)


def _run_posix(cmd: list[str], timeout_s: float, tail_bytes: int, grace_s: float, cleanup_on_exit: bool = False,
               limits: dict[str, int] | None = None) -> Result:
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
        # the limits, when any, go to the keeper as one JSON argument: it sets them in the command's own process
        extra = [json.dumps(limits, sort_keys=True)] if limits else []
        keeper = subprocess.Popen([sys.executable, "-E", "-s", KEEPER, str(report_w), str(control_r), lc_ctype, *extra,
                                   "--", *cmd],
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
        return _supervise(run, started, deadline, timeout_s, cleanup_on_exit, limits or {})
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
                             + (f", and the command's process group {run.pgid} was killed" if run.pgid else "")) from e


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
        _signal_group(pgid, signal.SIGKILL)
        crash = f" ({report['crash']})" if report and isinstance(report.get("crash"), str) else ""
        return FAILED, (f"the keeper did not report its cleanup{crash}; the command's process group was killed, and a "
                        "descendant that left it may still run"), returncode


def _supervise(run: _KeeperRun, started: float, deadline: float, timeout_s: float, cleanup_on_exit: bool = False,
               limits: dict[str, int] | None = None) -> Result:
    grace_s, reports, out, err = run.grace_s, run.reports, run.out, run.err
    first = reports.next(deadline + grace_s)
    if first and first.get("error"):  # the keeper could not start the command: nothing ran
        run.nothing_ran = True
        run.finish(done=True)
        e = OSError(first.get("errno"), first.get("strerror"), first.get("filename"))
        if first["error"] == "FileNotFoundError":
            raise FileNotFoundError(e.errno, e.strerror, e.filename)
        if first["error"] == "LimitError":  # a resource limit could not be set in the command's process (ADR-0007)
            raise LaunchError(str(first.get("strerror")))
        raise LaunchError(str(e))
    if not (first and type(first.get("pid")) is int):
        run.finish(done=False)
        why = "ended" if first == {} else "did not answer within the deadline and one grace period"
        said = err.text().strip()[-500:]  # before the command starts, the keeper's stderr is its own
        raise OutcomeUnknown(f"the keeper {why} before saying whether the command started; it was told to kill what it "
                             "started and its own process group was killed, but a command it started may still run"
                             + (f"; the keeper's stderr: {said}" if said else ""))
    run.pgid = pgid = first["pid"]

    returncode, timed_out = None, False
    report = reports.next(deadline)
    if report is None:
        timed_out = True
    elif type(report.get("exit")) is int:
        returncode = report["exit"]
    else:  # the keeper failed or ended while the command ran: nothing will now kill the tree but this
        _signal_group(pgid, signal.SIGKILL)
        run.finish(done=False)
        crash = f" ({report['crash']})" if isinstance(report.get("crash"), str) else ""
        raise OutcomeUnknown(f"the keeper ended while the command ran{crash}; the command's process group {pgid} was "
                             "killed, and a descendant that left it may still run")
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
                  exit_cleanup=exit_cleanup, exit_cleanup_detail=exit_detail,
                  limits=_limit_records(limits or {}, returncode, None))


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
    k32.CreateIoCompletionPort.restype = w.HANDLE
    k32.CreateIoCompletionPort.argtypes = [w.HANDLE, w.HANDLE, ctypes.c_size_t, w.DWORD]
    k32.GetQueuedCompletionStatus.restype = w.BOOL
    k32.GetQueuedCompletionStatus.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD), ctypes.POINTER(ctypes.c_size_t),
                                              ctypes.POINTER(ctypes.c_void_p), w.DWORD]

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


def _extended_limit_info():
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION (with its BASIC and IO_COUNTERS parts), for SetInformationJobObject and
    QueryInformationJobObject, class 9."""
    import ctypes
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

    return EXTENDED


_JOB_FLAGS = {"process_user_cpu_seconds": 0x2, "task_user_cpu_seconds": 0x4, "task_processes": 0x8,
              "task_commit_charge_bytes": 0x200}  # JOB_OBJECT_LIMIT_PROCESS_TIME, _JOB_TIME, _ACTIVE_PROCESS, _JOB_MEMORY
_JOB_MESSAGES = {"task_user_cpu_seconds": 1, "process_user_cpu_seconds": 2, "task_processes": 3,
                 "task_commit_charge_bytes": 10}  # JOB_OBJECT_MSG_END_OF_JOB_TIME, _END_OF_PROCESS_TIME,
#                                                   _ACTIVE_PROCESS_LIMIT, _JOB_MEMORY_LIMIT
_PRESERVE_JOB_TIME = 0x40  # JOB_OBJECT_LIMIT_PRESERVE_JOB_TIME


def _kill_on_close(job, on: bool, limits: dict[str, int] | None = None, *, preserve_job_time: bool = False) -> bool:
    """Set (or clear) JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: with it, closing the last handle to the job, as Windows does
    when this process dies, terminates every process in it. The call sets the job's whole limit record, so the resource
    limits (ADR-0007) go in every call, kill-on-close or not: clearing kill-on-close after a normal exit keeps them.
    preserve_job_time keeps the task's CPU time limit and the time already used, instead of setting it afresh."""
    ctypes, k32, _, _ = _win32()
    EXTENDED = _extended_limit_info()

    info = EXTENDED()
    flags = 0x2000 if on else 0  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    basic = info.BasicLimitInformation
    for name, value in (limits or {}).items():
        if name == "task_user_cpu_seconds" and preserve_job_time:
            flags |= _PRESERVE_JOB_TIME  # not with JOB_TIME: the limit set before stays, with the time used
            continue
        flags |= _JOB_FLAGS[name]
        if name == "process_user_cpu_seconds":
            basic.PerProcessUserTimeLimit = value * 10_000_000  # 100-ns units
        elif name == "task_user_cpu_seconds":
            basic.PerJobUserTimeLimit = value * 10_000_000
        elif name == "task_processes":
            basic.ActiveProcessLimit = value
        elif name == "task_commit_charge_bytes":
            info.JobMemoryLimit = value
    basic.LimitFlags = flags
    return bool(k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)))  # ExtendedLimitInformation


def _job_port(job, k32):
    """A completion port associated with the job, so its limit messages (JOB_OBJECT_MSG_*) can be read; None when it
    cannot be made (the limits are then reported as not readable, never as not exceeded)."""
    import ctypes
    from ctypes import wintypes as w
    port = k32.CreateIoCompletionPort(ctypes.c_void_p(-1).value, None, 0, 1)
    if not port:
        return None

    class ASSOCIATE(ctypes.Structure):  # JOBOBJECT_ASSOCIATE_COMPLETION_PORT
        _fields_ = [("CompletionKey", ctypes.c_void_p), ("CompletionPort", w.HANDLE)]

    assoc = ASSOCIATE(None, port)
    if not k32.SetInformationJobObject(job, 7, ctypes.byref(assoc), ctypes.sizeof(assoc)):  # AssociateCompletionPort
        k32.CloseHandle(port)
        return None
    return port


def _job_messages(port, k32, wait_s: float = 0.25) -> set[int] | None:
    """Every message the job posted, read until the port stays empty for wait_s; None without a port."""
    if port is None:
        return None
    import ctypes
    from ctypes import wintypes as w
    seen, n, key, overlapped = set(), w.DWORD(), ctypes.c_size_t(), ctypes.c_void_p()
    while k32.GetQueuedCompletionStatus(port, ctypes.byref(n), ctypes.byref(key), ctypes.byref(overlapped),
                                        int(wait_s * 1000)):
        seen.add(n.value)
    return seen


def _spawn_windows(cmd: list[str], limits: dict[str, int] | None = None):
    ctypes, k32, _, _ = _win32()
    job = k32.CreateJobObjectW(None, None)  # no security attributes: the handle is not inheritable
    if not job:
        raise LaunchError(f"cannot create a Job Object (error {ctypes.get_last_error()})")
    port = _job_port(job, k32) if limits else None  # before any process is in the job, so no message is missed
    if not _kill_on_close(job, True, limits):
        error = ctypes.get_last_error()
        k32.CloseHandle(job)
        if port:
            k32.CloseHandle(port)
        raise LaunchError(f"cannot make the Job Object kill its processes when this process dies, or set its limits "
                          f"(error {error}); not run")
    try:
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
    except BaseException:
        if port:
            k32.CloseHandle(port)
        raise
    return proc, job, port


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
        cleanup_on_exit: bool = False, limits: dict[str, int] | None = None) -> Result:
    """Run `cmd` (an argument list, never a shell string) until it exits or `timeout_s` passes (equality expires).
    With cleanup_on_exit (ADR-0006), whatever the command leaves running after a normal exit is ended too, and
    Result.exit_cleanup says what was found and verified; without it, as before, such processes are left alone.
    With limits (ADR-0007, LIMITS), each is enforced as its name says, and Result.limits reports each one; a limit this
    platform cannot enforce raises ValueError before anything starts (check_limits).

    Raises FileNotFoundError when the command does not exist, and LaunchError when it cannot be launched or contained;
    in both cases nothing ran, and these are the only OSErrors it raises. Raises OutcomeUnknown when the command may
    have run and its outcome is not known: the keeper ended or stopped answering, or any unexpected error came after
    the keeper started (POSIX) or the command was resumed (Windows); what could be found was killed first. Never returns
    before the readers are done or the bounded waits have passed.
    """
    limits = check_limits(limits)
    if not WINDOWS:
        return _run_posix(cmd, timeout_s, tail_bytes, grace_s, cleanup_on_exit, limits)
    started = time.monotonic()
    deadline = started + timeout_s
    proc, job, port = _spawn_windows(cmd, limits)  # LaunchError before the command's first instruction: nothing ran
    try:
        result = _supervise_windows(proc, job, started, deadline, timeout_s, tail_bytes, grace_s, cleanup_on_exit,
                                    limits, port)
    except BaseException as e:
        if port:
            _win32()[1].CloseHandle(port)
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
    if port:
        _win32()[1].CloseHandle(port)
    return result


def _supervise_windows(proc: subprocess.Popen, job, started: float, deadline: float, timeout_s: float, tail_bytes: int,
                       grace_s: float, cleanup_on_exit: bool = False, limits: dict[str, int] | None = None,
                       port=None) -> Result:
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
    if not timed_out and not cleanup_on_exit and not _kill_on_close(job, False, limits, preserve_job_time=True):
        note = (f"the Job Object's kill-on-close limit could not be cleared (error {_win32()[0].get_last_error()}): closing "
                "it ended any process the command left running")
    for stream, tail in ((proc.stdout, out), (proc.stderr, err)):
        if not tail.thread.is_alive():
            stream.close()  # a reader still blocked on a held pipe keeps its fd until this process exits
    messages = _job_messages(port, _win32()[1]) if limits else None
    return Result(proc.poll(), out.text(), err.text(), elapsed, timed_out, cleanup, detail, note,
                  exit_cleanup=exit_cleanup, exit_cleanup_detail=exit_detail,
                  limits=_limit_records(limits or {}, proc.poll(), messages))
