#!/usr/bin/env python3
"""host_watchdog containment: what a timeout actually leaves running, and what the run costs in memory.

Each test drives the watchdog as a host does (its CLI, one command after `--`) and checks observable facts:
which processes are still alive afterwards, how long the watchdog took to return, what it wrote to the state and
the escalation package, and how much memory it used. Written red first against the watchdog of main at 9f69e21
(the reliability review of 2026-12-01), where a timeout killed only the direct child and said "session killed".

  W1. a grandchild is dead after a timeout, and the watchdog returns within a bounded time
  W2. an orphaned grandchild (its parent already exited, the pipes still open) is dead after the timeout
  W3. a grandchild that ignores SIGTERM is killed by the escalation (POSIX)
  W4. a descendant that leaves the process group (setsid) is dead on Linux; on macOS the watchdog says it cannot
      verify cleanup rather than claim it (and the escaped process does survive there). W4f (Linux): an escaped
      descendant that keeps forking while the cleanup runs leaves nothing alive when the cleanup is reported verified.
      W4w (Windows): a descendant that asks to break away from the Job Object is refused and killed
  W5. the timeout reason states the cleanup it verified, never "session killed"
  W6. 256 MiB of output: the watchdog's peak memory stays bounded, and the tail is kept (W6e: the same on stderr)
  W7. the tail of a large output is still redacted
  W8. a timeout in one watchdog does not touch a concurrent watchdog's command
  W9. a command that cannot be launched (not executable) fails closed with exit 3, never exit 1 (a repair grant)
  A1-A3. alive(), which the other tests trust, reads an end only from the system saying so, on macOS (A1), Linux (A2)
      and Windows (A3); a question left unanswered fails the test

Slower than test_host_watchdog.py (seconds, not milliseconds): each timeout case waits for a real deadline.
"""
from __future__ import annotations

import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "host_watchdog.py"
WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
MACOS = sys.platform == "darwin"
# the deadline the tree cases use: long enough for a child and a grandchild to start (Windows CI is the slowest)
TREE_TIMEOUT = 6.0 if WINDOWS else 3.0
# the most a watchdog may take past its deadline to return (grace periods included); the old one never returned on
# Windows while a descendant held its pipes
RETURN_SLACK = 20.0

# The command tree: tree.py <dir> <mode>. The child starts one grandchild and waits; the grandchild sets itself up
# for the mode, then writes its pid to <dir>/grandchild.pid (atomically) and sleeps; the child writes its own to
# <dir>/child.pid first. Modes:
#   plain        the grandchild just sleeps
#   orphan       the child exits as soon as the grandchild is ready (the grandchild keeps the inherited pipes open)
#   ignore-term  the grandchild ignores SIGTERM
#   setsid       the grandchild calls os.setsid(): a new session and process group (POSIX)
#   storm        the grandchild calls os.setsid(), ignores SIGTERM, and keeps forking children that each call os.setsid()
#                (400 at most, one every 10 ms, so it is still forking when a 3 s deadline passes): an escaped descendant
#                that creates more while the cleanup runs (POSIX)
#   detach       the grandchild drops stdin, stdout and stderr (DEVNULL), and the child exits 0 once it is ready
#   breakaway    the child starts the grandchild with CREATE_BREAKAWAY_FROM_JOB (Windows); if Windows refuses, it
#                records that and starts it normally
#   <mode>-thread-exit  (Linux, x86_64 or aarch64) as <mode> (plain, setsid, detach or detach-setsid), but the
#                grandchild's main thread then ends alone (the exit system call, as pthread_exit in main does) while
#                another thread runs on; /proc then shows the grandchild as Z. Its pid is written only once its main
#                thread is seen to have ended
TREE = r'''
import os, subprocess, sys, time
d, mode = sys.argv[1], sys.argv[2]
base = mode[:-len("-thread-exit")] if mode.endswith("-thread-exit") else mode
with open(os.path.join(d, "child.pid.tmp"), "w") as f:
    f.write(str(os.getpid()))
os.replace(os.path.join(d, "child.pid.tmp"), os.path.join(d, "child.pid"))
grand = r"""
import os, signal, sys, time
d, mode = sys.argv[1], sys.argv[2]
base = mode[:-len("-thread-exit")] if mode.endswith("-thread-exit") else mode
if base == "ignore-term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if base in ("setsid", "storm", "detach-setsid"):
    os.setsid()
if base == "storm":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
def write_pid():
    tmp = os.path.join(d, "grandchild.pid.tmp")
    with open(tmp, "w") as f:
        f.write(str(os.getpid()))
    os.replace(tmp, os.path.join(d, "grandchild.pid"))
if mode.endswith("-thread-exit"):
    import ctypes, threading
    SYS_exit = {"x86_64": 60, "aarch64": 93}[os.uname().machine]
    def worker():  # runs on after the main thread ends; writes the pid once /proc shows that end
        while open(f"/proc/{os.getpid()}/stat").read().rsplit(")", 1)[1].split()[0] != "Z":
            time.sleep(0.01)
        write_pid()
        while True:
            time.sleep(0.2)
    threading.Thread(target=worker).start()
    ctypes.CDLL(None).syscall(SYS_exit, 0)  # ends the main thread alone
write_pid()
forks = 0
while True:
    if base == "storm" and forks < 400:
        forks += 1
        if os.fork() == 0:
            os.setsid()
            while True:
                time.sleep(0.2)
        time.sleep(0.01)
    else:
        time.sleep(0.2)
"""
argv = [sys.executable, "-c", grand, d, mode]
if base == "breakaway":  # Windows: ask to leave the supervisor's Job Object
    try:
        g = subprocess.Popen(argv, creationflags=0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        open(os.path.join(d, "breakaway-refused"), "w").close()
        g = subprocess.Popen(argv)
elif base in ("detach", "detach-setsid"):  # a background child that lets go of the output pipes; the command exits
    g = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
else:
    g = subprocess.Popen(argv)
while not os.path.exists(os.path.join(d, "grandchild.pid")):
    time.sleep(0.02)
print("tree ready", flush=True)
if base in ("orphan", "detach", "detach-setsid"):
    sys.exit(0)
while True:
    time.sleep(0.2)
'''


