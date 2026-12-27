#!/usr/bin/env python3
"""tools/host_watchdog.py's --escalation-out, --brief and --decision with paths that are no plain files, a terminal stop
that cannot be written down, and messages that cannot be printed.

Not in tools/test_host_watchdog.py: that file is one of the two whose injected faults tools/fault_mutants.py inventories,
and it accepts only the forms those two use (test_watchdog_locale.py is apart for the same reason)."""
from __future__ import annotations

import contextlib
import errno
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "host_watchdog.py"
_spec = importlib.util.spec_from_file_location("hdw_report", TOOL)
wd = importlib.util.module_from_spec(_spec)
sys.modules["hdw_report"] = wd
_spec.loader.exec_module(wd)


def run_watchdog(state: Path, task: str, *extra: str, cmd: list[str], cwd: Path = REPO) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), "--task-id", task, "--state", str(state), *extra, "--", *cmd],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, cwd=cwd)


class EscalationOut(unittest.TestCase):
    """Break test of 7c3fcb0c, F1 and F2: the report is renamed over what --escalation-out names. What that would harm is
    refused before the command runs, and a stop whose report cannot be written is still a stop: exit 2, never the 1 that
    grants a repair."""

    RAN = "import sys; open(sys.argv[1], 'w').write('ran'); sys.exit(1)"

    def refused(self, d: Path, out, why: str, kept: tuple = (), cwd: Path = REPO, also: tuple = ()) -> None:
        """Refused with exit 3: the command did not run, nothing was made, and what is there (kept) is as it was."""
        before = {p: p.read_bytes() if p in kept else None for p in d.rglob("*")}
        r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out", str(out),
                         *also, cmd=[sys.executable, "-c", self.RAN, str(d / "ran")], cwd=cwd)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)
        self.assertIn(why, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual({p: p.read_bytes() if p in kept else None for p in d.rglob("*")}, before)

    def stopped(self, r, state: Path) -> None:
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("NO PACKAGE", r.stderr)
        self.assertIn("repair allowance exhausted", r.stderr)
        self.assertIn("repair allowance exhausted", json.loads(state.read_text(encoding="utf-8"))["terminal_reason"])

    @unittest.skipIf(sys.platform == "win32", "creating a symbolic link needs a privilege on Windows")
    def test_a_link_is_refused_and_its_target_kept(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "target").write_text("old")
            for target in ("target", "missing", os.devnull):  # a file, nothing, a character device
                with self.subTest(target=target):
                    link = d / ("link-" + Path(target).name)
                    os.symlink(target, link)
                    self.refused(d, link, "is a symbolic link")
                    self.assertEqual(os.readlink(link), target)
            self.assertEqual((d / "target").read_text(), "old")
            self.assertFalse((d / "missing").exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "making a device node, as root on Linux")
    def test_a_device_is_refused_and_stays_one(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            node = d / "null"
            try:
                os.mknod(node, 0o666 | stat.S_IFCHR, os.makedev(1, 3))  # a private one, never the machine's
            except OSError as e:
                self.skipTest(f"no device node can be made here ({e})")
            self.refused(d, node, "is a device")
            self.assertTrue(stat.S_ISCHR(os.lstat(node).st_mode))

    @unittest.skipIf(sys.platform == "win32", "descriptors have no paths on Windows")
    def test_a_descriptors_path_and_a_directory_are_refused(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.refused(d, "/dev/fd/1", "/dev/fd/1")  # what a shell's >(...) and /dev/stdout name: here a pipe
            (d / "dir").mkdir()
            self.refused(d, d / "dir", "is a directory")

    @unittest.skipIf(sys.platform == "win32", "POSIX modes")
    def test_a_folder_that_cannot_be_written_is_refused(self):
        if os.geteuid() == 0:
            self.skipTest("permission bits do not bind root")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "closed").mkdir(mode=0o555)
            self.refused(d, d / "closed" / "r.json", "cannot be created beside")

    def test_the_tasks_own_state_and_lock_are_refused(self):
        # GPT on 2b4d9157: the package replaced the state just saved, so the next call found an invalid state
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state, lock = d / "state.json", d / "state.json.lock"
            (d / "sub").mkdir()
            names = [state, lock, d / "sub" / ".." / "state.json", d / "STATE.json", Path("state.json"), Path("State.Json.LOCK")]
            for out in names:  # neither exists yet
                with self.subTest("new", out=str(out)):
                    self.refused(d, out, "this task's own", cwd=d)
            r = run_watchdog(state, "t", "--timeout", "10", cmd=[sys.executable, "-c", "pass"])
            self.assertEqual(r.returncode, 0, r.stderr)
            os.link(state, d / "other-name.json")
            for out in [*names, d / "other-name.json"]:
                with self.subTest("there", out=str(out)):
                    self.refused(d, out, "this task's own", kept=(state,), cwd=d)

    def test_the_tasks_brief_and_decision_are_refused(self):
        # the package, which holds what they said, replaced the user's own file (the coordinator on a649c92f)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            files = (d / "brief.json", d / "decision.json")
            for f in files:
                f.write_text('{"a": 1}\n')
            os.link(files[0], d / "other-name.json")
            also = ("--brief", str(files[0]), "--decision", str(files[1]))
            for out, option in ((files[0], "--brief"), (d / "Brief.JSON", "--brief"), (d / "other-name.json", "--brief"),
                                (files[1], "--decision"), (Path("decision.json"), "--decision")):
                with self.subTest(out=out.name):
                    self.refused(d, out, f"this task's own {option} file", kept=files, cwd=d, also=also)
            r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out",
                             str(d / "r.json"), *also, cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2, r.stderr)  # control: a file of its own
            self.assertEqual(json.loads((d / "r.json").read_text(encoding="utf-8"))["brief"], {"a": 1})

    def test_another_tasks_lock_is_refused_and_still_holds(self):
        # GPT on e03523ec, P1: the report took the place of the lock file, and a second supervisor of that task ran
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            code = "import sys, time; print('up', flush=True); open(sys.argv[1], 'w').close(); time.sleep(20)"
            up = d / "up"
            other = subprocess.Popen([sys.executable, str(TOOL), "--task-id", "b", "--state", str(d / "b.json"), "--timeout", "30",
                                      "--", sys.executable, "-c", code, str(up)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(200):
                    if up.exists():
                        break
                    time.sleep(0.1)
                self.assertTrue(up.exists())
                for name in ("b.json.lock", "B.json.LOCK", "b.json", "no-such.lock"):
                    r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out", str(d / name),
                                     cmd=[sys.executable, "-c", self.RAN, str(d / "ran")])
                    with self.subTest(name=name):
                        self.assertEqual(r.returncode, 3, r.stderr)
                        self.assertFalse((d / "ran").exists() or (d / "state.json").exists())
                r = run_watchdog(d / "b.json", "b", "--timeout", "10", cmd=[sys.executable, "-c", self.RAN, str(d / "ran")])
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertIn("another supervisor is running this task", r.stderr)
                self.assertFalse((d / "ran").exists())
            finally:
                other.terminate()
                other.wait(30)

    def test_any_tasks_state_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            other = d / "other.json"
            self.assertEqual(run_watchdog(other, "b", "--timeout", "10", cmd=[sys.executable, "-c", "pass"]).returncode, 0)
            os.link(other, d / "alias.json")  # known by what it holds
            self.refused(d, d / "alias.json", "is the state of task b", kept=(other,))
            self.refused(d, other, "may be a task's state", kept=(other,))
            (d / "other.json.lock").unlink()  # a state from before the lock (ADR-0005)
            self.refused(d, other, "is the state of task b", kept=(other,))
            other.write_text("{", encoding="utf-8")  # one that is damaged, kept for its host
            (d / "other.json.lock").touch()
            self.refused(d, other, "may be a task's state", kept=(other,))

    def test_a_state_that_appears_during_the_run_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            code = ("import subprocess, sys; subprocess.run([sys.executable, sys.argv[1], '--task-id', 'b', '--state', sys.argv[2], "
                    "'--timeout', '10', '--', sys.executable, '-c', 'pass'], check=True); sys.exit(1)")
            r = run_watchdog(d / "state.json", "t", "--timeout", "30", "--allowance", "0", "--escalation-out", str(d / "b.json"),
                             cmd=[sys.executable, "-c", code, str(TOOL), str(d / "b.json")])
            self.stopped(r, d / "state.json")
            self.assertEqual(json.loads((d / "b.json").read_text(encoding="utf-8"))["task_id"], "b")

    def test_a_report_under_another_tasks_lock_or_state_is_refused(self):
        # fresh test of 69f52111: a folder was made where that task's lock goes, and it was refused from then on
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "gone.json.lock").touch()  # a task whose state was moved away
            for out in ("b.json.lock/r.json", "B.LOCK/x/r.json", "new/b.json.lock/r.json", "gone.json/r.json", "gone.json/x/r.json"):
                with self.subTest(out=out):
                    self.refused(d, d / out, "a task's lock or state")
            for folder in ("dir", "old.lock"):  # controls: a folder that is there is no task's file, whatever its name
                (d / folder).mkdir()
            (d / "dir.lock").touch()
            for out in ("dir/r.json", "dir/new/r.json", "old.lock/r.json"):
                with self.subTest(out=out):
                    (d / "state.json").unlink(missing_ok=True)
                    r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out", str(d / out),
                                     cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
                    self.assertEqual((r.returncode, (d / out).is_file()), (2, True), r.stderr)

    def test_a_state_under_another_tasks_lock_or_state_is_refused(self):
        # fresh test of 4be74aab, 1: the same for the state, whose folder kept the other task from its lock
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "gone.json.lock").touch()
            for state in ("a.json.lock/x.json", "A.LOCK/new/x.json", "new/a.json.lock/x.json", "gone.json/x.json",
                          "a.json.lock./x.json", "a.json.lock /x.json", "a.json.lock. "):  # the last three: a.json.lock on Windows
                with self.subTest(state=state):
                    r = run_watchdog(d / state, "x", "--timeout", "10", cmd=[sys.executable, "-c", self.RAN, str(d / "ran")])
                    self.assertEqual(r.returncode, 3, r.stderr)
                    self.assertIn("lock", r.stderr)
                    self.assertEqual(os.listdir(d), ["gone.json.lock"])
            for out in ("a.json.lock.", "a.json.lock /r.json"):
                with self.subTest(out=out):
                    self.refused(d, d / out, "lock")
            (d / "old.lock").mkdir()  # controls, as for a report
            (d / "dir").mkdir()
            (d / "dir.lock").touch()
            for state in ("old.lock/x.json", "dir/new/x.json", "new/deep/x.json"):
                with self.subTest(state=state):
                    r = run_watchdog(d / state, "x", "--timeout", "10", cmd=[sys.executable, "-c", "pass"])
                    self.assertEqual((r.returncode, (d / state).is_file()), (0, True), r.stderr)

    def test_a_large_report_is_replaced_and_not_parsed(self):
        # fresh test of 4be74aab, 2: 1 GB at --escalation-out took 2 GB of memory, before and after the run
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state = json.dumps({"task_id": "b", "attempts": 0, "repairs_used": 0, "history": []})
            out = d / "r.json"
            out.write_text(state.ljust(wd.STATE_MAX_BYTES), encoding="utf-8")  # the largest that is looked into
            self.refused(d, out, "is the state of task b", kept=(out,))
            out.write_text(state.ljust(wd.STATE_MAX_BYTES + 1), encoding="utf-8")
            (d / "r.json.lock").touch()  # a real state of any size has its lock beside it
            self.refused(d, out, "may be a task's state", kept=(out,))
            (d / "r.json.lock").unlink()
            r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out", str(out),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["status"], "blocked")

    def test_a_check_that_fails_is_no_proof_that_the_file_is_no_state(self):
        # GPT on 013ccb1d, P2: a state without its lock was replaced when parsing or validating it ran out of memory
        doc = json.dumps({"task_id": "b", "attempts": 0, "repairs_used": 0, "history": []})
        for step in ("_unique_state_object", "_validate_state"):  # while it is parsed, and after
            for error in (MemoryError(), RuntimeError("unexpected")):
                for when, want in (("before", 3), ("after", 2)):
                    with self.subTest(step=step, error=type(error).__name__, when=when), tempfile.TemporaryDirectory() as td:
                        d = Path(td)
                        out, ran = d / "b.json", d / "ran"
                        (d / "source").write_text(doc, encoding="utf-8")
                        if when == "before":
                            shutil.copy(d / "source", out)
                        code = "import shutil, sys; open(sys.argv[3], 'w').close(); shutil.copy(sys.argv[1], sys.argv[2]); sys.exit(1)"
                        said = io.StringIO()
                        with patch.object(wd, step, side_effect=error), contextlib.redirect_stderr(said):
                            got = wd.script(["--task-id", "t", "--state", str(d / "state.json"), "--timeout", "30", "--allowance", "0",
                                             "--escalation-out", str(out), "--", sys.executable, "-c", code, str(d / "source"),
                                             str(out), str(ran)])
                        self.assertEqual((got, ran.exists()), (want, when == "after"), said.getvalue())
                        self.assertIn(f"cannot be checked, so it may be a task's state ({type(error).__name__})", said.getvalue())
                        self.assertEqual(out.read_text(encoding="utf-8"), doc)

    def test_only_what_a_supervisor_would_take_is_a_state(self):
        # each field of a state with each odd value: a report stays replaceable, whatever it holds
        record = {"outcome": '"failed"', "ts": "1.5", "elapsed_s": "2", "log_tail": '""', "failing_tests": "[]", "diff_hash": '""',
                  "error": '""'}
        repair = {"task_id": '"b"', "attempts": "1", "repairs_used": "1", "history": None, "repair_pending": "true"}
        flight = {"task_id": '"b"', "attempts": "0", "repairs_used": "0", "history": "[]", "in_flight": None}
        started = {"started": "1.5", "pid": "7"}
        stopped = {"task_id": '"b"', "attempts": "0", "repairs_used": "0", "history": "[]", "terminal_reason": '"stopped"'}
        odd = ("null", "true", "[]", "{}", "[[1]]", '"x"', '"\\ud800"', "-1", "1.5", "NaN", "Infinity", "-Infinity", "1e999",
               "9" * 400, "9" * 5000)
        text, number = {'"x"', '"\\ud800"'}, {"1.5"}
        valid = {"task_id": text, "terminal_reason": text, "log_tail": text, "diff_hash": text, "error": text, "ts": number,
                 "elapsed_s": number, "started": number, "pid": {"9" * 400}, "failing_tests": {"[]"}, "repair_pending": {"true"}}

        def dump(fields, **inner):
            return "{" + ", ".join(f'"{k}": {inner[k] if v is None else v}' for k, v in fields.items()) + "}"

        def state(top, inner):
            return dump(top, history=f"[{dump(inner)}]", in_flight=dump(inner))
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "r.json"

            def is_state(content) -> bool:
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
                why = wd._supervisors_file(path)
                self.assertTrue(why is None or "is the state of task" in why, why and why[:300])
                return why is not None
            for top, inner in ((repair, record), (flight, started), (stopped, {})):
                self.assertTrue(is_state(state(top, inner)))
                for part in (top, inner):
                    for field in part:
                        for value in odd:
                            if value == part[field]:
                                continue
                            with self.subTest(field=field, value=value[:12]):
                                changed = {**part, field: value}
                                content = state(changed, inner) if part is top else state(top, changed)
                                self.assertEqual(is_state(content), value in valid.get(field, ()))
                        with self.subTest(missing=field):
                            left = {k: v for k, v in part.items() if k != field}
                            content = state(left, inner) if part is top else state(top, left)
                            self.assertEqual(is_state(content), field in ("repair_pending", "in_flight", "terminal_reason"))
            whole = state(stopped, {})
            for content in (*odd, "", " ", "{", '{"status": "blocked", "task_id": "b"}', "[" * 100_000, "[" * 100_000 + "]" * 100_000,
                            '{"a":' * 100_000, whole[:-1] + ', "task_id": "b"}', whole + whole, b"\xff\xfe", b"\xed\xa0\x80",
                            whole.encode().replace(b"stopped", b"\xff"), whole.encode("utf-16"), b"\xef\xbb\xbf" + whole.encode()):
                with self.subTest(content=content[:20], size=len(content)):
                    self.assertFalse(is_state(content))

    @contextlib.contextmanager
    def lookups_fail(self, target: Path, times: int = 1000):
        """stat and lstat of target end in an I/O error, the first so many times."""
        left = [times]

        def failing(real):
            def look(path, *args, **kw):
                if left[0] and isinstance(path, (str, os.PathLike)) and os.fspath(path) == str(target):
                    left[0] -= 1
                    raise OSError(errno.EIO, "Input/output error", str(path))
                return real(path, *args, **kw)
            return look
        with patch.object(os, "stat", failing(os.stat)), patch.object(os, "lstat", failing(os.lstat)):
            yield

    def test_a_lookup_that_fails_is_no_proof_that_nothing_is_there(self):
        # the class of GPT's P2 on 013ccb1d: os.path.lexists and samefile's handler took an I/O error for "no such file"
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state = d / "state.json"
            for name in ("damaged.json", "damaged.json.lock", "gone.lock", "brief.json"):
                (d / name).write_text("{")
            os.link(d / "brief.json", d / "alias.json")
            for out, target, why in ((d / "damaged.json", d / "damaged.json.lock", "may be a task's state"),
                                     (d / "gone" / "r.json", d / "gone.lock", "a task's lock or state"),
                                     (d / "alias.json", d / "brief.json", "may be, this task's own --brief file"),
                                     (d / "r.json", d / "r.json", "cannot inspect")):
                with self.subTest(out=out.name, target=target.name), self.lookups_fail(target):
                    self.assertIn(why, wd.report_write_problem(out, state, str(d / "brief.json")) or "accepted")
            with self.lookups_fail(state):
                self.assertIn("cannot inspect", wd.state_write_problem(state) or "accepted")
            if sys.platform != "win32":  # controls: errors that do say that nothing is there
                os.symlink("loop", d / "loop")
                for brief in (d / "loop", d / "brief.json" / "x", d / ("n" * 300)):
                    self.assertIsNone(wd.report_write_problem(d / "alias.json", state, str(brief)))

    def test_a_stopped_task_whose_state_cannot_be_looked_up_does_not_run_again(self):
        # Path.exists says no to an I/O error from Python 3.14 on: the task looked new, ran, and lost its state
        for times in (1, 2, 3, 4, 5, 6, 1000):
            with self.subTest(times=times), tempfile.TemporaryDirectory() as td:
                state, ran, said = Path(td) / "s.json", Path(td) / "ran", io.StringIO()
                state.write_text(json.dumps({"task_id": "t", "attempts": 0, "repairs_used": 0, "history": [], "terminal_reason": "stopped"}))
                with self.lookups_fail(state, times), contextlib.redirect_stderr(said):
                    code = wd.script(["--task-id", "t", "--state", str(state), "--timeout", "30", "--", sys.executable, "-c", self.RAN,
                                      str(ran)])
                self.assertIn(code, (2, 3), said.getvalue())
                self.assertFalse(ran.exists())
                self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["terminal_reason"], "stopped")

    def test_a_failed_launch_keeps_a_state_that_could_not_be_looked_up(self):
        # the same question decides whether the state is this call's own, to be removed when nothing could be launched
        for times in range(1, 7):
            with self.subTest(times=times), tempfile.TemporaryDirectory() as td:
                state, said = Path(td) / "s.json", io.StringIO()
                state.write_text(json.dumps({"task_id": "t", "attempts": 1, "repairs_used": 0, "history": [
                    {"ts": 1.5, "outcome": "success", "elapsed_s": 2, "log_tail": ""}]}))
                with self.lookups_fail(state, times), contextlib.redirect_stderr(said):
                    code = wd.script(["--task-id", "t", "--state", str(state), "--timeout", "30", "--", str(Path(td) / "no-such-command")])
                self.assertEqual(code, 3, said.getvalue())
                self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["attempts"], 1)

    def test_a_state_may_not_be_named_like_a_lock(self):
        with tempfile.TemporaryDirectory() as td:
            for name in ("b.json.lock", "B.LOCK"):
                r = run_watchdog(Path(td) / name, "t", "--timeout", "10", cmd=[sys.executable, "-c", "pass"])
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertEqual(os.listdir(td), [])

    @unittest.skipIf(sys.platform == "win32", "creating a symbolic link needs a privilege on Windows")
    def test_the_state_through_a_linked_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            os.symlink(".", d / "here")
            self.refused(d, d / "here" / "state.json", "this task's own")
            self.refused(d, d / "here" / "new" / ".." / "state.json", "this task's own")

    def test_a_folder_that_cannot_be_made_is_refused(self):
        # GPT on 2b4d9157: the command ran, and the report was lost
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "file").write_text("x")
            names = [d / "file" / "r.json", d / "file" / "new" / "deep" / "r.json"]
            if sys.platform != "win32":
                (d / "closed").mkdir(mode=0o555)
                os.symlink("nothing", d / "dangling")
                names += [d / "dangling" / "r.json", d / "dangling" / "new" / "r.json", d / "new" / ("n" * 300) / "r.json",
                          d / "new" / ("n" * 300), d / "new" / ".."]
                if os.geteuid() != 0:  # permission bits do not bind root
                    names += [d / "closed" / "new" / "r.json", d / "closed" / "new" / "deep" / "r.json"]
            for out in names:
                with self.subTest(out=str(out)[len(td):][:40]):
                    self.refused(d, out, "--escalation-out")

    def test_a_folder_may_be_made_where_a_file_may_not(self):
        # fresh test of a649c92f, a: the check tried a file where _escalate makes a folder (a user in C:\\ on Windows)
        real = os.open

        def no_new_files(path, flags, *args, **kw):
            if flags & os.O_CREAT:
                raise PermissionError(13, "Permission denied")
            return real(path, flags, *args, **kw)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state = d / "runs" / "state.json"
            state.parent.mkdir()
            no_new_file = patch.object(wd, "_open_windows", side_effect=PermissionError(13, "Permission denied"))
            with patch.object(wd.os, "open", no_new_files), no_new_file:  # os.open, and what makes a file on Windows
                for out in (d / "new" / "r.json", d / "new" / "deep" / "r.json"):
                    self.assertIsNone(wd.report_write_problem(out, state))
                self.assertIn("cannot be created beside", wd.report_write_problem(d / "r.json", state))
                with patch.object(wd.os, "mkdir", side_effect=PermissionError(13, "Permission denied")):
                    self.assertIn("cannot be made", wd.report_write_problem(d / "new" / "r.json", state))
            self.assertEqual([p.name for p in d.iterdir()], ["runs"])

    def test_a_report_in_the_way_of_the_state_is_refused(self):
        # fresh test of a649c92f, c: accepted while none of them existed, and then there was no package
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for state, out in (("runs/s.json", "runs"), ("a/b/s.json", "a"), ("a/b/s.json", d / "a" / "b"),
                               ("runs/s.json", "RUNS"), ("s.json", "s.json/r.json"), ("s.json", "s.json.lock/x/r.json")):
                with self.subTest(state=state, out=str(out)):
                    r = run_watchdog(Path(state), "t", "--timeout", "10", "--escalation-out", str(out),
                                     cmd=[sys.executable, "-c", self.RAN, str(d / "ran")], cwd=d)
                    self.assertEqual(r.returncode, 3, r.stderr)
                    self.assertIn("this task's own", r.stderr)
                    self.assertEqual(list(d.iterdir()), [])

    def test_a_report_by_another_path_of_a_folder_still_to_be_made_is_refused(self):
        """Two paths of one folder that no link joins (a bind mount; macOS's /System/Volumes/Data): samefile knows them
        for one, realpath does not. With the folder below still absent the check passed, and once the command had run
        the report was refused: no package. SAMEFILE stands in for the mount."""
        with tempfile.TemporaryDirectory() as td:
            a, b, other = (Path(td).resolve() / name for name in ("a", "b", "other"))
            for d in (a, b, other):
                d.mkdir()
            real = os.path.samefile
            with patch.object(os.path, "samefile", lambda x, y: real(x, y) or {Path(x), Path(y)} <= {a, b}):
                for new in ("new", "new/deep"):
                    for name in ("s.json", "s.json.lock/r.json"):
                        with self.subTest(new=new, name=name):
                            self.assertIn("this task's own", wd.report_write_problem(b / new / name, a / new / "s.json") or "")
                for out in (b / "new" / "r.json", b / "else" / "s.json", b / "s.json", other / "new" / "s.json"):
                    with self.subTest(out=str(out.relative_to(Path(td).resolve()))):  # controls: other files
                        self.assertIsNone(wd.report_write_problem(out, a / "new" / "s.json"))
                # "new" is there on both paths, and two folders (another one mounted on b/new): two files, at any depth
                (a / "new").mkdir()
                (b / "new").mkdir()
                for name in ("s.json", "deep/s.json"):
                    with self.subTest(existing=name):
                        self.assertIsNone(wd.report_write_problem(b / "new" / name, a / "new" / name))

    def test_a_report_beside_the_state_or_in_another_folder_under_its_name_is_written(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "sub").mkdir()
            for n, out in enumerate((d / "sub" / "state.json", d / "made" / "state.json", d / "state2.json")):
                with self.subTest(out=out.name, n=n):
                    (d / "state.json").unlink(missing_ok=True)
                    r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out",
                                     str(out), cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["status"], "blocked")
                    self.assertIn("terminal_reason", json.loads((d / "state.json").read_text(encoding="utf-8")))

    def test_a_new_folder_is_made_for_the_report(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            out = d / "new" / "deep" / "r.json"
            r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out", str(out),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["status"], "blocked")

    def test_a_report_that_cannot_be_written_after_the_run_is_still_a_terminal_stop(self):
        # the command puts something in the report's way: a directory at its path, a file where its folder goes
        for name, code in (("r.json", "import os, sys; os.mkdir(sys.argv[1]); sys.exit(1)"),
                           ("new/r.json", "import os, sys; open(os.path.dirname(sys.argv[1]), 'w').close(); sys.exit(1)")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                d = Path(td)
                state = d / "state.json"
                r = run_watchdog(state, "t", "--timeout", "10", "--allowance", "0", "--escalation-out", str(d / name),
                                 cmd=[sys.executable, "-c", code, str(d / name)])
                self.stopped(r, state)
                self.assertEqual([p.name for p in d.iterdir() if p.name.endswith(".tmp")], [])

    @unittest.skipIf(sys.platform == "win32", "POSIX modes")
    def test_a_state_that_cannot_be_saved_at_the_stop_is_still_a_terminal_stop(self):
        if os.geteuid() == 0:
            self.skipTest("permission bits do not bind root")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "closed"
            d.mkdir()
            (d / "state.json.lock").write_text("")
            os.chmod(d, 0o555)
            try:
                r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--calls-limit", "0",
                                 cmd=[sys.executable, "-c", "pass"])
            finally:
                os.chmod(d, 0o755)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("could not be saved", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    @unittest.skipIf(sys.platform == "win32", "os.mkfifo is POSIX")
    def test_a_brief_or_decision_that_cannot_be_read_is_said(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            os.mkfifo(d / "brief")
            (d / "decision").write_text("SECRET-LOOKING, not JSON")
            r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--brief", str(d / "brief"),
                             "--decision", str(d / "decision"), cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2, r.stderr)
            for option in ("brief", "decision"):
                self.assertEqual(r.stderr.count(f"--{option} {d / option} could not be read as JSON"), 1, r.stderr)
            self.assertNotIn("SECRET-LOOKING", r.stderr)


@unittest.skipIf(sys.platform == "win32", "a pipe whose reader is gone, as POSIX has it")
class Messages(unittest.TestCase):
    """Break test of 2b4d9157, 3: a message that could not be written changed the exit code: a traceback's 1 (one repair
    granted) for a success, a stop or a refusal, or 120 where only Python's flush at exit met the error; and with
    --cleanup-on-exit it came before the attempt was recorded."""

    # exit code: options, command, attempts recorded
    CASES = {"success": (0, [], "", 1), "repair granted": (1, [], "sys.exit(1)", 1),
             "stopped": (2, ["--allowance", "0"], "sys.exit(1)", 1), "refused": (3, ["--escalation-out", "."], "", 0),
             "usage error": (3, ["--no-such-option"], "", 0), "help": (0, ["--help"], "", 0)}

    def test_no_message_changes_the_exit_code_or_the_record(self):
        for streams in (("stderr",), ("stdout",), ("stdout", "stderr")):
            for unbuffered in (False, True):  # buffered, stdout meets the error only when Python flushes it at exit
                env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
                if unbuffered:
                    env["PYTHONUNBUFFERED"] = "1"
                for name, (code, options, does, attempts) in self.CASES.items():
                    with self.subTest(name, closed=streams, unbuffered=unbuffered), tempfile.TemporaryDirectory() as td:
                        state = Path(td) / "state.json"
                        # it leaves a process behind, so that --cleanup-on-exit has something to say
                        leaves = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; "
                                  "time.sleep(60)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
                                  "stderr=subprocess.DEVNULL); " + does)
                        reader, writer = os.pipe()
                        os.close(reader)
                        try:
                            to = {s: writer if s in streams else subprocess.DEVNULL for s in ("stdout", "stderr")}
                            r = subprocess.run([sys.executable, str(TOOL), "--task-id", "t", "--state", str(state),
                                                "--timeout", "30", "--cleanup-on-exit", *options, "--", sys.executable,
                                                "-c", leaves], env=env, timeout=60, **to)
                        finally:
                            os.close(writer)
                        self.assertEqual(r.returncode, code)
                        doc = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
                        self.assertEqual(len(doc.get("history", [])), attempts)
                        self.assertNotIn("in_flight", doc)

class OneIsARepairGrant(unittest.TestCase):
    """GPT on e03523ec, P2, and the class behind it: an error that nobody expected ended in Python's exit 1, and that is a
    repair grant. 3 when nothing was launched, 2 once the command may have run."""

    HUGE = "9" * 21

    def script(self, *argv: str, **patched) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            for name, effect in patched.items():
                stack.enter_context(patch.object(wd, name, side_effect=effect))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = wd.script(list(argv))
        return code, err.getvalue()

    def test_no_value_of_an_option_ends_in_1(self):
        bad = {"--hold-fd": (self.HUGE, "-" + self.HUGE, "-1", "0", "2147483648", "9" * 5000, "1.5", ""),
               "--timeout": ("nan", "inf", "-inf", "-1", "0", "1e400", self.HUGE, "x"),
               "--allowance": (self.HUGE, "-1", "2"),
               "--repair-exit-code": (self.HUGE, "-1", "0", "256"),
               "--calls-used": ("-1", "-" + self.HUGE, "nan"), "--calls-limit": ("-1", "1e3"),
               "--cash-spent": ("nan", "inf", "-1", "1e400"), "--cash-cap": ("nan", "-inf", "-1")}
        for option, values in bad.items():
            for value in values:
                with self.subTest(option=option, value=value[:25]), tempfile.TemporaryDirectory() as td:
                    r = run_watchdog(Path(td) / "s.json", "t", *(() if option == "--timeout" else ("--timeout", "10")),
                                     f"{option}={value}", cmd=[sys.executable, "-c", EscalationOut.RAN, str(Path(td) / "ran")])
                    self.assertEqual(r.returncode, 3, r.stderr)
                    self.assertNotIn("Traceback", r.stderr)
                    self.assertEqual(os.listdir(td), [])
        for option in ("--calls-used", "--calls-limit", "--cash-spent", "--cash-cap"):  # huge, and valid: no error
            with self.subTest(huge=option), tempfile.TemporaryDirectory() as td:
                r = run_watchdog(Path(td) / "s.json", "t", "--timeout", "10", option, self.HUGE, cmd=[sys.executable, "-c", "pass"])
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_path_or_argument_that_cannot_be_one_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            base = ["--task-id", "t", "--timeout", "10"]
            state = ["--state", str(Path(td) / "s.json")]
            for bad in ("a\0b", *(() if sys.platform == "win32" else ("a\ud800b",))):
                for argv in ([*base, "--state", bad], *([*base, *state, option, bad] for option in (
                        "--escalation-out", "--brief", "--decision"))):
                    with self.subTest(argv=ascii(argv[-2:])):
                        code, err = self.script(*argv, "--", sys.executable, "-c", "pass")
                        self.assertEqual(code, 3, err)
                        self.assertNotIn("Traceback", err)
                with self.subTest(command=ascii(bad)):
                    self.assertEqual(self.script(*base, *state, "--", sys.executable, "-c", "pass", bad)[0], 3)
            self.assertEqual(os.listdir(td), [])

    def test_a_save_that_fails_before_or_after_the_run(self):
        full = OSError(28, "No space left on device")
        real = wd.save_state
        for name, effects, want in (("before", [full], 3), ("after", [None, full], 2)):
            with self.subTest(name), tempfile.TemporaryDirectory() as td:
                state, ran, left = Path(td) / "s.json", Path(td) / "ran", list(effects)

                def save(path, doc):
                    effect = left.pop(0)
                    if effect:
                        raise effect
                    real(path, doc)
                for child in ("pass", "import sys; sys.exit(1)"):  # a success, and a failure that may be repaired
                    left[:] = effects
                    state.unlink(missing_ok=True)
                    code, err = self.script("--task-id", "t", "--state", str(state), "--timeout", "30", "--", sys.executable, "-c",
                                            f"open({str(ran)!r}, 'w').close(); {child}", save_state=save)
                    self.assertEqual(code, want, err)
                    self.assertIn("unexpected error (OSError", err)
                    self.assertEqual(ran.exists(), name == "after")
                if name == "after":  # and the next call does not run it again
                    ran.unlink()
                    self.assertIn("in_flight", json.loads(state.read_text(encoding="utf-8")))
                    r = run_watchdog(state, "t", "--timeout", "10", cmd=[sys.executable, "-c", EscalationOut.RAN, str(ran)])
                    self.assertEqual((r.returncode, ran.exists()), (2, False), r.stderr)

    def test_the_installed_command_too(self):
        # fresh test of 69f52111: pyproject.toml named main(), so holdshort-watchdog still ended in 1
        entry = re.search(r'(?m)^holdshort-watchdog = "([\w.]+):(\w+)"$', (REPO / "pyproject.toml").read_text(encoding="utf-8"))
        module, function = entry.groups()
        for fails, child, want in ((1, "pass", 3), (2, "pass", 2), (2, "import sys; sys.exit(1)", 2), (0, "pass", 0),
                                   (0, "import sys; sys.exit(1)", 1)):  # the n-th save fails; 0: none
            with self.subTest(fails=fails, child=child), tempfile.TemporaryDirectory() as td:
                generated = (f"import sys\nfrom {module} import {function}\nimport {module} as m\nreal, calls = m.save_state, []\n"
                             "def save(path, doc):\n    calls.append(1)\n"
                             f"    if len(calls) == {fails}:\n        raise OSError(28, 'No space left on device')\n"
                             f"    real(path, doc)\nm.save_state = save\nsys.exit({function}())\n")
                r = subprocess.run([sys.executable, "-c", generated, "--task-id", "t", "--state", str(Path(td) / "s.json"), "--timeout",
                                    "30", "--", sys.executable, "-c", child], capture_output=True, text=True, timeout=60, cwd=REPO)
                self.assertEqual(r.returncode, want, r.stderr)

    def test_a_state_that_the_command_replaced_with_a_directory(self):  # the same without a patch, from outside
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "s.json"
            r = run_watchdog(state, "t", "--timeout", "30", cmd=[
                sys.executable, "-c", "import os, sys; os.remove(sys.argv[1]); os.mkdir(sys.argv[1]); sys.exit(1)", str(state)])
            self.assertEqual(r.returncode, 2, r.stderr)

    def test_an_incomplete_copy_of_the_tools(self):
        with tempfile.TemporaryDirectory() as td:
            shutil.copy(TOOL, td)
            r = subprocess.run([sys.executable, str(Path(td) / TOOL.name), "--task-id", "t", "--state", str(Path(td) / "s.json"),
                                "--", sys.executable, "-c", "pass"], capture_output=True, text=True, timeout=60, cwd=td)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("incomplete copy", r.stderr)


class OwnFiles(unittest.TestCase):
    """The state, the report and the lock on Windows (the known limits of 2026-12-08), and what POSIX already held."""

    STATE = {"task_id": "t", "attempts": 0, "repairs_used": 0, "history": []}

    @staticmethod
    def access(path, like: str | None = None) -> str:
        """Windows: the owner and access list of path, or of the security descriptor that LIKE writes, as one text."""
        import ctypes
        from ctypes import wintypes as w
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        sd, text, size = ctypes.create_string_buffer(65536), ctypes.c_wchar_p(), w.DWORD()
        adv.GetFileSecurityW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.c_void_p, ctypes.c_void_p]
        adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
            ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_void_p]
        if like is None:
            ok, at = adv.GetFileSecurityW(str(path), 0x5, sd, len(sd), ctypes.byref(size)), sd  # its owner and DACL
        else:
            at = ctypes.c_void_p()
            ok = adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(like, 1, ctypes.byref(at), None)
        if not (ok and adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(at, 1, 0x5, ctypes.byref(text), None)):
            raise ctypes.WinError(ctypes.get_last_error())
        return text.value.replace("D:PAI(", "D:P(")  # AI: a mark of how it was made, which grants nothing

    @unittest.skipUnless(os.name == "nt", "access lists are Windows; POSIX modes: test_host_watchdog")
    def test_a_new_or_replaced_state_or_report_is_its_users_alone(self):
        me = re.search(r"S-1-[\d-]+", subprocess.run(["whoami", "/user"], capture_output=True, text=True, check=True).stdout)[0]
        alone = self.access(None, f"O:{me}D:P(A;;FA;;;{me})")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            subprocess.run(["icacls", td, "/grant", "*S-1-1-0:(OI)(CI)F"], capture_output=True, check=True)
            state, out, plain = d / "state.json", d / "stop.json", d / "plain"
            plain.write_text("")
            self.assertIn(";;;WD)", self.access(plain))  # control: a file made here is everyone's
            wd.save_state(state, self.STATE)
            self.assertEqual(self.access(state), alone)
            out.write_text("{}")  # to be replaced; the default report is new
            for extra, report in ((("--escalation-out", str(out)), out), ((), wd.package_path(state, "blocked"))):
                r = run_watchdog(state, "t", "--timeout", "10", "--allowance", "0", *extra,
                                 cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["status"], "blocked")
                self.assertEqual((self.access(report), self.access(state)), (alone, alone))
            self.assertEqual([p.name for p in d.iterdir() if p.suffix == ".tmp"], [])

    def test_a_link_made_at_the_lock_after_its_check_is_not_followed(self):
        for there in (False, True):
            with self.subTest(target_exists=there), tempfile.TemporaryDirectory() as td:
                lock, target, real = wd._TaskLock(Path(td) / "s.json"), Path(td) / "target", os.lstat
                if there:
                    target.write_text("")
                try:
                    os.symlink(target, Path(td) / "probe")
                except OSError as e:
                    self.skipTest(f"no symbolic link can be made here ({e})")

                made: list = []

                def then_a_link(path, *args, **kw):
                    try:
                        return real(path, *args, **kw)
                    finally:
                        if str(path) == str(lock.path) and not made:
                            made.append(os.symlink(target, lock.path))
                self.addCleanup(lock.release)
                with patch.object(wd.os, "lstat", then_a_link):
                    self.assertEqual(lock.acquire(), lock.FAILED)
                self.assertTrue(os.path.islink(lock.path))
                self.assertEqual(os.path.exists(target), there)
                self.assertIn("link", lock.error)

    def test_names_that_windows_takes_for_one_file_share_one_lock(self):
        for name in ("foo.", "foo ", "foo. ."):
            self.assertEqual((wd._file_name(name, True), wd._file_name(name, False)), ("foo", name))
        self.assertEqual((wd._file_name("foo.json", True), wd._file_name("..", True)), ("foo.json", ".."))
        with tempfile.TemporaryDirectory() as td:
            first, second = wd._TaskLock(Path(td) / "foo"), wd._TaskLock(Path(td) / "foo.")
            self.assertEqual(first.acquire(), first.OK)
            try:
                self.assertEqual(second.acquire(), second.BUSY if os.name == "nt" else second.OK)
            finally:
                first.release()
                second.release()
            report = Path(td) / f"foo.blocked.{'0' * 16}.json."  # another task's default report, on Windows
            self.assertEqual(wd.state_name_problem(report) is not None, os.name == "nt")
            self.assertEqual(wd._same_place(Path(td) / "s.json", Path(td) / "s.json."), os.name == "nt")


class ImportedStreams(unittest.TestCase):
    def test_a_stream_without_flush_is_enough_for_an_importer(self):
        # fresh test of a649c92f, b: main() raised AttributeError
        class Lines:
            def __init__(self):
                self.text = io.StringIO()

            def write(self, text):
                return self.text.write(text)
        out, err = Lines(), Lines()
        with tempfile.TemporaryDirectory() as td, patch.object(sys, "stdout", out), patch.object(sys, "stderr", err):
            done = wd.main(["--task-id", "t", "--state", str(Path(td) / "s.json"), "--timeout", "30", "--",
                            sys.executable, "-c", "pass"])
            refused = wd.main(["--task-id", " ", "--state", str(Path(td) / "s.json"), "--timeout", "30"])
        self.assertEqual((done, refused), (0, 3))
        self.assertIn("completed", out.text.getvalue())
        self.assertIn("FAIL-CLOSED", err.text.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
