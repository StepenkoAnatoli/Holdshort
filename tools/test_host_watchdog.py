#!/usr/bin/env python3
"""Tests for tools/host_watchdog.py — HITL timeout / repair-cap / no-progress enforcement.

Invariants (each a real loop-prevention failure mode, HITL §6/§9 after the 2026-10-12
tightening to ONE repair total per original task, plan R01/R02/R03):
  H1. wall-clock timeout kills the command tree and escalates (exit 2 + package); what a timeout leaves
      running, and the output bound, are tools/test_watchdog_containment.py's
  H2. success exits 0 and is recorded
  H3. first failure exits 1 (repair consumed); second DISTINCT failure exits 2 with the
      repair-cap reason — there is no second cycle, CI or otherwise, without a fresh task
  H4. no-progress escalates even with the allowance free: same failing tests, repeated
      identical error, identical diff hash
  H5. counters survive restart: rerunning with the same --state never resets repairs_used
  H6. the escalation package is the HITL §6 package (brief, decision, history, diff/PR,
      action options)
  H7. pre-run ceilings and safety signals escalate without running the command
  H8. pure policy units: equality expires the deadline; allowance boundary; safety-first ordering

Hermetic and fast: sleeps are sub-second; no network; state files live in temp dirs.
"""
from __future__ import annotations

import importlib.util
import copy
import io
import json
import locale
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "host_watchdog.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


wd = _load("hdw", TOOL)
SLEEP5 = [sys.executable, "-c", "import time; time.sleep(5)"]


def run_watchdog(state: Path, task: str, *extra: str, cmd: list[str] | None = None,
                 cwd: Path | None = None, timeout: float = 60.0) -> subprocess.CompletedProcess:
    argv = [sys.executable, str(TOOL), "--task-id", task, "--state", str(state), *extra]
    if cmd is not None:
        argv += ["--", *cmd]
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          cwd=cwd or REPO)


def on_stderr(text: str) -> str:
    """text as a child Python writes it to a piped stderr in this environment: the locale's encoding, with what it
    cannot hold backslash-escaped (Python's fixed stderr error handler). Unchanged under UTF-8; under an ASCII locale
    with Python's UTF-8 mode off (LC_ALL=C, PYTHONUTF8=0) an em dash arrives as \\u2014."""
    encoding = locale.getpreferredencoding(False)
    return text.encode(encoding, "backslashreplace").decode(encoding)