class Unanswered(AssertionError):
    """The system did not say whether a process has ended: the test that asked fails, and never reads it as an end."""


# the most one `ps` may take to answer (macOS)
PS_TIMEOUT = 10.0
GONE = (errno.ENOENT, errno.ESRCH)  # what /proc answers for a process, or a thread, that has ended


def _exists(pid: int) -> bool:
    """POSIX: False only when the kernel says there is no such process (ESRCH); True for a zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def alive(pid: int) -> bool:
    """True while the process exists and is not a zombie. An end is read from the system's answer; a question left
    unanswered (a `ps` that fails or hangs, an unreadable /proc entry, a refused OpenProcess) raises Unanswered: read as
    an end, it passed the containment tests with the process still running. The limit: on Linux the answer is what this
    process's /proc shows, so where /proc is masked or shows another PID namespace, a process that runs has no entry
    there and still reads as ended."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            error = ctypes.get_last_error()
            if error == 87:  # ERROR_INVALID_PARAMETER: no process has this pid
                return False
            raise Unanswered(f"OpenProcess({pid}) failed with error {error}")
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                raise Unanswered(f"GetExitCodeProcess({pid}) failed with error {ctypes.get_last_error()}")
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    if LINUX:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError as e:
            if e.errno in GONE:
                return False
            raise Unanswered(f"/proc/{pid}/stat: {e!r}") from e
        if stat[stat.rindex(")") + 2] != "Z":
            return True
        # Z is the main thread's state: a process whose main thread ended while another thread runs is still alive
        try:
            tasks = os.listdir(f"/proc/{pid}/task")
        except OSError as e:
            if e.errno in GONE:
                return False
            raise Unanswered(f"/proc/{pid}/task: {e!r}") from e
        for tid in tasks:
            try:
                t = Path(f"/proc/{pid}/task/{tid}/stat").read_text()
            except OSError as e:
                if e.errno in GONE:
                    continue
                raise Unanswered(f"/proc/{pid}/task/{tid}/stat: {e!r}") from e
            if t[t.rindex(")") + 2] not in "ZX":
                return True
        return False
    for _ in range(3):  # the process may end between the two questions: `ps` then fails, and the next kill says ESRCH
        if not _exists(pid):
            return False
        try:
            ps = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, timeout=PS_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Unanswered(f"ps did not answer for {pid}: {e!r}") from e
        st = ps.stdout.strip()
        if ps.returncode == 0 and st:
            return not st.startswith(b"Z")
        time.sleep(0.05)
    if not _exists(pid):
        return False
    raise Unanswered(f"ps exit {ps.returncode} for {pid}, which exists: {ps.stdout!r} {ps.stderr!r}")


