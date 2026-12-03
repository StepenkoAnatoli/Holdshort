#!/usr/bin/env python3
"""The keeper between host_execution and the command, on POSIX (ADR-0005).

host_execution starts this process in a new session of its own, with two private channels: REPORT, one end of a
socketpair, which the keeper writes, and CONTROL, a pipe which only the supervisor (the host_watchdog process) holds open
for writing. The keeper:

0. reports {"keeper": its pid} before anything else, with its own pidfd attached where the system has pidfds, so that
   the supervisor can signal it, and on Linux 6.9 or later its process group, without opening a pidfd by pid (GPT's
   fifth review of #175);
1. sets its own SIGCHLD handler, which also clears SA_NOCLDWAIT, so that the kernel reaps none of its children at exit
   and it holds the command unreaped from its start (he._Child); becomes a child subreaper (Linux, where /proc is its
   own pid namespace's: he._proc_is_ours); then starts the command in a new session, so the command leads its own
   process group exactly as it did when the supervisor started it directly: a signal the command sends to its own
   group never reaches the keeper;
2. reports {"pid": ...}, with the command's pidfd attached (SCM_RIGHTS) where the system has pidfds: it is opened
   while the command is this process's unreaped child, so it names the command, and the supervisor never opens one by
   pid (GPT's third review of #175). Or it reports {"error": ...} with the OSError's errno, strerror and filename when
   the command could not start (nothing ran). Then it points its own stdin, stdout and stderr at /dev/null, so that
   only the command's tree holds the supervisor's output pipes;
3. reports {"exit": status} when the command ends (a negative status is the signal that killed it, as Popen gives it).
   As a subreaper (Linux) it reaps every child that exits, the command included. Without one (macOS, or Linux where
   /proc is another pid namespace's or prctl failed) it learns the exit without reaping the command (he._ExitWatch),
   so that the command's pid, which is its group id, stays reserved until the keeper is done with that group: the
   cleanups below and the supervisor's death;
4. obeys CONTROL: "terminate <grace>" runs host_execution's timeout cleanup on the command's tree (SIGTERM, the grace
   period, SIGKILL, and on Linux the /proc sweep and the kernel's "no child left" check) and reports {"cleanup",
   "detail", "exit"}; "reap <grace>", sent only after the command exited normally with cleanup_on_exit (ADR-0006),
   ends what the command left running the same way and reports {"cleanup", "detail", "exit"}, with cleanup
   "none-left" when nothing was left (Linux); "done" ends the keeper and leaves alone whatever still runs (a detached
   background child after a normal exit, without cleanup_on_exit);
5. when CONTROL reaches end of file without "done", the supervisor is gone (killed, crashed, interrupted): the keeper
   kills every descendant it can find (Linux, each by its identity, until the kernel says it has no child left) or the
   command's group while it has not reaped the command (macOS), then exits. No process group id is signalled once it
   may be another group's (ADR-0006). This holds at any point after the command started, also after the command exited
   while a descendant still holds the output pipes.

LC_CTYPE is the supervisor's value as JSON (null when it is unset): Python may set LC_CTYPE while the keeper starts
(PEP 538 locale coercion), and the command gets the supervisor's value back. Any failure of the keeper itself after the
command started is reported as {"crash": ...} before the tree is killed.

usage: host_keeper.py REPORT_FD CONTROL_FD LC_CTYPE -- COMMAND...
"""
from __future__ import annotations

import json
import os
import select
import signal
import socket
import subprocess
import sys
import time

import host_execution as he


def _report(fd: int, record: dict, fds: list[int] | None = None) -> None:
    """Write one report line; `fds` go with its first byte (SCM_RIGHTS) when REPORT is a socket, and the line says how
    many it carries ("fds": n), which is how the supervisor ties them to it (he._Reports)."""
    data = (json.dumps(record) + "\n").encode("utf-8")
    try:
        if fds:
            line = (json.dumps({**record, "fds": len(fds)}) + "\n").encode("utf-8")
            try:
                with socket.socket(fileno=os.dup(fd)) as sock:
                    data = line[socket.send_fds(sock, [line], fds):]
            except OSError:
                pass  # not a socket, or the descriptor was refused: nothing was sent, and the line goes without it
        while data:
            data = data[os.write(fd, data):]
    except OSError:  # the supervisor is gone; CONTROL's end of file says so too
        pass


def _pidfd(pid: int) -> int | None:
    """A pidfd for this process itself, or for the command while it is this process's unreaped child (so its pid is its
    own), or None."""
    if not hasattr(os, "pidfd_open"):
        return None
    try:
        return os.pidfd_open(pid)
    except OSError:
        return None


def _hello(report: int) -> None:
    """The first report: this process's pid, with its own pidfd where the system has pidfds (GPT's fifth review of #175).
    The supervisor never opens a pidfd for the keeper by pid: the keeper could have been reaped and its pid given to
    another process first. This one names the keeper whatever happens to it after."""
    own = _pidfd(os.getpid())
    _report(report, {"keeper": os.getpid()}, [own] if own is not None else None)
    if own is not None:
        os.close(own)


