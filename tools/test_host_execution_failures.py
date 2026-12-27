#!/usr/bin/env python3
"""host_execution failure paths, by injection (GPT review of #159).

Each case runs tools/host_execution.py in a child Python process with one internal step made to fail, and checks what
the run reports and what is left running. Written red first against 2affcda/f4d2dc2:

  F1. Linux: one live escaped descendant is hidden from the /proc scan. A single empty scan is not proof the tree is
      gone, so the cleanup must not be reported "verified" (2affcda reported it verified).
  F2. Windows: resuming the suspended command fails and TerminateJobObject fails too. The run must still return within a
      bounded time, with the command terminated and never run (2affcda waited without a limit on the suspended process).
  F3. Windows: resuming fails (TerminateJobObject works): the command is not run and is terminated.
  F4. Windows: AssignProcessToJobObject fails: the command is not run, is terminated, and the run returns in bounded time.
  F5. Linux: a supervisor that already has a child of its own. Before ADR-0005 the supervisor ran the cleanup check and
      could only report "not verified"; since then the keeper, whose only children are the command's tree, runs it, so
      the cleanup is verified, and the supervisor's other child is neither killed nor reaped.

Added with ADR-0005 (the keeper, and the Job Object's kill-on-close limit). F1's fault is now injected into the keeper,
the process that runs the scan:

  F6. POSIX, at the watchdog: a keeper that starts the command, then ends without saying whether it started. The
      command may have run, so the watchdog stops the task as "outcome unknown" (exit 2), not "nothing ran" (exit 3,
      which let the next invocation run it again: the review of the first ADR-0005 version), and a second invocation
      does not start it again. The keeper's process group, the command's tree with it here, is killed.
  F7. Windows: the Job Object cannot be given its kill-on-close limit: the command is not run (it is never created).
  F8. POSIX: a keeper that fails before it reports: what it wrote to stderr is in the "outcome unknown" reason, which
      was empty before (second review of ADR-0005).
  F9. POSIX: the keeper's file is missing (an incomplete copy of tools/): exit 3, nothing ran, nothing recorded, not a
      task stopped for good as "outcome unknown" (second review of ADR-0005).

Added after GPT's review of #164:

  F10. POSIX, at the watchdog: an OSError after the command started (here from reading the keeper's report) stops the
       task as "outcome unknown" (exit 2), kills the command, and a second invocation does not start it again. Before,
       the watchdog took any OSError for "nothing ran": exit 3, the in-flight mark cleared, and the task free to run.
  F11. POSIX: a keeper that reports late (after the deadline) and then never answers: the run still returns within
       six grace periods of the deadline, and reports the cleanup failed. On Linux the kill goes through the pidfd the
       keeper sent with the pid, as the real keeper does: from 6.9 SIGKILL is sent to the command's group, and the
       detail says that every member's death was not checked (GPT's fourth review); on an older kernel
       the command alone, and its grandchild still runs and the detail says so (the kernel probed, pidfd_kill_reach).
       On macOS there is no pidfd, so nothing is sent: the command and its grandchild still run when the run returns,
       and the detail says so (GPT's second and third reviews of #175).
  F12. Windows: the kill-on-close limit cannot be cleared after a normal exit: the result says so in its note, and the
       detached child the job then ends is indeed gone; through the watchdog, the note is printed (third review).
  F13. Before anything runs, every failure is LaunchError (or FileNotFoundError), never another OSError (third review):
       POSIX, the keeper's control pipe cannot be made (the report socketpair made before it is closed, no descriptor
       leaks); Windows, the suspended command cannot be created (PermissionError).

Added with the follow-up of 2026-12-27:

  F14. Linux: a sandbox answers signal 0 through another process's pidfd with EPERM, whether that process is there or
       not (its probe on the caller's own pidfd passes). EPERM was taken for "unreaped", so a reaped parent whose pid
       another process had taken vouched for that process's child, which was signalled. The kernel's record of the
       pidfd decides now; where it cannot be read, only the keeper's own children are signalled, by pid.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
sys.path.insert(0, str(TOOLS))
from test_watchdog_containment import TREE, alive, gone_within, kill_quietly, pidfd_kill_reach, subreaper_needed  # noqa: E402

# runs in a child process: host_execution with the injection the case names, then prints the result as JSON
HARNESS = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import host_execution as he
case, d, tree = sys.argv[2], sys.argv[3], sys.argv[4]
started = time.monotonic()
cmd = [sys.executable, tree, d, "setsid" if case in ("hidden", "busy") else "detach" if case.startswith("clear-fails") else "plain"]
pid_seen = []
if case == "hidden":  # the keeper runs the scan: a keeper whose /proc scan cannot see the grandchild
    fake = os.path.join(d, "hidden_keeper.py")
    with open(fake, "w") as f:
        f.write("import os, sys\n"
                f"sys.path.insert(0, {sys.argv[1]!r})\n"
                "import host_execution as he\n"
                "real = he._proc_table\n"
                "def table():\n"
                "    t = real()\n"
                f"    p = os.path.join({d!r}, 'grandchild.pid')\n"
                "    hide = int(open(p).read()) if os.path.exists(p) else None\n"
                "    return {k: v for k, v in t.items() if k != hide}\n"
                "he._proc_table = table\n"
                "import host_keeper\n"
                "sys.exit(host_keeper.main(sys.argv[1:]))\n")
    he.KEEPER = fake
if case == "busy":
    import subprocess
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
if case == "broken-keeper":  # a keeper that fails before it reports, saying why on stderr
    fake = os.path.join(d, "broken_keeper.py")
    with open(fake, "w") as f:
        f.write("import sys\nprint('keeper broke: no such module frobnicate', file=sys.stderr)\nsys.exit(1)\n")
    he.KEEPER = fake
if case == "missing-keeper":
    he.KEEPER = os.path.join(d, "no_such_keeper.py")
if case == "late-keeper":  # starts the command in its own session, reports half a grace period after the deadline, then
    fake = os.path.join(d, "late_keeper.py")  # ignores SIGTERM and never reads its control pipe
    with open(fake, "w") as f:
        f.write("import json, os, signal, socket, subprocess, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "p = subprocess.Popen(sys.argv[5:], start_new_session=True)\n"
                "fds = [os.pidfd_open(p.pid)] if hasattr(os, 'pidfd_open') else []\n"  # sent with the pid, as the real keeper
                "time.sleep(3.5)\n"
                "line = (json.dumps({'pid': p.pid, 'fds': len(fds)}) + '\\n').encode()\n"  # as he._Reports reads it
                "socket.send_fds(socket.socket(fileno=int(sys.argv[1])), [line], fds) if fds else os.write(int(sys.argv[1]), line)\n"
                "while True:\n"
                "    time.sleep(1)\n")
    he.KEEPER = fake
if case == "no-pipes":  # the control pipe, made after the report socketpair, fails (EMFILE)
    real_pipe, pipes = os.pipe, []
    def pipe():
        pipes.append(1)
        if len(pipes) == 1:
            raise OSError(24, "Too many open files (injected)")
        return real_pipe()
    he.os.pipe = pipe
if case in ("resume", "resume-terminate", "assign", "kill-on-close", "clear-fails", "clear-fails-watchdog", "create-fails"):
    real_win32 = he._win32
    real_popen = he.subprocess.Popen
    class Popen(real_popen):
        def __init__(self, *a, **k):
            if case == "create-fails":
                raise PermissionError(13, "Access is denied (injected)")
            super().__init__(*a, **k)
            pid_seen.append(self.pid)
    he.subprocess.Popen = Popen
    class K:
        def __init__(self, k):
            self._k = k
        def __getattr__(self, name):
            return getattr(self._k, name)
        def TerminateJobObject(self, *a):
            return 0 if case == "resume-terminate" else self._k.TerminateJobObject(*a)
        def AssignProcessToJobObject(self, *a):
            return 0 if case == "assign" else self._k.AssignProcessToJobObject(*a)
        def SetInformationJobObject(self, *a):
            set_calls.append(1)
            if case == "kill-on-close" or (case.startswith("clear-fails") and len(set_calls) > 1):  # setting works,
                return 0                                                                    # clearing it does not
            return self._k.SetInformationJobObject(*a)
    set_calls = []
    def win32():
        c, k, t, a = real_win32()
        return c, K(k), t, a
    he._win32 = win32
    if case in ("resume", "resume-terminate"):
        he._resume_threads = lambda pid: 0
out = {"case": case}
fds_before = len(os.listdir("/dev/fd")) if os.path.isdir("/dev/fd") else None
try:
    if case == "clear-fails-watchdog":  # the same injection, through the watchdog: the note must be printed
        import contextlib, io
        import host_watchdog as wd
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf), contextlib.redirect_stdout(io.StringIO()):
            code = wd.main(["--task-id", "note", "--state", os.path.join(d, "state.json"), "--timeout", "60", "--", *cmd])
        out.update(watchdog_exit=code, watchdog_stderr=buf.getvalue())
    else:
        r = he.run(cmd, 3.0, grace_s=1.0)
        out.update(cleanup=r.cleanup, detail=r.cleanup_detail, timed_out=r.timed_out, note=r.note)
except (OSError, he.OutcomeUnknown) as e:
    out.update(error=type(e).__name__, message=str(e))
out["fds_leaked"] = None if fds_before is None else len(os.listdir("/dev/fd")) - fds_before
out["seconds"] = time.monotonic() - started
out["pids"] = pid_seen
if case == "busy":
    out["other_alive"] = other.poll() is None
    other.kill()
    out["other_status"] = other.wait(timeout=10)
print(json.dumps(out))
'''

# runs in a child process: host_watchdog twice on one task; the first run's third read of the keeper's report (after
# its first line and the command's pid) raises an OSError once the command has written its pid (an I/O error after the
# launch)
POSTLAUNCH = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import host_execution as he
import host_watchdog as wd
d = sys.argv[2]
real = he._Reports.next
calls = {"n": 0}
def next_(self, until):
    calls["n"] += 1
    if calls["n"] == 3:
        for _ in range(500):
            if os.path.exists(os.path.join(d, "cmd.pid")):
                break
            time.sleep(0.02)
        raise OSError(5, "Input/output error (injected)")
    return real(self, until)
he._Reports.next = next_
code = ("import os, sys, time; d = sys.argv[1]; open(os.path.join(d, 'launches'), 'a').write('x'); "
        "open(os.path.join(d, 'cmd.pid.tmp'), 'w').write(str(os.getpid())); os.replace(os.path.join(d, 'cmd.pid.tmp'), os.path.join(d, 'cmd.pid')); "
        "time.sleep(60)")
argv = ["--task-id", "post", "--state", os.path.join(d, "state.json"), "--timeout", "30",
        "--escalation-out", os.path.join(d, "esc.json"), "--", sys.executable, "-c", code, d]
first = wd.main(argv)
calls["n"] = 99  # no more injection: a second invocation that launched would run normally
second = wd.main(argv)
print(json.dumps({"first": first, "second": second}))
'''

# runs in a child process: host_watchdog twice on one task, with a keeper that starts the command tree (in its own
# process group), counts its own launches, waits for the grandchild, and exits without a report
SILENT = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
import host_execution as he
import host_watchdog as wd
d, tree = sys.argv[2], sys.argv[3]
fake = os.path.join(d, "silent_keeper.py")
with open(fake, "w") as f:
    f.write("import os, subprocess, sys, time\n"
            f"open({os.path.join(d, 'launches')!r}, 'a').write('x')\n"
            "subprocess.Popen(sys.argv[5:])\n"
            f"while not os.path.exists({os.path.join(d, 'grandchild.pid')!r}):\n"
            "    time.sleep(0.02)\n")
he.KEEPER = fake
argv = ["--task-id", "silent", "--state", os.path.join(d, "state.json"), "--timeout", "30",
        "--escalation-out", os.path.join(d, "esc.json"), "--", sys.executable, tree, d, "plain"]
first = wd.main(argv)
second = wd.main(argv)
print(json.dumps({"first": first, "second": second}))
'''


class Failures(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="he-fail-"))
        (self.dir / "tree.py").write_text(TREE, encoding="utf-8")
        (self.dir / "harness.py").write_text(HARNESS, encoding="utf-8")
        self.pids: list[int] = []

    def tearDown(self):
        for pid in self.pids:
            kill_quietly(pid)
        shutil.rmtree(self.dir, ignore_errors=True)

    def harness(self, case: str, wait: float = 60.0) -> dict | None:
        """The harness's JSON result, or None when it did not return within `wait` seconds (it is then killed)."""
        out_path = self.dir / f"{case}.out"
        with open(out_path, "wb") as out:
            p = subprocess.Popen([sys.executable, str(self.dir / "harness.py"), str(TOOLS), case, str(self.dir), str(self.dir / "tree.py")],
                                 stdout=out, stderr=subprocess.STDOUT)
            try:
                p.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=30)
                return None
        text = out_path.read_text(encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, text)
        return json.loads(text.strip().splitlines()[-1])

    def grandchild(self) -> int | None:
        path = self.dir / "grandchild.pid"
        if not path.exists():
            return None
        pid = int(path.read_text())
        self.pids.append(pid)
        return pid

    @unittest.skipUnless(LINUX, "the /proc sweep and the subreaper are Linux")
    def test_f1_a_descendant_the_scan_misses_is_never_reported_verified(self):
        subreaper_needed()
        r = self.harness("hidden")
        self.assertIsNotNone(r, "the run did not return")
        pid = self.grandchild()
        self.assertIsNotNone(pid, "the escaped grandchild never started")
        self.assertTrue(r.get("timed_out"), r)
        self.assertNotEqual(r["cleanup"], "verified", f"an empty scan was taken for proof while {pid} lives: {r}")
        self.assertEqual(r["cleanup"], "failed", r)
        self.assertTrue(alive(pid), "the hidden process is still alive, so 'failed' is the true report")

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_f5_a_supervisor_with_another_child_still_verifies_and_leaves_that_child_alone(self):
        subreaper_needed()
        r = self.harness("busy")
        self.assertIsNotNone(r, "the run did not return")
        pid = self.grandchild()
        self.assertEqual(r["cleanup"], "verified", r)
        self.assertFalse(alive(pid), "the escaped grandchild survived a verified cleanup")
        self.assertTrue(r["other_alive"], "the supervisor's other child was killed")
        self.assertEqual(r["other_status"], -9, "the other child's exit status was taken from its own Popen")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f2_resume_and_job_termination_both_fail_and_the_run_still_returns(self):
        r = self.harness("resume-terminate", wait=60)
        self.assertIsNotNone(r, "the run waited without a limit on the suspended command")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertLess(r["seconds"], 30, r)
        self.assertEqual(len(r["pids"]), 1, r)
        self.assertFalse(alive(r["pids"][0]), "the suspended command was left behind")
        self.assertIsNone(self.grandchild(), "the command ran")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f3_resume_fails_and_the_command_is_terminated_unrun(self):
        r = self.harness("resume", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertFalse(alive(r["pids"][0]), r)
        self.assertIsNone(self.grandchild(), "the command ran")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f4_job_assignment_fails_and_the_command_is_terminated_unrun(self):
        r = self.harness("assign", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertLess(r["seconds"], 30, r)
        self.assertFalse(alive(r["pids"][0]), r)
        self.assertIsNone(self.grandchild(), "the command ran")

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_f6_a_keeper_that_never_reports_stops_the_task_as_outcome_unknown(self):
        (self.dir / "silent.py").write_text(SILENT, encoding="utf-8")
        done = subprocess.run([sys.executable, str(self.dir / "silent.py"), str(TOOLS), str(self.dir), str(self.dir / "tree.py")],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        r = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual((r["first"], r["second"]), (2, 2), done.stderr)
        self.assertEqual((self.dir / "launches").read_text(), "x", "the task was started again")
        state = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        self.assertIn("outcome unknown", state["terminal_reason"])
        self.assertNotIn("in_flight", state)
        self.assertEqual(state["history"], [], "an attempt with no known outcome was recorded as one")
        grand = self.grandchild()
        self.assertIsNotNone(grand, "the fake keeper's command never started")
        child = int((self.dir / "child.pid").read_text())
        self.pids.append(child)
        self.assertFalse(alive(child), "the command of a silent keeper was left running")
        self.assertFalse(alive(grand), "the grandchild of a silent keeper was left running")

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_f8_a_keeper_that_fails_says_why_in_the_reason(self):
        r = self.harness("broken-keeper", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "OutcomeUnknown", r)
        self.assertIn("keeper broke: no such module frobnicate", r["message"])
        self.assertIsNone(self.grandchild(), "the command ran")

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_f9_a_missing_keeper_is_a_launch_error_and_nothing_runs(self):
        r = self.harness("missing-keeper", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertIn("missing or unreadable", r["message"])
        self.assertIsNone(self.grandchild(), "the command ran")

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_f10_an_oserror_after_the_launch_is_outcome_unknown_not_nothing_ran(self):
        (self.dir / "post.py").write_text(POSTLAUNCH, encoding="utf-8")
        done = subprocess.run([sys.executable, str(self.dir / "post.py"), str(TOOLS), str(self.dir)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        r = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual((r["first"], r["second"]), (2, 2), done.stderr)
        self.assertEqual((self.dir / "launches").read_text(), "x", "the command was started again")
        pid = int((self.dir / "cmd.pid").read_text())
        self.pids.append(pid)
        self.assertTrue(gone_within(pid, 10), "the command outlived an error after its launch")
        state = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        self.assertIn("outcome unknown", state["terminal_reason"])
        self.assertIn("OSError", state["terminal_reason"])
        self.assertIn("; the keeper: ", state["terminal_reason"])  # what was done to the keeper's own group
        self.assertEqual(state["history"], [])
        self.assertNotIn("in_flight", state)

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_f11_a_late_silent_keeper_still_returns_within_six_grace_periods(self):
        r = self.harness("late-keeper", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertTrue(r.get("timed_out"), r)
        self.assertEqual(r["cleanup"], "failed", r)
        self.assertIn("did not report its cleanup", r["detail"])
        self.assertLessEqual(r["seconds"], 3.0 + 6 * 1.0 + 0.5, r)  # the harness: a 3 s deadline, 1 s grace periods
        child, grand = int((self.dir / "child.pid").read_text()), self.grandchild()
        self.pids.append(child)
        if not LINUX:  # macOS: no pidfd shows that the group id is still the command's, so nothing is sent
            self.assertIn("nothing was signalled", r["detail"])
            self.assertTrue(alive(child) and alive(grand), "on macOS the supervisor signalled the command's group")
            return
        reach = pidfd_kill_reach()
        if reach == "none":  # Linux without pidfds: nothing holds the command's id, so nothing is sent
            self.assertIn("nothing was signalled", r["detail"])
            return
        self.assertTrue(gone_within(child, 10), "the command outlived the run")
        if reach == "group":  # Linux 6.9 or later: the command's group, through its pidfd
            self.assertIn("SIGKILL was sent to the command's process group", r["detail"])
            self.assertIn("that every member died was not checked", r["detail"])
            self.assertTrue(gone_within(grand, 10), "the command's group outlived the run")
        else:  # an older kernel: the command alone, never its group id; the grandchild in its group is left, and named
            self.assertIn("SIGKILL was sent to the command itself", r["detail"])
            time.sleep(0.5)
            self.assertTrue(alive(grand), "before Linux 6.9 the supervisor reached the command's group")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f12_a_kill_on_close_limit_that_cannot_be_cleared_is_noted(self):
        r = self.harness("clear-fails", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertFalse(r.get("timed_out"), r)
        self.assertIn("could not be cleared", r.get("note", ""), r)
        grand = self.grandchild()
        self.assertIsNotNone(grand, "the detached child never started")
        self.assertTrue(gone_within(grand, 10), "the note says the job ended the detached child, but it lives")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f12_through_the_watchdog_the_note_is_printed(self):
        r = self.harness("clear-fails-watchdog", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("watchdog_exit"), 0, r)
        self.assertIn("host_watchdog: note", r["watchdog_stderr"])
        self.assertIn("could not be cleared", r["watchdog_stderr"])

    @unittest.skipIf(WINDOWS, "the keeper's pipes are POSIX")
    def test_f13_a_pipe_that_cannot_be_made_is_a_launch_error(self):
        r = self.harness("no-pipes", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertIn("cannot create the keeper's pipes", r["message"])
        self.assertEqual(r["fds_leaked"], 0, "the report socketpair's descriptors were left open")
        self.assertIsNone(self.grandchild(), "the command ran")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f13_a_command_that_cannot_be_created_is_a_launch_error(self):
        r = self.harness("create-fails", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertIn("cannot create the command", r["message"])
        self.assertEqual(r["pids"], [], "the command was created")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f7_a_job_without_kill_on_close_is_refused_and_nothing_runs(self):
        r = self.harness("kill-on-close", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertIn("kill its processes", r["message"])
        self.assertEqual(r["pids"], [], "the command was created")
        self.assertIsNone(self.grandchild(), "the command ran")

    PIDFD_CASE = r'''
import json, os, signal, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import host_execution as he
case, real, me = sys.argv[2], signal.pidfd_send_signal, os.getpid()
own = lambda fd: f"Pid:\t{me}\n" in open(f"/proc/self/fdinfo/{fd}").read()
def refused(fd, sig, *args):  # as a selective seccomp filter: signal 0 to any process but this one, there or not
    if (sig == 0 or stays) and not own(fd):
        raise PermissionError(1, "Operation not permitted (a stand-in)")
    return real(fd, sig, *args)
stays = case == "unproven-below"  # there every signal: the command is shown to be the keeper's, and stays
signal.pidfd_send_signal = refused
sleeper = lambda: he._Child(["sleep", "60"], start_new_session=True)
out = {}
if case == "answers":  # what _unreaped says of a running process, a zombie and a reaped one
    p = sleeper()
    fd = os.pidfd_open(p.pid)
    out["running"], out["held"] = he._unreaped(fd), he._owns_unreaped(p, None, fd)
    p.kill()
    os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT)
    out["zombie"] = he._unreaped(fd)
    shows = getattr(he, "_pidfd_shows_unreaped", None)
    he._pidfd_shows_unreaped = lambda fd: None
    out["unknown_held"], out["still_held"] = he._owns_unreaped(p, None, fd), p.held
    he._pidfd_shows_unreaped = shows
    p.wait()
    out["reaped"] = he._unreaped(fd)
elif case == "reused":  # PID was a child of this process, is reaped, and names a stranger's process now, with a child
    gone = sleeper()
    gone_fd = os.pidfd_open(gone.pid)
    gone.kill()
    gone.wait()
    stranger = subprocess.Popen(["sh", "-c", "sleep 60 & echo $!; wait"], stdout=subprocess.PIPE, text=True)
    child = int(stranger.stdout.readline())
    open_, stat_ = os.pidfd_open, he._proc_stat
    os.pidfd_open = lambda pid: os.dup(gone_fd) if pid == stranger.pid else open_(pid)
    he._proc_stat = lambda pid: ("S", me, me) if pid == stranger.pid else stat_(pid)
    he._signal_shown(signal.SIGKILL, {me: [stranger.pid], stranger.pid: [child]}, me)
    time.sleep(0.5)
    out["child_alive"] = (stat_(child) or "Z")[0] != "Z"
    if out["child_alive"]:
        os.kill(child, signal.SIGKILL)
    stranger.kill()
    stranger.wait()
elif case.startswith("unproven"):  # nothing shows whether a process is reaped: the record is unreadable too
    if not he._become_subreaper():
        out["unusable"] = he._why_no_subreaper()
    else:
        he._pidfd_shows_unreaped = lambda fd: None
        p = he._Child(["sh", "-c", "sleep 60 & echo $!; wait"], stdout=subprocess.PIPE, start_new_session=True)
        out["pid"], out["below"] = p.pid, int(p.stdout.readline())
        kill, out["killed"] = os.kill, []
        if stays:
            he._pidfd_shows_unreaped = lambda fd: True if f"Pid:\t{p.pid}\n" in open(f"/proc/self/fdinfo/{fd}").read() else None
        def recorded(pid, sig):  # "unproven-kept": the kernel refuses the signal, so the command stays
            out["killed"].append(pid)
            if case == "unproven-kept":
                raise PermissionError(1, "Operation not permitted (a stand-in)")
            kill(pid, sig)
        os.kill = recorded
        out["cleanup"], out["detail"] = he._terminate_posix(p, 1.0)
        os.kill = kill
        out["alive"] = [pid for pid in (p.pid, out["below"]) if (he._proc_stat(pid) or "Z")[0] != "Z"]
        for pid in out["alive"]:
            os.kill(pid, signal.SIGKILL)
        p.wait()
print(json.dumps(out))
'''

    def pidfd_case(self, name: str) -> dict:
        r = subprocess.run([sys.executable, "-c", self.PIDFD_CASE, str(TOOLS), name], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def need_pidfd_record(self) -> None:
        """F14 needs pidfds, and the kernel's record of them as _pidfd_shows_unreaped reads it (Linux 5.5)."""
        import host_execution
        if not host_execution._pidfds():
            self.skipTest("pidfds cannot be used here")
        fd = os.pidfd_open(os.getpid())
        try:
            if "NSpid:" not in Path(f"/proc/self/fdinfo/{fd}").read_text():
                self.skipTest("this kernel's /proc/self/fdinfo shows no NSpid for a pidfd")
        finally:
            os.close(fd)

    @unittest.skipUnless(LINUX, "pidfds are Linux")
    def test_f14_a_refused_signal_0_is_no_proof_that_a_process_is_unreaped(self):
        self.need_pidfd_record()
        r = self.pidfd_case("answers")
        self.assertEqual((r["running"], r["zombie"], r["reaped"]), (True, True, False), r)
        self.assertEqual((r["held"], r["unknown_held"], r["still_held"]), (True, False, True), r)

    @unittest.skipUnless(LINUX, "pidfds are Linux")
    def test_f14_a_reaped_parent_vouches_for_no_child_of_the_process_that_took_its_pid(self):
        self.need_pidfd_record()
        self.assertTrue(self.pidfd_case("reused")["child_alive"], "another task's process was signalled")

    def unproven(self, case: str) -> dict:
        self.need_pidfd_record()
        subreaper_needed()
        r = self.pidfd_case(case)
        self.assertNotIn("unusable", r)
        return r

    @unittest.skipUnless(LINUX, "pidfds are Linux")
    def test_f14_without_any_proof_the_keepers_own_children_are_still_ended(self):
        r = self.unproven("unproven")
        self.assertEqual((r["cleanup"], r["alive"]), ("verified", []), r)
        self.assertEqual(r["killed"][0], r["pid"], r)  # the process below it only once it was the keeper's child

    @unittest.skipUnless(LINUX, "pidfds are Linux")
    def test_f14_only_the_keepers_own_children_are_signalled_without_proof(self):
        r = self.unproven("unproven-kept")
        self.assertEqual((r["cleanup"], r["alive"]), ("failed", [r["pid"], r["below"]]), r)
        self.assertEqual(set(r["killed"]), {r["pid"]}, r)
        r = self.unproven("unproven-below")
        self.assertEqual((r["cleanup"], r["alive"], r["killed"]), ("failed", [r["pid"], r["below"]], []), r)
        self.assertIn(f"nothing was signalled to {r['below']} or below", r["detail"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