def kill_quietly(pid: int) -> None:
    if WINDOWS:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return not alive(pid)


def subreaper_needed() -> None:
    """The crash file's prerequisite of that name, for the tests here and in test_host_execution_failures.py whose
    expected cleanup needs the keeper a subreaper: skip with the reason, or fail with HOLDSHORT_REQUIRE_SECCOMP=1."""
    if LINUX:
        from test_watchdog_crash import subreaper_needed as needed  # here: that file imports this one
        needed()


def pidfd_kill_reach() -> str:
    """Linux: what host_execution's last-resort kill through the command's pidfd reaches on this kernel (ADR-0006,
    _signal_command_group): "group" from Linux 6.9, which signals the process group a pidfd's process leads
    (PIDFD_SIGNAL_PROCESS_GROUP); "command" on an older kernel, which refuses that flag, so the command alone is killed;
    "none" without pidfds, when nothing is sent. Probed on a group leader, as the command is one. Only EINVAL, which a
    kernel before 6.9 gives for the flag, means "command"; any other error is raised as it came, so that a broken probe
    fails the test that asked instead of passing as an older kernel (GPT's fourth review of #175)."""
    import host_execution as he
    if not he._pidfds():
        return "none"
    leader = subprocess.Popen(["sleep", "30"], start_new_session=True)
    fd = os.pidfd_open(leader.pid)
    try:
        signal.pidfd_send_signal(fd, 0, None, he.PIDFD_SIGNAL_PROCESS_GROUP)
        return "group"
    except OSError as e:
        if e.errno == errno.EINVAL:
            return "command"
        raise
    finally:
        os.close(fd)
        leader.kill()
        leader.wait()


def watchdog(state: Path, task: str, timeout: float, cmd: list[str], *extra: str, wait: float | None = None):
    """Run the watchdog; returns (CompletedProcess or None when it did not return in time, seconds taken)."""
    argv = [sys.executable, str(TOOL), "--task-id", task, "--state", str(state), "--timeout", str(timeout), *extra, "--", *cmd]
    # the watchdog's own output goes to files, not pipes, so a hung watchdog cannot hang this test on pipe reads
    out_path, err_path = state.with_name(state.name + ".out"), state.with_name(state.name + ".err")
    started = time.monotonic()
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        p = subprocess.Popen(argv, stdout=out, stderr=err)
        try:
            p.wait(timeout=wait if wait is not None else timeout + RETURN_SLACK)
        except subprocess.TimeoutExpired:
            p.kill()  # the watchdog itself hung; the caller cleans up the command tree it left
            p.wait(timeout=30)
            return None, time.monotonic() - started
    took = time.monotonic() - started
    read = lambda p_: p_.read_text(encoding="utf-8", errors="replace")  # noqa: E731
    return subprocess.CompletedProcess(argv, p.returncode, read(out_path), read(err_path)), took


