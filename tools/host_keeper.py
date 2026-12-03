#!/usr/bin/env python3
"""The keeper between host_execution and the command, on POSIX (ADR-0005).

host_execution starts this process in a new session of its own, with two private pipes: REPORT, which the keeper
writes, and CONTROL, which only the supervisor (the host_watchdog process) holds open for writing. The keeper:

1. becomes a child subreaper (Linux), then starts the command in a new session, so the command leads its own process
   group exactly as it did when the supervisor started it directly: a signal the command sends to its own group never
   reaches the keeper;
2. reports {"pid": ..., "start": ...} (start: the command's start time from /proc on Linux, read before the keeper can
   reap it, so that the supervisor can open a pidfd and show it is the command's; null elsewhere), or {"error": ...}
   with the OSError's errno, strerror and filename when the command could not start (nothing ran), then points its own stdin, stdout and stderr at /dev/null, so that only the command's tree
   holds the supervisor's output pipes;
3. reports {"exit": status} when the command ends (a negative status is the signal that killed it, as Popen gives it),
   and reaps every child it adopted as a subreaper;
4. obeys CONTROL: "terminate <grace>" runs host_execution's timeout cleanup on the command's tree (SIGTERM, the grace
   period, SIGKILL, and on Linux the /proc sweep and the kernel's "no child left" check) and reports {"cleanup",
   "detail", "exit"}; "reap <grace>", sent only after the command exited normally with cleanup_on_exit (ADR-0006),
   ends what the command left running the same way and reports {"cleanup", "detail", "exit"}, with cleanup
   "none-left" when nothing was left (Linux); "done" ends the keeper and leaves alone whatever still runs (a detached
   background child after a normal exit, without cleanup_on_exit);
5. when CONTROL reaches end of file without "done", the supervisor is gone (killed, crashed, interrupted): the keeper
   kills every descendant it can find (Linux, each by its identity) or the command's group while it still has a member
   (macOS), then exits. No process group id is signalled once it may be another group's (ADR-0006). This holds at any point after
   the command started, also after the command exited while a descendant still holds the output pipes.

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
import subprocess
import sys
import time

import host_execution as he


def _report(fd: int, record: dict) -> None:
    try:
        os.write(fd, (json.dumps(record) + "\n").encode("utf-8"))
    except OSError:  # the supervisor is gone; CONTROL's end of file says so too
        pass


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
    by a process group id the reaped command may have left to another group), until none is left or 5 s pass; or
    (macOS) the command's group, only while it still has a member (GPT review of #175)."""
    if not (he.LINUX and he._subreaper):
        he._signal_group_while_alive(proc, proc.pid, signal.SIGKILL)
        return
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        _reap(proc)
        if not he._signal_descendants(signal.SIGKILL, proc):
            return
        time.sleep(0.02)


def main(argv: list[str]) -> int:
    if len(argv) < 5 or argv[3] != "--":
        return 2
    report, control, lc_ctype, cmd = int(argv[0]), int(argv[1]), json.loads(argv[2]), argv[4:]
    env = dict(os.environ)
    if lc_ctype is None:
        env.pop("LC_CTYPE", None)
    else:
        env["LC_CTYPE"] = lc_ctype
    wake_r, wake_w = os.pipe()  # not inheritable (PEP 446): the command never sees it
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    signal.signal(signal.SIGCHLD, lambda signum, frame: None)  # a child's end wakes select() below
    he._become_subreaper()
    try:
        proc = subprocess.Popen(cmd, start_new_session=True, env=env)
    except OSError as e:
        _report(report, {"error": type(e).__name__, "errno": e.errno, "strerror": e.strerror,
                         "filename": e.filename if isinstance(e.filename, str) else None})
        return 0
    row = he._proc_stat(proc.pid) if he.LINUX else None  # not yet reaped: this pid is still the command's
    _report(report, {"pid": proc.pid, "start": row[3] if row else None})
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.close(null)
    running, pending = True, b""
    try:
        while True:
            _reap(proc)
            if running and proc.returncode is not None:
                running = False
                _report(report, {"exit": proc.returncode})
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
