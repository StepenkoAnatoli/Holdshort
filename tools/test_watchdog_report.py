#!/usr/bin/env python3
"""tools/host_watchdog.py's --escalation-out, --brief and --decision with paths that are no plain files, and a terminal
stop that cannot be written down.

Not in tools/test_host_watchdog.py: that file is one of the two whose injected faults tools/fault_mutants.py inventories,
and it accepts only the forms those two use (test_watchdog_locale.py is apart for the same reason)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "host_watchdog.py"


def run_watchdog(state: Path, task: str, *extra: str, cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), "--task-id", task, "--state", str(state), *extra, "--", *cmd],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, cwd=REPO)


class EscalationOut(unittest.TestCase):
    """Break test of 7c3fcb0c, F1 and F2: the report is renamed over what --escalation-out names. What that would harm is
    refused before the command runs, and a stop whose report cannot be written is still a stop: exit 2, never the 1 that
    grants a repair."""

    RAN = "import sys; open(sys.argv[1], 'w').write('ran'); sys.exit(1)"

    def refused(self, d: Path, out, why: str) -> None:
        r = run_watchdog(d / "state.json", "t", "--timeout", "10", "--allowance", "0", "--escalation-out", str(out),
                         cmd=[sys.executable, "-c", self.RAN, str(d / "ran")])
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)
        self.assertIn(why, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual([n for n in ("ran", "state.json", "state.json.lock") if (d / n).exists()], [])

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