class Tree(unittest.TestCase):
    """W1-W5: a timeout kills the whole command tree, the watchdog returns, and the reason says what was verified."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="wd-tree-"))
        self.script = self.dir / "tree.py"
        self.script.write_text(TREE, encoding="utf-8")
        self.pids: list[int] = []

    def tearDown(self):
        for pid in self.pids:
            kill_quietly(pid)
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_tree(self, mode: str):
        esc = self.dir / "esc.json"
        r, took = watchdog(self.dir / "state.json", f"tree-{mode}", TREE_TIMEOUT, [sys.executable, str(self.script), str(self.dir), mode],
                           "--escalation-out", str(esc))
        pidfile = self.dir / "grandchild.pid"
        self.assertTrue(pidfile.exists(), f"{mode}: the grandchild never started within the {TREE_TIMEOUT}s deadline")
        pid = int(pidfile.read_text())
        self.pids.append(pid)
        self.assertIsNotNone(r, f"{mode}: the watchdog did not return within {TREE_TIMEOUT + RETURN_SLACK:g}s of a {TREE_TIMEOUT:g}s deadline "
                                f"(took {took:.1f}s): a descendant holding its pipes keeps it waiting")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        pkg = json.loads(esc.read_text(encoding="utf-8"))
        state = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["history"][-1]["outcome"], "timeout")
        return pid, pkg["reason"], took

    def test_w1_grandchild_is_dead_after_a_timeout(self):
        pid, reason, took = self.run_tree("plain")
        self.assertTrue(gone_within(pid, 5), f"the grandchild {pid} survived the timeout; reason: {reason}")
        self.assertLess(took, TREE_TIMEOUT + RETURN_SLACK)

    def test_w2_orphaned_grandchild_is_dead_after_a_timeout(self):
        # its parent has exited, so nothing links it to the command by parent pid any more; it still holds the pipes
        pid, reason, _ = self.run_tree("orphan")
        self.assertTrue(gone_within(pid, 5), f"the orphaned grandchild {pid} survived the timeout; reason: {reason}")

    @unittest.skipIf(WINDOWS, "SIGTERM is POSIX: Windows terminates a job without a signal")
    def test_w3_grandchild_ignoring_sigterm_is_killed(self):
        pid, reason, _ = self.run_tree("ignore-term")
        self.assertTrue(gone_within(pid, 5), f"the SIGTERM-ignoring grandchild {pid} survived; reason: {reason}")

    @unittest.skipIf(WINDOWS, "setsid is POSIX")
    def test_w4_descendant_that_leaves_the_process_group(self):
        subreaper_needed()
        pid, reason, _ = self.run_tree("setsid")
        if LINUX:
            self.assertTrue(gone_within(pid, 5), f"the setsid grandchild {pid} survived on Linux; reason: {reason}")
            self.assertIn("cleanup verified", reason)
        else:
            # macOS has no subreaper: a descendant outside the group cannot be found, so cleanup is not claimed; and the
            # escaped process does survive there, so "not verified" is the true report, not a cautious one
            self.assertIn("cleanup not verified", reason, reason)
            self.assertNotIn("cleanup verified", reason.replace("cleanup not verified", ""))
            self.assertTrue(alive(pid), f"the setsid grandchild {pid} did not survive on macOS")

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_w4f_an_escaped_descendant_that_forks_during_cleanup_leaves_nothing_when_verified(self):
        subreaper_needed()
        pid, reason, _ = self.run_tree("storm")
        self.assertIn("process tree killed, cleanup verified", reason)
        # verified must mean empty: no process of this tree is alive, the forked ones included
        mark = str(self.dir).encode()
        left = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                try:
                    if mark in (entry / "cmdline").read_bytes() and alive(int(entry.name)):
                        left.append(int(entry.name))
                except OSError:
                    continue
        self.pids.extend(left)
        self.assertEqual(left, [], f"reported verified while {len(left)} process(es) of the tree live")

    @unittest.skipUnless(WINDOWS, "Job Object breakaway is Windows")
    def test_w4w_descendant_that_asks_to_break_away_from_the_job(self):
        pid, reason, _ = self.run_tree("breakaway")
        refused = (self.dir / "breakaway-refused").exists()
        self.assertTrue(gone_within(pid, 5), f"the grandchild {pid} survived (breakaway refused: {refused}); reason: {reason}")
        self.assertIn("process tree killed, cleanup verified", reason)
        self.assertTrue(refused, "Windows allowed CREATE_BREAKAWAY_FROM_JOB: the job must not permit breakaway")

    def test_w5_reason_states_the_verified_cleanup(self):
        subreaper_needed()
        _, reason, _ = self.run_tree("plain")
        self.assertTrue(reason.startswith("wall-clock timeout: "), reason)
        self.assertNotIn("session killed", reason)
        if MACOS:
            self.assertIn("cleanup not verified", reason)
        else:
            self.assertIn("process tree killed, cleanup verified", reason)


# W6: a probe runs the watchdog as its only child and reports the watchdog's peak memory. The noisy command writes in
# 64 KiB chunks, so its own memory stays small.
PROBE = r'''
import json, os, subprocess, sys
argv = json.loads(sys.argv[1])
p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
p.wait(timeout=600)
if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
    pmc = PMC(); pmc.cb = ctypes.sizeof(PMC)
    if not k32.K32GetProcessMemoryInfo(int(p._handle), ctypes.byref(pmc), pmc.cb):
        raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo")
    peak = pmc.PeakWorkingSetSize
else:
    import resource
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
print(json.dumps({"rc": p.returncode, "peak": peak}))
'''
NOISY_MIB = 256
NOISY = ("import sys\nchunk = b'x' * 65535 + b'\\n'\nout = sys.stdout.buffer\n"
         f"for _ in range({NOISY_MIB * 16}):\n    out.write(chunk)\nout.write(b'END-OF-OUTPUT\\n')\nout.flush()\n")
PEAK_LIMIT = 128 * 1024 * 1024
# the same on stderr, and the command fails: a failed attempt's tail is stdout + stderr (a success keeps stdout only)
NOISY_ERR = ("import sys\nchunk = b'x' * 65535 + b'\\n'\nerr = sys.stderr.buffer\n"
             f"for _ in range({NOISY_MIB * 16}):\n    err.write(chunk)\nerr.write(b'END-OF-OUTPUT\\n')\nerr.flush()\nsys.exit(1)\n")


class Output(unittest.TestCase):
    def test_w6_peak_memory_is_bounded_and_the_tail_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            argv = [sys.executable, str(TOOL), "--task-id", "noisy", "--state", str(state), "--timeout", "300", "--",
                    sys.executable, "-c", NOISY]
            p = subprocess.run([sys.executable, "-c", PROBE, json.dumps(argv)], capture_output=True, text=True, timeout=600)
            self.assertEqual(p.returncode, 0, p.stderr)
            got = json.loads(p.stdout)
            self.assertEqual(got["rc"], 0)
            self.assertLess(got["peak"], PEAK_LIMIT,
                            f"peak memory {got['peak'] / 2**20:.0f} MiB for {NOISY_MIB} MiB of output (limit {PEAK_LIMIT / 2**20:.0f} MiB)")
            tail = json.loads(state.read_text(encoding="utf-8"))["history"][-1]["log_tail"]
            self.assertTrue(tail.rstrip("\n").endswith("END-OF-OUTPUT"), tail[-80:])

    def test_w6e_stderr_is_bounded_on_its_own(self):
        """Pins existing behaviour (coverage, not a regression test): #159's executor already bounded each stream."""
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            argv = [sys.executable, str(TOOL), "--task-id", "noisy-err", "--state", str(state), "--timeout", "300",
                    "--allowance", "0", "--", sys.executable, "-c", NOISY_ERR]
            p = subprocess.run([sys.executable, "-c", PROBE, json.dumps(argv)], capture_output=True, text=True, timeout=600)
            self.assertEqual(p.returncode, 0, p.stderr)
            got = json.loads(p.stdout)
            self.assertEqual(got["rc"], 2, "a failed attempt with no repair allowance is a terminal stop")
            self.assertLess(got["peak"], PEAK_LIMIT,
                            f"peak memory {got['peak'] / 2**20:.0f} MiB for {NOISY_MIB} MiB of stderr (limit {PEAK_LIMIT / 2**20:.0f} MiB)")
            tail = json.loads(state.read_text(encoding="utf-8"))["history"][-1]["log_tail"]
            self.assertTrue(tail.rstrip("\n").endswith("END-OF-OUTPUT"), tail[-80:])

    def test_w7_the_tail_of_a_large_output_is_still_redacted(self):
        token = "ghp_" + "a" * 36
        code = ("import sys\nout = sys.stdout.buffer\nfor _ in range(48):\n    out.write(b'y' * 65535 + b'\\n')\n"
                f"out.write(b'token {token}\\nEND-OF-OUTPUT\\n')\nout.flush()\nsys.exit(1)\n")
        with tempfile.TemporaryDirectory() as td:
            state, esc = Path(td) / "state.json", Path(td) / "esc.json"
            r, _ = watchdog(state, "redact-tail", 120, [sys.executable, "-c", code], "--allowance", "0", "--escalation-out", str(esc))
            self.assertIsNotNone(r)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            for where, text in (("state", json.loads(state.read_text(encoding="utf-8"))["history"][-1]["log_tail"]),
                                ("package", json.loads(esc.read_text(encoding="utf-8"))["log_tail"])):
                self.assertIn("END-OF-OUTPUT", text, where)
                self.assertNotIn(token, text, where)
                self.assertIn("[REDACTED-", text, where)