def _exit_status(proc: subprocess.Popen, watch) -> int | None:
    """The command's exit status once it has exited, else None.
    - No exit watch (a subreaper, Linux): every exited child is reaped, the command included; no process group id is
      signalled there, so nothing needs the command unreaped.
    - An exit watch (no subreaper: macOS, or Linux when prctl failed): the command is not reaped, so that its group id
      stays its own for he._signal_group_unreaped; only a command whose status the watch could not read (the watch
      began as it was exiting) is reaped here, and no group is signalled after that."""
    if watch is None:
        _reap(proc)
        return proc.returncode
    if not watch.poll():
        return None
    if watch.status is None:
        proc.wait()
    return watch.status if watch.status is not None else proc.returncode


def _reap(proc: subprocess.Popen) -> None:
    """Reap every child that has exited: the command (its status kept for its Popen) and the orphans this process
    adopted as a subreaper. The keeper has no other child to protect."""
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        if pid == proc.pid and proc.returncode is None:
            proc.returncode = os.waitstatus_to_exitcode(status)


def _kill_all(proc: subprocess.Popen) -> None:
    """The supervisor is gone: SIGKILL every descendant of the keeper (Linux, a subreaper: each by its identity, never
    by a process group id the reaped command may have left to another group), until the kernel says the keeper has no
    child left or 5 s pass. An empty /proc scan does not end the sweep: the scan is not atomic, and a descendant forked
    while it ran may be missing from it (GPT's third review of #175). Without a subreaper (macOS): the command's group,
    only while the keeper has not reaped the command (GPT review of #175)."""
    if not (he.LINUX and he._subreaper):
        he._signal_group_unreaped(proc, signal.SIGKILL)
        return
    deadline = time.monotonic() + 5
    while True:
        _reap(proc)
        he._signal_descendants(signal.SIGKILL, proc)
        if not he._has_children() or time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def main(argv: list[str]) -> int:
    if len(argv) < 5 or argv[3] != "--":
        return 2
    report, control, lc_ctype, cmd = int(argv[0]), int(argv[1]), json.loads(argv[2]), argv[4:]
    _hello(report)
    env = dict(os.environ)
    if lc_ctype is None:
        env.pop("LC_CTYPE", None)
    else:
        env["LC_CTYPE"] = lc_ctype
    wake_r, wake_w = os.pipe()  # not inheritable (PEP 446): the command never sees it
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    # A child's end wakes select() below. This also sets SIGCHLD's disposition before the command starts, a handler
    # with SA_NOCLDWAIT cleared: the kernel does not reap the command at its exit, and nothing in this process but its
    # own code below reaps it, so the keeper holds it unreaped from its start (he._Child.held).
    signal.signal(signal.SIGCHLD, lambda signum, frame: None)
    he._become_subreaper()
    try:
        proc = he._Child(cmd, start_new_session=True, env=env)
    except OSError as e:
        _report(report, {"error": type(e).__name__, "errno": e.errno, "strerror": e.strerror,
                         "filename": e.filename if isinstance(e.filename, str) else None})
        return 0
    # nothing has reaped the command yet: its pid is its own, for the exit watch and the pidfd alike
    watch = None if he._subreaper else he._ExitWatch(proc)
    if watch is not None and not watch.available:
        watch = None  # nothing learns the exit without a reap: it is reaped, and no group is signalled after
    pidfd = _pidfd(proc.pid)
    _report(report, {"pid": proc.pid}, [pidfd] if pidfd is not None else None)
    if pidfd is not None:
        os.close(pidfd)
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.close(null)
    running, pending = True, b""
    try:
        while True:
            status = _exit_status(proc, watch) if running or watch is None else None
            if running and status is not None:
                running = False
                _report(report, {"exit": status})
            ready = select.select([control, wake_r], [], [], 1.0)[0]
            try:
                while os.read(wake_r, 512):
                    pass
            except BlockingIOError:
                pass
            if control not in ready:
                continue
            chunk = os.read(control, 4096)
            if not chunk:  # the supervisor is gone without saying "done"
                _kill_all(proc)
                return 0
            pending += chunk
            while b"\n" in pending:
                line, _, pending = pending.partition(b"\n")
                words = line.decode("ascii", "replace").split()
                if words == ["done"]:
                    return 0
                if len(words) == 2 and words[0] == "terminate":
                    cleanup, detail = he._terminate_posix(proc, float(words[1]))
                    running = False
                    _report(report, {"cleanup": cleanup, "detail": detail, "exit": proc.poll()})
                elif len(words) == 2 and words[0] == "reap":
                    cleanup, detail = he._cleanup_after_exit(proc, float(words[1]))
                    _report(report, {"cleanup": cleanup, "detail": detail, "exit": proc.poll()})
    except Exception as e:  # noqa: BLE001 - a keeper that cannot keep watch takes the command's tree with it
        _report(report, {"crash": repr(e)[:500]})
        _kill_all(proc)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
