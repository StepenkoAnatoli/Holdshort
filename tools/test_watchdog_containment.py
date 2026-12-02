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

Resource limits (--limit, ADR-0007), each on the platforms that claim it:

  L1. POSIX process_cpu_seconds: a busy command is ended by SIGXCPU long before its deadline, and the limit is reported
      exceeded on that evidence; the attempt is a failed one (exit 1)
  L2. POSIX process_open_files: the command gets EMFILE at the limit, a child it starts has the same limit, the keeper
      (Linux, read from /proc) does not, and the limit is not claimed exceeded: the supervisor cannot see EMFILE
  L3. Linux process_address_space_bytes: an allocation above it fails in the command (MemoryError)
  L4. a limit this platform cannot enforce, and a malformed --limit, exit 3 before anything starts (no state written)
  L5. Windows task_processes: the command cannot start more processes than the limit, and the Job Object's message
      makes it reported exceeded
  L6. Windows task_user_cpu_seconds: a busy command's job is ended at the limit, reported exceeded
  L7. Windows task_commit_charge_bytes: an allocation above it fails, reported exceeded
  L8. Windows process_user_cpu_seconds: a busy command is ended at the limit, reported exceeded
  L9. Windows: clearing kill-on-close after a normal exit keeps the other limits on the job (its limit flags read back)

Slower than test_host_watchdog.py (seconds, not milliseconds): each timeout case waits for a real deadline.
"""
from __future__ import annotations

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
TREE = r'''
import os, subprocess, sys, time
d, mode = sys.argv[1], sys.argv[2]
with open(os.path.join(d, "child.pid.tmp"), "w") as f:
    f.write(str(os.getpid()))
os.replace(os.path.join(d, "child.pid.tmp"), os.path.join(d, "child.pid"))
grand = r"""
import os, signal, sys, time
d, mode = sys.argv[1], sys.argv[2]
if mode == "ignore-term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode in ("setsid", "storm", "detach-setsid"):
    os.setsid()
if mode == "storm":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
tmp = os.path.join(d, "grandchild.pid.tmp")
with open(tmp, "w") as f:
    f.write(str(os.getpid()))
