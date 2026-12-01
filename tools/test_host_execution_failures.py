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
  F5. Linux: a command started while the supervisor already has a child of its own cannot be verified by "this process
      has no children", so the cleanup is "not verified", and the other child is neither killed nor reaped.

Added with ADR-0005 (the keeper and the Job Object's kill-on-close limit):

  F6. POSIX: the keeper starts the command and its grandchild, then ends without saying whether the command started.
      The run refuses (LaunchError) and kills the keeper's whole process group: neither the command nor its grandchild
      is left running.
  F7. Windows: the Job Object cannot be given its kill-on-close limit: the command is not run (it is never created).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
sys.path.insert(0, str(TOOLS))
from test_watchdog_containment import TREE, alive, kill_quietly  # noqa: E402

# runs in a child process: host_execution with the injection the case names, then prints the result as JSON
HARNESS = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import host_execution as he
case, d, tree = sys.argv[2], sys.argv[3], sys.argv[4]
started = time.monotonic()
cmd = [sys.executable, tree, d, "setsid" if case in ("hidden", "busy") else "plain"]
pid_seen = []
if case == "hidden":
    real = he._proc_table
    def table():
        t = real()
        p = os.path.join(d, "grandchild.pid")
        hide = int(open(p).read()) if os.path.exists(p) else None
        return {k: v for k, v in t.items() if k != hide}
    he._proc_table = table
if case == "busy":
    import subprocess
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
if case == "silent-keeper":  # a keeper that starts the tree, waits for the grandchild, and exits without a report
    fake = os.path.join(d, "silent_keeper.py")
    with open(fake, "w") as f:
        f.write("import os, subprocess, sys, time\n"
                "subprocess.Popen(sys.argv[4:])\n"
                "while not os.path.exists(os.path.join(sys.argv[6], 'grandchild.pid')):\n"
                "    time.sleep(0.02)\n")
    he.KEEPER = fake
if case in ("resume", "resume-terminate", "assign", "kill-on-close"):
    real_win32 = he._win32
    real_popen = he.subprocess.Popen
    class Popen(real_popen):
        def __init__(self, *a, **k):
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
            return 0 if case == "kill-on-close" else self._k.SetInformationJobObject(*a)
    def win32():
        c, k, t, a = real_win32()
        return c, K(k), t, a
    he._win32 = win32
    if case in ("resume", "resume-terminate"):
        he._resume_threads = lambda pid: 0
out = {"case": case}
try:
    r = he.run(cmd, 3.0, grace_s=1.0)
    out.update(cleanup=r.cleanup, detail=r.cleanup_detail, timed_out=r.timed_out)
except OSError as e:
    out.update(error=type(e).__name__, message=str(e))
out["seconds"] = time.monotonic() - started
out["pids"] = pid_seen
if case == "busy":
    out["other_alive"] = other.poll() is None
    other.kill()
    out["other_status"] = other.wait(timeout=10)
print(json.dumps(out))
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
        r = self.harness("hidden")
        self.assertIsNotNone(r, "the run did not return")
        pid = self.grandchild()
        self.assertIsNotNone(pid, "the escaped grandchild never started")
        self.assertTrue(r.get("timed_out"), r)
        self.assertNotEqual(r["cleanup"], "verified", f"an empty scan was taken for proof while {pid} lives: {r}")
        self.assertEqual(r["cleanup"], "failed", r)
        self.assertTrue(alive(pid), "the hidden process is still alive, so 'failed' is the true report")

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_f5_a_supervisor_with_another_child_reports_not_verified_and_leaves_that_child_alone(self):
        r = self.harness("busy")
        self.assertIsNotNone(r, "the run did not return")
        self.grandchild()
        self.assertEqual(r["cleanup"], "not-verified", r)
        self.assertIn("other children", r["detail"])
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
    def test_f6_a_keeper_that_never_reports_has_its_whole_group_killed(self):
        r = self.harness("silent-keeper", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertIn("ended without reporting", r["message"])
        self.assertLess(r["seconds"], 30, r)
        grand = self.grandchild()
        self.assertIsNotNone(grand, "the fake keeper's command never started")
        child = int((self.dir / "child.pid").read_text())
        self.pids.append(child)
        self.assertFalse(alive(child), "the command of a silent keeper was left running")
        self.assertFalse(alive(grand), "the grandchild of a silent keeper was left running")

    @unittest.skipUnless(WINDOWS, "Job Objects are Windows")
    def test_f7_a_job_without_kill_on_close_is_refused_and_nothing_runs(self):
        r = self.harness("kill-on-close", wait=60)
        self.assertIsNotNone(r, "the run did not return")
        self.assertEqual(r.get("error"), "LaunchError", r)
        self.assertIn("kill its processes", r["message"])
        self.assertEqual(r["pids"], [], "the command was created")
        self.assertIsNone(self.grandchild(), "the command ran")


if __name__ == "__main__":
    unittest.main(verbosity=2)
