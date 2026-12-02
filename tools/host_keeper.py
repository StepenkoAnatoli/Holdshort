#!/usr/bin/env python3
"""The keeper between host_execution and the command, on POSIX (ADR-0005).

host_execution starts this process in a new session of its own, with two private pipes: REPORT, which the keeper
writes, and CONTROL, which only the supervisor (the host_watchdog process) holds open for writing. The keeper:

1. becomes a child subreaper (Linux), then starts the command in a new session, so the command leads its own process
   group exactly as it did when the supervisor started it directly: a signal the command sends to its own group never
   reaches the keeper;
2. reports {"pid": ...}, or {"error": ...} with the OSError's errno, strerror and filename when the command could not
   start (nothing ran), then points its own stdin, stdout and stderr at /dev/null, so that only the command's tree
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
   kills the command's group and, on Linux, every descendant it can find, then exits. This holds at any point after
   the command started, also after the command exited while a descendant still holds the output pipes.

LC_CTYPE is the supervisor's value as JSON (null when it is unset): Python may set LC_CTYPE while the keeper starts
(PEP 538 locale coercion), and the command gets the supervisor's value back. Any failure of the keeper itself after the
command started is reported as {"crash": ...} before the tree is killed.

LIMITS, when given, is a JSON object of resource limits (ADR-0007, host_execution.LIMITS): the keeper sets them in the
command's own process after fork and before exec (preexec_fn; the keeper has no thread), so neither the keeper nor
the supervisor is limited. A limit that cannot be set is reported as {"error": "LimitError"}: nothing ran.

usage: host_keeper.py REPORT_FD CONTROL_FD LC_CTYPE [LIMITS] -- COMMAND...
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
    """The supervisor is gone: SIGKILL the command's group, then (Linux) every descendant of the keeper, until none is
    left or 5 s pass."""
    he._signal_group(proc.pid, signal.SIGKILL)
    if not (he.LINUX and he._subreaper):
        return
    me, deadline = os.getpid(), time.monotonic() + 5
    while time.monotonic() < deadline:
        _reap(proc)
        live = he._descendants(he._proc_table(), me, set())
        if not live:
            return
        for pid in live:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.02)


def main(argv: list[str]) -> int:
    if len(argv) >= 5 and argv[3] == "--":
        limits, cmd = {}, argv[4:]
    elif len(argv) >= 6 and argv[4] == "--":
        limits, cmd = json.loads(argv[3]), argv[5:]
    else:
        return 2
    report, control, lc_ctype = int(argv[0]), int(argv[1]), json.loads(argv[2])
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
    triples = he._rlimits(limits) if limits else None
    try:
        proc = subprocess.Popen(cmd, start_new_session=True, env=env,
                                preexec_fn=(lambda: he._apply_rlimits(triples)) if triples else None)
    except subprocess.SubprocessError as e:  # the limits could not be set in the command's process: it never ran
        _report(report, {"error": "LimitError", "errno": None, "filename": None,
                         "strerror": f"the resource limits {sorted(limits)} could not be set in the command's process ({e})"})
        return 0
    except OSError as e:
        _report(report, {"error": type(e).__name__, "errno": e.errno, "strerror": e.strerror,
                         "filename": e.filename if isinstance(e.filename, str) else None})
        return 0
    _report(report, {"pid": proc.pid})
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
