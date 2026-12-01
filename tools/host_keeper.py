#!/usr/bin/env python3
"""The keeper between host_execution and the command, on POSIX (ADR-0005).

host_execution starts this process as the leader of a new session. The keeper starts the command as its child, in the
same session and process group, and waits for it. Its one extra job is to outlive its supervisor by a moment: when the
supervisor (host_watchdog) dies, even by SIGKILL, the keeper kills the whole command tree and exits, so nothing the
command started keeps running without a supervisor.

- Linux: the kernel sends the keeper SIGTERM when the supervisor thread that started it ends (PR_SET_PDEATHSIG), and
  the keeper is a child subreaper (PR_SET_CHILD_SUBREAPER), so a descendant that left the process group is still its
  descendant and is found in /proc and killed.
- macOS: there is no parent-death signal; the keeper checks every 0.1 s whether its parent changed. A descendant that
  left the process group cannot be found there and survives: the same limit host_execution reports on a timeout.

The keeper is single-threaded and sleeps in select() on its signal wakeup pipe, so a SIGCHLD (the command ended) or a
SIGTERM wakes it at once. A SIGTERM while the supervisor is alive is the supervisor's own group signal on a timeout:
the command received it too, and the keeper goes on waiting for the command, so the supervisor's SIGTERM -> grace ->
SIGKILL sequence and the exit status it sees are what they were before the keeper existed.

The keeper reports one JSON line on the status descriptor the supervisor passes: {"pid": <command pid>} once the
command started, or {"error": .., "errno": .., "strerror": .., "filename": ..} when it could not start (nothing ran).
It writes nothing to stdout or stderr, which belong to the command. It exits with the command's status, and when the
command died of a signal it dies of the same signal (without a core file).

usage: host_keeper.py STATUS_FD SUPERVISOR_PID -- COMMAND...
"""
from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import time

LINUX = sys.platform.startswith("linux")
if LINUX:
    from host_execution import _descendants, _proc_table  # the same /proc walk the supervisor uses


def _prctl(option: int, arg: int) -> bool:
    try:
        import ctypes
        return ctypes.CDLL(None, use_errno=True).prctl(option, arg, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def _kill_tree() -> None:
    """The supervisor is gone: kill every descendant (on Linux through /proc, the ones that left the group included),
    then the keeper's own process group, the keeper with it. Never returns."""
    if LINUX:
        me = os.getpid()
        deadline = time.monotonic() + 5
        try:
            while time.monotonic() < deadline:
                live = _descendants(_proc_table(), me, set())
                if not live:
                    break
                for pid in live:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                try:  # reap this process's zombie children (orphans re-parented here); nothing else waits for them now
                    while os.waitpid(-1, os.WNOHANG)[0]:
                        pass
                except ChildProcessError:
                    pass
                time.sleep(0.02)
        except Exception:  # noqa: BLE001 - the group kill below still runs
            pass
    try:
        os.killpg(os.getpgrp(), signal.SIGKILL)
    finally:
        os._exit(137)


def _report(fd: int, record: dict) -> None:
    """One JSON line to the supervisor, then the descriptor is closed. A supervisor that is already gone cannot read
    it (EPIPE); the loop then finds the keeper orphaned and kills the tree."""
    try:
        os.write(fd, (json.dumps(record) + "\n").encode("utf-8"))
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def _die_like(rc: int) -> int:
    """Exit as the command did: with its status, or by the signal that killed it (core files off)."""
    if rc >= 0:
        return rc
    sig = -rc
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass
    try:
        signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
        time.sleep(1)
    except (OSError, ValueError):
        pass
    return 128 + sig


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[2] != "--":
        return 2
    status = int(argv[0])
    supervisor = int(argv[1])
    cmd = argv[3:]

    wake_r, wake_w = os.pipe()  # non-inheritable (PEP 446): the command never sees them
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    signal.signal(signal.SIGCHLD, lambda signum, frame: None)
    signal.signal(signal.SIGTERM, lambda signum, frame: None)  # see the module docstring
    if LINUX:
        _prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
        _prctl(36, 1)  # PR_SET_CHILD_SUBREAPER

    def orphaned() -> bool:
        return os.getppid() != supervisor

    if orphaned():  # the supervisor died before the parent-death signal was armed
        _kill_tree()
    try:
        proc = subprocess.Popen(cmd)
    except OSError as e:
        _report(status, {"error": type(e).__name__, "errno": e.errno, "strerror": e.strerror,
                         "filename": e.filename if isinstance(e.filename, str) else None})
        return 127
    _report(status, {"pid": proc.pid})
    try:
        while True:
            if orphaned():
                _kill_tree()
            rc = proc.poll()
            if rc is not None:
                break
            select.select([wake_r], [], [], 0.1)
            try:
                while os.read(wake_r, 512):
                    pass
            except BlockingIOError:
                pass
    except BaseException:  # noqa: BLE001 - a keeper that cannot keep watch takes its command with it, silently
        _kill_tree()
    return _die_like(rc)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