os.replace(tmp, os.path.join(d, "grandchild.pid"))
forks = 0
while True:
    if mode == "storm" and forks < 400:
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
if mode == "breakaway":  # Windows: ask to leave the supervisor's Job Object
    try:
        g = subprocess.Popen(argv, creationflags=0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        open(os.path.join(d, "breakaway-refused"), "w").close()
        g = subprocess.Popen(argv)
elif mode in ("detach", "detach-setsid"):  # a background child that lets go of the output pipes; the command exits
    g = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
else:
    g = subprocess.Popen(argv)
while not os.path.exists(os.path.join(d, "grandchild.pid")):
    time.sleep(0.02)
print("tree ready", flush=True)
if mode in ("orphan", "detach", "detach-setsid"):
    sys.exit(0)
while True:
    time.sleep(0.2)
'''


def alive(pid: int) -> bool:
    """True while the process exists and is not a zombie."""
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
            return False
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    if LINUX:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        return stat[stat.rindex(")") + 2] != "Z"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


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


def limited(td: Path, task: str, code: str, *limits: str, timeout: float = 60):
    """The watchdog on `python -c code <td>/<task>.seen` with each NAME=VALUE in limits; (CompletedProcess, the line it
    printed). The command writes what it saw to that file (sys.argv[1]): the watchdog does not print its output."""
    state = td / f"{task}.json"
    argv = [a for item in limits for a in ("--limit", item)]
    r, _ = watchdog(state, task, timeout, [sys.executable, "-c", code, str(td / f"{task}.seen")], *argv)
    assert r is not None, "the watchdog did not return"
    lines = [x for x in r.stderr.splitlines() if x.startswith("host_watchdog: limits")]
    return r, lines[0] if len(lines) == 1 else ""


ALLOCATE = ("import sys\ntry:\n    b = bytearray(1 << 30)\n    said = 'allocated'\nexcept MemoryError:\n"
            "    said = 'MemoryError'\nopen(sys.argv[1], 'w').write(said)\n")


class Limits(unittest.TestCase):
    def setUp(self):
        self.td = Path(tempfile.mkdtemp(prefix="wd-limits-"))

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    @unittest.skipIf(WINDOWS, "RLIMIT_CPU is POSIX")
    def test_l1_process_cpu_seconds_ends_a_busy_command_by_sigxcpu(self):
        started = time.monotonic()
        r, line = limited(self.td, "cpu", "while True: pass", "process_cpu_seconds=1")
        self.assertLess(time.monotonic() - started, 30, "the CPU limit did not end the command before its deadline")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)  # a failed attempt: one repair granted
        self.assertIn("process_cpu_seconds=1 (RLIMIT_CPU): EXCEEDED, the command was ended by SIGXCPU", line, r.stderr)

    @unittest.skipIf(WINDOWS, "RLIMIT_NOFILE is POSIX")
    def test_l2_process_open_files_binds_the_command_and_its_child_and_not_the_keeper(self):
        code = ("import errno, json, os, resource, subprocess, sys\n"
                "keeper = None\n"
                "if os.path.exists('/proc/%d/limits' % os.getppid()):\n"
                "    keeper = [l for l in open('/proc/%d/limits' % os.getppid()) if l.startswith('Max open files')][0].split()[3]\n"
                "child = subprocess.run([sys.executable, '-c', 'import resource; print(resource.getrlimit(resource.RLIMIT_NOFILE)[0])'],"
                " capture_output=True, text=True).stdout.strip()\n"
                "held, err = [], None\n"
                "try:\n"
                "    for _ in range(200):\n"
                "        held.append(open(os.devnull))\n"
                "except OSError as e:\n"
                "    err = e.errno\n"
                "for f in held:\n    f.close()\n"
                "open(sys.argv[1], 'w').write(json.dumps({'own': resource.getrlimit(resource.RLIMIT_NOFILE)[0], 'child': child,"
                " 'keeper': keeper, 'emfile': err == errno.EMFILE}))\n")
        r, line = limited(self.td, "nofile", code, "process_open_files=32")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        seen = json.loads((self.td / "nofile.seen").read_text(encoding="utf-8"))
        self.assertEqual((seen["own"], seen["child"], seen["emfile"]), (32, "32", True), seen)
        if LINUX:
            self.assertNotEqual(seen["keeper"], "32", "the keeper was limited too")
        self.assertIn("process_open_files=32 (RLIMIT_NOFILE): not known to be exceeded", line, r.stderr)

    @unittest.skipUnless(LINUX, "RLIMIT_AS is applied on Linux only")
    def test_l3_process_address_space_bytes_makes_a_large_allocation_fail(self):
        r, line = limited(self.td, "as", ALLOCATE, "process_address_space_bytes=536870912")
        self.assertEqual((self.td / "as.seen").read_text(encoding="utf-8"), "MemoryError", r.stdout + r.stderr)
        self.assertIn("process_address_space_bytes=536870912 (RLIMIT_AS)", line, r.stderr)

    def test_l4_a_limit_this_platform_cannot_enforce_or_a_malformed_one_is_refused(self):
        refused = ["task_processes=4"] if not WINDOWS else ["process_open_files=64", "process_cpu_seconds=5"]
        if MACOS:
            refused.append("process_address_space_bytes=1073741824")
        refused += ["process_open_files=0", "process_open_files=abc", "no_such_limit=5", "noequals"]
        for item in refused:
            with self.subTest(item):
                state = self.td / "refused.json"
                r, _ = watchdog(state, "refused", 10, [sys.executable, "-c", "print('ran')"], "--limit", item)
                self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
                self.assertIn("FAIL-CLOSED", r.stderr)
                self.assertNotIn("ran", r.stdout)
                self.assertFalse(state.exists(), "nothing ran, so no state is written")

    def windows_case(self, task: str, code: str, limit: str, message: int):
        r, line = limited(self.td, task, code, limit)
        name = limit.split("=")[0]
        self.assertIn(f"{limit} (", line, r.stdout + r.stderr)
        self.assertIn(f"{name}=", line)
        self.assertIn(f"EXCEEDED, the Job Object posted its limit message ({message})", line, r.stdout + r.stderr)
        return r

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_l5_task_processes_refuses_more_processes(self):
        code = ("import subprocess, sys\nkids, said = [], 'none refused'\nfor i in range(3):\n    try:\n"
                "        kids.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)']))\n"
                "    except OSError:\n        said = 'refused at %d' % i\n        break\nfor k in kids:\n    k.kill()\n"
                "open(sys.argv[1], 'w').write(said)\n")
        r = self.windows_case("procs", code, "task_processes=2", 3)
        self.assertEqual((self.td / "procs.seen").read_text(encoding="utf-8"), "refused at 1", r.stdout + r.stderr)

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_l6_task_user_cpu_seconds_ends_a_busy_job(self):
        started = time.monotonic()
        r = self.windows_case("jobcpu", "while True: pass", "task_user_cpu_seconds=1", 1)
        self.assertLess(time.monotonic() - started, 40)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_l7_task_commit_charge_bytes_makes_a_large_allocation_fail(self):
        r = self.windows_case("commit", ALLOCATE, "task_commit_charge_bytes=268435456", 10)
        self.assertEqual((self.td / "commit.seen").read_text(encoding="utf-8"), "MemoryError", r.stdout + r.stderr)

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_l8_process_user_cpu_seconds_ends_a_busy_process(self):
        started = time.monotonic()
        r = self.windows_case("proccpu", "while True: pass", "process_user_cpu_seconds=1", 2)
        self.assertLess(time.monotonic() - started, 40)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_l9_clearing_kill_on_close_keeps_the_other_limits(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import ctypes
        import host_execution as he
        _, k32, _, _ = he._win32()
        job = k32.CreateJobObjectW(None, None)
        self.assertTrue(job)
        try:
            limits = {"task_processes": 3, "task_commit_charge_bytes": 1 << 28, "task_user_cpu_seconds": 60}
            self.assertTrue(he._kill_on_close(job, True, limits))
            self.assertTrue(he._kill_on_close(job, False, limits, preserve_job_time=True))
            info = he._extended_limit_info()()
            self.assertTrue(k32.QueryInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info), None))
            flags = info.BasicLimitInformation.LimitFlags
            self.assertFalse(flags & 0x2000, "kill-on-close was not cleared")
            self.assertEqual(flags & (0x8 | 0x200 | 0x4), 0x8 | 0x200 | 0x4, hex(flags))
            self.assertEqual((info.BasicLimitInformation.ActiveProcessLimit, info.JobMemoryLimit), (3, 1 << 28))
            self.assertEqual(info.BasicLimitInformation.PerJobUserTimeLimit, 60 * 10_000_000)
        finally:
            k32.CloseHandle(job)


if __name__ == "__main__":
    unittest.main(verbosity=2)
