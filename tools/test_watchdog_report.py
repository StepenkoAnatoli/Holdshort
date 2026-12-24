#!/usr/bin/env python3
"""tools/host_watchdog.py's --escalation-out, --brief and --decision with paths that are no plain files, a terminal stop
that cannot be written down, and messages that cannot be printed.

Not in tools/test_host_watchdog.py: that file is one of the two whose injected faults tools/fault_mutants.py inventories,
and it accepts only the forms those two use (test_watchdog_locale.py is apart for the same reason)."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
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
            with patch.object(wd.os, "open", no_new_files):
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