class Watchdog(unittest.TestCase):

    def test_invalid_budget_configuration_never_launches_or_changes_state(self):
        cases = [
            ["--cash-spent=nan"], ["--cash-spent=inf"], ["--cash-spent=-inf"],
            ["--cash-spent=-1"], ["--cash-cap=nan"], ["--cash-cap=inf"],
            ["--cash-cap=-inf"], ["--cash-cap=-1"],
            ["--calls-used=-1"], ["--calls-limit=-1"], ["--task-id", " "],
        ]
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            original = json.dumps({"task_id": "validated", "attempts": 0,
                                   "repairs_used": 0, "history": []}).encode()
            state.write_bytes(original)
            for flags in cases:
                with self.subTest(flags=flags), patch.object(wd.subprocess, "run") as run:
                    with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                        result = wd.main(["--task-id", "validated", "--state", str(state),
                                          "--timeout", "10", *flags, "--", "synthetic-command"])
                    self.assertEqual(result, 3)
                    run.assert_not_called()
                    self.assertEqual(state.read_bytes(), original)
            self.assertEqual(list(Path(td).iterdir()), [state], "invalid config must not create a stop package")

    def test_fractional_call_counters_are_rejected_before_launch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "ran.txt"
            for flag in ("--calls-used=0.5", "--calls-limit=1.5"):
                with self.subTest(flag=flag):
                    result = run_watchdog(root / "state.json", "typed", "--timeout", "10", flag,
                        cmd=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"])
                    # a usage error is invalid configuration, exit 3 (argparse's own 2 is this tool's terminal stop)
                    self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                    self.assertFalse(marker.exists())
                    self.assertFalse((root / "state.json").exists())

    def test_an_invalid_timeout_never_launches_and_exits_3(self):
        """Partly a regression test: `abc` and the empty value are usage errors, which exited 2 before #162. The numeric
        values (0, negatives, nan, infinities) already exited 3: those cases pin existing behaviour."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "ran.txt"
            for value in ("0", "-1", "nan", "inf", "-inf", "abc", ""):
                with self.subTest(timeout=value):
                    result = run_watchdog(root / "state.json", "timeout", f"--timeout={value}",
                                          cmd=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"])
                    self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                    self.assertIn("FAIL-CLOSED", result.stderr)
                    self.assertFalse(marker.exists(), "the command ran")
                    self.assertFalse((root / "state.json").exists(), "an attempt was recorded")

    def test_a_usage_error_is_invalid_configuration_exit_3(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "ran.txt"
            ran = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"]
            for name, extra in (("an unknown option", ("--timeout", "10", "--no-such-option")),
                                ("no --timeout", ()),
                                ("a non-integer allowance", ("--timeout", "10", "--allowance", "one"))):
                with self.subTest(name):
                    result = run_watchdog(root / "state.json", "usage", *extra, cmd=ran)
                    self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                    self.assertIn("FAIL-CLOSED", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertFalse(marker.exists())
                    self.assertFalse((root / "state.json").exists())

    def test_a_missing_executable_fails_closed_with_exit_3(self):
        """Pins existing behaviour (coverage, not a regression test): the handler predates #159 and passed before #162."""
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            result = run_watchdog(state, "missing", "--timeout", "10", cmd=["holdshort-no-such-command-xyz"])
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)  # never 1: that grants a repair
            self.assertIn(on_stderr("FAIL-CLOSED — command not found"), result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(state.exists(), "nothing ran, so no attempt is recorded")

    def test_each_state_write_flushes_the_file_and_the_directory(self):
        """ADR-0005: `in_flight` must survive a lost machine, so each state write flushes the file before the rename and,
        on POSIX, the directory after it (second review of ADR-0005: neither was flushed). The order against the launch
        is the next test's."""
        import os
        import stat
        synced: list[str] = []
        real = os.fsync

        def fsync(fd):
            synced.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            return real(fd)

        with tempfile.TemporaryDirectory() as td, patch.object(wd.os, "fsync", fsync):
            wd.save_state(Path(td) / "state.json", {"task_id": "t", "attempts": 0, "repairs_used": 0, "history": []})
        self.assertEqual(synced, ["file"] if os.name == "nt" else ["file", "dir"])

    def test_the_in_flight_mark_is_on_disk_before_the_command_starts(self):
        """The order, not only the calls (GPT review of #164): the write that records in_flight is flushed, file and (on
        POSIX) directory, before host_execution.run is entered, and the state then on disk carries the mark."""
        import os
        import stat
        events: list = []
        real_fsync = os.fsync

        def fsync(fd):
            events.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            return real_fsync(fd)

        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"

            def run(cmd, timeout, **_):
                events.append(("run", json.loads(state.read_text(encoding="utf-8")).get("in_flight") is not None))
                return wd.host_execution.Result(0, "ran\n", "", 0.1, False)

            with patch.object(wd.os, "fsync", fsync), patch.object(wd.host_execution, "run", run), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(wd.main(["--task-id", "ordered", "--state", str(state), "--timeout", "10", "--", "cmd"]), 0)
        launch = events.index(("run", True))
        self.assertEqual(events[:launch], ["file"] if os.name == "nt" else ["file", "dir"], events)
        self.assertEqual(events[launch + 1:], ["file"] if os.name == "nt" else ["file", "dir"], "the outcome write")

    def test_a_note_from_the_executor_is_printed_beside_the_outcome(self):
        """host_execution's note (Windows: kill-on-close could not be cleared) reaches the host: printed, and the outcome
        unchanged (GPT review of #164)."""
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            note = "the Job Object's kill-on-close limit could not be cleared (error 5): closing it ended any process"
            result = wd.host_execution.Result(0, "ran\n", "", 0.1, False, note=note)
            err = io.StringIO()
            with patch.object(wd.host_execution, "run", lambda cmd, timeout, **_: result), redirect_stderr(err), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(wd.main(["--task-id", "noted", "--state", str(state), "--timeout", "10", "--", "cmd"]), 0)
            self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["history"][0]["outcome"], "success")
        self.assertIn(f"host_watchdog: note — {note}", err.getvalue())

    def test_cleanup_on_exit_is_off_by_default_and_its_result_is_printed_beside_the_outcome(self):
        """ADR-0006: --cleanup-on-exit reaches the executor only when given, and what it found is printed; the exit code
        stays the command's outcome, including when the cleanup failed."""
        seen = []
        for flag, result, code in (
                ([], wd.host_execution.Result(0, "", "", 0.1, False), 0),
                (["--cleanup-on-exit"], wd.host_execution.Result(0, "", "", 0.1, False, exit_cleanup="none-left"), 0),
                (["--cleanup-on-exit"], wd.host_execution.Result(1, "", "", 0.1, False, exit_cleanup="failed",
                                                                 exit_cleanup_detail="1 process(es) still in the Job Object"), 1)):
            with tempfile.TemporaryDirectory() as td:
                state = Path(td) / "state.json"
                err = io.StringIO()

                def run(cmd, timeout, cleanup_on_exit=False, _result=result):
                    seen.append(cleanup_on_exit)
                    return _result
                with patch.object(wd.host_execution, "run", run), redirect_stderr(err), redirect_stdout(io.StringIO()):
                    self.assertEqual(wd.main(["--task-id", "reap", "--state", str(state), "--timeout", "10", *flag, "--",
                                              "cmd"]), code)
            lines = [x for x in err.getvalue().splitlines() if "after the command exited" in x]
            self.assertEqual(lines, [f"host_watchdog: after the command exited — {result.exit_cleanup_summary()}"]
                             if result.exit_cleanup else [])
        self.assertEqual(seen, [False, True, True])
        self.assertEqual(wd.host_execution.Result(0, "", "", 0, False, exit_cleanup="failed", exit_cleanup_detail="x")
                         .exit_cleanup_summary(), "cleanup FAILED (x)")

    def test_a_lock_file_this_user_cannot_write_still_serves(self):
        """A lock file left by another user (here: read-only) must not block the task: it is locked through a read-only
        descriptor (second review of ADR-0005). As root on POSIX the mode is not enforced, so CI's runners carry it."""
        import os
        import stat
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            lock = Path(td) / "state.json.lock"
            lock.write_bytes(b"")
            os.chmod(lock, stat.S_IREAD)
            try:
                result = run_watchdog(state, "readonly-lock", "--timeout", "30", cmd=[sys.executable, "-c", "print('ran')"])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            finally:
                os.chmod(lock, stat.S_IREAD | stat.S_IWRITE)

    def test_a_launch_failure_on_a_saved_state_leaves_no_attempt_in_flight(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            doc = {"task_id": "missing", "attempts": 1, "repairs_used": 1,
                   "history": [{"ts": 1.0, "outcome": "failed", "elapsed_s": 0.1, "failing_tests": [],
                                "diff_hash": "a", "error": "failed", "log_tail": ""}], "repair_pending": True}
            state.write_text(json.dumps(doc), encoding="utf-8")
            result = run_watchdog(state, "missing", "--timeout", "10", cmd=["holdshort-no-such-command-xyz"])
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            after = json.loads(state.read_text(encoding="utf-8"))
            self.assertNotIn("in_flight", after, "a launch that never ran was left looking interrupted")
            self.assertEqual(after["history"], doc["history"])
            self.assertEqual(after["attempts"], 1)

    def test_invalid_saved_state_is_preserved_and_never_launches(self):
        zero = {"task_id": "validated", "attempts": 0, "repairs_used": 0, "history": []}
        failed = {"task_id": "validated", "attempts": 1, "repairs_used": 1,
                  "history": [{"ts": 1.0, "outcome": "failed", "elapsed_s": 0.1,
                               "failing_tests": [], "diff_hash": "a", "error": "failed",
                               "log_tail": ""}], "repair_pending": True}
        cases = [("empty object", {}), ("array", []), ("null", None)]
        for field in ("task_id", "attempts", "repairs_used", "history"):
            doc = copy.deepcopy(zero)
            del doc[field]
            cases.append((f"missing {field}", doc))
        for field, value in (
                ("task_id", None), ("task_id", 3), ("task_id", "another-task"),
                ("attempts", "1"), ("attempts", True), ("attempts", 0.5), ("attempts", -1),
                ("attempts", 1), ("repairs_used", "0"), ("repairs_used", False),
                ("repairs_used", -1), ("repairs_used", 2), ("repairs_used", 1),
                ("history", {}), ("repair_pending", "false"), ("repair_pending", 1),
                ("repair_pending", True), ("terminal_reason", False), ("terminal_reason", "")):
            doc = copy.deepcopy(zero)
            doc[field] = value
            cases.append((f"invalid {field}={value!r}", doc))
        for field, value in (
                ("outcome", "unknown"), ("ts", float("nan")), ("ts", True), ("ts", -1),
                ("elapsed_s", float("inf")), ("elapsed_s", -0.1), ("log_tail", []),
                ("failing_tests", {}), ("failing_tests", [3]), ("diff_hash", None), ("error", [])):
            doc = copy.deepcopy(failed)
            doc["history"][0][field] = value
            cases.append((f"invalid record {field}={value!r}", doc))
        doc = copy.deepcopy(failed)
        doc["terminal_reason"] = "blocked"
        cases.append(("terminal with pending repair", doc))
        doc = copy.deepcopy(failed)
        doc["history"] = ["invalid-record"]
        cases.append(("string history record", doc))
        doc = copy.deepcopy(failed)
        doc["repairs_used"] = 0
        doc["repair_pending"] = False
        cases.append(("reset repair counter after failure", doc))
        doc = copy.deepcopy(zero)
        doc["attempts"] = 1
        doc["history"] = [{"ts": 1, "outcome": "timeout", "elapsed_s": 1, "log_tail": ""}]
        cases.append(("timeout without terminal authority", doc))
        for value in (None, [], "x", {"started": 1.0}, {"pid": 5}, {"started": 1.0, "pid": 5, "extra": 1},
                      {"started": -1, "pid": 5}, {"started": float("inf"), "pid": 5}, {"started": "1", "pid": 5},
                      {"started": 1.0, "pid": 0}, {"started": 1.0, "pid": True}, {"started": 1.0, "pid": 5.0}):
            doc = copy.deepcopy(zero)
            doc["in_flight"] = value
            cases.append((f"in_flight={value!r}", doc))
        doc = copy.deepcopy(failed)
        doc["in_flight"] = {"started": 1.0, "pid": 5}
        cases.append(("in flight with a pending repair", doc))
        doc = copy.deepcopy(zero)
        doc.update(terminal_reason="blocked", in_flight={"started": 1.0, "pid": 5})
        cases.append(("in flight after a terminal stop", doc))
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            for name, doc in cases:
                with self.subTest(name=name), patch.object(wd.subprocess, "run") as run:
                    original = json.dumps(doc).encode()
                    state.write_bytes(original)
                    with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                        result = wd.main(["--task-id", "validated", "--state", str(state),
                                          "--timeout", "10", "--", "synthetic-command"])
                    self.assertEqual(result, 3)
                    run.assert_not_called()
                    self.assertEqual(state.read_bytes(), original, "invalid counters must never reset")
            # no stop package and no temporary file: only the state and its empty lock file (ADR-0005)
            lock = state.with_name("state.json.lock")
            self.assertEqual(sorted(Path(td).iterdir()), [state, lock])
            self.assertEqual(lock.read_bytes(), b"")

    def test_unreadable_or_ambiguous_json_state_is_preserved(self):
        cases = [b"{", b"\xff", b'{"task_id":"validated","attempts":9,"attempts":0,"repairs_used":0,"history":[]}']
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            for original in cases:
                with self.subTest(original=original), patch.object(wd.subprocess, "run") as run:
                    state.write_bytes(original)
                    with redirect_stderr(io.StringIO()):
                        result = wd.main(["--task-id", "validated", "--state", str(state),
                                          "--timeout", "10", "--", "synthetic-command"])
                    self.assertEqual(result, 3)
                    run.assert_not_called()
                    self.assertEqual(state.read_bytes(), original)

    def test_existing_directory_is_not_initialized_as_new_state(self):
        with tempfile.TemporaryDirectory() as td, patch.object(wd.subprocess, "run") as run:
            with redirect_stderr(io.StringIO()):
                result = wd.main(["--task-id", "validated", "--state", td,
                                  "--timeout", "10", "--", "synthetic-command"])
            self.assertEqual(result, 3)
            run.assert_not_called()
            self.assertEqual(list(Path(td).iterdir()), [])
            self.assertFalse(Path(td + ".lock").exists(), "a lock file was created beside a directory")

    def test_complete_legacy_state_keeps_consumed_repair_counter(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            history = [
                {"ts": 1, "outcome": "failed", "elapsed_s": 0.1, "log_tail": "",
                 "failing_tests": [], "diff_hash": "a", "error": "failed"},
                {"ts": 2, "outcome": "success", "elapsed_s": 0.1, "log_tail": ""},
            ]
            state.write_text(json.dumps({"task_id": "legacy", "attempts": 2,
                                         "repairs_used": 1, "history": history}))
            with patch.object(wd.host_execution, "run", return_value=wd.host_execution.Result(0, "ok", "", 0.1, False)):
                with redirect_stdout(io.StringIO()):
                    result = wd.main(["--task-id", "legacy", "--state", str(state),
                                      "--timeout", "10", "--", "synthetic-command"])
            self.assertEqual(result, 0)
            saved = json.loads(state.read_text())
            self.assertEqual(saved["attempts"], 3)
            self.assertEqual(saved["repairs_used"], 1)
            self.assertEqual(saved["history"][:2], history)

    def test_target_command_argument_terminators_are_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            received = root / "args.json"
            result = run_watchdog(root / "state.json", "argv", "--timeout", "10",
                cmd=[sys.executable, "-c",
                     f"import json,sys; open({str(received)!r}, 'w').write(json.dumps(sys.argv[1:]))",
                     "--", "-literal", "--"])
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(received.read_text()), ["--", "-literal", "--"])

    def test_zero_cash_ceiling_blocks_without_launching(self):
        with tempfile.TemporaryDirectory() as td, patch.object(wd.subprocess, "run") as run:
            with redirect_stderr(io.StringIO()):
                result = wd.main(["--task-id", "zero", "--state", str(Path(td) / "state.json"),
                                  "--timeout", "10", "--cash-spent=0", "--cash-cap=0",
                                  "--", "synthetic-command"])
            self.assertEqual(result, 2, "valid exhausted ceilings remain terminal stops")
            run.assert_not_called()

    def test_repair_pending_cannot_reopen_two_failed_attempts(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            record = {"ts": 1, "outcome": "failed", "elapsed_s": 0.1, "log_tail": "",
                      "failing_tests": [], "diff_hash": "a", "error": "failed"}
            original = json.dumps({"task_id": "bounded", "attempts": 2, "repairs_used": 1,
                                   "history": [record, dict(record, ts=2, diff_hash="b")],
                                   "repair_pending": True}).encode()
            state.write_bytes(original)
            with patch.object(wd.subprocess, "run") as run, redirect_stderr(io.StringIO()):
                result = wd.main(["--task-id", "bounded", "--state", str(state),
                                  "--timeout", "10", "--", "synthetic-command"])
            self.assertEqual(result, 3)
            run.assert_not_called()
            self.assertEqual(state.read_bytes(), original)

    def test_first_failed_attempt_after_success_can_consume_one_pending_repair(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state.json"
            history = [
                {"ts": 1, "outcome": "success", "elapsed_s": 0.1, "log_tail": ""},
                {"ts": 2, "outcome": "failed", "elapsed_s": 0.1, "log_tail": "",
                 "failing_tests": [], "diff_hash": "a", "error": "failed"},
            ]
            state.write_text(json.dumps({"task_id": "bounded", "attempts": 2, "repairs_used": 1,
                                         "history": history, "repair_pending": True}))
            with patch.object(wd.host_execution, "run", return_value=wd.host_execution.Result(0, "ok", "", 0.1, False)):
                with redirect_stdout(io.StringIO()):
                    result = wd.main(["--task-id", "bounded", "--state", str(state),
                                      "--timeout", "10", "--", "synthetic-command"])
            self.assertEqual(result, 0)
            saved = json.loads(state.read_text())
            self.assertEqual(saved["attempts"], 3)
            self.assertEqual(saved["repairs_used"], 1)
            self.assertFalse(saved["repair_pending"])

    def test_invalid_utf8_child_output_keeps_diagnostics_and_attempts(self):
        # Force the supervisor's default text codec to UTF-8, even on a Windows
        # machine whose locale codec would otherwise accept the synthetic byte.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for child_exit in (0, 1):
                with self.subTest(child_exit=child_exit):
                    state = root / f"state-{child_exit}.json"
                    command = [sys.executable, "-c",
                               "import os,sys; os.write(1,b'output-\\xff-tail'); "
                               "os.write(2,b'error-\\xff-tail'); " + f"sys.exit({child_exit})"]
                    result = subprocess.run(
                        [sys.executable, "-X", "utf8", str(TOOL), "--task-id", "bytes",
                         "--state", str(state), "--timeout", "10", "--allowance", "0", "--", *command],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
                    self.assertEqual(result.returncode, 0 if child_exit == 0 else 2,
                                     result.stdout + result.stderr)
                    self.assertNotIn("UnicodeDecodeError", result.stdout + result.stderr)
                    self.assertNotIn("Traceback", result.stdout + result.stderr)
                    saved = json.loads(state.read_text(encoding="utf-8"))
                    self.assertEqual(saved["attempts"], 1)
                    self.assertEqual(saved["history"][0]["outcome"], "success" if child_exit == 0 else "failed")
                    self.assertIn("output-\ufffd-tail", saved["history"][0]["log_tail"])
                    if child_exit == 1:
                        self.assertIn("error-\ufffd-tail", saved["history"][0]["log_tail"])
                        package = json.loads((root / f"state-{child_exit}.blocked.json").read_text(encoding="utf-8"))
                        self.assertIn("output-\ufffd-tail", package["log_tail"])
                        self.assertIn("error-\ufffd-tail", package["log_tail"])

    # H8 (pure, fastest first) ------------------------------------------------
    def test_h8_timeout_equality_expires(self):
        self.assertTrue(wd.timed_out(started=0.0, now=10.0, limit_s=10.0))
        self.assertTrue(wd.timed_out(started=0.0, now=10.1, limit_s=10.0))
        self.assertFalse(wd.timed_out(started=0.0, now=9.9, limit_s=10.0))

    def test_h8_repair_allowance_boundary(self):
        self.assertTrue(wd.repair_allowed(repairs_used=0, allowance=1))
        self.assertFalse(wd.repair_allowed(repairs_used=1, allowance=1))

    def test_h8_safety_beats_free_repair(self):
        verdict, reason = wd.decide(repairs_used=0, allowance=1, prev=None,
                                    curr={"failing_tests": [], "diff_hash": "x", "error": "new"},
                                    calls_used=0, calls_limit=None, cash_spent=0.0,
                                    cash_cap=None, high_risk="privilege escalation signal")
        self.assertEqual(verdict, "blocked")
        self.assertIn("high-risk", reason)

    def test_h8_no_progress_beats_free_repair(self):
        prev = {"failing_tests": ["t1"], "diff_hash": "aa", "error": "boom"}
        curr = {"failing_tests": ["t1"], "diff_hash": "bb", "error": "other"}
        verdict, reason = wd.decide(repairs_used=0, allowance=1, prev=prev, curr=curr,
                                    calls_used=0, calls_limit=None, cash_spent=0.0, cash_cap=None)
        self.assertEqual(verdict, "blocked")
        self.assertIn("no progress", reason)

    # H2 ----------------------------------------------------------------------
    def test_h2_success_exits_zero(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            r = run_watchdog(tdp / "s.json", "h2", "--timeout", "10",
                             cmd=[sys.executable, "-c", "print('ok')"])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            st = json.loads((tdp / "s.json").read_text())
            self.assertEqual(st["attempts"], 1)
            self.assertEqual(st["repairs_used"], 0)

    # H1 ----------------------------------------------------------------------
    def test_h1_timeout_kills_and_escalates(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            esc = tdp / "esc.json"
            r = run_watchdog(tdp / "s.json", "h1", "--timeout", "0.3",
                             "--escalation-out", str(esc), cmd=SLEEP5, timeout=60.0)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("blocked", r.stderr)
            self.assertIn("timeout", r.stderr.lower())
            pkg = json.loads(esc.read_text())
            self.assertEqual(pkg["status"], "blocked")
            self.assertIn("timeout", pkg["reason"].lower())

    # H3 ----------------------------------------------------------------------
    def test_h3_one_repair_total_then_cap(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            st = tdp / "s.json"
            first = run_watchdog(st, "h3", "--timeout", "10", "--diff-hash", "aaa",
                                 "--error", "first boom",
                                 "--escalation-out", str(tdp / "e1.json"),
                                 cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
            mid = json.loads(st.read_text())
            self.assertEqual(mid["repairs_used"], 1)
            second = run_watchdog(st, "h3", "--timeout", "10", "--diff-hash", "bbb",
                                  "--error", "second boom",
                                  "--escalation-out", str(tdp / "e2.json"),
                                  cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(second.returncode, 2, second.stdout + second.stderr)
            self.assertIn("repair allowance exhausted", second.stderr)
            self.assertIn("R01/R02/R03", second.stderr)
            pkg = json.loads((tdp / "e2.json").read_text())
            self.assertIn("repair allowance exhausted", pkg["reason"])

    # H4 ----------------------------------------------------------------------
    def test_h4_same_failing_tests_escalate(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            st = tdp / "s.json"
            run_watchdog(st, "h4a", "--timeout", "10", "--failing-tests", "t1,t2",
                         "--diff-hash", "aa", "--error", "e1",
                         cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            r = run_watchdog(st, "h4a", "--timeout", "10", "--failing-tests", "t1,t2",
                             "--diff-hash", "zz", "--error", "e2",
                             "--escalation-out", str(tdp / "esc.json"),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("same failing tests", r.stderr)

    def test_h4_repeated_error_escalates(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            st = tdp / "s.json"
            run_watchdog(st, "h4b", "--timeout", "10", "--diff-hash", "aa", "--error", "boom-x",
                         cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            r = run_watchdog(st, "h4b", "--timeout", "10", "--diff-hash", "bb", "--error", "boom-x",
                             "--escalation-out", str(tdp / "esc.json"),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2)
            self.assertIn("repeated identical error", r.stderr)

    def test_h4_identical_diff_escalates(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            st = tdp / "s.json"
            run_watchdog(st, "h4c", "--timeout", "10", "--diff-hash", "same", "--error", "e1",
                         cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            r = run_watchdog(st, "h4c", "--timeout", "10", "--diff-hash", "same", "--error", "e2",
                             "--escalation-out", str(tdp / "esc.json"),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2)
            self.assertIn("no meaningful file changes", r.stderr)

    # H5 ----------------------------------------------------------------------
    def test_h5_counters_survive_restart(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            st = tdp / "s.json"
            run_watchdog(st, "h5", "--timeout", "10", "--diff-hash", "a", "--error", "e1",
                         cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            before = json.loads(st.read_text())
            # a fresh process with the same state file sees the consumed repair
            r = run_watchdog(st, "h5", "--timeout", "10", "--diff-hash", "b", "--error", "e2",
                             "--escalation-out", str(tdp / "esc.json"),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            after = json.loads(st.read_text())
            self.assertEqual(r.returncode, 2)
            self.assertEqual(before["repairs_used"], 1)
            self.assertEqual(after["repairs_used"], 1, "restart must never grant a fresh allowance")
            self.assertEqual(after["attempts"], 2)

    # H6 ----------------------------------------------------------------------
    def test_h6_escalation_package_has_hitl_fields(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            brief = tdp / "brief.json"
            brief.write_text(json.dumps({"objective": "fix t", "attempts": 1}))
            decision = tdp / "decision.json"
            decision.write_text(json.dumps({"Route": "delegate", "HumanGate": "none"}))
            st = tdp / "s.json"
            run_watchdog(st, "h6", "--timeout", "10", "--diff-hash", "a", "--error", "e1",
                         cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            esc = tdp / "pkg.json"
            r = run_watchdog(st, "h6", "--timeout", "10", "--brief", str(brief),
                             "--decision", str(decision), "--diff-hash", "b", "--error", "e2",
                             "--diff-ref", "abc123", "--pr-url", "https://example.test/pr/1",
                             "--escalation-out", str(esc),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"])
            self.assertEqual(r.returncode, 2)
            pkg = json.loads(esc.read_text())
            self.assertEqual(pkg["status"], "blocked")
            self.assertEqual(pkg["task_id"], "h6")
            self.assertEqual(pkg["brief"]["objective"], "fix t")
            self.assertEqual(pkg["decision"]["HumanGate"], "none")
            self.assertTrue(pkg["attempt_history"], "complete attempt history required")
            self.assertEqual(pkg["diff_ref"], "abc123")
            self.assertIn("/pr/1", pkg["pr_url"])
            self.assertEqual(pkg["actions"], [])
            self.assertFalse(pkg["human_requested"])

    # H7 ----------------------------------------------------------------------
    def test_h7_ceilings_and_safety_escalate_without_running(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            marker = tdp / "ran.txt"
            # calls ceiling: the payload would create the marker if it ran
            r = run_watchdog(tdp / "s1.json", "h7a", "--timeout", "10",
                             "--calls-used", "4", "--calls-limit", "4",
                             "--escalation-out", str(tdp / "e1.json"),
                             cmd=[sys.executable, "-c",
                                  f"open({str(marker)!r}, 'w').write('ran')"])
            self.assertEqual(r.returncode, 2)
            self.assertFalse(marker.exists(), "ceiling must block before dispatch")
            # high-risk signal likewise
            r2 = run_watchdog(tdp / "s2.json", "h7b", "--timeout", "10",
                              "--high-risk", "data deletion signal",
                              "--escalation-out", str(tdp / "e2.json"),
                              cmd=[sys.executable, "-c", "print('should not run')"])
            self.assertEqual(r2.returncode, 2)
            self.assertIn("high-risk", r2.stderr)


    def test_explicit_human_request_preserves_manual_stop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "ran.txt"
            package = root / "stop.json"
            result = run_watchdog(root / "state.json", "manual", "--timeout", "10",
                                  "--human-requested", "--gate-raised",
                                  "--escalation-out", str(package),
                                  cmd=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"])
            self.assertEqual(result.returncode, 2)
            self.assertFalse(marker.exists())
            doc = json.loads(package.read_text())
            self.assertEqual(doc["status"], "needs-human")
            self.assertTrue(doc["human_requested"])
            self.assertIn("Approve", doc["actions"])

    def test_allowance_cannot_override_one_repair_contract(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "ran.txt"
            result = run_watchdog(root / "state.json", "invalid", "--timeout", "10",
                                  "--allowance", "2",
                                  cmd=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"])
            self.assertEqual(result.returncode, 3)
            self.assertFalse(marker.exists())

    def test_terminal_repair_failure_blocks_next_launch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state.json"
            fail = [sys.executable, "-c", "import sys; sys.exit(1)"]
            self.assertEqual(run_watchdog(state, "bounded", "--timeout", "10", "--diff-hash", "a", cmd=fail).returncode, 1)
            self.assertEqual(run_watchdog(state, "bounded", "--timeout", "10", "--diff-hash", "b", cmd=fail).returncode, 2)
            marker = root / "ran.txt"
            result = run_watchdog(state, "bounded", "--timeout", "10",
                                  cmd=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"])
            self.assertEqual(result.returncode, 2)
            self.assertFalse(marker.exists())

    def test_terminal_timeout_and_gate_survive_restart(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name, flags, command in (
                ("timeout", ["--timeout", "0.1"], [sys.executable, "-c", "import time; time.sleep(10)"]),
                ("gate", ["--timeout", "10", "--gate-raised"], [sys.executable, "-c", "print('must not run')"]),
            ):
                with self.subTest(name=name):
                    state = root / f"{name}.json"
                    stopped = run_watchdog(state, name, *flags, cmd=command)
                    self.assertEqual(stopped.returncode, 2, stopped.stdout + stopped.stderr)
                    before = json.loads(state.read_text())
                    self.assertTrue(before["terminal_reason"])
                    marker = root / f"{name}.txt"
                    resumed = run_watchdog(state, name, "--timeout", "10",
                        cmd=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"])
                    self.assertEqual(resumed.returncode, 2, resumed.stdout + resumed.stderr)
                    self.assertFalse(marker.exists(), "terminal stop must persist without repeating caller flags")
                    self.assertEqual(json.loads(state.read_text())["attempts"], before["attempts"])

    def test_logs_are_redacted_before_state_and_package_writes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "state.json"
            package = root / "stop.json"
            fixture = "ghp_" + "a" * 36
            result = run_watchdog(state, "redacted", "--timeout", "10", "--allowance", "0",
                                  "--escalation-out", str(package),
                                  cmd=[sys.executable, "-c", "import sys; print('ghp_' + 'a'*36); sys.exit(1)"])
            self.assertEqual(result.returncode, 2)
            for text in (state.read_text(), package.read_text(), result.stdout, result.stderr):
                self.assertNotIn(fixture, text, "synthetic credential reached a writer")



# Child output and console lines under an ASCII locale --------------------------------------------------------------
# LC_ALL=C with Python's UTF-8 safeguards off makes the locale codec ASCII. host_execution decoded the kept output with
# that codec and errors="replace", so every non-ASCII character a command printed reached .stdout, .stderr, the state
# file's log_tail and the escalation package as U+FFFD; and host_watchdog's stderr lines (Python's backslashreplace)
# printed a path's surrogate escapes as \udcXX instead of the path's own bytes.
ASCII_LOCALE = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
UTF8_LOCALE = {"PYTHONUTF8": "1"}
import os  # noqa: E402 (here, not with the imports above, so this block stays apart from theirs)
PRINTS = ("import os; os.write(1, b'caf\\xc3\\xa9 \\xe2\\x80\\x94 \\xe6\\x97\\xa5 ok\\n'); "
          "os.write(2, b'err \\xc3\\xa9 \\xff \\xc3 end\\n')")
PROBE = ("import json, sys; sys.path.insert(0, sys.argv[1]); import host_execution as he; "
         "r = he.run([sys.executable, '-c', sys.argv[2]], 30); "
         "print(json.dumps({'rc': r.returncode, 'out': r.stdout, 'err': r.stderr}))")


# safe_print in a child: plain, non-ASCII, a surrogate-escaped path (b"\xff" is never valid, so every POSIX Python holds
# it as \udcff), plain; on stdout and stderr, both pipes (block-buffered, so an unflushed text layer shows as disorder)
SAFE_PRINT = ("import os, sys; sys.path.insert(0, sys.argv[1]); import host_watchdog as wd\n"
              "for f in (sys.stdout, sys.stderr):\n"
              "    for line in ('one', 'two \\N{EM DASH} \\N{CJK UNIFIED IDEOGRAPH-65E5}', 'path ' + os.fsdecode(b'st\\xff'), 'three'):\n"
              "        wd.safe_print(line, file=f)\n")

def in_locale(argv: list, settings: dict, **kw) -> subprocess.CompletedProcess:
    # PYTHONUNBUFFERED is kept: the order test (L4) must hold with the children's streams buffered and unbuffered
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LC_", "LANG", "PYTHON")) or k == "PYTHONUNBUFFERED"}
    env.update(settings)
    return subprocess.run(argv, capture_output=True, timeout=120, env=env, cwd=REPO, **kw)


@unittest.skipIf(sys.platform == "win32", "the C locale and its ASCII codec are POSIX's")
class AsciiLocale(unittest.TestCase):

    def probe(self, settings: dict) -> dict:
        done = in_locale([sys.executable, "-c", PROBE, str(REPO / "tools"), PRINTS], settings)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.decode("ascii").strip().splitlines()[-1])

    def argument(self, arg: bytes) -> str:
        """arg as a Python under the ASCII locale holds it in sys.argv."""
        done = in_locale([sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1]))", arg], ASCII_LOCALE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_l1_non_ascii_utf8_output_survives_into_stdout_and_stderr(self):
        r = self.probe(ASCII_LOCALE)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["out"], "caf\u00e9 \u2014 \u65e5 ok\n")
        self.assertEqual(r["err"], "err \u00e9 \ufffd \ufffd end\n")

    def test_l2_invalid_bytes_are_replaced_and_a_utf8_locale_is_unchanged(self):
        expected = {"rc": 0, "out": b"caf\xc3\xa9 \xe2\x80\x94 \xe6\x97\xa5 ok\n".decode("utf-8", "replace"),
                    "err": b"err \xc3\xa9 \xff \xc3 end\n".decode("utf-8", "replace")}
        self.assertEqual(self.probe(UTF8_LOCALE), expected)  # what subprocess's text mode gives under UTF-8
        self.assertEqual(self.probe(ASCII_LOCALE), expected)

    def test_l3_the_watchdog_keeps_the_text_in_its_state_and_package_and_prints_what_it_was_given(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            name = b"st\xc3\xa9"  # a path whose bytes are not ASCII: under C it reaches Python as surrogate escapes
            child = [sys.executable, "-c", PRINTS + "; raise SystemExit(1)"]
            done = in_locale([sys.executable, str(TOOL), "--task-id", "t", "--state", bytes(root) + b"/" + name + b".json",
                              "--timeout", "30", "--allowance", "0", "--", *child], ASCII_LOCALE)
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            self.assertNotIn(b"Traceback", done.stdout + done.stderr)
            # the path as given: its own bytes where Python holds it as surrogate escapes (Linux); on macOS, which
            # decodes the command line as UTF-8 whatever the locale, a real non-ASCII character, escaped like the rest
            shown = name if self.argument(name) != "st\u00e9" else b"st\\xe9"
            self.assertIn(b"package: " + bytes(root) + b"/" + shown + b".blocked.json", done.stderr)
            self.assertNotIn(b"\\udc", done.stderr)
            self.assertIn(b"blocked \\u2014 ", done.stderr)  # what an ASCII console cannot hold, escaped, not dropped
            state = json.loads(Path(os.fsdecode(bytes(root) + b"/" + name + b".json")).read_text(encoding="utf-8"))
            package = json.loads(Path(os.fsdecode(bytes(root) + b"/" + name + b".blocked.json")).read_text(encoding="utf-8"))
            for tail in (state["history"][0]["log_tail"], package["log_tail"]):
                self.assertIn("caf\u00e9 \u2014 \u65e5 ok\n", tail)
                self.assertIn("err \u00e9 \ufffd \ufffd end\n", tail)
            # and stdout: a completed task's non-ASCII id prints as its own bytes (Linux, as before); on macOS it is a
            # real character, escaped (before, it raised UnicodeEncodeError there after the task had run)
            done = in_locale([sys.executable, str(TOOL), "--task-id", b"caf\xc3\xa9", "--state", str(root / "s.json"),
                              "--timeout", "30", "--", sys.executable, "-c", "pass"], ASCII_LOCALE)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            shown = b"caf\xc3\xa9" if self.argument(b"caf\xc3\xa9") != "caf\u00e9" else b"caf\\xe9"
            self.assertIn(b"task " + shown + b" completed", done.stdout)
            self.assertEqual(done.stderr, b"")

    def test_l4_escaped_lines_keep_their_order_among_plain_ones_on_an_ascii_pipe(self):
        done = in_locale([sys.executable, "-c", SAFE_PRINT, str(REPO / "tools")], ASCII_LOCALE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        expected = b"one\ntwo \\u2014 \\u65e5\npath st\xff\nthree\n"
        self.assertEqual(done.stdout, expected)
        self.assertEqual(done.stderr, expected)

    def test_l5_a_utf8_console_gets_the_same_bytes_and_a_lone_surrogate_is_never_printable(self):
        # a UTF-8 console as en_US.UTF-8 gives one: strict stdout (C.UTF-8 alone gets surrogateescape from Python, and
        # not every machine has en_US.UTF-8); stderr keeps its fixed backslashreplace
        utf8 = {"LC_ALL": "C.UTF-8", "PYTHONUTF8": "0", "PYTHONIOENCODING": "utf-8:strict"}
        seen = in_locale([sys.executable, "-c", "import sys; print(sys.stdout.encoding, sys.stdout.errors, "
                          "sys.stderr.encoding, sys.stderr.errors)"], utf8)
        self.assertEqual(seen.stdout.split(), [b"utf-8", b"strict", b"utf-8", b"backslashreplace"], seen.stderr)
        done = in_locale([sys.executable, "-c", SAFE_PRINT, str(REPO / "tools")], utf8)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # the non-ASCII line exactly as print() wrote it before; the path as its own bytes, where stdout raised
        # UnicodeEncodeError (strict) and stderr printed \udcff (backslashreplace)
        expected = "one\ntwo \N{EM DASH} \N{CJK UNIFIED IDEOGRAPH-65E5}\n".encode("utf-8") + b"path st\xff\nthree\n"
        self.assertEqual(done.stdout, expected)
        self.assertEqual(done.stderr, expected)


    def test_l7_a_key_beside_kept_non_ascii_output_is_still_redacted(self):
        # what L1 keeps (a letter such as an e-acute, no longer U+FFFD) is a word character to the redaction's \b, so
        # an sk- key the command wrote right after one reached the state file and the package unredacted
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            key_bytes = b"sk-" + b"Q" * 30
            child = [sys.executable, "-c", "import os; os.write(1, b'cl\\xc3\\xa9' + b'sk-' + b'Q' * 30 + b'\\n'); "
                     "raise SystemExit(1)"]
            done = in_locale([sys.executable, str(TOOL), "--task-id", "t", "--state", str(root / "s.json"),
                              "--timeout", "30", "--allowance", "0", "--", *child], ASCII_LOCALE)
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            for name in ("s.json", "s.blocked.json"):
                with self.subTest(file=name):
                    data = (root / name).read_bytes()
                    self.assertNotIn(key_bytes, data)
                    self.assertIn(b"[REDACTED-generic-sk-key]", data)
                    tail = json.loads(data.decode("utf-8"))
                    tail = tail["log_tail"] if "log_tail" in tail else tail["history"][0]["log_tail"]
                    self.assertIn("cl\N{LATIN SMALL LETTER E WITH ACUTE}[REDACTED-generic-sk-key]", tail)


class OtherEncodings(unittest.TestCase):
    """host_execution's promise beside L1: every encoding but ASCII decodes the kept output as before (T1)."""

    def test_l9_a_non_ascii_text_encoding_is_used_as_before(self):
        sys.path.insert(0, str(REPO / "tools"))
        try:
            import host_execution as he
        finally:
            sys.path.pop(0)
        data = bytes(range(0x20, 0x7f)) + bytes(range(0x80, 0x100)) + "caf\N{LATIN SMALL LETTER E WITH ACUTE}".encode("utf-8")
        for encoding in ("cp1252", "latin-1", "shift_jis", "utf-8"):
            with self.subTest(encoding=encoding), patch.object(he, "_text_encoding", return_value=encoding):
                self.assertEqual(he._output_encoding(), encoding)
                self.assertEqual(he._decode(data), data.decode(encoding, "replace").replace("\r\n", "\n").replace("\r", "\n"))
        with patch.object(he, "_text_encoding", return_value="ANSI_X3.4-1968"):
            self.assertEqual(he._output_encoding(), "utf-8")

class ConsoleStreams(unittest.TestCase):
    """safe_print on streams that are not a console's: no bytes underneath, no encoding, or no stream at all."""

    def test_l6_a_stream_without_bytes_gets_escapes_and_nothing_raises(self):
        class AsciiWrapper:  # a text stream with an encoding and no .buffer, which raises on what it cannot hold
            encoding = "ascii"

            def __init__(self):
                self.parts = []

            def write(self, s):
                self.parts.append(s.encode("ascii").decode("ascii"))
                return len(s)

            def flush(self):
                pass

        wrapper = AsciiWrapper()
        wd.safe_print("a \N{EM DASH} b " + "st\udcff", file=wrapper)
        self.assertEqual("".join(wrapper.parts), "a \\u2014 b st\\udcff\n")
        plain = io.StringIO()  # no encoding: printed to as before
        wd.safe_print("a \N{EM DASH} b", file=plain)
        self.assertEqual(plain.getvalue(), "a \N{EM DASH} b\n")
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):  # pythonw
            wd.safe_print("a \N{EM DASH} b")
            wd.safe_print("a \N{EM DASH} b", file=sys.stderr)

    def test_l8_on_windows_a_lone_surrogate_is_escaped_not_written_as_a_byte(self):
        # Windows names files in UTF-16 (PEP 529: surrogatepass), so a lone U+DCFF in a name is a code unit of it, and
        # writing it as the byte 0xFF names another file. Branch only: os.name stands in for Windows, the stream for
        # its piped stderr (cp1252, backslashreplace); the real Windows console and argv are not modelled here.
        buf = io.BytesIO()
        stream = io.TextIOWrapper(buf, encoding="cp1252", errors="backslashreplace")
        with patch.object(wd.os, "name", "nt"):
            wd.safe_print("package: st" + chr(0xDCFF) + ".blocked.json", file=stream)
        stream.flush()
        self.assertNotIn(b"st\xff.", buf.getvalue())
        self.assertIn(b"st\\udcff.blocked.json", buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
