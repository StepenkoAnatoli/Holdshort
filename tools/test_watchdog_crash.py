#!/usr/bin/env python3
"""host_watchdog when the supervisor itself dies, or two supervisors meet on one task (ADR-0005).

Each case drives the watchdog CLI as a host does and checks what is left running and what the next invocation does.
C1 to C5 were written red first against 5e38295 (main at b571add with #162's usage-error fix), where a killed watchdog
left its whole command tree running and wrote nothing, so the next invocation launched the task again:

  C1. the watchdog is killed hard (SIGKILL; TerminateProcess on Windows) mid-run: the command and its grandchild are
      dead within 10 s
  C2. Linux: the same when the grandchild has left the process group (setsid)
  C3. after such a crash, the next invocation for the task does not launch: exit 2, a terminal "supervisor interrupted"
      reason and a blocked package, because the interrupted attempt's outcome is unknown
  C4. while one supervisor runs a task, a second invocation on its state refuses with exit 3, launches nothing, and
      leaves the first to finish and record its attempt
  C5. a command that exits normally still leaves a detached background child running, as before (no new killing)

Added after the review of the first ADR-0005 version, each failing on that version:

  C6. the keeper between the supervisor and the command is invisible: the command's exit status, its death by a
      signal (SIGKILL too, which that version reported as 137), and its stdout and stderr come back as the command
      produced them; and on POSIX the command still leads its own process group, so a command that ignores SIGINT or
      SIGHUP and sends it to its own group goes on and exits 0 (that version's keeper, in the command's group, died of
      it or killed the tree)
  C7. the watchdog is killed after the command exited while a descendant still holds the output pipes (the run is not
      over until they close): the descendant is dead within 10 s (that version's keeper had already exited)

Added after the second review:

  C1b. POSIX: the same as C1 when the watchdog gets SIGTERM (a host's own timeout, a cancelled job) or SIGINT (Ctrl-C),
       and the task then stops as interrupted
  C6 also checks the environment: with PYTHONCOERCECLOCALE=0 under the C locale, the command sees LC_CTYPE as it would
     if started directly (the keeper's own start set it to C.UTF-8)
  C8. POSIX: the keeper is killed while the command runs: the watchdog stops the task as "outcome unknown" (exit 2); on
      Linux the command and its grandchild are dead within 10 s (on macOS nothing is signalled, see below)

Added with --cleanup-on-exit (ADR-0006, decision C of 2026-12-02; C5 above is the default and does not change):

  C9.  a command that exits normally leaving a background child in its group: with the flag the child is dead within
       10 s and the watchdog says so, verified on Linux and Windows; on macOS the group is killed and the cleanup is
       reported not verified
  C10. POSIX: the background child left the group (setsid) first. Linux finds it through the subreaper and kills it,
       verified; macOS cannot see it, and must say "not verified", never "verified" or "nothing was left"
  C11. a command that leaves nothing: "nothing was left running, verified" on Linux and Windows, "not verified" on
       macOS; and the exit code is the command's outcome either way

Added after GPT's review of #175 (a process group id may be reused once its leader is reaped and its group is empty;
written red first against ff1ebfa, where R1 and R3 failed):

  R1. Linux: once the command is reaped and only a setsid descendant is left, the keeper's cleanup (after a normal exit
      and on a timeout) signals no process group id; the descendant is killed by its own identity, verified
  R2. Linux: a process found by a scan is signalled only while it is still that process (its start time), so a pid
      taken by another process is left alone
  R3. POSIX: when the keeper does not report its cleanup after the command's exit was reported, the supervisor
      signals no process group (the id may be another group's), and says so
  R4. POSIX, no subreaper (macOS; Linux forced): a group seen empty is never signalled, only probed

Added after GPT's second review of #175 (the keeper reaps the command before it reports the exit, so a keeper that dies
in between leaves the supervisor no proof that the group id is still the command's). Their scenarios run against
d301f9d's supervisor code: its fallback probed the reaped command's group id (R5), and in a pid namespace killed the
unrelated group that had taken that id (R7: killpg [[2, 0], [2, 9]], the other group dead):

  R5. POSIX: the keeper reaped the command and ended without reporting it: the supervisor's fallback signals no process
      group by its id, and says nothing was signalled (on Linux 6.9 or later, the command's group had no member left;
      on an older kernel, the command had exited; on macOS, nothing can be shown to be the command's); the setsid
      descendant, which is in no group of the command's, is not touched
  R6. Linux: the fallback still kills a running command's group, through the command's pidfd, on 6.9 and on an older
      kernel (simulated: the process-group flag refused with EINVAL); on 6.9 or later it also reaches a member left in
      the group after the command was reaped, which the older-kernel path leaves alone ("exited")
  R7. Linux, in a pid namespace of the test's own (skipped where one cannot be made): the reaped command's id is taken
      by a new, unrelated group leader before the fallback runs; the fallback leaves that group alive, though a
      numeric probe of the id finds it
  R8. Linux without pidfds (pidfd_open made to fail): only the keeper's own children are signalled by pid, a deeper
      descendant is not; a timeout's cleanup still ends a setsid descendant, through the repeated sweep, verified
  C8 on macOS: a killed keeper's command is not signalled (nothing there can show the group id is still the command's);
     the task still stops as "outcome unknown", and the reason says nothing was signalled
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "host_watchdog.py"
sys.path.insert(0, str(ROOT / "tools"))
from test_watchdog_containment import LINUX, TREE, WINDOWS, alive, gone_within, kill_quietly  # noqa: E402


def wait_for(path: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return path.exists()


class Crash(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="wd-crash-"))
        (self.dir / "tree.py").write_text(TREE, encoding="utf-8")
        self.state = self.dir / "state.json"
        self.pids: list[int] = []
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=30)
        for pid in self.pids:
            kill_quietly(pid)
        shutil.rmtree(self.dir, ignore_errors=True)

    def start(self, task: str, timeout: float, cmd: list[str], name: str = "first") -> subprocess.Popen:
        out = open(self.dir / f"{name}.out", "wb")
        self.addCleanup(out.close)
        p = subprocess.Popen([sys.executable, str(TOOL), "--task-id", task, "--state", str(self.state), "--timeout", str(timeout),
                              "--escalation-out", str(self.dir / f"{name}.esc.json"), "--", *cmd], stdout=out, stderr=subprocess.STDOUT)
        self.procs.append(p)
        return p

    def run_once(self, task: str, cmd: list[str], name: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), "--task-id", task, "--state", str(self.state), "--timeout", "30",
                               "--escalation-out", str(self.dir / f"{name}.esc.json"), "--", *cmd],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)

    def tree(self, mode: str) -> list[str]:
        return [sys.executable, str(self.dir / "tree.py"), str(self.dir), mode]

    def pids_of_tree(self) -> tuple[int, int]:
        self.assertTrue(wait_for(self.dir / "grandchild.pid", 30), "the tree never started")
        child, grand = int((self.dir / "child.pid").read_text()), int((self.dir / "grandchild.pid").read_text())
        self.pids += [child, grand]
        return child, grand

    def kill_hard(self, p: subprocess.Popen) -> None:
        if WINDOWS:
            p.kill()  # TerminateProcess: no handler runs
        else:
            os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=30)

    def crash(self, mode: str) -> tuple[int, int]:
        p = self.start("crash", 120, self.tree(mode))
        child, grand = self.pids_of_tree()
        self.kill_hard(p)
        return child, grand

    def test_c1_a_killed_watchdog_leaves_no_command_running(self):
        child, grand = self.crash("plain")
        self.assertTrue(gone_within(child, 10), f"the command {child} survived its supervisor")
        self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} survived its supervisor")

    def signal_watchdog(self, sig: int) -> None:
        p = self.start("crash", 120, self.tree("plain"))
        child, grand = self.pids_of_tree()
        os.kill(p.pid, sig)
        p.wait(timeout=30)
        self.assertTrue(gone_within(child, 10), f"the command {child} survived its supervisor's {sig!r}")
        self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} survived its supervisor's {sig!r}")
        r = self.run_once("crash", [sys.executable, "-c", "print('again')"], "second")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("supervisor interrupted", json.loads(self.state.read_text(encoding="utf-8"))["terminal_reason"])

    @unittest.skipIf(WINDOWS, "POSIX signals")
    def test_c1b_sigterm_to_the_watchdog_leaves_no_command_running(self):
        self.signal_watchdog(signal.SIGTERM)

    @unittest.skipIf(WINDOWS, "POSIX signals")
    def test_c1b_sigint_to_the_watchdog_leaves_no_command_running(self):
        self.signal_watchdog(signal.SIGINT)

    @unittest.skipUnless(LINUX, "a descendant outside the process group is found only through the Linux subreaper")
    def test_c2_linux_a_killed_watchdog_leaves_no_escaped_descendant(self):
        _, grand = self.crash("setsid")
        self.assertTrue(gone_within(grand, 10), f"the setsid grandchild {grand} survived its supervisor")

    def test_c3_after_a_crash_the_task_is_stopped_not_launched_again(self):
        self.crash("plain")
        marker = self.dir / "ran-again"
        r = self.run_once("crash", [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"], "second")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(marker.exists(), "the task was launched again after an interrupted attempt")
        pkg = json.loads((self.dir / "second.esc.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["status"], "blocked")
        self.assertIn("supervisor interrupted", pkg["reason"])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn("supervisor interrupted", state["terminal_reason"])
        self.assertNotIn("in_flight", state)
        # and it stays stopped: a third invocation refuses too, from the terminal reason
        again = self.run_once("crash", [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"], "third")
        self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
        self.assertFalse(marker.exists())

    def test_c4_a_second_supervisor_on_a_running_task_refuses(self):
        done, go, running = self.dir / "first-done", self.dir / "go", self.dir / "first-running"
        # the first command says it is running, then waits until the test says go, after the second invocation returned
        # (no race with Windows' lock retry window); it gives up after 60 s so that a failing test still ends
        first = self.start("shared", 120, [sys.executable, "-c",
                                           f"import os, time\nopen({str(running)!r}, 'w').write('yes')\n"
                                           f"for _ in range(1200):\n    if os.path.exists({str(go)!r}): break\n"
                                           f"    time.sleep(0.05)\nopen({str(done)!r}, 'w').write('ok')"])
        # the second supervisor starts only once the first one's command is running (GPT review of #164: the state
        # file appears before the launch, so waiting for it could test a supervisor that had not launched yet)
        self.assertTrue(wait_for(running, 30), "the first supervisor's command never started")
        marker = self.dir / "second-ran"
        r = self.run_once("shared", [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"], "second")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("another supervisor", r.stderr)
        self.assertFalse(marker.exists(), "the second supervisor launched the task")
        go.write_text("go")
        self.assertEqual(first.wait(timeout=120), 0)
        self.assertTrue(done.exists())
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual([h["outcome"] for h in state["history"]], ["success"])
        self.assertNotIn("in_flight", state)
        self.assertNotIn("terminal_reason", state)

    def test_c5_a_normal_exit_still_leaves_a_detached_child_running(self):
        p = self.start("detach", 60, self.tree("detach"))
        self.assertEqual(p.wait(timeout=60), 0, (self.dir / "first.out").read_text(errors="replace"))
        _, grand = self.pids_of_tree()
        time.sleep(1)
        self.assertTrue(alive(grand), "a normal exit killed a detached background child (a behaviour change)")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual([h["outcome"] for h in state["history"]], ["success"])
        self.assertNotIn("in_flight", state)

    def run_flagged(self, task: str, cmd: list[str], name: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), "--task-id", task, "--state", str(self.state), "--timeout", "60",
                               "--cleanup-on-exit", "--escalation-out", str(self.dir / f"{name}.esc.json"), "--", *cmd],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)

    def after_exit_line(self, r: subprocess.CompletedProcess) -> str:
        lines = [x for x in r.stderr.splitlines() if "after the command exited" in x]
        self.assertEqual(len(lines), 1, r.stdout + r.stderr)
        return lines[0]

    def test_c9_cleanup_on_exit_ends_a_background_child_left_in_the_group(self):
        r = self.run_flagged("reap", self.tree("detach"), "first")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, grand = self.pids_of_tree()
        self.assertTrue(gone_within(grand, 10), f"--cleanup-on-exit left the background child {grand} running")
        line = self.after_exit_line(r)
        if sys.platform == "darwin":
            self.assertIn("cleanup not verified (members of the command's process group were left and killed", line)
        else:
            self.assertIn("processes left running were killed, cleanup verified", line)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual([h["outcome"] for h in state["history"]], ["success"])
        self.assertNotIn("in_flight", state)

    @unittest.skipIf(WINDOWS, "setsid is POSIX")
    def test_c10_cleanup_on_exit_and_a_background_child_that_left_the_group(self):
        r = self.run_flagged("reap", self.tree("detach-setsid"), "first")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, grand = self.pids_of_tree()
        line = self.after_exit_line(r)
        if LINUX:
            self.assertTrue(gone_within(grand, 10), f"the setsid background child {grand} survived --cleanup-on-exit")
            self.assertIn("processes left running were killed, cleanup verified", line)
        else:  # macOS cannot see it: the report must not claim it
            self.assertIn("cleanup not verified (no member of the command's process group was left", line)
            self.assertNotIn("verified,", line.replace("not verified", ""))

    def test_c11_cleanup_on_exit_when_nothing_is_left(self):
        for code, rc, name in (("print('done')", 0, "ok"), ("import sys; sys.exit(1)", 1, "failed")):
            with self.subTest(name):
                self.state.unlink(missing_ok=True)
                r = self.run_flagged(f"reap-{name}", [sys.executable, "-c", code], name)
                self.assertEqual(r.returncode, rc, r.stdout + r.stderr)  # the command's outcome, as without the flag
                line = self.after_exit_line(r)
                if sys.platform == "darwin":
                    self.assertIn("cleanup not verified (no member of the command's process group was left", line)
                else:
                    self.assertIn("nothing was left running, verified", line)

    def test_c5_has_no_cleanup_line_without_the_flag(self):
        r = self.run_once("plain", [sys.executable, "-c", "print('done')"], "plain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("after the command exited", r.stderr)

    def run_direct(self, code: str) -> dict:
        """host_execution.run on `python -c code`, in a child process (the run makes its caller a subreaper)."""
        probe = ("import json, sys; sys.path.insert(0, sys.argv[1]); import host_execution as he; "
                 "r = he.run([sys.executable, '-c', sys.argv[2]], 30); "
                 "print(json.dumps({'rc': r.returncode, 'out': r.stdout, 'err': r.stderr, 'timed_out': r.timed_out}))")
        done = subprocess.run([sys.executable, "-c", probe, str(ROOT / "tools"), code], capture_output=True, text=True,
                              timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_c6_the_keeper_is_invisible_in_the_result(self):
        r = self.run_direct("import sys; print('to out'); print('to err', file=sys.stderr); sys.exit(7)")
        self.assertEqual((r["rc"], r["out"], r["err"], r["timed_out"]), (7, "to out\n", "to err\n", False))
        if WINDOWS:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            r = self.run_direct(f"import os; os.kill(os.getpid(), {int(sig)})")
            self.assertEqual((r["rc"], r["out"], r["err"]), (-sig, "", ""), sig.name)
        r = self.run_direct("import os; print(os.getpgrp() == os.getpid(), os.getsid(0) == os.getpid())")
        self.assertEqual(r["out"], "True True\n", "the command no longer leads its own session and process group")
        for sig in (signal.SIGINT, signal.SIGHUP):
            r = self.run_direct(f"import os, signal, time; signal.signal({int(sig)}, signal.SIG_IGN); "
                                f"os.killpg(os.getpgrp(), {int(sig)}); time.sleep(0.5); print('survived')")
            self.assertEqual((r["rc"], r["out"], r["timed_out"]), (0, "survived\n", False), sig.name)

    def test_c6_the_command_sees_the_supervisors_environment(self):
        env = {"PATH": os.environ.get("PATH", ""), "LANG": "C", "PYTHONCOERCECLOCALE": "0"}
        if WINDOWS:
            env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
        show = "import os; print(sorted((k, v) for k, v in os.environ.items() if k.startswith(('LC_', 'LANG', 'PYTHON'))))"
        probe = ("import json, subprocess, sys; sys.path.insert(0, sys.argv[1]); import host_execution as he; "
                 "cmd = [sys.executable, '-c', sys.argv[2]]; "
                 "print(json.dumps([he.run(cmd, 30).stdout, subprocess.run(cmd, capture_output=True, text=True).stdout]))")
        done = subprocess.run([sys.executable, "-c", probe, str(ROOT / "tools"), show], capture_output=True, text=True,
                              timeout=120, env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        through_keeper, direct = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(through_keeper, direct)

    def test_c7_a_watchdog_killed_while_a_descendant_holds_the_pipes_leaves_it_dead(self):
        p = self.start("drain", 120, self.tree("orphan"))
        child, grand = self.pids_of_tree()
        self.assertTrue(gone_within(child, 30), "the command never exited")
        time.sleep(0.5)  # the run is now waiting for the pipes the grandchild holds
        self.assertTrue(alive(grand))
        self.kill_hard(p)
        self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} holding the pipes survived its supervisor")

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_c8_a_killed_keeper_stops_the_task_as_outcome_unknown_and_kills_the_command_on_linux(self):
        p = self.start("keeper", 120, self.tree("plain"))
        child, grand = self.pids_of_tree()
        keepers = subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()
        self.assertEqual(len(keepers), 1, f"the watchdog should have one child, its keeper: {keepers}")
        os.kill(int(keepers[0]), signal.SIGKILL)
        self.assertEqual(p.wait(timeout=60), 2, (self.dir / "first.out").read_text(errors="replace"))
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn("outcome unknown", state["terminal_reason"])
        self.assertNotIn("in_flight", state)
        if not LINUX:  # macOS: nothing can show that the group id is still the command's, so nothing is sent
            self.assertIn("nothing was signalled", state["terminal_reason"])
            return
        self.assertTrue(gone_within(child, 10), f"the command {child} survived its keeper")
        self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} survived its keeper")


REUSE = r'''
import errno, json, os, signal, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import host_execution as he
d, tree, case = sys.argv[2], sys.argv[3], sys.argv[4]
if os.environ.get("OLD_KERNEL") == "1":  # a kernel before 6.9 refuses pidfd_send_signal's flags with EINVAL
    real_send = he.signal.pidfd_send_signal
    def send(fd, sig, info=None, flags=0):
        if flags:
            raise OSError(errno.EINVAL, "flags (simulated kernel before 6.9)")
        return real_send(fd, sig, info, flags)
    he.signal.pidfd_send_signal = send
def alive(pid):
    try:
        st = open(f"/proc/{pid}/stat").read()
        return st[st.rindex(")") + 2] != "Z"
    except OSError:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
def start_tree(mode):
    proc = subprocess.Popen([sys.executable, tree, d, mode], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    row = he._proc_stat(proc.pid) if he.LINUX else None  # as the keeper reports it, before any reap
    while not os.path.exists(os.path.join(d, "grandchild.pid")):
        time.sleep(0.02)
    return proc, (row[3] if row else None), int(open(os.path.join(d, "grandchild.pid")).read())
class Keeper:
    pid = 0
def fake_run(proc, start):
    r, w = os.pipe()
    os.close(w)  # the keeper's report pipe at end of file: it ended and says nothing more
    cr, cw = os.pipe()
    run = he._KeeperRun(Keeper(), cw, he._Reports(r), None, None, 0.2)
    run.pgid, run.pidfd = proc.pid, he._command_pidfd(proc.pid, start)
    return run
calls = []
real_killpg = he.os.killpg
def killpg(pgid, sig):
    calls.append([pgid, int(sig)])
    return real_killpg(pgid, sig)
he.os.killpg = killpg
out = {}
if case in ("exit", "timeout", "nosubreaper"):
    if case != "nosubreaper":
        he._become_subreaper()
    proc = subprocess.Popen([sys.executable, tree, d, "detach-setsid"], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while not os.path.exists(os.path.join(d, "grandchild.pid")):
        time.sleep(0.02)
    proc.wait()  # the leader is reaped: its pid, which is its group id, may be reused from here
    if case == "nosubreaper":
        he._subreaper = False
    fn = he._terminate_posix if case == "timeout" else he._cleanup_after_exit
    out["cleanup"], out["detail"] = fn(proc, 1.0)
    out["leader"] = proc.pid
elif case == "identity":
    he._become_subreaper()
    child = subprocess.Popen(["sleep", "30"])
    start = he._proc_stat(child.pid)[3]
    he._signal_process(child.pid, start + 1, signal.SIGKILL)  # another process's start time: must not be signalled
    time.sleep(0.3)
    out["after_wrong"] = child.poll()
    he._signal_process(child.pid, start, signal.SIGKILL)
    out["after_right"] = child.wait(timeout=10)
elif case == "unreported":
    r, w = os.pipe()
    os.close(w)  # the keeper's report pipe at end of file: it says nothing more
    cr, cw = os.pipe()
    class Keeper:
        pid = 0
    run = he._KeeperRun(Keeper(), cw, he._Reports(r), None, None, 0.2)
    out["cleanup"], out["detail"], out["rc"] = he._keeper_cleanup(run, "reap", 424242, 0)
elif case == "reaped-unreported":  # the keeper reaped the command, then ended before reporting the exit
    proc, start, grand = start_tree("detach-setsid")
    run = fake_run(proc, start)
    proc.wait()
    out["cleanup"], out["detail"], out["rc"] = he._keeper_cleanup(run, "reap", proc.pid, None)
    out["outcome"], out["pidfd"] = run.group_signal, run.pidfd is not None
    time.sleep(0.3)
    out["descendant_alive"] = alive(grand)
elif case in ("alive", "member-after-reap"):
    proc, start, grand = start_tree("plain" if case == "alive" else "detach")
    run = fake_run(proc, start)
    if case == "member-after-reap":
        proc.wait()  # the command exited and is reaped; its grandchild is still in its group
    out["outcome"] = he._signal_command_group(run, signal.SIGKILL)
    if case == "alive":
        proc.wait(timeout=10)
    time.sleep(0.5)
    out["command_alive"], out["member_alive"] = proc.poll() is None, alive(grand)
elif case == "reuse":  # run as PID 1 of a pid namespace of its own, so that the test can choose the next pid
    leader = subprocess.Popen(["sleep", "0.2"], start_new_session=True)
    run = fake_run(leader, he._proc_stat(leader.pid)[3])
    leader.wait()
    while True:  # an empty group: no member, no zombie
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                break
        except ChildProcessError:
            break
    with open("/proc/sys/kernel/ns_last_pid", "w") as f:
        f.write(str(leader.pid - 1))
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)  # an unrelated group, with the old id
    out["reused"] = other.pid == leader.pid
    try:
        os.killpg(leader.pid, 0)
        out["probe_finds_a_group"] = True
    except ProcessLookupError:
        out["probe_finds_a_group"] = False
    out["outcome"] = he._signal_command_group(run, signal.SIGKILL)
    time.sleep(0.3)
    out["other_alive"] = other.poll() is None
    other.kill()
    other.wait()
elif case == "nopidfd":
    def refuse(pid, flags=0):
        raise OSError(errno.ENOSYS, "pidfd_open made to fail")
    he.os.pidfd_open = refuse
    he._become_subreaper()
    child = subprocess.Popen(["bash", "-c", "sleep 300 & echo $! > " + os.path.join(d, "deep.pid") + "; wait"])
    while not os.path.exists(os.path.join(d, "deep.pid")) or not open(os.path.join(d, "deep.pid")).read().strip():
        time.sleep(0.02)
    deep = int(open(os.path.join(d, "deep.pid")).read())
    out["deep_sent"] = he._signal_process(deep, he._proc_stat(deep)[3], signal.SIGKILL)
    time.sleep(0.3)
    out["deep_alive"] = alive(deep)
    out["child_sent"] = he._signal_process(child.pid, he._proc_stat(child.pid)[3], signal.SIGKILL)
    out["child_rc"] = child.wait(timeout=10)
    he._terminate_posix(child, 1.0)  # reap what is left of it; deep is now the keeper's child
    out["deep_alive_after_sweep"] = alive(deep)
    proc, start, grand = start_tree("detach-setsid")
    proc.wait()
    out["cleanup"], out["detail"] = he._terminate_posix(proc, 1.0)
    out["setsid_alive"] = alive(grand)
out["killpg"] = calls
print(json.dumps(out))
'''


@unittest.skipIf(WINDOWS, "process groups are POSIX")
class GroupIdReuse(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="wd-reuse-"))
        (self.dir / "tree.py").write_text(TREE, encoding="utf-8")
        (self.dir / "reuse.py").write_text(REUSE, encoding="utf-8")
        self.pids: list[int] = []

    def tearDown(self):
        for pid in self.pids:
            kill_quietly(pid)
        shutil.rmtree(self.dir, ignore_errors=True)

    def case(self, name: str, old_kernel: bool = False) -> dict:
        env = dict(os.environ, OLD_KERNEL="1" if old_kernel else "0")
        done = subprocess.run([sys.executable, str(self.dir / "reuse.py"), str(ROOT / "tools"), str(self.dir),
                               str(self.dir / "tree.py"), name], capture_output=True, text=True, timeout=120, env=env)
        grand = self.dir / "grandchild.pid"
        if grand.exists():
            self.pids.append(int(grand.read_text()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_r1_linux_cleanup_signals_no_group_id_after_the_leader_is_reaped(self):
        for name in ("exit", "timeout"):
            with self.subTest(name):
                for f in ("child.pid", "grandchild.pid"):
                    (self.dir / f).unlink(missing_ok=True)
                r = self.case(name)
                self.assertEqual(r["cleanup"], "verified", r)
                self.assertEqual([c for c in r["killpg"] if c[1] != 0], [], f"a process group id was signalled: {r}")
                self.assertTrue(gone_within(self.pids[-1], 10), "the setsid descendant survived the cleanup")

    @unittest.skipUnless(LINUX, "start times are read from /proc")
    def test_r2_a_pid_taken_by_another_process_is_not_signalled(self):
        r = self.case("identity")
        self.assertIsNone(r["after_wrong"], "a process with another start time was signalled")
        self.assertEqual(r["after_right"], -9, r)

    def test_r3_no_group_signal_when_the_keeper_is_silent_after_the_commands_exit(self):
        r = self.case("unreported")
        self.assertEqual(r["cleanup"], "failed", r)
        self.assertEqual(r["killpg"], [], f"the supervisor signalled a process group after the command had exited: {r}")
        self.assertIn("nothing was signalled", r["detail"])

    def test_r4_without_a_subreaper_a_group_seen_empty_is_never_signalled(self):
        r = self.case("nosubreaper")
        self.assertEqual(r["cleanup"], "not-verified", r)
        self.assertEqual([c for c in r["killpg"] if c[1] != 0], [], f"an empty group's id was signalled: {r}")

    def test_r5_no_group_signal_when_the_keeper_reaped_the_command_and_ended_unreported(self):
        for old in ((False, True) if LINUX else (False,)):
            with self.subTest(old_kernel=old):
                for f in ("child.pid", "grandchild.pid"):
                    (self.dir / f).unlink(missing_ok=True)
                r = self.case("reaped-unreported", old)
                self.assertEqual(r["cleanup"], "failed", r)
                self.assertEqual(r["killpg"], [], f"the supervisor signalled the reaped command's group id: {r}")
                expected = ("exited" if old else ("empty", "exited")) if LINUX else ("unavailable",)
                self.assertIn(r["outcome"], expected, r)
                self.assertTrue(r["descendant_alive"], f"the setsid descendant was signalled: {r}")
                self.assertTrue("nothing was signalled" in r["detail"] or "had no member left" in r["detail"], r)

    @unittest.skipUnless(LINUX, "pidfds are Linux")
    def test_r6_linux_the_fallback_still_kills_a_running_commands_group(self):
        for old in (False, True):
            with self.subTest(old_kernel=old):
                for f in ("child.pid", "grandchild.pid"):
                    (self.dir / f).unlink(missing_ok=True)
                r = self.case("alive", old)
                self.assertEqual(r["outcome"], "sent", r)
                self.assertFalse(r["command_alive"] or r["member_alive"], f"the command's group survived: {r}")
                for f in ("child.pid", "grandchild.pid"):
                    (self.dir / f).unlink(missing_ok=True)
                r = self.case("member-after-reap", old)
                self.assertEqual([c for c in r["killpg"] if c[1] != 0], [], r)
                if old:
                    self.assertEqual(r["outcome"], "exited", r)
                    self.assertTrue(r["member_alive"], r)
                elif r["outcome"] == "sent":  # Linux 6.9 or later: the member is reached through the pidfd
                    self.assertFalse(r["member_alive"], r)
                else:
                    self.assertEqual(r["outcome"], "exited", r)  # this kernel is older than 6.9

    @unittest.skipUnless(LINUX and shutil.which("unshare"), "pid namespaces are Linux")
    def test_r7_linux_a_group_that_took_the_reaped_commands_id_is_left_alone(self):
        for old in (False, True):
            with self.subTest(old_kernel=old):
                env = dict(os.environ, OLD_KERNEL="1" if old else "0")
                done = subprocess.run(["unshare", "-rpf", "--mount-proc", sys.executable, str(self.dir / "reuse.py"),
                                       str(ROOT / "tools"), str(self.dir), str(self.dir / "tree.py"), "reuse"],
                                      capture_output=True, text=True, timeout=120, env=env)
                if done.returncode != 0 and "reuse" not in done.stdout:
                    self.skipTest(f"no pid namespace here: {done.stderr.strip()[-200:]}")
                r = json.loads(done.stdout.strip().splitlines()[-1])
                if not r["reused"]:
                    self.skipTest(f"the kernel did not give the old id again: {r}")
                self.assertTrue(r["probe_finds_a_group"], r)  # what a numeric check would have found
                self.assertTrue(r["other_alive"], f"the unrelated group that took the id was killed: {r}")
                self.assertIn(r["outcome"], ("empty", "exited"), r)

    @unittest.skipUnless(LINUX, "the subreaper and /proc are Linux")
    def test_r8_linux_without_pidfds_only_the_keepers_children_are_signalled_by_pid(self):
        r = self.case("nopidfd")
        self.assertFalse(r["deep_sent"], r)
        self.assertTrue(r["deep_alive"], f"a descendant that is not the keeper's child was signalled by pid: {r}")
        self.assertTrue(r["child_sent"], r)
        self.assertEqual(r["child_rc"], -9, r)
        self.assertFalse(r["deep_alive_after_sweep"], f"the sweep did not reach the re-parented descendant: {r}")
        self.assertEqual(r["cleanup"], "verified", r)
        self.assertFalse(r["setsid_alive"], r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