class Isolation(unittest.TestCase):
    def test_w8_a_timeout_does_not_touch_a_concurrent_watchdogs_command(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            slow = [sys.executable, "-c", "import time; time.sleep(%s); print('B-DONE')" % (TREE_TIMEOUT + 2)]
            b_result = {}
            b = threading.Thread(target=lambda: b_result.update(r=watchdog(d / "b.json", "b", 120, slow)[0]))
            b.start()
            time.sleep(0.5)
            hang = [sys.executable, "-c", "import time; time.sleep(600)"]
            a, _ = watchdog(d / "a.json", "a", TREE_TIMEOUT, hang)
            b.join(180)
            self.assertIsNotNone(a)
            self.assertEqual(a.returncode, 2, a.stdout + a.stderr)
            rb = b_result.get("r")
            self.assertIsNotNone(rb, "the concurrent watchdog did not return")
            self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
            self.assertIn("B-DONE", json.loads((d / "b.json").read_text(encoding="utf-8"))["history"][-1]["log_tail"])


class Launch(unittest.TestCase):
    @unittest.skipIf(WINDOWS, "an execute permission bit is POSIX")
    def test_w9_an_unlaunchable_command_fails_closed_with_exit_3(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "not-executable.py"
            script.write_text("print('ran')\n", encoding="utf-8")
            script.chmod(0o644)
            state = Path(td) / "state.json"
            r, _ = watchdog(state, "noexec", 10, [str(script)])
            self.assertIsNotNone(r)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)  # exit 1 would tell the host a repair was granted
            self.assertIn("FAIL-CLOSED", r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            self.assertFalse(state.exists(), "nothing ran, so no attempt is recorded")


def ps_problem() -> str | None:
    """Why this system has no `ps` that can be asked about a process, or None. Asked about this process, which runs: a
    `ps` that is not there or cannot be started, or that fails or says nothing (one without -p), cannot be asked. One that answers, even
    wrongly, or that hangs is no reason to skip: the test that uses it then fails."""
    try:
        ps = subprocess.run(["ps", "-o", "stat=", "-p", str(os.getpid())], capture_output=True, timeout=PS_TIMEOUT)
    except OSError as e:
        return f"no ps on this system: {e!r}"
    if ps.returncode or not ps.stdout.strip():
        return f"ps -o stat= -p PID does not work on this system: exit {ps.returncode}, {ps.stdout!r} {ps.stderr!r}"
    return None


class Alive(unittest.TestCase):
    """Each platform's branch of alive() is chosen by patching LINUX and WINDOWS, so A1 runs on every POSIX system (the
    test that asks the system's own `ps` only where there is one, except on macOS, which needs it) and A2 and A3
    everywhere."""

    def on(self, linux: bool = False, windows: bool = False) -> None:
        for name, value in (("LINUX", linux), ("WINDOWS", windows)):
            patch = mock.patch.dict(globals(), {name: value})
            patch.start()
            self.addCleanup(patch.stop)

    def sleeper(self) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def ps(self, body: str) -> None:
        """Put a `ps` with this shell body first on PATH."""
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / "ps").write_text(f"#!/bin/sh\n{body}\n")
        (d / "ps").chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PATH": f"{d}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)

    @unittest.skipIf(WINDOWS, "ps and signals are POSIX")
    def test_a1_macos_a_ps_that_does_not_answer_is_not_an_end(self):
        self.on()
        p = self.sleeper()
        for body in ("exit 1", "echo Z; exit 1", "exit 0"):
            with self.subTest(ps=body):
                self.ps(body)
                with self.assertRaises(Unanswered):
                    alive(p.pid)
        self.ps("exec sleep 30")
        with mock.patch.dict(globals(), {"PS_TIMEOUT": 0.5}), self.assertRaises(Unanswered):
            alive(p.pid)

    @unittest.skipIf(WINDOWS, "ps and signals are POSIX")
    def test_a1_macos_an_end_is_read_from_esrch_or_from_ps(self):
        why = None if MACOS else ps_problem()  # only macOS's alive() asks ps: elsewhere it may be missing
        if why:
            self.skipTest(why)
        self.on()
        p = self.sleeper()
        self.assertTrue(alive(p.pid))
        p.kill()  # not waited for yet: a zombie, which this system's own ps shows
        self.assertTrue(gone_within(p.pid, 10))
        p.wait()
        self.ps("exit 1")  # not needed any more: the kernel says there is no such process
        self.assertFalse(alive(p.pid))

    @unittest.skipIf(WINDOWS, "ps and signals are POSIX")
    def test_a1_a_ps_that_answers_wrongly_or_hangs_is_no_reason_to_skip(self):
        for body, reason in (("exit 1", "does not work"), ("exit 0", "does not work"), ("echo Z", None), ("echo S", None)):
            with self.subTest(ps=body):
                self.ps(body)
                said = ps_problem()
                self.assertTrue(said is None if reason is None else said and reason in said, said)
        self.ps("exec sleep 30")
        with mock.patch.dict(globals(), {"PS_TIMEOUT": 0.5}), self.assertRaises(subprocess.TimeoutExpired):
            ps_problem()
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {"PATH": empty}):
            self.assertIn("no ps on this system", ps_problem())

    @unittest.skipIf(WINDOWS, "ps and signals are POSIX")
    def test_a1_macos_a_process_that_ends_before_ps_looks_has_ended(self):
        self.on()
        self.ps("exit 1")
        with mock.patch.object(os, "kill", side_effect=[None, ProcessLookupError()]):
            self.assertFalse(alive(4242))

    def test_a2_linux_an_unreadable_proc_entry_is_not_an_end(self):
        self.on(linux=True)
        zombie, live = "7 (x) Z 1", "7 (x) S 1"
        ended, refused = ProcessLookupError(errno.ESRCH, "ended"), PermissionError(errno.EACCES, "refused")
        # (what /proc/7/stat, /proc/7/task and /proc/7/task/8/stat answer; what alive says, None for Unanswered)
        for stat, tasks, thread, says in (
                (live, None, None, True), (ended, None, None, False), (refused, None, None, None),
                (OSError(errno.EMFILE, "too many open files"), None, None, None),
                (zombie, ended, None, False), (zombie, refused, None, None),
                (zombie, ["8"], live, True), (zombie, ["8"], zombie, False),
                (zombie, ["8"], ended, False), (zombie, ["8"], refused, None)):
            with self.subTest(stat=stat, tasks=tasks, thread=thread), \
                    mock.patch.object(Path, "read_text", side_effect=[stat, thread]), \
                    mock.patch.object(os, "listdir", side_effect=[tasks]):
                if says is None:
                    with self.assertRaises(Unanswered):
                        alive(7)
                else:
                    self.assertIs(alive(7), says)

    def test_a3_windows_a_refused_open_or_exit_code_is_not_an_end(self):
        import ctypes
        self.on(windows=True)
        # (OpenProcess's handle, GetExitCodeProcess's answer and code, the last error; what alive says)
        for handle, got, code, error, says in ((None, 0, 0, 87, False), (None, 0, 0, 5, None), (64, 0, 0, 6, None),
                                               (64, 1, 259, 0, True), (64, 1, 1, 0, False)):
            k32 = mock.MagicMock()
            k32.OpenProcess.return_value = handle

            def exit_code(h, ref, got=got, code=code):
                ref._obj.value = code
                return got

            k32.GetExitCodeProcess.side_effect = exit_code
            with self.subTest(handle=handle, got=got, code=code, error=error), \
                    mock.patch.object(ctypes, "WinDLL", return_value=k32, create=True), \
                    mock.patch.object(ctypes, "get_last_error", return_value=error, create=True):
                if says is None:
                    with self.assertRaises(Unanswered):
                        alive(7)
                else:
                    self.assertIs(alive(7), says)
                self.assertEqual(k32.CloseHandle.call_count, 1 if handle else 0, "the handle is closed")

    @unittest.skipUnless(WINDOWS, "asks the real kernel32")
    def test_a3_windows_a_real_process_is_alive_until_it_ends(self):
        p = self.sleeper()
        self.assertTrue(alive(p.pid))
        p.kill()
        p.wait()
        self.assertFalse(alive(p.pid))


if __name__ == "__main__":
    unittest.main(verbosity=2)
