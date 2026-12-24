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
import contextlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "host_watchdog.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # site loader/sys-modules owned
    spec.loader.exec_module(mod)
    return mod


wd = _load("hdw", TOOL)
SLEEP5 = [sys.executable, "-c", "import time; time.sleep(5)"]


def run_watchdog(state: Path, task: str, *extra: str, cmd: list[str] | None = None,
                 cwd: Path | None = None, timeout: float = 60.0) -> subprocess.CompletedProcess:
    argv = [sys.executable, str(TOOL), "--task-id", task, "--state", str(state), *extra]
    tail = ["--", *cmd] if cmd is not None else []
    # the command: two lists, each bound once and never changed (GPT on 660c1df, F2)
    return subprocess.run(argv + tail, capture_output=True, text=True, timeout=timeout,
                          cwd=cwd or REPO)


def on_stderr(text: str) -> str:
    """text as a child Python writes it to a piped stderr in this environment: the locale's encoding, with what it
    cannot hold backslash-escaped (Python's fixed stderr error handler). Unchanged under UTF-8; under an ASCII locale
    with Python's UTF-8 mode off (LC_ALL=C, PYTHONUTF8=0) an em dash arrives as \\u2014."""
    encoding = locale.getpreferredencoding(False)
    return text.encode(encoding, "backslashreplace").decode(encoding)


def observed(log: list, target: str, fn):
    """fn, with each exception it raises recorded in log as (target, call number, errno or exception name) where the
    exception leaves fn: a witness, apart from the fault's own code, that an injected fault raised (GPT on 680fb49)."""
    calls = []

    def run(*a, **k):
        calls.append(1)
        try:
            return fn(*a, **k)
        except BaseException as e:
            log.append((target, len(calls), getattr(e, "errno", None) or type(e).__name__))
            raise  # no-act: what the fault raised, after it is recorded
    return run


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
                with self.subTest(flags=flags), patch.object(wd.subprocess, "run") as run:  # site wd-budget/run tripwire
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
                        cmd=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)])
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
                                          cmd=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)])
                    self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                    self.assertIn("FAIL-CLOSED", result.stderr)
                    self.assertFalse(marker.exists(), "the command ran")
                    self.assertFalse((root / "state.json").exists(), "an attempt was recorded")

    def test_a_usage_error_is_invalid_configuration_exit_3(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "ran.txt"
            ran = [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)]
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

        with tempfile.TemporaryDirectory() as td, patch.object(wd.os, "fsync", fsync):  # site wd-flush/fsync instrument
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
                return wd.host_execution.Result(0, "ran\n", "", 0.1, False)  # no-act: the result the site wd-in-flight/run substitutes; its removal is the site's

            with patch.object(wd.os, "fsync", fsync), patch.object(wd.host_execution, "run", run), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):  # site wd-in-flight/fsync instrument; site wd-in-flight/run act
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
                    redirect_stdout(io.StringIO()):  # site wd-note/run act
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
            with self.subTest(code=code, cleanup=result.exit_cleanup):  # a row per entry (GPT on eeed58f, F9)
                with tempfile.TemporaryDirectory() as td:
                    state = Path(td) / "state.json"
                    err = io.StringIO()

                    def run(cmd, timeout, cleanup_on_exit=False, _result=result):
                        seen.append(cleanup_on_exit)
                        return _result
                    with patch.object(wd.host_execution, "run", run), redirect_stderr(err), redirect_stdout(io.StringIO()):  # site wd-cleanup/run act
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
                with self.subTest(name=name), patch.object(wd.subprocess, "run") as run:  # site wd-invalid-state/run tripwire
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
                with self.subTest(original=original), patch.object(wd.subprocess, "run") as run:  # site wd-ambiguous-state/run tripwire
                    state.write_bytes(original)
                    with redirect_stderr(io.StringIO()):
                        result = wd.main(["--task-id", "validated", "--state", str(state),
                                          "--timeout", "10", "--", "synthetic-command"])
                    self.assertEqual(result, 3)
                    run.assert_not_called()
                    self.assertEqual(state.read_bytes(), original)

    def test_existing_directory_is_not_initialized_as_new_state(self):
        with tempfile.TemporaryDirectory() as td, patch.object(wd.subprocess, "run") as run:  # site wd-existing-dir/run tripwire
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
            with patch.object(wd.host_execution, "run", return_value=wd.host_execution.Result(0, "ok", "", 0.1, False)):  # site wd-legacy/run act -> with patch.object(wd.host_execution, "run", wd.host_execution.run):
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
                     "import json,sys; open(sys.argv[1], 'w').write(json.dumps(sys.argv[2:]))", str(received),
                     "--", "-literal", "--"])
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(received.read_text()), ["--", "-literal", "--"])

    def test_zero_cash_ceiling_blocks_without_launching(self):
        with tempfile.TemporaryDirectory() as td, patch.object(wd.subprocess, "run") as run:  # site wd-zero-cash/run tripwire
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
            with patch.object(wd.subprocess, "run") as run, redirect_stderr(io.StringIO()):  # site wd-repair-pending/run tripwire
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
            with patch.object(wd.host_execution, "run", return_value=wd.host_execution.Result(0, "ok", "", 0.1, False)):  # site wd-first-failed/run act -> with patch.object(wd.host_execution, "run", wd.host_execution.run):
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
                               "import os,sys; os.write(1,b'output-\\xff-tail'); "  # no-act: the command under supervision, its output under test
                               "os.write(2,b'error-\\xff-tail'); sys.exit(int(sys.argv[1]))", str(child_exit)]  # no-act: the command under supervision, its output under test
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
                        package = json.loads(wd.package_path(state, "blocked").read_text(encoding="utf-8"))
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
                                  "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)])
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
                                  cmd=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)])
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
                                  cmd=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)])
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
                                  cmd=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)])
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
                        cmd=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)])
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


