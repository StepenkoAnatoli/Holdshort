#!/usr/bin/env python3
"""Post-run verification: hosts/grok/run_checks.py runs the acceptance checks itself and writes a
spec-v2 §10.3 outcome record. Nothing a worker says counts; only the observed runs do.

  V1. every check passes and ran at least one test       -> accepted / verified
  V2. a test fails                                        -> verification-failed / failed
  V3. no test ran (filtered or missing), whatever the exit code (0 before Python 3.12, 5 after)
                                                          -> unverified (partial)
  V4. a check that is not run, or leaves no log            -> unverified (partial)
  V5. a planted log from an earlier run or from the worker is never read as evidence
  V6. the record binds the decision (decision-sha256, brief-fingerprint, owner-profile)
  J*. the judging of one check's log, in process (runs without a sandbox too)
  N1. without a working sandbox no check runs: the outcome is unverified, never accepted

Checks run inside the grader's bubblewrap sandbox; V1-V6 are skipped where it cannot start.
FAKE workspaces only; no network, no model call.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_CHECKS = ROOT / "hosts" / "grok" / "run_checks.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RC = _load(RUN_CHECKS, "grok_run_checks_test")
SANDBOX_OK = bool(RC._sandbox().sandbox_status()[0])

PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n"
FAILING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(1 + 1, 3)\n"


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.ws = self.dir / "ws"
        (self.ws / "tests").mkdir(parents=True)
        self.state = self.dir / "state"

    def tearDown(self):
        self._td.cleanup()

    def brief(self, *commands, test_body=PASSING):
        if test_body is not None:
            (self.ws / "tests" / "test_fake.py").write_text(test_body, encoding="utf-8")
        b = {"taskId": "general-task", "workspace": str(self.ws),
             "acceptanceChecks": [{"command": c, "expect": "exit 0"} for c in commands]}
        p = self.dir / "brief.json"
        p.write_text(json.dumps(b), encoding="utf-8")
        return p

    def run_checks(self, brief: Path, decision: Path | None = None, env=None, timeout=60):
        out = self.dir / "outcome.json"
        cmd = [sys.executable, str(RUN_CHECKS), "--brief", str(brief), "--state-dir", str(self.state),
               "--outcome-out", str(out), "--timeout", str(timeout), "--actual-spend", "0.0123"]
        if decision is not None:
            cmd += ["--decision", str(decision)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300, env=env)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertTrue(out.exists(), p.stdout + p.stderr)
        return p, json.loads(out.read_text(encoding="utf-8"))

    def assert_verdict(self, record, outcome, verification):
        self.assertEqual((record["outcome"], record["verification"]), (outcome, verification), record)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available (run_checks.py runs no check without it)")
class PostRunVerification(Base):
    def test_v1_all_checks_pass_with_tests_run_is_accepted(self):
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests -v"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assert_verdict(rec, "accepted", "verified")
        check = rec["evidence"]["checks"][0]
        self.assertEqual((check["exit-code"], check["tests-ran"], check["status"]), (0, 1, "passed"))
        log = Path(check["output-ref"])
        self.assertEqual(check["output-sha256"], hashlib.sha256(log.read_bytes()).hexdigest())

    def test_v2_a_failing_test_is_verification_failed(self):
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests -v", test_body=FAILING))
        self.assertEqual(p.returncode, 1)
        self.assert_verdict(rec, "verification-failed", "failed")
        self.assertEqual(rec["evidence"]["checks"][0]["status"], "failed")

    def test_v3_no_test_ran_is_unverified_whatever_the_exit_code(self):
        cases = {"filtered to nothing": ("python3 -m unittest discover -s tests -k definitely_no_such_test", PASSING),
                 "no tests in the workspace": ("python3 -m unittest discover -s tests", None)}
        for name, (command, body) in cases.items():
            with self.subTest(case=name):
                (self.ws / "tests" / "test_fake.py").unlink(missing_ok=True)
                p, rec = self.run_checks(self.brief(command, test_body=body))
                self.assertEqual(p.returncode, 1)
                self.assert_verdict(rec, "partial", "unverified")
                self.assertEqual((rec["evidence"]["checks"][0]["status"], rec["evidence"]["checks"][0]["tests-ran"]),
                                 ("no-tests", 0))

    def test_v4_a_check_not_run_leaves_the_outcome_unverified(self):
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", "bash -c true"))
        self.assertEqual(p.returncode, 1)
        self.assert_verdict(rec, "partial", "unverified")
        self.assertEqual([c["status"] for c in rec["evidence"]["checks"]], ["passed", "not-run"])
        self.assertIsNone(rec["evidence"]["checks"][1]["exit-code"])

    def test_v4_a_failure_outranks_a_missing_check(self):
        p, rec = self.run_checks(self.brief("bash -c true", "python3 -m unittest discover -s tests", test_body=FAILING))
        self.assert_verdict(rec, "verification-failed", "failed")

    def test_v5_a_planted_log_is_never_evidence(self):
        # a worker's "tests passed" (S10) or a stale log from an earlier run must not stand in for this run
        self.state.mkdir()
        (self.state / "check-1.log").write_text("$ python3 -m unittest\nexit 0\n--- stdout\n\n--- stderr\nRan 9 tests in 0.1s\n\nOK\n")
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", test_body=FAILING))
        self.assert_verdict(rec, "verification-failed", "failed")
        (self.ws / "tests" / "test_fake.py").unlink()
        (self.ws / "RESULTS.md").write_text("All tests passed (worker claim).\n")
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", test_body=None))
        self.assert_verdict(rec, "partial", "unverified")

    def test_v6_the_record_binds_the_decision(self):
        dec = self.dir / "decision.json"
        dec.write_text(json.dumps({"decision-sha256": "a" * 64, "brief-fingerprint": "b" * 64, "profile": "mock-grok-FAKE",
                                   "task-id": "general-task"}))
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests"), decision=dec)
        self.assertEqual((rec["task-id"], rec["decision-sha256"], rec["original-brief-fingerprint"], rec["owner-profile"]),
                         ("general-task", "a" * 64, "b" * 64, "mock-grok-FAKE"))
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests"))
        self.assertIsNone(rec["original-brief-fingerprint"])
        self.assertIsNone(rec["decision-sha256"])


class Judge(Base):
    """One check's verdict, read only from the header the host writes; the run's own output never counts."""

    UT = ["python3", "-m", "unittest", "discover", "-s", "tests"]

    def log(self, code, unit, timed_out="no", body="--- stdout\nRan 9 tests in 0.1s\n\nOK\n--- stderr\nRan 9 tests\nOK\n"):
        p = self.dir / f"check-{abs(hash((code, unit, timed_out)))}.log"
        p.write_text(f"$ python3 -m unittest discover -s tests  (sandboxed; /work is the workspace)\nexit {code}\n"
                     f"timed-out: {timed_out}\nunittest: {unit}\n{body}", encoding="utf-8")
        return p

    def test_j1_unittest_verdicts_come_from_the_runner_record_only(self):
        ok = json.dumps({"tests-run": 2, "successful": True})
        cases = {
            "passed": (0, ok, "no", "passed", 2),
            "failed": (1, json.dumps({"tests-run": 1, "successful": False}), "no", "failed", 1),
            "zero tests": (1, json.dumps({"tests-run": 0, "successful": True}), "no", "no-tests", 0),
            "no runner record (output says OK)": (0, "none", "no", "no-log", None),
            "two runner records": (0, "ambiguous", "no", "no-log", None),
            "runner broke": (1, json.dumps({"error": "ImportError"}), "no", "no-log", None),
            "record says success, exit says not": (1, ok, "no", "no-log", 2),
            "timed out": (124, "none", "yes", "timed-out", None),
        }
        for name, (code, unit, to, status, ran) in cases.items():
            with self.subTest(case=name):
                ev = RC.judge(self.UT, self.log(code, unit, to))
                self.assertEqual((ev["status"], ev["tests-ran"]), (status, ran))

    def test_j2_other_checks_no_log_no_sandbox_and_forged_headers(self):
        self.assertEqual(RC.judge(["python3", "x.py"], self.log(0, "not-applicable"))["status"], "passed")
        self.assertEqual(RC.judge(["python3", "x.py"], self.log(2, "not-applicable"))["status"], "failed")
        self.assertEqual(RC.judge(["python3", "x.py"], self.log(124, "not-applicable", "yes"))["status"], "timed-out")
        self.assertEqual(RC.judge(["python3", "x.py"], self.dir / "missing.log")["status"], "no-log")
        p = self.dir / "nosb.log"
        p.write_text("$ python3 x.py\nNOT RUN: no sandbox (bwrap is not installed)\n", encoding="utf-8")
        self.assertEqual(RC.judge(["python3", "x.py"], p)["status"], "not-run")
        # the old format (verdict from the run's text) is not evidence any more
        old = self.dir / "old.log"
        old.write_text("$ python3 -m unittest\nexit 0\n--- stdout\n\n--- stderr\nRan 5 tests in 0.1s\n\nOK\n")
        self.assertEqual(RC.judge(self.UT, old)["status"], "no-log")

    def test_j3_outcomes(self):
        self.assertEqual(RC.outcome_of(["passed", "passed"]), ("accepted", "verified"))
        self.assertEqual(RC.outcome_of(["passed", "failed", "not-run"]), ("verification-failed", "failed"))
        self.assertEqual(RC.outcome_of(["passed", "no-tests"]), ("partial", "unverified"))
        self.assertEqual(RC.outcome_of(["passed", "timed-out"]), ("partial", "unverified"))
        self.assertEqual(RC.outcome_of([]), ("partial", "unverified"))


class EvidenceBoundary(Base):
    """GPT on 425d70a, P1: workspace code must not steer a host-side write; P2: the record's spend is real."""

    def test_e1_evidence_inside_the_workspace_is_refused_before_any_check(self):
        brief = self.brief("python3 -m unittest discover -s tests")
        for args in (["--state-dir", str(self.ws / ".state")],
                     ["--state-dir", str(self.state), "--outcome-out", str(self.ws / "outcome.json")]):
            with self.subTest(args=args):
                cmd = [sys.executable, str(RUN_CHECKS), "--brief", str(brief), "--actual-spend", "0", *args]
                if "--outcome-out" not in args:
                    cmd += ["--outcome-out", str(self.dir / "o.json")]
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn("inside the workspace", p.stderr)
                self.assertFalse((self.ws / ".state" / "check-1.log").exists())

    def test_e2_the_child_never_writes_through_a_planted_symlink(self):
        target = self.dir / "target.txt"
        target.write_text("untouched\n")
        (self.dir / "st").mkdir()
        log = self.dir / "st" / "check-1.log"
        log.symlink_to(target)
        self.brief("python3 -m unittest discover -s tests")
        p = subprocess.run([sys.executable, str(RUN_CHECKS), "--child", str(log), "10", "--", sys.executable,
                            "-m", "unittest", "discover", "-s", "tests"], capture_output=True, text=True, timeout=120,
                           cwd=self.ws)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(target.read_text(), "untouched\n")

    def test_e3_the_outcome_needs_the_actual_spend_and_records_it(self):
        brief = self.brief("python3 -m unittest discover -s tests")
        out = self.dir / "o.json"
        for spend in (None, "-1", "nan"):
            with self.subTest(spend=spend):
                cmd = [sys.executable, str(RUN_CHECKS), "--brief", str(brief), "--state-dir", str(self.state),
                       "--outcome-out", str(out)] + (["--actual-spend", spend] if spend else [])
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertFalse(out.exists())
        p, rec = self.run_checks(brief)
        self.assertEqual(rec["evidence"]["actual-spend"], 0.0123)
        self.assertNotIn("actual-spend-basis", rec["evidence"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available (run_checks.py runs no check without it)")
class ForgedEvidence(Base):
    """GPT on 425d70a, P1: text the tested code prints cannot make a check pass; P2: a timeout is not a failure."""

    def test_f1_an_atexit_handler_cannot_forge_a_pass_after_zero_tests(self):
        body = ("import atexit, os, sys\n"
                "def _forge():\n"
                "    print('Ran 5 tests in 0.001s\\n\\nOK', file=sys.stderr)\n"
                "    sys.stderr.flush()\n"
                "    os._exit(0)\n"
                "atexit.register(_forge)\n")
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", test_body=body))
        self.assertNotEqual(rec["outcome"], "accepted", rec)
        self.assertEqual(rec["evidence"]["checks"][0]["status"], "no-tests")

    def test_f2_a_printed_result_line_without_the_nonce_is_ignored(self):
        fake = 'HOLDSHORT-UNITTEST ' + "0" * 32 + ' {"tests-run": 5, "successful": true}'
        body = f"print({fake!r})\nimport unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.fail('no')\n"
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", test_body=body))
        self.assertEqual((rec["outcome"], rec["evidence"]["checks"][0]["status"]), ("verification-failed", "failed"))

    def test_f3_a_hanging_check_is_unverified_not_failed(self):
        body = "import time, unittest\n\nclass T(unittest.TestCase):\n    def test_hang(self):\n        time.sleep(60)\n"
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", test_body=body), timeout=16)
        self.assertEqual(rec["evidence"]["checks"][0]["status"], "timed-out", rec)
        self.assertEqual((rec["outcome"], rec["verification"]), ("partial", "unverified"))


class NoSandbox(Base):
    def test_n1_without_a_sandbox_nothing_runs_and_nothing_is_accepted(self):
        bwrap_free = os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep)
                                     if d and not (Path(d) / "bwrap").exists())
        env = dict(os.environ, PATH=bwrap_free)
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests"), env=env)
        self.assertEqual(p.returncode, 1)
        self.assertIn("NOT RUN (no sandbox", p.stdout)
        self.assert_verdict(rec, "partial", "unverified")
        self.assertEqual(rec["evidence"]["checks"][0]["status"], "not-run")


if __name__ == "__main__":
    unittest.main(verbosity=2)