class SupervisorPreflight(unittest.TestCase):
    """The predicates a dispatcher checks before it commits to a run (hosts/grok/dispatch.py supervisor_problem). GPT on
    7da420c: they must refuse what the watchdog would refuse, by the same paths and the same representation."""

    STATE = {"task_id": "t", "attempts": 0, "repairs_used": 0, "history": []}

    def test_timeout_problem_refuses_a_number_outside_float_range_cleanly(self):
        # F2: math.isfinite(10**400) raised OverflowError instead of refusing; the watchdog itself reads --timeout with
        # float(), which makes such a value inf, and refuses it
        for bad in (0, -5, 10 ** 400, -(10 ** 400), float("inf"), float("-inf"), float("nan"), None, "30"):
            with self.subTest(bad=repr(bad) if not isinstance(bad, int) or abs(bad) < 10 ** 20
                              else ("-" if bad < 0 else "") + "10**400"):
                self.assertEqual(wd.timeout_problem(bad), "--timeout must be > 0")
        for good in (30, 0.5):  # 10**300 is finite but longer than the executor can wait: refused, by the next test
            self.assertIsNone(wd.timeout_problem(good))
        r = run_watchdog(Path(tempfile.gettempdir()) / "unused-preflight-state.json", "t",
                         "--timeout", "1" + "0" * 400, cmd=[sys.executable, "-c", "pass"])
        self.assertEqual(r.returncode, 3, r.stderr)  # the watchdog's own refusal of the same value: unchanged
        self.assertIn("--timeout must be > 0", r.stderr)

    def _fixtures(self):
        """(label, prepare(dir, state)) for the paths save_state creates or replaces before a launch."""
        import os

        def tmp_dir(d, s):
            (d / (s.name + ".tmp")).mkdir()

        def state_dir(d, s):
            s.mkdir()

        def tmp_regular(d, s):
            (d / (s.name + ".tmp")).write_text("left by a crash")  # no-act: a fixture, prepared before the call

        def tmp_readonly(d, s):
            t = d / (s.name + ".tmp")
            t.write_text("x")  # no-act: a fixture, prepared before the call
            os.chmod(t, 0o400)

        def dir_unreadable(d, s):
            os.chmod(d, 0o300)

        def dir_unwritable(d, s):
            os.chmod(d, 0o500)

        fx = [("fresh directory", lambda d, s: None), ("existing state", lambda d, s: s.write_text("{}")),  # no-act: a fixture, prepared before the call
              ("a leftover temporary file", tmp_regular), ("the temporary file is a directory", tmp_dir),
              ("the state is a directory", state_dir)]
        if os.name != "nt":
            fx += [("a read-only leftover temporary file", tmp_readonly),
                   ("a directory that cannot be read (its flush)", dir_unreadable),
                   ("a directory that cannot be written", dir_unwritable)]
        return fx

    def test_state_write_problem_agrees_with_save_state(self):
        # GPT on 7da420c, F1: the preflight probed a random sibling while save_state wrote a fixed <state>.tmp. Since
        # GPT on 1d5ac28 (F1) save_state writes a new, exclusively created sibling and renames it over the state; the
        # check creates one the same way. For each fixture the check's verdict must be save_state's, and an entry at
        # the old fixed name (a leftover file, a directory, a read-only file) obstructs neither.
        import os
        for label, prepare in self._fixtures():
            with self.subTest(label), tempfile.TemporaryDirectory() as td:
                d = Path(td) / "st"
                d.mkdir()
                s = d / "watchdog-state.json"
                prepare(d, s)
                try:
                    listing = sorted(p.name for p in d.iterdir()) if os.access(d, os.R_OK) else None
                    tmp = d / (s.name + ".tmp")
                    before = tmp.read_bytes() if tmp.is_file() and os.access(tmp, os.R_OK) else None
                    problem = wd.state_write_problem(s)
                    if listing is not None:  # the check leaves the directory as it found it
                        self.assertEqual(sorted(p.name for p in d.iterdir()), listing)
                    if before is not None:
                        self.assertEqual(tmp.read_bytes(), before)  # opened for writing, never truncated
                    try:
                        wd.save_state(s, self.STATE)
                        saved = None
                    except OSError as e:
                        saved = e
                    self.assertEqual(problem is None, saved is None, f"check: {problem!r}; save_state: {saved!r}")
                finally:
                    os.chmod(d, 0o700)

    @unittest.skipIf(sys.platform == "win32", "POSIX file types")
    def test_a_fifo_or_a_link_at_the_old_temporary_name_is_neither_opened_nor_written(self):
        # save_state's old open(<state>.tmp, "w") would block on a FIFO there and write through a symbolic link (the
        # check refused both). It no longer opens any existing name: the check passes, save_state succeeds, and both
        # entries are left as they were.
        import os
        import stat
        import threading
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s = d / "watchdog-state.json"
            tmp = d / (s.name + ".tmp")
            target = d / "elsewhere"
            target.write_text("keep")
            for make in (lambda: os.mkfifo(tmp), lambda: os.symlink(target, tmp)):
                make()
                box = {}

                def both():
                    box["p"] = wd.state_write_problem(s)
                    wd.save_state(s, self.STATE)
                    box["saved"] = True
                th = threading.Thread(target=both, daemon=True)
                th.start()
                th.join(10)
                self.assertFalse(th.is_alive(), "blocked on the entry at the old temporary name")
                self.assertIsNone(box["p"])
                self.assertTrue(box.get("saved"))
                self.assertEqual(target.read_text(), "keep")
                self.assertTrue(stat.S_ISFIFO(os.lstat(tmp).st_mode) or tmp.is_symlink())
                self.assertEqual(json.loads(s.read_text(encoding="utf-8")), self.STATE)
                tmp.unlink()

    @unittest.skipIf(sys.platform == "win32", "the sticky bit is POSIX")
    def test_state_write_problem_refuses_a_rename_the_sticky_bit_forbids(self):
        # rename() in a sticky directory needs the caller to own the file or the directory; ownership is faked, since
        # only root could create another user's file, and root is exempt from the rule
        import os
        import stat
        real_lstat = os.lstat
        me = 4242
        for owner, expect in ((me + 2, "sticky"), (me, None)):
            with self.subTest(owner=owner), tempfile.TemporaryDirectory() as td:
                d = Path(td)
                s = d / "watchdog-state.json"
                s.write_text("{}")
                os.chmod(d, 0o1777)

                def faked(real, name):
                    def call(p, *a, **k):
                        seen.add((name, Path(p)))  # what the check asked: the witness that it saw this owner
                        st = real(p, *a, **k)
                        uid = me + 1 if Path(p) == d else owner if Path(p) == s else me
                        return os.stat_result(tuple(st)[:4] + (uid,) + tuple(st)[5:10])  # no-act: the value the sites wd-sticky/* substitute; their removal is theirs
                    return call
                seen = set()
                try:
                    with patch.object(wd.os, "lstat", faked(real_lstat, "lstat")), patch.object(wd.os, "stat", faked(os.stat, "stat")), \
                            patch.object(wd.os, "geteuid", lambda: seen.add(("geteuid", None)) or me):  # site wd-sticky/lstat act; site wd-sticky/stat act; site wd-sticky/geteuid act
                        p = wd.state_write_problem(s)
                finally:
                    os.chmod(d, 0o700)
                # the check saw the faked owners of the state and the directory, and the faked euid (GPT on 8f6150e, F2)
                self.assertLessEqual({("lstat", s), ("stat", d), ("geteuid", None)}, seen, seen)
                if expect is None:
                    self.assertIsNone(p)
                else:
                    self.assertIn(expect, p or "")
                self.assertTrue(stat.S_ISREG(real_lstat(s).st_mode))

    def test_the_timeout_bound_is_the_longest_wait_the_executor_makes_on_every_platform(self):
        # GPT on d081534, F1: a finite --timeout such as 10**300 passed the predicate, and the supervisor's wait for it
        # (select.select on POSIX, after the reservation and the issued authorization) could not represent it
        import math
        import select
        import socket
        import threading
        he = wd.host_execution
        bound = he.TIMEOUT_MAX_S
        self.assertEqual(bound, 0xFFFFFFFE // 1000 - math.ceil(he.GRACE_S))  # Windows' longest wait less one grace
        self.assertEqual(bound, 4294965)
        self.assertIsNone(wd.timeout_problem(bound))  # the bound itself is accepted
        self.assertIsNone(wd.timeout_problem(30))
        for label, over in (("nextafter(bound)", math.nextafter(bound, math.inf)), ("bound + 1", bound + 1),
                            ("10**300", 10 ** 300), ("1e300", 1e300)):
            with self.subTest(over=label):  # one label per value: a case is its call site and its label
                self.assertIn(f"--timeout must be at most {bound} seconds", wd.timeout_problem(over))
        # the preflight's verdict for 1e300 against an isolated select, on a local socket pair that is already readable
        a, b = socket.socketpair()
        try:
            b.send(b"x")
            with self.assertRaises((OverflowError, ValueError, OSError)):
                select.select([a], [], [], 1e300)
            # every wait the executor makes for the longest accepted timeout takes it on this platform, without
            # blocking: select (POSIX, timeout plus one grace period), a finished thread's join (both)
            self.assertEqual(select.select([a], [], [], bound + he.GRACE_S)[0], [a])
        finally:
            a.close()
            b.close()
        t = threading.Thread(target=lambda: None)
        t.start()
        t.join(bound + he.GRACE_S)
        self.assertFalse(t.is_alive())
        if wd.os.name == "nt":  # Popen.wait: WaitForSingleObject in milliseconds, at most 0xFFFFFFFE
            p = subprocess.Popen([sys.executable, "-c", "pass"])
            while p.poll() is None:
                pass
            p.returncode = None  # make wait() ask Windows again, with the longest timeout  # site wd-timeout-bound/returncode owned
            self.assertEqual(p.wait(timeout=bound + he.GRACE_S), 0)
            # beyond the limit the wait is not honoured: for a process still running, a wait of 2**32 milliseconds is
            # refused (OverflowError) or ends at once (TimeoutExpired: the count wraps), where an honoured one would
            # block for 49.7 days. CI's Windows runner did not refuse the value (run 48028514355 on 6ec6bbb).
            live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            box = {}

            def over():
                try:
                    live.wait(timeout=4294967.296)
                    box["r"] = "returned"
                except Exception as e:  # recorded, asserted below
                    box["r"] = type(e).__name__
            th = threading.Thread(target=over, daemon=True)
            th.start()
            th.join(15)
            live.kill()
            live.wait()
            self.assertIn(box.get("r"), ("OverflowError", "TimeoutExpired"), "a wait beyond the limit was honoured")
        r = run_watchdog(Path(tempfile.gettempdir()) / "unused-preflight-state.json", "t",
                         "--timeout", str(bound + 1), cmd=[sys.executable, "-c", "pass"])
        self.assertEqual(r.returncode, 3, r.stderr)  # the watchdog refuses it itself, before its lock or state
        self.assertIn(f"--timeout must be at most {bound} seconds", r.stderr)

    @unittest.skipIf(sys.platform == "win32", "save_state flushes the directory on POSIX only")
    def test_state_write_problem_refuses_a_directory_the_filesystem_cannot_flush(self):
        # GPT on d081534, F2: opening the directory does not show that it can be flushed; a filesystem that answers a
        # directory fsync with EINVAL passed the check and failed save_state
        import errno
        import os
        import stat
        real = os.fsync

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EINVAL, "Invalid argument")  # act wd-dir-flush/raise raise
            return real(fd)
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "watchdog-state.json"
            with patch.object(wd.os, "fsync", fsync):  # site wd-dir-flush/fsync act
                problem = wd.state_write_problem(s)
                with self.assertRaises(OSError):
                    wd.save_state(s, self.STATE)
            self.assertIsNotNone(problem)
            self.assertIn("cannot be flushed", problem)
            s.unlink(missing_ok=True)
            self.assertIsNone(wd.state_write_problem(s))  # control: the same directory, flushed for real

    @unittest.skipIf(sys.platform == "win32", "save_state flushes the directory on POSIX only")
    def test_state_write_problem_closes_the_directory_when_its_flush_is_interrupted(self):
        # GPT on bd4bff0, F11: an interruption during the directory fsync left its descriptor open; it is closed
        # exactly once and the interruption still propagates
        import os
        import stat
        real_fsync, real_close = os.fsync, os.close
        dir_fds, closes = [], []

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                dir_fds.append(fd)
                raise KeyboardInterrupt  # act wd-dir-flush-interrupt/raise raise
            return real_fsync(fd)

        def close(fd):
            if fd in dir_fds:
                closes.append(fd)
            return real_close(fd)
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "watchdog-state.json"
            with patch.object(wd.os, "fsync", fsync), patch.object(wd.os, "close", close):  # site wd-dir-flush-interrupt/fsync act; site wd-dir-flush-interrupt/close instrument
                with self.assertRaises(KeyboardInterrupt):
                    wd.state_write_problem(s)
            self.assertEqual(len(dir_fds), 1)
            self.assertEqual(closes, dir_fds)  # closed, once
            with self.assertRaises(OSError):  # and no longer open
                os.fstat(dir_fds[0])
            self.assertEqual(list(Path(td).iterdir()), [])
            self.assertIsNone(wd.state_write_problem(s))  # control: the same directory, flushed for real


    def test_save_state_never_writes_through_another_name_for_an_existing_file(self):
        # GPT on 1d5ac28, F1 (P1): save_state opened the fixed <state>.tmp with truncation. A hard link there made the
        # save overwrite the file at the other name, or truncate the previous state in place before the rename.
        import os
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s = d / "watchdog-state.json"
            tmp = d / (s.name + ".tmp")
            other = d / "elsewhere.txt"
            other.write_bytes(b"another file\n")
            try:
                os.link(other, tmp)
            except OSError as e:
                self.skipTest(f"no hard links here ({e})")
            self.assertIsNone(wd.state_write_problem(s))
            wd.save_state(s, self.STATE)
            self.assertEqual(other.read_bytes(), b"another file\n")  # the other file, byte for byte
            self.assertEqual(tmp.read_bytes(), b"another file\n")
            self.assertEqual(json.loads(s.read_text(encoding="utf-8")), self.STATE)
            # the previous state, aliased at the old temporary name and kept at a third name
            old = s.read_bytes()
            tmp.unlink()
            os.link(s, tmp)
            backup = d / "state.bak"
            os.link(s, backup)
            self.assertIsNone(wd.state_write_problem(s))
            wd.save_state(s, dict(self.STATE, attempts=1))
            self.assertEqual(backup.read_bytes(), old)  # the previous state's file, byte for byte
            self.assertEqual(tmp.read_bytes(), old)
            self.assertEqual(json.loads(s.read_text(encoding="utf-8"))["attempts"], 1)
            self.assertEqual(sorted(p.name for p in d.iterdir()), sorted([s.name, tmp.name, other.name, backup.name]))

    def _bounded(self, fn, seconds=10):
        """fn() in a thread: {"r": result} or {"e": exception}; fails the test instead of hanging on a blocking open."""
        import threading
        box = {}

        def go():
            try:
                box["r"] = fn()
            except BaseException as e:  # SystemExit included: load_state reports with it
                box["e"] = e
        th = threading.Thread(target=go, daemon=True)
        th.start()
        th.join(seconds)
        self.assertFalse(th.is_alive(), "blocked on a FIFO")
        return box

    @unittest.skipIf(sys.platform == "win32", "FIFOs are POSIX")
    def test_a_fifo_at_the_lock_or_the_state_is_refused_without_blocking(self):
        # GPT on 1d5ac28, F3: _TaskLock opened <state>.lock and load_state read the state with blocking opens; a FIFO
        # with no writer at either path made the supervisor (and the dispatch preflight) wait forever
        import os
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "watchdog-state.json"
            os.mkfifo(s.with_name(s.name + ".lock"))
            lock = wd._TaskLock(s)
            self.assertEqual(self._bounded(lock.acquire).get("r"), wd._TaskLock.FAILED)
            self.assertIn("not a regular file", lock.error)
            r = run_watchdog(s, "t", "--timeout", "5", cmd=[sys.executable, "-c", "pass"], timeout=30)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("cannot lock", r.stderr)
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "watchdog-state.json"
            os.mkfifo(s)
            e = self._bounded(lambda: wd.load_state(s, "t")).get("e")
            self.assertIsInstance(e, SystemExit)
            self.assertIn("not a regular file", str(e))
            r = run_watchdog(s, "t", "--timeout", "5", cmd=[sys.executable, "-c", "pass"], timeout=30)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("invalid", r.stderr)

    @unittest.skipIf(sys.platform == "win32", "FIFOs are POSIX")
    def test_the_escalation_package_neither_reads_nor_writes_through_a_fifo_or_a_link(self):
        # the same sweep for the package the supervisor writes when it stops (by default beside the state): its brief
        # and decision were read with read_text, and the package written with write_text, both blocking on a FIFO
        # and the write following a hard or symbolic link
        import os
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s = d / "state.json"
            brief = d / "brief.json"
            os.mkfifo(brief)
            out = d / "stop.json"
            other = d / "elsewhere.json"
            other.write_text("keep")
            os.link(other, out)
            r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", "--brief", str(brief),
                             "--escalation-out", str(out), cmd=[sys.executable, "-c", "import sys; sys.exit(1)"],
                             timeout=30)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["brief"], {"_unparsed_path": str(brief)})
            self.assertEqual(other.read_text(), "keep")
            out.unlink()
            os.mkfifo(out)
            s.unlink()
            r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", "--escalation-out", str(out),
                             cmd=[sys.executable, "-c", "import sys; sys.exit(1)"], timeout=30)
            self.assertEqual(r.returncode, 2, r.stderr)  # the FIFO is replaced by the package, never opened
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["status"], "blocked")


    @unittest.skipIf(sys.platform == "win32", "POSIX modes")
    def test_a_replaced_report_or_state_is_never_more_open_than_before(self):
        # GPT on a723774, F1 (P1): the new sibling took the umask's mode (0644 under umask 022) and was renamed over an
        # owner-only report, which can hold the brief, the decision and the log tail
        import os
        import stat
        fail = [sys.executable, "-c", "import sys; sys.exit(1)"]
        old_umask = os.umask(0o022)
        try:
            with tempfile.TemporaryDirectory() as td:
                d = Path(td)
                s = d / "state.json"
                out = d / "stop.json"
                out.write_text("{}")
                os.chmod(out, 0o600)
                for _ in range(2):  # the second run stops the stopped task again and replaces the report again
                    r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", "--escalation-out", str(out),
                                     cmd=fail)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(s).st_mode), 0o600)  # the state: owner-only
                os.chmod(out, 0o400)  # narrower than the default: kept
                r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", "--escalation-out", str(out), cmd=fail)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o400)
                default = wd.package_path(s, "blocked")  # a new report beside the state: owner-only from the start
                r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", cmd=fail)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(stat.S_IMODE(os.stat(default).st_mode), 0o600)
        finally:
            os.umask(old_umask)

    @unittest.skipIf(sys.platform == "win32", "Windows limits the whole path, not one name")
    def test_a_state_or_report_name_near_the_component_limit_is_written(self):
        # GPT on a723774, F3: the temporary name appended the pid and 16 hex to the whole state name, so a 240-byte
        # state name (its lock and report fit in 255) failed with ENAMETOOLONG
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s = d / ("s" * 235 + ".json")  # 240 bytes; the lock is 245 and the default report 248
            self.assertIsNone(wd.state_write_problem(s))
            wd.save_state(s, self.STATE)
            self.assertEqual(json.loads(s.read_text(encoding="utf-8")), self.STATE)
            fail = [sys.executable, "-c", "import sys; sys.exit(1)"]
            r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", cmd=fail)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertTrue(wd.package_path(s, "blocked").is_file())
            out = d / ("p" * 250 + ".json")  # an explicit report name of 255 bytes
            r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", "--escalation-out", str(out), cmd=fail)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertTrue(out.is_file())
            self.assertEqual(sorted(p.name for p in d.iterdir() if p.name.endswith(".tmp")), [])

    @unittest.skipIf(sys.platform == "win32", "creating a symbolic link needs a privilege on Windows")
    def test_a_link_at_the_lock_is_refused_and_never_followed(self):
        # GPT on a723774, F4: _TaskLock opened <state>.lock with O_CREAT through links, so a dangling symbolic link
        # there made the supervisor (and the dispatch preflight) create its target
        import os
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s = d / "state.json"
            target = d / "made-through-the-link"
            os.symlink(target, s.with_name(s.name + ".lock"))
            lock = wd._TaskLock(s)
            self.assertEqual(lock.acquire(), wd._TaskLock.FAILED)
            self.assertIn("link", lock.error)
            self.assertFalse(os.path.lexists(target))
            r = run_watchdog(s, "t", "--timeout", "5", cmd=[sys.executable, "-c", "pass"], timeout=30)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertFalse(os.path.lexists(target))
            target.write_text("")  # a link to an existing file is refused too
            self.assertEqual(wd._TaskLock(s).acquire(), wd._TaskLock.FAILED)


    @unittest.skipIf(sys.platform == "win32", "POSIX modes")
    def test_state_write_problem_narrows_its_sibling_as_save_state_does(self):
        # GPT on 26570ad, 4: a 0400 state needs fchmod on the new sibling (the save keeps the mode); where fchmod is
        # denied the preflight passed and the real save failed, after the dispatch had reserved the decision
        import os
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "state.json"
            wd.save_state(s, self.STATE)
            os.chmod(s, 0o400)

            def deny(fd, mode):
                raise PermissionError(1, "Operation not permitted")  # act wd-fchmod/raise raise
            with patch.object(wd.os, "fchmod", deny):  # site wd-fchmod/fchmod act
                problem = wd.state_write_problem(s)
                with self.assertRaises(OSError):
                    wd.save_state(s, self.STATE)
            self.assertIsNotNone(problem)
            self.assertIn("mode", problem)
            self.assertIsNone(wd.state_write_problem(s))  # control: the same file, fchmod allowed
            self.assertEqual(sorted(p.name for p in Path(td).iterdir()), ["state.json"])  # no sibling left

    @unittest.skipIf(sys.platform == "win32", "Windows limits the whole path, not one name")
    def test_the_default_report_of_a_long_state_name_is_published(self):
        # GPT on 26570ad, 6: a 249-byte state name (its lock is 254 bytes) gave a 257-byte default report name, and the
        # report failed with ENAMETOOLONG after the task had run
        import os
        fail = [sys.executable, "-c", "import sys; sys.exit(1)"]
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / ("s" * 244 + ".json")
            for status, extra in (("blocked", ()), ("needs-human", ("--human-requested",))):
                with self.subTest(status):
                    if s.exists():
                        s.unlink()
                    r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", *extra, cmd=fail)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    out = wd.package_path(s, status)
                    self.assertLessEqual(len(os.fsencode(out.name)), 255)
                    self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["status"], status)
                    self.assertIn(out, wd.supervisor_paths(s))
                    self.assertEqual(wd.package_path(s, status), out)  # deterministic
            short = Path(td) / "state.json"  # a name that fits keeps its stem whole
            self.assertRegex(wd.package_path(short, "blocked").name, r"^state\.blocked\.[0-9a-f]{16}\.json$")


    @unittest.skipIf(sys.platform == "win32", "Windows limits the whole path, not one name")
    def test_distinct_states_never_share_a_default_report(self):
        # GPT on cf46401, 2 (P1): a long state's shortened report name could be a shorter state's plain one (two .json
        # names of 249 and 247 bytes), and "work.json" and "work.state" shared one: the later report replaced the
        # earlier task's
        import hashlib
        long_stem = "s" * 244
        short_stem = "s" * 225 + "~" + hashlib.sha256(long_stem.encode()).hexdigest()[:16]
        fail = [sys.executable, "-c", "import sys; sys.exit(1)"]
        for a_name, b_name in ((long_stem + ".json", short_stem + ".json"), ("work.json", "work.state")):
            for status, extra in (("blocked", ()), ("needs-human", ("--human-requested",))):
                with self.subTest(a=a_name[:12], b=b_name[:12], status=status), tempfile.TemporaryDirectory() as td:
                    a, b = Path(td) / a_name, Path(td) / b_name
                    self.assertNotEqual(wd.package_path(a, status), wd.package_path(b, status))
                    for s in (a, b):
                        r = run_watchdog(s, "t", "--timeout", "5", "--allowance", "0", *extra, cmd=fail)
                        self.assertEqual(r.returncode, 2, r.stderr)
                    for s in (a, b):  # both reports kept, each where its own state names it
                        self.assertEqual(json.loads(wd.package_path(s, status).read_text(encoding="utf-8"))["status"],
                                         status)

    def test_the_default_report_fits_the_directorys_own_name_limit(self):
        # GPT on cf46401, 6: on a directory with a 143-byte name limit, a 136-byte state (its lock is 141) gave a
        # 144-byte report name; the limit is the directory's (os.pathconf PC_NAME_MAX), with 255 bytes as the fallback
        import errno
        import os
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / ("s" * 131 + ".json")
            with patch.object(wd.os, "pathconf", lambda path, name: 143, create=True):  # site wd-name-limit/pathconf-143 act
                for status in ("blocked", "needs-human"):
                    out = wd.package_path(s, status)
                    self.assertLessEqual(len(os.fsencode(out.name)), 143)
                    self.assertIn(out, wd.supervisor_paths(s))

            def unknown(path, name):
                raise OSError(errno.EINVAL, "Invalid argument")  # act wd-pathconf/raise raise -> return 255
            long, failures = Path(td) / ("s" * 244 + ".json"), []
            with patch.object(wd.os, "pathconf", observed(failures, "pathconf", unknown), create=True):  # not reported  # site wd-name-limit/pathconf-unknown act
                self.assertLessEqual(len(os.fsencode(wd.package_path(long, "blocked").name)), 255)
                self.assertEqual(wd._name_max(Path(td)), 255)
            self.assertEqual(failures, [("pathconf", 1, errno.EINVAL), ("pathconf", 2, errno.EINVAL)])  # the filesystem did not report it (GPT on 680fb49)


    def test_state_write_problem_refuses_and_removes_its_sibling_when_a_close_fails(self):
        # GPT on cf46401, 7: a close of the probe sibling that reported EIO skipped its removal, and the error escaped
        # the preflight instead of refusing
        import os
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "state.json"
            real, failed = os.close, []

            def close(fd):
                real(fd)
                if not failed:
                    failed.append(fd)
                    raise OSError(5, "Input/output error")  # act wd-probe-close/raise raise
            with patch.object(wd.os, "close", close):  # site wd-probe-close/close act
                try:
                    problem = wd.state_write_problem(s)
                except OSError as e:
                    problem = e
            self.assertIsInstance(problem, str)
            self.assertIn("Input/output error", problem)
            self.assertEqual(list(Path(td).iterdir()), [])  # the sibling it created is gone


    def test_state_write_problem_removes_its_sibling_when_interrupted(self):
        # GPT on c5e4566, F6: an interruption during the probe sibling's flush skipped both its close and its removal
        # (they followed the try block); each cleanup is attempted once, and the interruption is what is raised
        import os
        for where in ("fsync", "close"):
            with self.subTest(where), tempfile.TemporaryDirectory() as td:
                s = Path(td) / "state.json"
                real_fsync, real_close, real_new = os.fsync, os.close, wd._new_sibling
                sibling, closed = [], []

                def new_sibling(path):
                    fd, tmp = real_new(path)
                    sibling.append(fd)
                    return fd, tmp

                def fsync(fd):
                    if where == "fsync" and sibling and fd == sibling[0]:
                        raise KeyboardInterrupt  # act wd-sibling-interrupt/fsync-raise raise
                    return real_fsync(fd)

                def close(fd):
                    real_close(fd)
                    if sibling and fd == sibling[0]:
                        closed.append(fd)
                        if where == "close":
                            raise KeyboardInterrupt  # act wd-sibling-interrupt/close-raise raise
                with contextlib.ExitStack() as stack:
                    stack.enter_context(patch.object(wd, "_new_sibling", new_sibling))  # site wd-sibling-interrupt/new-sibling instrument
                    stack.enter_context(patch.object(wd.os, "close", close))  # site wd-sibling-interrupt/close act
                    if where == "fsync":  # only where the flush is interrupted (GPT on 8f6150e, F2)
                        stack.enter_context(patch.object(wd.os, "fsync", fsync))  # site wd-sibling-interrupt/fsync act
                    with self.assertRaises(KeyboardInterrupt):
                        wd.state_write_problem(s)
                self.assertEqual(closed, sibling)  # closed once
                self.assertEqual(list(Path(td).iterdir()), [])  # and removed

    def test_a_save_that_cannot_open_its_sibling_still_removes_it_when_the_close_fails(self):
        # GPT on c5e4566, F6 (the same pattern in _write_replacing): a failing close skipped the removal
        import os
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "state.json"
            real_close, real_fdopen = os.close, os.fdopen

            def close(fd):
                real_close(fd)
                raise OSError(5, "Input/output error")  # act wd-save-close/raise raise

            def fdopen(*a, **k):
                raise OSError(24, "Too many open files")  # act wd-save-fdopen/raise raise -> return real_fdopen(*a, **k)
            failures = []
            with patch.object(wd.os, "fdopen", observed(failures, "fdopen", fdopen)), \
                    patch.object(wd.os, "close", observed(failures, "close", close)):  # site wd-save/fdopen act; site wd-save/close act
                with self.assertRaisesRegex(OSError, "Too many open files"):  # the original error
                    wd.save_state(s, dict(SupervisorPreflight.STATE))
            self.assertEqual(failures, [("fdopen", 1, 24), ("close", 1, 5)])  # both faults raised, each once (GPT on 680fb49)
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_a_state_named_like_a_default_report_is_refused(self):
        # GPT on c5e4566, F4: "work.json"'s blocked report is "work.blocked.<16 hex>.json"; another task whose state was
        # that path had it replaced by work.json's escalation, which holds only work.json's lock. Report names are
        # reserved: a state named like one is refused, by the watchdog and by the preflight's predicate
        fail = [sys.executable, "-c", "import sys; sys.exit(1)"]
        ok = [sys.executable, "-c", "pass"]
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            a = d / "work.json"
            for status in ("blocked", "needs-human"):
                report = wd.package_path(a, status)
                tail = report.name[len("work"):]
                spellings = {  # the report's own name, and names a case-insensitive filesystem takes for it
                    "exact": report.name, "upper case": report.name.upper(),
                    "kelvin sign for k": "work" + tail.replace("k", "\u212a"),
                    "no stem": tail, "another stem": "other" + tail,
                }
                for label, name in spellings.items():
                    with self.subTest(status=status, spelling=label):
                        b = d / name
                        r = run_watchdog(b, "b", "--timeout", "5", cmd=ok)
                        self.assertEqual(r.returncode, 3, r.stderr)
                        self.assertIn("named like a default escalation report", r.stderr)
                        self.assertEqual(list(d.iterdir()), [])  # refused before its lock: nothing created
                        self.assertIn("named like a default escalation report", wd.state_name_problem(b))
            for status, extra in (("blocked", ()), ("needs-human", ("--human-requested",))):
                r = run_watchdog(a, "a", "--timeout", "5", "--allowance", "0", *extra, cmd=fail)
                self.assertEqual(r.returncode, 2, r.stderr)
                a.unlink()
            self.assertEqual(sorted(p.name for p in d.iterdir() if p.suffix == ".json"),
                             sorted(wd.package_path(a, st).name for st in ("blocked", "needs-human")))
            for name in ("work.blocked.json", "work.blocked.c35b.json", "blocked.c35b8a9e4d122e8c.json",
                         "work.blocked.c35b8a9e4d122e8c.json.bak", "work.failed.c35b8a9e4d122e8c.json"):
                with self.subTest(control=name):  # names that only resemble a report are states as before
                    self.assertIsNone(wd.state_name_problem(d / name))
                    r = run_watchdog(d / name, "c", "--timeout", "5", cmd=ok)
                    self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_directory_too_short_for_a_default_report_is_refused_before_the_command(self):
        # GPT on c5e4566, F5: shortening the stem to nothing could still leave a report name over the directory's
        # limit: at 32 bytes "s.json"'s needs-human report was 34 bytes, while the state, its lock and the 24-byte
        # sibling all fit. The supervisor now refuses such a directory before the command runs; the smallest limit it
        # accepts is the length of ".needs-human.<16 hex>.json", and there both reports are written
        import os
        minimum = len(os.fsencode(".needs-human." + "0" * 16 + ".json"))
        self.assertEqual(minimum, 34)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s, marker = d / "s.json", d / "ran"
            cmd = [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close(); sys.exit(1)", str(marker)]
            for limit in (32, minimum - 1):
                with self.subTest(limit=limit):  # the row first, then its site (GPT on eeed58f, F9)
                    with patch.object(wd.os, "pathconf", lambda p, n: limit, create=True):  # site wd-short-dir/pathconf act
                        for extra in ((), ("--human-requested",)):
                            rc = wd.main(["--task-id", "t", "--state", str(s), "--timeout", "10", "--allowance", "0",
                                          *extra, "--", *cmd])
                            self.assertEqual(list(d.iterdir()), [])  # nothing ran, nothing was created
                            self.assertEqual(rc, 3)
                        self.assertIn("too short for its default escalation report", wd.state_name_problem(s))
                        out = d / "out"  # an explicit --escalation-out needs no default name: the task runs
                        out.mkdir()
                        rc = wd.main(["--task-id", "t", "--state", str(s), "--timeout", "10", "--allowance", "0",
                                      "--escalation-out", str(out / "r.json"), "--", *cmd])
                        self.assertEqual(rc, 2)
                        self.assertTrue(marker.exists())
                        for f in (s, marker, out / "r.json", wd._TaskLock(s).path):
                            f.unlink()
                        out.rmdir()
            for status, extra in (("blocked", ()), ("needs-human", ("--human-requested",))):
                with self.subTest(status=status):  # the row first, then its site (GPT on eeed58f, F9)
                    with patch.object(wd.os, "pathconf", lambda p, n: minimum, create=True):  # site wd-short-dir/pathconf-minimum act
                        self.assertIsNone(wd.state_name_problem(s))
                        self.assertEqual(wd.os.pathconf(d, "PC_NAME_MAX"), minimum)  # the limit in force (F2)
                        if s.exists():
                            s.unlink()
                        rc = wd.main(["--task-id", "t", "--state", str(s), "--timeout", "10", "--allowance", "0",
                                      *extra, "--", *cmd])
                        self.assertEqual(rc, 2)
                        report = wd.package_path(s, status)
                        self.assertLessEqual(len(os.fsencode(report.name)), minimum)
                        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["status"], status)


class RepairExitCode(unittest.TestCase):
    """--repair-exit-code (owner decision 2026-12-08, option c): a caller that opts in names the one exit code that
    proves its command sent nothing (the Grok dispatcher's child: it closed its handoff before any request). With it,
    only that code makes a failed attempt repairable; every other failure is terminal. Without it, nothing changes.
    These run on Linux, macOS and Windows (the watchdog-containment job)."""

    CODE = 6

    def exiting(self, code: int) -> list[str]:
        return [sys.executable, "-c", "import sys; sys.exit(int(sys.argv[1]))", str(code)]

    def state(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))

    def test_without_opting_in_the_code_is_an_ordinary_failure(self):
        # the shared contract: an ordinary command exiting with the chosen code keeps today's repair behaviour
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "state.json"
            r = run_watchdog(s, "t", "--timeout", "30", cmd=self.exiting(self.CODE))
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("caller may retry once", r.stderr)
            self.assertNotIn("conditional", r.stderr)  # not opted in: today's report
            self.assertTrue(self.state(s)["repair_pending"])
            r = run_watchdog(s, "t", "--timeout", "30", "--diff-hash", "changed", cmd=self.exiting(0))  # the repair runs
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_opted_in_only_the_named_code_grants_the_repair(self):
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "state.json"
            r = run_watchdog(s, "t", "--timeout", "30", "--repair-exit-code", str(self.CODE), cmd=self.exiting(self.CODE))
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("caller may retry once", r.stderr)
            # opted in, the grant is conditional: the caller's own record decides (owner decision 2026-12-08)
            self.assertIn("conditional: the caller admits the repair only if its own record holds a valid terminal "
                          "outcome for this attempt", r.stderr)
            self.assertTrue(self.state(s)["repair_pending"])

    def test_opted_in_with_several_codes_each_grants_the_repair(self):
        for code in (6, 7):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as td:
                s = Path(td) / "state.json"
                r = run_watchdog(s, "t", "--timeout", "30", "--repair-exit-code", "6", "--repair-exit-code", "7",
                                 cmd=self.exiting(code))
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertTrue(self.state(s)["repair_pending"])
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "state.json"
            r = run_watchdog(s, "t", "--timeout", "30", "--repair-exit-code", "6", "--repair-exit-code", "7",
                             cmd=self.exiting(5))
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("not 6, 7", self.state(s)["terminal_reason"])

    def test_opted_in_any_other_failure_is_terminal(self):
        # the marker command stands below, its path in its literal list (GPT on 660c1df, F2, F6)
        for code in (1, 3, 5, 7, 255):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as td:
                s = Path(td) / "state.json"
                r = run_watchdog(s, "t", "--timeout", "30", "--repair-exit-code", str(self.CODE),
                                 cmd=self.exiting(code))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertNotIn("caller may retry", r.stderr)
                self.assertIn(f"outcome unknown: the command exited {code}", r.stderr)
                st = self.state(s)
                self.assertFalse(st["repair_pending"])
                self.assertIn("outcome unknown", st["terminal_reason"])
                self.assertEqual(st["repairs_used"], 0)
                marker = Path(td) / "ran"  # and nothing runs again for the task
                r = run_watchdog(s, "t", "--timeout", "30", "--repair-exit-code", str(self.CODE),
                                 cmd=[sys.executable, "-c", "import sys; open(sys.argv[1], 'w').close()", str(marker)])
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertFalse(marker.exists())

    def test_opted_in_a_terminal_failure_records_its_cleanup_as_a_repairable_one_does(self):
        # break test of #188 at bd596b5 (H3): "each attempt in the state file records the cleanup the watchdog found"
        # (README); the terminal branch added with --repair-exit-code wrote no exit_cleanup, so a reader of the history
        # (hosts/grok/run_checks.py) saw a verified cleanup as unknown
        entries = {}
        for code in (self.CODE, 5):
            with tempfile.TemporaryDirectory() as td:
                s = Path(td) / "state.json"
                r = run_watchdog(s, "t", "--timeout", "30", "--cleanup-on-exit", "--repair-exit-code", str(self.CODE),
                                 cmd=self.exiting(code))
                self.assertIn(r.returncode, (1, 2), r.stderr)
                entries[code] = self.state(s)["history"][-1]
        self.assertEqual(entries[5]["outcome"], "failed")
        self.assertIn("exit_cleanup", entries[5], entries[5])
        self.assertIsNotNone(entries[self.CODE]["exit_cleanup"], entries[self.CODE])
        self.assertEqual(entries[5]["exit_cleanup"], entries[self.CODE]["exit_cleanup"])

    def test_opted_in_success_and_timeout_are_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / "state.json"
            r = run_watchdog(s, "t", "--timeout", "30", "--repair-exit-code", str(self.CODE), cmd=self.exiting(0))
            self.assertEqual(r.returncode, 0, r.stderr)
            s2 = Path(td) / "state2.json"
            r = run_watchdog(s2, "t", "--timeout", "1", "--repair-exit-code", str(self.CODE),
                             cmd=[sys.executable, "-c", "import time; time.sleep(30)"])
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("wall-clock timeout", self.state(s2)["terminal_reason"])

    def test_an_invalid_code_is_refused_before_anything_runs(self):
        for bad in ("0", "256", "-1", "x"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as td:
                s = Path(td) / "state.json"
                r = run_watchdog(s, "t", "--timeout", "30", "--repair-exit-code", bad, cmd=self.exiting(0))
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertEqual(list(Path(td).iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
