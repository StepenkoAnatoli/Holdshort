#!/usr/bin/env python3
"""Post-run verification: hosts/grok/run_checks.py runs the acceptance checks itself and writes a
spec-v2 §10.3 outcome record. Nothing a worker says counts; only the observed runs do.

  V1. every check passes and ran at least one test       -> partial / advisory (exit 0; never accepted / verified:
      the owner chose advisory for F1 on 0bccd46, because workspace code shares the runner's interpreter)
  V2. a test fails                                        -> verification-failed / failed
  V3. no test ran (filtered or missing), whatever the exit code (0 before Python 3.12, 5 after)
                                                          -> unverified (partial)
  V4. a check that is not run, or leaves no log            -> unverified (partial)
  V5. a planted log from an earlier run or from the worker is never read as evidence
  V6. the record binds the decision (decision-sha256, brief-fingerprint, owner-profile)
  J*. the judging of one check's log, in process (runs without a sandbox too)
  N1. without a working sandbox no check runs: the outcome is unverified, never accepted
  A*. the honest limit: the known forgeries still yield only an advisory pass, and nothing reports verified
  R*. the host's unittest runner: tampering, real passes only, no repair spent, standard options (-f, -b, --locals)
  W*. a passing log counts only when host_watchdog itself exited 0 (offline, fake route; no sandbox needed)

Checks run inside the grader's bubblewrap sandbox; V1-V6 are skipped where it cannot start.
FAKE workspaces only; no network, no model call.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()
RUN_CHECKS = ROOT / "hosts" / "grok" / "run_checks.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RC = _load(RUN_CHECKS, "grok_run_checks_test")
# Runs run_checks.py as a program with TEST_QUARANTINE_ROOT set in its process: the quarantine namespace has no flag or
# variable (one per user, GPT on d4af6e7); tests move it, as tests move openrouter.TEST_STATE_ROOT. argv: run_checks.py,
# the test root, then run_checks.py's own arguments.
QDRIVER = ("import importlib.util, sys\n"
           "spec = importlib.util.spec_from_file_location('run_checks_qdriver', sys.argv[1])\n"
           "rc = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(rc)\n"
           "rc.TEST_QUARANTINE_ROOT = sys.argv[2]\nsys.argv = [sys.argv[1], *sys.argv[3:]]\nsys.exit(rc.main())\n")
SANDBOX_OK = bool(RC._sandbox().sandbox_status()[0])
if os.environ.get("HOLDSHORT_REQUIRE_SANDBOX") and not SANDBOX_OK:   # CI's grader-sandbox job: fail, never skip
    sys.exit("HOLDSHORT_REQUIRE_SANDBOX is set and the grading sandbox is unavailable: " + RC._sandbox().sandbox_status()[1])

FAKE_REMOVE = "def _remove(top):\n    import shutil\n    shutil.rmtree(top)\n    return ''\n"   # sandbox_grade.py's, for a fake one
PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n"
FAILING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(1 + 1, 3)\n"


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        # only the harness's own temp base is resolved (macOS reaches /tmp and /var through symlinks, which the
        # quarantine walk refuses); the symlinks a test builds stay as built (GPT on 7519b31)
        self.dir = Path(os.path.realpath(self._td.name))
        self.addCleanup(os.umask, os.umask(0o022))   # under 002 every state folder made here is one that others may write
        self.ws = self.dir / "ws"
        (self.ws / "tests").mkdir(parents=True)
        self.state = self.dir / "state"
        # never the user's real quarantine directory (hermetic tests): the root stands for <home>/.local/state
        self.qroot = self.dir / "state-root"
        self.qroot.mkdir()
        self.qdir = self.qroot / "holdshort" / "grok" / "quarantine"
        self._qroot_before, RC.TEST_QUARANTINE_ROOT = RC.TEST_QUARANTINE_ROOT, str(self.qroot)
        self._env = mock.patch.dict(os.environ)   # main() in process takes what leads into the workspace out of it
        self._env.start()

    def tearDown(self):
        self._env.stop()
        RC.TEST_QUARANTINE_ROOT = self._qroot_before
        self._td.cleanup()

    def cmd(self, *args, root=None) -> list[str]:
        """run_checks.py with this test's quarantine root (see QDRIVER)."""
        return [sys.executable, "-c", QDRIVER, str(RUN_CHECKS), str(root or self.qroot), *args]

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
        cmd = self.cmd("--brief", str(brief), "--state-dir", str(self.state), "--outcome-out", str(out), "--timeout",
                       str(timeout), "--actual-spend", "0.0123")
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
    def test_v1_all_checks_pass_with_tests_run_is_an_advisory_pass(self):
        p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests -v"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)  # exit 0: every check ran and passed (advisory)
        self.assert_verdict(rec, "partial", "advisory")
        self.assertIn("outcome: partial (advisory", p.stdout)
        check = rec["evidence"]["checks"][0]
        self.assertEqual((check["exit-code"], check["tests-ran"], check["status"]), (0, 1, "advisory-pass"))
        self.assertIn("\nevidence: advisory", Path(check["output-ref"]).read_text())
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
        self.assertEqual([c["status"] for c in rec["evidence"]["checks"]], ["advisory-pass", "not-run"])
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


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available (run_checks.py runs no check without it)")
class RunnerIntegrity(Base):
    """GPT on 966b74c: workspace code imported during discovery must not be able to fake the runner's result (P1), a
    suite where nothing actually passed is not a pass (P1), and a timeout spends no watchdog repair (P2)."""

    FAILING_TEST = "\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.fail('real failure')\n"

    def verdict(self, body, command="python3 -m unittest discover -s tests"):
        p, rec = self.run_checks(self.brief(command, test_body=body))
        return rec, rec["evidence"]["checks"][0]

    def test_r1_replacing_testprogram_runtests_does_not_fake_a_pass(self):
        body = ("import sys, unittest\n"
                "um = sys.modules['unittest.main']  # the module (the attribute unittest.main is the class)\n"
                "class Fake:\n"
                "    testsRun = 5; failures = []; errors = []; skipped = []; expectedFailures = []\n"
                "    unexpectedSuccesses = []\n"
                "    def wasSuccessful(self):\n"
                "        return True\n"
                "um.TestProgram.runTests = lambda self: setattr(self, 'result', Fake())\n") + self.FAILING_TEST
        rec, check = self.verdict(body)
        self.assertNotEqual(rec["outcome"], "accepted", rec)
        self.assertIn(check["status"], ("failed", "tampered"), check)

    def test_r2_patching_testcase_run_is_detected(self):
        body = ("import unittest\n"
                "def run(self, result=None):\n"
                "    result.startTest(self); result.addSuccess(self); result.stopTest(self)\n"
                "unittest.TestCase.run = run\n") + self.FAILING_TEST
        rec, check = self.verdict(body)
        self.assertEqual((rec["outcome"], check["status"]), ("verification-failed", "tampered"), rec)

    def test_r3_a_suite_where_nothing_passed_is_not_a_pass(self):
        skipped = ("import unittest\n\n@unittest.skip('not available')\nclass T(unittest.TestCase):\n"
                   "    def test_only(self):\n        self.assertTrue(False)\n")
        xfail = ("import unittest\n\nclass T(unittest.TestCase):\n    @unittest.expectedFailure\n"
                 "    def test_only(self):\n        self.assertTrue(False)\n")
        for name, body in (("all skipped", skipped), ("all expected failures", xfail)):
            with self.subTest(case=name):
                rec, check = self.verdict(body)
                self.assertEqual((rec["outcome"], check["status"]), ("partial", "no-tests"), rec)
        mixed = ("import unittest\n\nclass T(unittest.TestCase):\n    @unittest.skip('x')\n    def test_a(self):\n        pass\n"
                 "    def test_b(self):\n        pass\n")
        rec, check = self.verdict(mixed)
        self.assertEqual((rec["outcome"], check["status"]), ("partial", "advisory-pass"), "one real pass next to a skip")

    def test_r5_an_ordinary_rich_suite_is_not_flagged_as_tampered(self):
        # no false alarm: unittest.mock, assertLogs (unittest._log), IsolatedAsyncioTestCase (a lazy attribute),
        # subTest, setUpClass and addCleanup leave the harness as it was
        body = ("import asyncio, logging, os, unittest\nfrom unittest import mock\n\n"
                "class T(unittest.TestCase):\n"
                "    @classmethod\n    def setUpClass(cls):\n        cls.x = 1\n"
                "    def setUp(self):\n        self.addCleanup(lambda: None)\n"
                "    def test_subtests(self):\n        for i in range(3):\n            with self.subTest(i=i):\n"
                "                self.assertLess(i, 3)\n"
                "    @mock.patch('os.getcwd', return_value='/x')\n    def test_mock(self, m):\n"
                "        self.assertEqual(os.getcwd(), '/x')\n"
                "    def test_logs(self):\n        with self.assertLogs(level='INFO'):\n"
                "            logging.getLogger().info('hi')\n\n"
                "class A(unittest.IsolatedAsyncioTestCase):\n    async def test_async(self):\n"
                "        await asyncio.sleep(0)\n")
        rec, check = self.verdict(body, "python3 -m unittest discover -s tests -v")
        self.assertEqual((rec["outcome"], check["status"], check["tests-passed"]), ("partial", "advisory-pass", 4), rec)

    def test_r4_a_timeout_or_a_failing_check_spends_no_watchdog_repair(self):
        hang = "import time, unittest\n\nclass T(unittest.TestCase):\n    def test_hang(self):\n        time.sleep(60)\n"
        for name, body, timeout in (("timeout", hang, 16), ("failing", "import unittest\n" + self.FAILING_TEST, 60)):
            with self.subTest(case=name):
                import shutil
                shutil.rmtree(self.state, ignore_errors=True)
                p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", test_body=body), timeout=timeout)
                [wsf] = self.state.glob("check-1-*-watchdog.json")
                ws = json.loads(wsf.read_text(encoding="utf-8"))
                self.assertEqual(ws["repairs_used"], 0, ws)
                self.assertEqual(ws["history"][-1]["outcome"], "success", ws)


    def test_r6_standard_runner_options_are_honoured(self):
        # GPT on 0bccd46, F2: -f (failfast), -b (buffer) and --locals reach the runner as with python3 -m unittest
        two_failing = ("import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.fail('a')\n"
                       "    def test_b(self):\n        self.fail('b')\n")
        for flag, ran in (("", 2), (" -f", 1), (" --failfast", 1)):
            with self.subTest(flag=flag):
                rec, check = self.verdict(two_failing, "python3 -m unittest discover -s tests" + flag)
                self.assertEqual((check["status"], check["tests-ran"]), ("failed", ran), check)
        noisy = ("import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
                 "        print('LEAKED-' + 'OUTPUT')\n")
        for flag, leaked in (("", True), (" -b", False), (" --buffer", False)):
            with self.subTest(flag=flag):
                rec, check = self.verdict(noisy, "python3 -m unittest discover -s tests" + flag)
                self.assertEqual(check["status"], "advisory-pass", check)
                self.assertEqual("LEAKED-OUTPUT" in Path(check["output-ref"]).read_text(), leaked)
        # GPT on c6aa77d, F1: -c turns ^C into a stop of the suite; a stopped suite is incomplete, never a pass
        interrupted = ("import os, signal, unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"
                       "    def test_b(self):\n        os.kill(os.getpid(), signal.SIGINT)\n"
                       "    def test_c(self):\n        self.fail('never run')\n")
        rec, check = self.verdict(interrupted, "python3 -m unittest discover -s tests -c")
        self.assertEqual((rec["outcome"], check["status"], check["tests-ran"]), ("partial", "incomplete", 2), check)
        with_local = ("import unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n"
                      "        marker_local = 'LOCAL' + 'VALUE'\n        self.fail('no')\n")
        rec, check = self.verdict(with_local, "python3 -m unittest discover -s tests --locals")
        self.assertIn("marker_local = 'LOCALVALUE'", Path(check["output-ref"]).read_text())

class Judge(Base):
    """One check's verdict, read only from the header the host writes; the run's own output never counts."""

    UT = ["python3", "-m", "unittest", "discover", "-s", "tests"]

    def log(self, code, unit, timed_out="no", body="--- stdout\nRan 9 tests in 0.1s\n\nOK\n--- stderr\nRan 9 tests\nOK\n"):
        p = self.dir / f"check-{abs(hash((code, unit, timed_out)))}.log"
        p.write_text(f"$ python3 -m unittest discover -s tests  (sandboxed; /work is the workspace)\nrun: R1\nexit {code}\n"
                     f"timed-out: {timed_out}\nunittest: {unit}\nevidence: {RC.EVIDENCE}\n{body}", encoding="utf-8")
        return p

    def test_j1_unittest_verdicts_come_from_the_runner_record_only(self):
        def rec(**kw):
            r = {"tests-run": 2, "passed": 2, "failures": 0, "errors": 0, "skipped": 0, "expected-failures": 0,
                 "unexpected-successes": 0, "stopped": False, "tampered": [], "successful": True}
            r.update(kw)
            return json.dumps(r)
        cases = {
            "passed": (0, rec(), "no", "advisory-pass", 2),
            "failed": (1, rec(tests_run=1, passed=0, failures=1, successful=False), "no", "failed", 2),
            "zero tests": (1, rec(**{"tests-run": 0}, passed=0, successful=False), "no", "no-tests", 0),
            "only skips": (1, rec(passed=0, skipped=2, successful=False), "no", "no-tests", 2),
            "only expected failures": (1, rec(passed=0, **{"expected-failures": 2}, successful=False), "no", "no-tests", 2),
            "tampered harness": (1, rec(tampered=["run"], successful=False), "no", "tampered", 2),
            # GPT on c6aa77d, F1: a stopped suite (catchbreak) is incomplete; a stop after a failure (failfast) is failed
            "stopped after passes": (1, rec(stopped=True, successful=False), "no", "incomplete", 2),
            "stopped after a failure": (1, rec(stopped=True, passed=1, failures=1, successful=False), "no", "failed", 2),
            "no stopped field": (0, json.dumps({k: v for k, v in json.loads(rec()).items() if k != "stopped"}), "no",
                                 "no-log", None),
            "no runner record (output says OK)": (0, "none", "no", "no-log", None),
            "two runner records": (0, "ambiguous", "no", "no-log", None),
            "runner broke": (1, json.dumps({"error": "ImportError"}), "no", "no-log", None),
            # GPT on 0bccd46, F3: a runner error next to detected tampering is the violation, not missing evidence
            "error and tampered": (1, json.dumps({"error": "RuntimeError", "tampered": ["run"], "successful": False}),
                                   "no", "tampered", None),
            "error, tampered not a list of names": (1, json.dumps({"error": "X", "tampered": "run"}), "no", "no-log",
                                                    None),
            "record says success, exit says not": (1, rec(), "no", "no-log", 2),
            "timed out": (124, "none", "yes", "timed-out", None),
        }
        for name, (code, unit, to, status, ran) in cases.items():
            with self.subTest(case=name):
                ev = RC.judge(self.UT, "R1", self.log(code, unit, to))
                self.assertEqual((ev["status"], ev["tests-ran"]), (status, ran))
        self.assertEqual(RC.outcome_of(["advisory-pass", "tampered"]), ("verification-failed", "failed"))

    def test_j2_other_checks_no_log_no_sandbox_and_forged_headers(self):
        self.assertEqual(RC.judge(["python3", "x.py"], "R1", self.log(0, "not-applicable"))["status"], "advisory-pass")
        self.assertEqual(RC.judge(["python3", "x.py"], "R1", self.log(2, "not-applicable"))["status"], "failed")
        self.assertEqual(RC.judge(["python3", "x.py"], "R1", self.log(124, "not-applicable", "yes"))["status"], "timed-out")
        self.assertEqual(RC.judge(["python3", "x.py"], "R1", self.dir / "missing.log")["status"], "no-log")
        p = self.dir / "nosb.log"
        p.write_text("$ python3 x.py\nrun: R1\nNOT RUN: no sandbox (bwrap is not installed)\n", encoding="utf-8")
        self.assertEqual(RC.judge(["python3", "x.py"], "R1", p)["status"], "not-run")
        # the old format (verdict from the run's text) is not evidence any more
        old = self.dir / "old.log"
        old.write_text("$ python3 -m unittest\nexit 0\n--- stdout\n\n--- stderr\nRan 5 tests in 0.1s\n\nOK\n")
        self.assertEqual(RC.judge(self.UT, "R1", old)["status"], "no-log")

    def test_j3_outcomes(self):
        self.assertEqual(RC.outcome_of(["advisory-pass", "advisory-pass"]), ("partial", "advisory"))
        self.assertEqual(RC.outcome_of(["advisory-pass", "failed", "not-run"]), ("verification-failed", "failed"))
        self.assertEqual(RC.outcome_of(["advisory-pass", "no-tests"]), ("partial", "unverified"))
        self.assertEqual(RC.outcome_of(["advisory-pass", "timed-out"]), ("partial", "unverified"))
        self.assertEqual(RC.outcome_of(["passed"]), ("partial", "unverified"))  # an unknown status is no pass
        self.assertEqual(RC.outcome_of([]), ("partial", "unverified"))


class EvidenceBoundary(Base):
    """GPT on 425d70a, P1: workspace code must not steer a host-side write; P2: the record's spend is real."""

    def test_e1_evidence_inside_the_workspace_is_refused_before_any_check(self):
        brief = self.brief("python3 -m unittest discover -s tests")
        for args in (["--state-dir", str(self.ws / ".state")],
                     ["--state-dir", str(self.state), "--outcome-out", str(self.ws / "outcome.json")]):
            with self.subTest(args=args):
                cmd = self.cmd("--brief", str(brief), "--actual-spend", "0", *args)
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
        p = subprocess.run([sys.executable, str(RUN_CHECKS), "--child", str(log), "10", "R1", "0:0", "--", sys.executable,
                            "-m", "unittest", "discover", "-s", "tests"], capture_output=True, text=True, timeout=120,
                           cwd=self.ws)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(target.read_text(), "untouched\n")

    def test_e3_the_outcome_needs_the_actual_spend_and_records_it(self):
        brief = self.brief("python3 -m unittest discover -s tests")
        out = self.dir / "o.json"
        for spend in (None, "-1", "nan"):
            with self.subTest(spend=spend):
                cmd = self.cmd("--brief", str(brief), "--state-dir", str(self.state), "--outcome-out", str(out),
                               *(["--actual-spend", spend] if spend else []))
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


class WatchdogExit(Base):
    """GPT on 0bccd46, F4: a passing log counts only when the outer watchdog also succeeded; both are kept.
    GPT on c6aa77d, F2: the evidence is this invocation's own (a run-specific log path, and a header bound to the run id),
    so a run sharing the state directory cannot hand its log to another. main() runs in process against a fake route.py
    and sandbox_grade.py: offline, no sandbox needed."""

    FAKE_ROUTE = ("import json, sys\nfrom pathlib import Path\nRC, MODE, CLEANUP = {rc}, {mode!r}, {cleanup!r}\n"
                  "def supervise(command, task_id, state, timeout=30, hold_fd=None):\n"
                  "    log, run = Path(command[3]), command[5]\n"
                  "    entry = {{'outcome': 'success' if RC == 0 else 'failed'}}\n"
                  "    if CLEANUP != 'absent':\n"
                  "        entry['exit_cleanup'] = CLEANUP\n"
                  "    if CLEANUP in ('odd-outcome', 'no-outcome', 'list-outcome'):  # an outcome no producer writes\n"
                  "        e = {{'exit_cleanup': 'none-left', 'cleanup': 'verified'}}\n"
                  "        if CLEANUP != 'no-outcome':\n"
                  "            e['outcome'] = 'interrupted' if CLEANUP == 'odd-outcome' else ['success']\n"
                  "        Path(state).write_text(json.dumps({{'history': [e]}}))\n"
                  "    elif CLEANUP == 'deep':  # nesting deep enough to exhaust the JSON decoder's recursion\n"
                  "        Path(state).write_text('{{\"history\": ' + '[' * 200000 + ']' * 200000 + '}}')\n"
                  "    elif CLEANUP == 'dict-history':\n"
                  "        Path(state).write_text(json.dumps({{'history': {{'outcome': 'success'}}}}))\n"
                  "    elif CLEANUP == 'bad-utf8':\n"
                  "        Path(state).write_bytes(b'{{\"history\": [\\xff]}}')\n"
                  "    elif CLEANUP != 'no-state':  # host_watchdog's per-run state, as it records the attempt\n"
                  "        Path(state).write_text(json.dumps({{'history': [entry]}}))\n"
                  "    if MODE == 'replace-quarantine':  # the quarantine directory's path is taken over mid-check\n"
                  "        q = Path({qdir!r})\n"
                  "        q.rename(q.with_name('quarantine-validated'))\n"
                  "        q.mkdir(mode=0o700)\n"
                  "    if MODE == 'foreign':  # another invocation wrote the fixed name check-1.log; this run wrote nothing\n"
                  "        log, run = log.parent / 'check-1.log', None\n"
                  "    elif MODE == 'wrong-run':  # a log at this run's path whose header names another run\n"
                  "        run = 'another-run'\n"
                  "    rec = {{'tests-run': 1, 'passed': 1, 'failures': 0, 'errors': 0, 'skipped': 0, 'expected-failures': 0,\n"
                  "           'unexpected-successes': 0, 'stopped': False, 'tampered': [], 'successful': True}}\n"
                  "    log.write_text('$ python3 -m unittest discover -s tests  (sandboxed; /work is the workspace)\\n'\n"
                  "                   + ('run: ' + run + '\\n' if run else '') + 'exit 0\\ntimed-out: no\\nunittest: ' + json.dumps(rec) + '\\n'\n"
                  "                   'evidence: {evidence}\\n--- stdout\\n\\n--- stderr\\n')\n"
                  "    return RC\n")

    def run_main(self, watchdog_rc, mode="own", cleanup="none-left", extra=()):
        fake = self.dir / f"fakehost-{watchdog_rc}-{mode}-{cleanup}-{len(list(self.dir.glob('fakehost-*')))}"
        fake.mkdir()  # one directory per run: a rewritten route.py could load a stale .pyc
        (fake / "route.py").write_text(self.FAKE_ROUTE.format(rc=watchdog_rc, mode=mode, cleanup=cleanup,
                                                              evidence=RC.EVIDENCE, qdir=str(self.qdir)),
                                       encoding="utf-8")
        (fake / "sandbox_grade.py").write_text("def sandbox_status():\n    return True, ''\n" + FAKE_REMOVE, encoding="utf-8")
        brief, out = self.brief("python3 -m unittest discover -s tests"), fake / "outcome.json"
        argv, here, cwd = sys.argv, RC.HERE, os.getcwd()
        sys.argv = ["run_checks.py", "--brief", str(brief), "--state-dir", str(self.state), "--outcome-out", str(out),
                    "--actual-spend", "0", *extra]
        RC.HERE = fake
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = RC.main()
        finally:
            sys.argv, RC.HERE = argv, here
            os.chdir(cwd)
        return code, (json.loads(out.read_text(encoding="utf-8")) if out.exists() else None)

    def test_w1_a_passing_log_after_a_failed_watchdog_is_not_accepted(self):
        for rc in (2, 3, 1):
            with self.subTest(watchdog_exit=rc):
                code, rec = self.run_main(rc)
                check = rec["evidence"]["checks"][0]
                self.assertEqual(code, 1)
                self.assert_verdict(rec, "partial", "unverified")
                self.assertEqual((check["status"], check["watchdog-exit"], check["log-status"]),
                                 ("watchdog-failed", rc, "advisory-pass"), check)

    def test_w2_a_passing_log_with_a_successful_watchdog_is_an_advisory_pass(self):
        code, rec = self.run_main(0)
        check = rec["evidence"]["checks"][0]
        self.assertEqual(code, 0)
        self.assert_verdict(rec, "partial", "advisory")
        self.assertEqual((check["status"], check["watchdog-exit"]), ("advisory-pass", 0), check)
        run = rec["evidence"]["run-id"]
        self.assertEqual(Path(check["output-ref"]).name, f"check-1-{run}.log")

    def test_w3_another_invocations_log_is_never_this_runs_evidence(self):
        # GPT on c6aa77d, F2: with a fixed name, a concurrent run sharing the state directory could supply the log
        for mode in ("foreign", "wrong-run"):
            with self.subTest(mode=mode):
                code, rec = self.run_main(0, mode)
                check = rec["evidence"]["checks"][0]
                self.assertEqual(code, 1, rec)
                self.assert_verdict(rec, "partial", "unverified")
                self.assertEqual(check["status"], "no-log", check)

    def test_w4_each_invocation_has_its_own_paths(self):
        _, first = self.run_main(0)
        _, second = self.run_main(1)
        a, b = first["evidence"]["checks"][0]["output-ref"], second["evidence"]["checks"][0]["output-ref"]
        self.assertNotEqual(a, b)
        self.assertTrue(Path(a).exists() and Path(b).exists(), "a later run does not delete an earlier run's log")

    def marker(self) -> Path:
        st = os.stat(self.ws)  # keyed by the directory's identity, in host storage (GPT on e03f83a)
        return self.qdir / f"{st.st_dev}-{st.st_ino}.json"

    def test_q1_a_check_whose_cleanup_is_not_verified_is_no_pass_and_quarantines_the_workspace(self):
        # GPT on 2211eb2, F1: the watchdog can return the command's success after a cleanup that is not verified
        for cleanup in ("not-verified", "failed", "absent"):
            with self.subTest(cleanup=cleanup):
                self.marker().unlink(missing_ok=True)
                code, rec = self.run_main(0, cleanup=cleanup)
                check = rec["evidence"]["checks"][0]
                self.assertEqual(code, 1, rec)
                self.assert_verdict(rec, "partial", "unverified")
                self.assertEqual((check["status"], check["log-status"]), ("cleanup-unverified", "advisory-pass"), check)
                self.assertTrue(self.marker().exists())
                marker = json.loads(self.marker().read_text())
                self.assertEqual(marker["run-id"], rec["evidence"]["run-id"])

    def test_q2_a_quarantined_workspace_is_refused_until_a_human_clears_it(self):
        code, rec = self.run_main(0, cleanup="not-verified")
        self.assertTrue(self.marker().exists())
        code, rec = self.run_main(0)  # cleanup verified this time, but the workspace is quarantined
        self.assertEqual((code, rec), (2, None))
        code, rec = self.run_main(0, extra=["--clear-quarantine"])
        self.assertEqual((code, rec), (0, None))  # clears the marker and runs nothing
        self.assertFalse(self.marker().exists())
        code, rec = self.run_main(0)
        self.assertEqual((code, rec["evidence"]["checks"][0]["status"]), (0, "advisory-pass"))
        self.assertFalse(self.marker().exists(), "a verified cleanup leaves no marker")

    def test_q3_a_confirmed_cleanup_leaves_no_quarantine(self):
        for cleanup in ("none-left", "verified"):
            with self.subTest(cleanup=cleanup):
                self.run_main(0, cleanup=cleanup)
                self.assertFalse(self.marker().exists())

    def test_q4_missing_watchdog_state_is_not_evidence_that_nothing_launched(self):
        # GPT on e03f83a, F2: the state can be gone after a launch (a moved or removed state directory)
        code, rec = self.run_main(0, cleanup="no-state")
        check = rec["evidence"]["checks"][0]
        self.assertEqual((code, check["status"], check["cleanup"]), (1, "cleanup-unverified", "no-watchdog-state"), check)
        self.assertTrue(self.marker().exists())

    def test_q5_a_renamed_workspace_stays_quarantined(self):
        # GPT on e03f83a, F1: the marker was keyed to the workspace's name; the lock and the bind follow its identity
        self.run_main(0, cleanup="not-verified")
        moved = self.dir / "ws-moved"
        os.rename(self.ws, moved)
        self.ws = moved
        code, rec = self.run_main(0)
        self.assertEqual((code, rec), (2, None))

    def test_q6_no_evidence_path_may_be_or_hold_a_quarantine_marker(self):
        # GPT on e03f83a, F3: an outcome written at the marker's path made the next run refuse
        st = os.stat(self.ws)
        name = f"{st.st_dev}-{st.st_ino}.json"
        brief = self.brief("python3 -m unittest discover -s tests")
        cases = {"outcome is the marker": ["--outcome-out", str(self.qdir / name), "--state-dir", str(self.state)],
                 "outcome is the marker's temp": ["--outcome-out", str(self.qdir / (name + ".tmp")),
                                                   "--state-dir", str(self.state)],
                 "state inside the quarantine directory": ["--state-dir", str(self.qdir / "s")],
                 "quarantine directory inside the workspace": ["--state-dir", str(self.state)]}
        for case, args in cases.items():
            with self.subTest(case=case):
                root = self.ws / ".root" if "inside the workspace" in case else self.qroot
                root.mkdir(exist_ok=True)
                p = subprocess.run(self.cmd("--brief", str(brief), "--actual-spend", "0", *args, root=root),
                                   capture_output=True, text=True, timeout=60)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn("refusing: ", p.stderr)
                self.assertNotIn("check 1:", p.stdout)
                self.assertFalse((self.qdir / name).exists())

    def test_q7_the_quarantine_directory_is_opened_without_following_symlinks(self):
        # GPT on d4af6e7, F1: the directory was resolved before the private-directory check, so a symlink at its path
        # was followed and accepted
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        self.qdir.parent.mkdir(parents=True)
        self.qdir.symlink_to(elsewhere)
        code, rec = self.run_main(0)
        self.assertEqual((code, rec), (2, None))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_q8_markers_stay_in_the_directory_that_was_validated(self):
        # GPT on d4af6e7, F1: marker I/O by path could reach a directory that replaced the validated one
        code, rec = self.run_main(0, mode="replace-quarantine", cleanup="not-verified")
        st = os.stat(self.ws)
        name = f"{st.st_dev}-{st.st_ino}.json"
        self.assertTrue((self.qdir.with_name("quarantine-validated") / name).exists())
        self.assertEqual(list(self.qdir.iterdir()), [])

    def test_q9_one_quarantine_namespace_per_user(self):
        # GPT on d4af6e7, F2: a caller-chosen --quarantine-dir gave the same workspace another namespace
        brief = self.brief("python3 -m unittest discover -s tests")
        p = subprocess.run(self.cmd("--brief", str(brief), "--state-dir", str(self.state), "--quarantine-dir",
                                    str(self.dir / "other")), capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("unrecognized arguments: --quarantine-dir", p.stderr)
        self.assertNotIn("check 1:", p.stdout)

    def test_q10_a_state_that_is_not_utf8_is_unreadable_not_a_crash(self):
        # GPT on d4af6e7, F3
        code, rec = self.run_main(0, cleanup="bad-utf8")
        check = rec["evidence"]["checks"][0]
        self.assertEqual((code, check["status"], check["cleanup"]), (1, "cleanup-unverified", "unreadable"), check)
        self.assertTrue(self.marker().exists())

    def test_q11_no_trusted_home_means_no_run(self):
        # GPT on 2ba4bd1, F1: without a password-database entry the namespace fell back to $HOME
        from unittest import mock
        fakehome = self.dir / "fakehome"
        fakehome.mkdir()
        RC.TEST_QUARANTINE_ROOT = None
        with mock.patch("pwd.getpwuid", side_effect=KeyError("no such uid")), \
                mock.patch.dict(os.environ, {"HOME": str(fakehome)}):
            code, rec = self.run_main(0)
        self.assertEqual((code, rec), (2, None))
        self.assertEqual(list(fakehome.iterdir()), [])

    def test_q12_the_quarantine_path_must_not_be_writable_by_others(self):
        # GPT on 2ba4bd1, F2: only the leaf's mode was checked; a group-writable base or ancestor was accepted
        for where in ("base", "component"):
            with self.subTest(where=where):
                target = self.qroot if where == "base" else self.qroot / "holdshort"
                target.mkdir(exist_ok=True)
                os.chmod(target, 0o775)
                try:
                    code, rec = self.run_main(0)
                finally:
                    os.chmod(target, 0o755)
                self.assertEqual((code, rec), (2, None))

    def test_q13_a_history_that_is_not_a_list_is_unknown_not_a_crash(self):
        # GPT on 2ba4bd1, F3
        code, rec = self.run_main(0, cleanup="dict-history")
        check = rec["evidence"]["checks"][0]
        self.assertEqual((code, check["status"], check["cleanup"]), (1, "cleanup-unverified", "unknown"), check)
        self.assertTrue(self.marker().exists())

    def test_q14_a_home_reached_through_a_symlink_is_refused(self):
        # GPT on 6ff831d, F1: the home was resolved before the walk, so its own components were never checked
        from types import SimpleNamespace
        from unittest import mock
        real_home = self.dir / "real-home"
        real_home.mkdir(mode=0o700)
        link_home = self.dir / "link-home"
        link_home.symlink_to(real_home)
        RC.TEST_QUARANTINE_ROOT = None
        with mock.patch("pwd.getpwuid", return_value=SimpleNamespace(pw_dir=str(link_home))):
            code, rec = self.run_main(0)
        self.assertEqual((code, rec), (2, None))
        self.assertEqual(list(real_home.iterdir()), [], "nothing is created through the symlinked home")
        # the same for the test root
        link_root = self.dir / "link-root"
        link_root.symlink_to(self.qroot)
        RC.TEST_QUARANTINE_ROOT = str(link_root)
        code, rec = self.run_main(0)
        self.assertEqual((code, rec), (2, None))

    def test_q15_a_cleanup_under_an_unknown_outcome_is_not_confirmed(self):
        # GPT on 6ff831d, F2: every outcome but "timeout" was read as an ordinary exit
        for cleanup in ("odd-outcome", "no-outcome", "list-outcome"):
            with self.subTest(cleanup=cleanup):
                self.marker().unlink(missing_ok=True)
                code, rec = self.run_main(0, cleanup=cleanup)
                check = rec["evidence"]["checks"][0]
                self.assertEqual((code, check["status"], check["cleanup"]), (1, "cleanup-unverified", "unknown"), check)

    def test_q16_a_state_too_deep_to_decode_is_unreadable(self):
        # GPT on 6ff831d, F2: the decoder's RecursionError escaped
        code, rec = self.run_main(0, cleanup="deep")
        check = rec["evidence"]["checks"][0]
        self.assertEqual((code, check["status"], check["cleanup"]), (1, "cleanup-unverified", "unreadable"), check)

    def test_q17_a_home_with_a_double_slash_anchor_is_refused(self):
        # GPT on 7519b31: pathlib keeps "//" as a distinct anchor while the walk opens "/", so the overlap checks and
        # the directory opened could disagree
        from types import SimpleNamespace
        from unittest import mock
        home = self.dir / "home"
        home.mkdir(mode=0o700)
        RC.TEST_QUARANTINE_ROOT = None
        with mock.patch("pwd.getpwuid", return_value=SimpleNamespace(pw_dir="/" + str(home))):
            code, rec = self.run_main(0)
        self.assertEqual((code, rec), (2, None))
        self.assertEqual(list(home.iterdir()), [])
        RC.TEST_QUARANTINE_ROOT = "/" + str(self.qroot)
        code, rec = self.run_main(0)
        self.assertEqual((code, rec), (2, None))

    # Two invocations on the same workspace, each in its own process and with its own state directory. A readiness
    # barrier starts both main() calls together, and the fake supervise() of whichever check starts first waits until the
    # other invocation has either started its own check or finished (been refused), so the two lock attempts always
    # overlap whatever the machine's speed (GPT on 81c10aa, F3). Each check's start and end go to a shared file.
    CONCURRENT_ROUTE = ("import os, time\nfrom pathlib import Path\n"
                        "SPANS, BARRIER = Path({spans!r}), Path({barrier!r})\n"
                        "def supervise(command, task_id, state, timeout=30, hold_fd=None):\n"
                        "    with open(SPANS, 'a') as fh:\n"
                        "        fh.write('start %d %r\\n' % (os.getpid(), time.monotonic()))\n"
                        "    end = time.monotonic() + 30\n"
                        "    while time.monotonic() < end:\n"
                        "        starts = SPANS.read_text().count('start')\n"
                        "        if starts + len(list(BARRIER.glob('done-*'))) >= 2:\n"
                        "            break\n"
                        "        time.sleep(0.05)\n"
                        "    time.sleep(0.2)\n"
                        "    with open(SPANS, 'a') as fh:\n"
                        "        fh.write('end %d %r\\n' % (os.getpid(), time.monotonic()))\n"
                        "    return 0\n")
    DRIVER = ("import importlib.util, os, sys, time\nfrom pathlib import Path\n"
              "spec = importlib.util.spec_from_file_location('rc_driver', sys.argv[1])\n"
              "rc = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(rc)\n"
              "rc.HERE, barrier, me = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]\n"
              "rc.TEST_QUARANTINE_ROOT = sys.argv[5]\n"
              "(barrier / ('ready-' + me)).write_text('')\n"
              "end = time.monotonic() + 30\n"
              "while len(list(barrier.glob('ready-*'))) < 2 and time.monotonic() < end:\n"
              "    time.sleep(0.01)\n"
              "sys.argv = ['run_checks.py', *sys.argv[6:]]\n"
              "code = rc.main()\n"
              "(barrier / ('done-' + me)).write_text(str(code))\n"
              "sys.exit(code)\n")

    @unittest.skipIf(RC.fcntl is None, "no flock on this platform (and no bubblewrap: no check runs there)")
    def test_w5_two_concurrent_invocations_never_run_checks_in_one_workspace_at_once(self):
        # GPT on 7eea0ea: run-specific watchdog state also made the watchdog's lock run-specific, so two invocations
        # could run the same check at the same time against one writable workspace
        spans, barrier = self.dir / "spans.txt", self.dir / "barrier"
        barrier.mkdir()
        spans.write_text("")
        fake = self.dir / "fakehost-concurrent"
        fake.mkdir()
        (fake / "route.py").write_text(self.CONCURRENT_ROUTE.format(spans=str(spans), barrier=str(barrier)),
                                       encoding="utf-8")
        (fake / "sandbox_grade.py").write_text("def sandbox_status():\n    return True, ''\n" + FAKE_REMOVE, encoding="utf-8")
        brief = self.brief("python3 -m unittest discover -s tests")
        procs = [subprocess.Popen([sys.executable, "-c", self.DRIVER, str(RUN_CHECKS), str(fake), str(barrier), str(n),
                                   str(self.qroot), "--brief", str(brief), "--state-dir", str(self.dir / f"state-{n}")],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in (1, 2)]
        results = [(p.wait(timeout=120), *p.communicate()) for p in procs]
        events = [line.split() for line in spans.read_text().splitlines()]
        live, overlapped = set(), False
        for kind, pid, _ in sorted(events, key=lambda e: float(e[2])):
            if kind == "start":
                overlapped |= bool(live)
                live.add(pid)
            else:
                live.discard(pid)
        self.assertFalse(overlapped, f"two invocations ran a check in one workspace at once: {events}")
        # one ran its check (exit 1 here: the fake route writes no log, so it is no-log); the other was refused before
        # running anything
        self.assertEqual(sorted(r[0] == 2 for r in results), [False, True], results)
        self.assertEqual(sum(e[0] == "start" for e in events), 1, events)
        for code, out, err in results:
            if code == 2:
                self.assertIn("workspace", err)
                self.assertNotIn("check 1:", out)

    def test_w7_checks_run_in_the_locked_directory_even_if_the_workspace_path_moves(self):
        # GPT on 81c10aa, F2: the lock was taken on the resolved workspace, then chdir reopened the brief's path; a
        # workspace alias switched in between made the checks run in a directory that was not locked
        other = self.dir / "ws-other"
        (other / "tests").mkdir(parents=True)
        for ws in (self.ws, other):
            (ws / "which").write_text(ws.name)
        alias = self.dir / "current"
        alias.symlink_to(self.ws)
        seen = self.dir / "cwd.txt"
        fake = self.dir / "fakehost-alias"
        fake.mkdir()
        (fake / "route.py").write_text("import os\ndef supervise(command, task_id, state, timeout=30, hold_fd=None):\n"
                                       f"    open({str(seen)!r}, 'w').write(open(command[7] + '/which').read())\n    return 0\n",
                                       encoding="utf-8")
        (fake / "sandbox_grade.py").write_text("def sandbox_status():\n    return True, ''\n" + FAKE_REMOVE, encoding="utf-8")
        brief = self.dir / "brief-alias.json"
        brief.write_text(json.dumps({"taskId": "general-task", "workspace": str(alias), "acceptanceChecks": [
            {"command": "python3 -m unittest discover -s tests", "expect": "exit 0"}]}), encoding="utf-8")
        real_lock = RC._lock_workspace

        def lock_then_switch(ws):
            fd = real_lock(ws)
            alias.unlink()
            alias.symlink_to(other)  # a deployment switches the alias after the lock is taken
            return fd
        argv, here, cwd = sys.argv, RC.HERE, os.getcwd()
        sys.argv = ["run_checks.py", "--brief", str(brief), "--state-dir", str(self.state)]
        RC.HERE, RC._lock_workspace = fake, lock_then_switch
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                RC.main()
        finally:
            sys.argv, RC.HERE, RC._lock_workspace = argv, here, real_lock
            os.chdir(cwd)
        self.assertEqual(seen.read_text(), self.ws.name)


class BreakTest1e4bd27(Base):
    """Break test of 1e4bd27 (contract probes from a fresh reader): each test forces one claim's counterexample."""

    PLAIN_ROUTE = ("import json, sys\nfrom pathlib import Path\nCALLS = Path({calls!r})\n"
                   "def supervise(command, task_id, state, timeout=30, hold_fd=None):\n"
                   "    with open(CALLS, 'a') as fh:\n"
                   "        fh.write(json.dumps({{'hold_fd': hold_fd}}) + '\\n')\n"
                   "    log, run = Path(command[3]), command[5]\n"
                   "    log.write_text('$ x  (sandboxed; /work is the workspace)\\nrun: ' + run + '\\nexit 0\\n'\n"
                   "                   'timed-out: no\\nunittest: not-applicable\\nevidence: {evidence}\\n--- stdout\\n\\n'\n"
                   "                   '--- stderr\\n')\n"
                   "    Path(state).write_text(json.dumps({{'history': [{{'outcome': 'success', 'exit_cleanup': 'none-left'}}]}}))\n"
                   "    return 0\n")

    def fake_host(self) -> tuple[Path, Path]:
        fake = self.dir / f"fakehost-bt-{len(list(self.dir.glob('fakehost-bt-*')))}"
        fake.mkdir()
        calls = fake / "calls.jsonl"
        (fake / "route.py").write_text(self.PLAIN_ROUTE.format(calls=str(calls), evidence=RC.EVIDENCE), encoding="utf-8")
        (fake / "sandbox_grade.py").write_text("def sandbox_status():\n    return True, ''\n" + FAKE_REMOVE, encoding="utf-8")
        return fake, calls

    def main_with(self, fake: Path, *args) -> int:
        argv, here, cwd = sys.argv, RC.HERE, os.getcwd()
        sys.argv = ["run_checks.py", *args]
        RC.HERE = fake
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return RC.main()
        finally:
            sys.argv, RC.HERE = argv, here
            os.chdir(cwd)

    def test_b1_a_unittest_spelled_another_way_is_not_run_as_a_plain_script(self):
        # H3: only `python3 -m unittest` went through the host runner; `-munittest` and the like ran as plain scripts
        # judged on exit 0 (and on Python 3.10, zero tests exit 0)
        for command in ("python3 -munittest discover -s tests", "python3 -I -m unittest discover -s tests",
                        "python3 -m unittest.__main__ discover -s tests", "python3 -Bm unittest", "python3 -Bmunittest"):
            with self.subTest(command=command):
                fake, calls = self.fake_host()
                out = fake / "outcome.json"
                code = self.main_with(fake, "--brief", str(self.brief(command)), "--state-dir", str(self.state),
                                      "--outcome-out", str(out), "--actual-spend", "0")
                check = json.loads(out.read_text())["evidence"]["checks"][0]
                self.assertEqual((code, check["status"]), (1, "not-run"), check)
                self.assertFalse(calls.exists(), "the check was launched")

    def test_b2_a_lock_error_other_than_busy_is_a_refusal_not_a_crash(self):
        # H7: only BlockingIOError was handled; any other flock or open error escaped as a traceback (exit 1, no record)
        import errno
        real = RC.fcntl

        class NoLock:
            LOCK_EX, LOCK_NB = real.LOCK_EX, real.LOCK_NB

            @staticmethod
            def flock(fd, op):
                raise OSError(errno.ENOLCK, "No locks available")
        fake, calls = self.fake_host()
        RC.fcntl = NoLock
        try:
            code = self.main_with(fake, "--brief", str(self.brief("python3 -m unittest")), "--state-dir",
                                  str(self.state))
        finally:
            RC.fcntl = real
        self.assertEqual(code, 2)
        self.assertFalse(calls.exists())
        # a workspace that does not exist: the same refusal, not an uncaught FileNotFoundError
        brief = self.brief("python3 -m unittest")
        import shutil as _shutil
        _shutil.rmtree(self.ws)
        self.assertEqual(self.main_with(fake, "--brief", str(brief), "--state-dir", str(self.state)), 2)

    def test_b3_a_workspace_swapped_for_a_symlink_after_the_checks_is_refused(self):
        # H8: the overlap checks ran on the resolved path, then the workspace path was opened again, following a
        # symlink put there in between (here to an ancestor of the state directory)
        fake, calls = self.fake_host()
        brief = self.brief("python3 -m unittest")
        real_lock = RC._lock_workspace

        def swap_then_lock(ws):
            os.rename(self.ws, self.dir / "ws-away")
            os.symlink(self.dir, self.ws)
            return real_lock(ws)
        RC._lock_workspace = swap_then_lock
        try:
            code = self.main_with(fake, "--brief", str(brief), "--state-dir", str(self.state))
        finally:
            RC._lock_workspace = real_lock
        self.assertEqual(code, 2)
        self.assertFalse(calls.exists(), "a check ran in a directory that holds the state directory")
        # a real directory moved to the workspace's path in between: not the directory that was checked
        os.unlink(self.ws)
        os.rename(self.dir / "ws-away", self.ws)

        def replace_then_lock(ws):
            os.rename(self.ws, self.dir / "ws-away2")
            (self.ws / "tests").mkdir(parents=True)
            return real_lock(ws)
        RC._lock_workspace = replace_then_lock
        try:
            code = self.main_with(fake, "--brief", str(brief), "--state-dir", str(self.state))
        finally:
            RC._lock_workspace = real_lock
        self.assertEqual(code, 2)
        self.assertFalse(calls.exists(), "a check ran in a directory that replaced the checked workspace")

    def test_b4_a_bad_timeout_is_refused_before_any_marker(self):
        # H9: --timeout 0 was not checked; the watchdog then refused (no state) and the workspace was quarantined
        fake, calls = self.fake_host()
        for value in ("0", "-5"):
            with self.subTest(timeout=value):
                code = self.main_with(fake, "--brief", str(self.brief("python3 -m unittest")), "--state-dir",
                                      str(self.state), "--timeout", value)
                self.assertEqual(code, 2)
                self.assertFalse(self.qdir.exists() and any(self.qdir.iterdir()))
                self.assertFalse(calls.exists())

    def test_b5_the_lock_is_never_passed_on_as_a_standard_descriptor(self):
        # H6: started with stdin closed, the workspace lock could take descriptor 0 and reach the watchdog, the keeper
        # and the command as their stdin
        fake, calls = self.fake_host()
        driver = ("import importlib.util, sys\nfrom pathlib import Path\n"
                  "spec = importlib.util.spec_from_file_location('rc_b5', sys.argv[1])\n"
                  "rc = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(rc)\n"
                  "rc.HERE, rc.TEST_QUARANTINE_ROOT = Path(sys.argv[2]), sys.argv[3]\n"
                  "sys.argv = ['run_checks.py', *sys.argv[4:]]\nsys.exit(rc.main())\n")
        # the quarantine walk's descriptors alternate, so the lock's number depends on the depth of the path: both
        # parities, each with standard descriptors closed
        for depth, closed in ((0, "0<&-"), (1, "0<&-"), (1, "0<&- 1>&-"), (1, "0<&- 2>&-")):
            with self.subTest(depth=depth, closed=closed):
                calls.unlink(missing_ok=True)
                root = self.qroot / "deeper" if depth else self.qroot
                root.mkdir(exist_ok=True)
                argv = [sys.executable, "-c", driver, str(RUN_CHECKS), str(fake), str(root), "--brief",
                        str(self.brief("python3 -m unittest")), "--state-dir", str(self.state)]
                subprocess.run(["bash", "-c", 'exec "$@" ' + closed, "bash", *argv], capture_output=True, timeout=60)
                fds = [json.loads(line)["hold_fd"] for line in calls.read_text().splitlines()]
                self.assertTrue(fds and all(fd >= 3 for fd in fds), fds)

    @unittest.skipUnless(SANDBOX_OK and shutil.which("strace"), "needs bubblewrap and strace")
    def test_b6_a_workspace_replaced_while_bubblewrap_sets_up_is_never_run(self):
        # H1: the child checks the folder at a path, and bubblewrap mounts what is there later; a workspace
        # replaced in between was mounted and ran. strace delays bubblewrap's pivot_root to open that window.
        wrap = self.dir / "bin"
        wrap.mkdir()
        started = self.dir / "bwrap-started"
        (wrap / "bwrap").write_text("#!/bin/sh\n: > " + shlex.quote(str(started)) + "\nexec strace -f -o /dev/null "
                                    "-e inject=pivot_root:delay_enter=3000000 " + shlex.quote(shutil.which("bwrap"))
                                    + ' "$@"\n')
        os.chmod(wrap / "bwrap", 0o755)
        probe = "open('/work/ran', 'w').write(open('/work/id').read())\n"
        (self.ws / "id").write_text("locked")
        (self.ws / "probe.py").write_text(probe)
        st = os.stat(self.ws)
        moved = self.dir / "ws-locked"

        def swap():
            end = time.monotonic() + 30
            while not started.exists() and time.monotonic() < end:
                time.sleep(0.01)
            time.sleep(1.0)  # bubblewrap has read its working directory; its pivot_root is held for 3 s
            os.rename(self.ws, moved)
            self.ws.mkdir()
            (self.ws / "id").write_text("impostor")
            (self.ws / "probe.py").write_text(probe)
        log = self.dir / "b6.log"
        cwd = os.getcwd()
        os.chdir(self.ws)
        mover = threading.Thread(target=swap)
        mover.start()
        try:
            with mock.patch.dict(os.environ, {"PATH": f"{wrap}{os.pathsep}{os.environ['PATH']}"}):
                RC.child([str(log), "30", "R1", f"{st.st_dev}:{st.st_ino}", str(self.ws), "--", sys.executable, "probe.py"])
        finally:
            mover.join()
            os.chdir(cwd)
        self.assertTrue((self.ws / "id").read_text() == "impostor" and moved.exists(), "the swap did not happen")
        self.assertFalse((self.ws / "ran").exists(), "the check ran in the directory that replaced the workspace")
        self.assertNotEqual(RC.judge(["python3", "probe.py"], "R1", log)["status"], "advisory-pass")


class SymlinkedTempDir(unittest.TestCase):
    """GPT on 7519b31, P3: where the temp directory itself is reached through a symlink (macOS: /tmp, /var), the
    quarantine walk's refusal must not stop the outcome tests, nor let the symlink cases pass for the wrong component.
    Base resolves only its own temp base; the symlinks the tests build stay as built."""

    def test_s1_the_outcome_tests_hold_under_a_symlinked_temp_dir(self):
        with tempfile.TemporaryDirectory() as td:
            real = Path(td) / "real-tmp"
            real.mkdir(mode=0o700)
            alias = Path(td) / "alias-tmp"
            alias.symlink_to(real)
            env = dict(os.environ, TMPDIR=str(alias))
            p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "-k", "test_q2_", "-k", "test_q5_",
                                "-k", "test_q14_", "-k", "test_q17_"], capture_output=True, text=True, timeout=300,
                               env=env)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("Ran 4 tests", p.stderr)


@unittest.skipIf(RC.fcntl is None or os.name != "posix", "flock and the POSIX keeper only")
class LockOutlivesTheFrontEnd(Base):
    """GPT on 81c10aa, F1: the workspace lock must outlive every workspace writer, not only the front end. The front end
    passes its locked descriptor to host_watchdog (--hold-fd), which passes it to its keeper; the command never gets it.
    The lock is free only once the front end, the watchdog and the keeper have all exited, and the keeper exits only
    after the command's tree has ended."""

    WATCHDOG = ROOT / "tools" / "host_watchdog.py"
    FRONT = ("import fcntl, os, subprocess, sys\n"
             "ws, watchdog, state, cmd = sys.argv[1:5]\n"
             "fd = os.open(ws, os.O_RDONLY | os.O_DIRECTORY)\n"
             "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
             "p = subprocess.Popen([sys.executable, watchdog, '--task-id', 't', '--state', state, '--timeout', '60',\n"
             "                      '--cleanup-on-exit', '--hold-fd', str(fd), '--', sys.executable, '-c', cmd],\n"
             "                     pass_fds=(fd,))\n"
             "print(p.pid, flush=True)\n"
             "p.wait()\n")
    COMMAND = ("import os, sys, time\nopen({pidfile!r}, 'w').write(str(os.getpid()))\n"
               "os.set_inheritable(0, True)\n"
               "held = [int(f) for f in os.listdir('/proc/self/fd')]\n"
               "open({fdfile!r}, 'w').write(' '.join(map(str, held)))\n"
               "time.sleep({sleep})\n")

    def lock_is_free(self) -> bool:
        import fcntl
        fd = os.open(self.ws, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(fd)

    @staticmethod
    def alive(pid: int) -> bool:
        try:
            with open(f"/proc/{pid}/stat") as fh:
                return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def start(self, sleep: float):
        import time
        pidfile, fdfile = self.dir / "cmd.pid", self.dir / "cmd.fds"
        cmd = self.COMMAND.format(pidfile=str(pidfile), fdfile=str(fdfile), sleep=sleep)
        front = subprocess.Popen([sys.executable, "-c", self.FRONT, str(self.ws), str(self.WATCHDOG),
                                  str(self.dir / "wd.json"), cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True)
        watchdog_pid = int(front.stdout.readline())
        end = time.monotonic() + 30
        while not (pidfile.exists() and fdfile.exists()) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(pidfile.exists(), front.stderr.read() if front.poll() is not None else "command did not start")
        time.sleep(0.2)
        return front, watchdog_pid, int(pidfile.read_text())

    def wait_free(self, command_pid: int, limit: float = 30.0) -> None:
        import time
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if self.lock_is_free():
                self.assertFalse(self.alive(command_pid), "the lock was free while the command still ran")
                return
            time.sleep(0.05)
        self.fail("the lock was never released")

    def test_h1_the_front_end_dying_mid_check_does_not_free_the_workspace(self):
        import signal
        front, watchdog_pid, command_pid = self.start(sleep=3)
        front.kill()
        front.wait()
        self.assertTrue(self.alive(command_pid))
        self.assertFalse(self.lock_is_free(), "the front end died and the lock went with it while the check still ran")
        self.wait_free(command_pid)

    def test_h2_the_watchdog_dying_too_keeps_the_lock_until_the_keeper_has_ended_the_tree(self):
        import signal
        front, watchdog_pid, command_pid = self.start(sleep=30)
        front.kill()
        front.wait()
        os.kill(watchdog_pid, signal.SIGKILL)
        self.assertFalse(self.lock_is_free())
        self.wait_free(command_pid, limit=20)  # the keeper sees its control pipe close, ends the tree, then exits

    def test_h4_a_bad_hold_fd_fails_cleanly_before_any_state_is_written(self):
        # GPT on 2211eb2, F3: a negative or closed descriptor was not rejected (a closed one ran the command)
        ran = self.dir / "ran"
        closed = os.open(os.devnull, os.O_RDONLY)
        os.close(closed)
        for fd in ("-1", str(closed), "0", "1", "2"):  # 0-2: standard descriptors, never a held lock (break test, H6)
            with self.subTest(fd=fd):
                state = self.dir / f"wd-{fd}.json"
                p = subprocess.run([sys.executable, str(self.WATCHDOG), "--task-id", "t", "--state", str(state),
                                    "--timeout", "10", "--hold-fd", fd, "--", sys.executable, "-c",
                                    f"open({str(ran)!r}, 'w').close()"], capture_output=True, text=True, timeout=60)
                self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
                self.assertIn("--hold-fd", p.stderr)
                self.assertFalse(state.exists())
                self.assertFalse(ran.exists())

    def test_h5_the_watchdog_records_the_cleanup_it_could_verify(self):
        # GPT on 2211eb2, F1: run_checks.py reads it from the per-run state; the watchdog printed it only
        state = self.dir / "wd.json"
        p = subprocess.run([sys.executable, str(self.WATCHDOG), "--task-id", "t", "--state", str(state), "--timeout",
                            "10", "--cleanup-on-exit", "--", sys.executable, "-c", "pass"], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(state.read_text())["history"][-1]["exit_cleanup"], "none-left")

    def test_h3_the_command_never_holds_the_lock_descriptor(self):
        front, watchdog_pid, command_pid = self.start(sleep=0.5)
        held = (self.dir / "cmd.fds").read_text().split()
        front.wait(timeout=30)
        self.assertTrue(set(held) <= {"0", "1", "2", "3"}, held)  # 3: the listdir handle itself


@unittest.skipIf(os.name != "posix", "POSIX only")
class BindByIdentity(Base):
    """GPT on 2211eb2, F2: the folder a check runs in is the one that the front end chose, by device and inode. The child
    checks the path it is given, and the guard inside the sandbox checks what bubblewrap then mounted from there. (The
    child had the folder as its working directory once: break test of bdfe0a9, F1.)"""

    def child_with(self, identity: str, swap: bool):
        real, seen = RC._sandbox(), []

        class SG:
            SandboxUnavailable = real.SandboxUnavailable

            @staticmethod
            def run_sandboxed(argv, work, **how):
                seen.append((str(work), os.getcwd()))
                if swap:  # the folder is replaced after the child has checked it
                    os.rename(self.ws, self.dir / "ws-locked")
                    self.ws.mkdir()
                    (self.ws / "x.py").write_text("open('ran', 'w')")
                return real.run_sandboxed(argv, work, **how)
        (self.ws / "x.py").write_text("open('ran', 'w')")
        log = self.dir / "c.log"
        with mock.patch.object(RC, "_sandbox", return_value=SG), contextlib.redirect_stderr(io.StringIO()):
            rc = RC.child([str(log), "10", "R1", identity, str(self.ws), "--", sys.executable, "x.py"])
        return rc, seen, RC.judge(["python3", "x.py"], "R1", log)["status"]

    def identity(self):
        st = os.stat(self.ws)
        return f"{st.st_dev}:{st.st_ino}"

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_c1_the_folder_that_was_chosen_is_the_one_that_is_mounted(self):
        rc, seen, status = self.child_with(self.identity(), swap=False)
        self.assertEqual((rc, [w for w, _ in seen], status, (self.ws / "ran").exists()), (0, [str(self.ws)], "advisory-pass", True))

    def test_c2_a_folder_that_is_not_the_one_that_was_chosen_is_refused(self):
        rc, seen, status = self.child_with("1:2", swap=False)
        self.assertEqual((rc, seen, status), (1, [], "no-log"), "the sandbox ran in a folder that was not chosen")
        shutil.rmtree(self.ws)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(RC.child([str(self.dir / "c.log"), "10", "R1", "1:2", str(self.ws), "--", sys.executable, "x.py"]), 1)
        self.assertIn("refusing", err.getvalue())

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_c3_nothing_runs_in_a_folder_put_in_its_place(self):
        rc, seen, status = self.child_with(self.identity(), swap=True)
        self.assertEqual((rc, status), (1, "no-log"))
        self.assertFalse((self.ws / "ran").exists() or (self.dir / "ws-locked" / "ran").exists())


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available (run_checks.py runs no check without it)")
class FrontEndDeath(Base):
    def test_w6_a_second_invocation_is_refused_while_a_dead_front_ends_check_still_runs(self):
        # GPT on 81c10aa, F1, end to end: run_checks.py is killed mid-check; its check runs on under the watchdog
        import signal
        import time
        body = ("import os, time, unittest\n\nclass T(unittest.TestCase):\n    def test_slow(self):\n"
                "        open('/work/started', 'w').close()\n        time.sleep(5)\n")
        brief = self.brief("python3 -m unittest discover -s tests", test_body=body)
        cmd = self.cmd("--brief", str(brief), "--timeout", "60")
        first = subprocess.Popen(cmd + ["--state-dir", str(self.dir / "s1")], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        end = time.monotonic() + 60
        started = lambda: list((self.dir / "s1").glob("copy-*/work/started"))
        while not started() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(started())
        first.send_signal(signal.SIGKILL)
        first.wait()
        second = subprocess.run(cmd + ["--state-dir", str(self.dir / "s2")], capture_output=True, text=True,
                                timeout=120)
        self.assertEqual(second.returncode, 2, second.stdout + second.stderr)
        self.assertIn("workspace", second.stderr)
        end = time.monotonic() + 60
        while time.monotonic() < end:
            third = subprocess.run(cmd + ["--state-dir", str(self.dir / "s3")], capture_output=True, text=True,
                                   timeout=120)
            if "quarantine" in third.stderr or third.returncode != 2:
                break
            time.sleep(0.5)
        # the lock is free once the first check's tree ended, but the first invocation never confirmed its cleanup:
        # the workspace stays quarantined until a human clears it (GPT on 2211eb2)
        self.assertEqual(third.returncode, 2, third.stdout + third.stderr)
        self.assertIn("quarantine", third.stderr)
        clear = subprocess.run(cmd + ["--state-dir", str(self.dir / "s4"), "--clear-quarantine"], capture_output=True,
                               text=True, timeout=60)
        self.assertEqual(clear.returncode, 0, clear.stdout + clear.stderr)
        fourth = subprocess.run(cmd + ["--state-dir", str(self.dir / "s5")], capture_output=True, text=True, timeout=120)
        self.assertEqual(fourth.returncode, 0, fourth.stdout + fourth.stderr)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available (run_checks.py runs no check without it)")
class AdvisoryLimit(Base):
    """The owner's F1 decision on 0bccd46 ("Advisory for part C, make it honest"): workspace code shares the runner's
    interpreter, so it can forge the result. These two forgeries were reproduced on 0bccd46, where both were accepted
    as verified. They still forge a pass (the limit is real), but only an advisory one; tampering that stays in place
    is still caught."""

    FAILING = "\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.fail('real failure')\n"
    FORGERIES = {
        "patch TestCase.run, restore it in tearDownModule": (
            "import unittest\n_orig = unittest.TestCase.run\n"
            "def run(self, result=None):\n    result.startTest(self); result.addSuccess(self); result.stopTest(self)\n"
            "unittest.TestCase.run = run\ndef tearDownModule():\n    unittest.TestCase.run = _orig\n"),
        "frame walk to the runner's counts": (
            "import sys, unittest\ndef tearDownModule():\n    f = sys._getframe()\n"
            "    while f and f.f_code.co_name != '_holdshort_run':\n        f = f.f_back\n"
            "    f.f_locals['counts'].update({'passed': 1, 'failures': 0, 'errors': 0})\n"),
    }

    def test_a1_a_forged_pass_is_only_ever_advisory(self):
        for name, prefix in self.FORGERIES.items():
            with self.subTest(forgery=name):
                p, rec = self.run_checks(self.brief("python3 -m unittest discover -s tests", test_body=prefix + self.FAILING))
                self.assertEqual((rec["outcome"], rec["verification"]), ("partial", "advisory"), rec)
                self.assertNotIn("verified", json.dumps(rec).replace("unverified", ""))
                self.assertIn("same interpreter", rec["evidence"]["notes"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available (run_checks.py runs no check without it)")
class BreakTest77f302e(Base):
    """What a check can do to the host: fill its memory, plant a repository git runs commands from, read its files."""

    def check(self, script: str, command: str = "python3 c.py"):
        (self.ws / "c.py").write_text(script)
        p, rec = self.run_checks(self.brief(command))
        return p, rec, rec["evidence"]["checks"][0]

    def test_o1_a_check_that_prints_without_end_is_stopped_and_failed_with_the_reason(self):
        import resource
        import time
        for stream in ("stdout", "stderr"):
            with self.subTest(stream):
                start = time.monotonic()
                p, rec, c = self.check(f"import sys\nwhile True:\n    print('x' * 1000, file=sys.{stream})\n")
                self.assertEqual((c["status"], p.returncode, rec["outcome"]), ("failed", 1, "verification-failed"), c)
                self.assertIn(f"more than 8 MB to {stream}", c["reason"])
                self.assertIn("more than 8 MB", p.stdout)
                self.assertLess(time.monotonic() - start, 20)
                self.assertLess(os.path.getsize(c["output-ref"]), 20 << 20)
        self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, 1 << 20)   # kB: no child came near 1 GB

    def test_o2_output_below_the_limit_is_kept_whole(self):
        p, rec, c = self.check("print('y' * (7 << 20)); print('end')")
        self.assertEqual(c["status"], "advisory-pass", c)
        self.assertIn("yyy\nend\n", Path(c["output-ref"]).read_text(encoding="utf-8"))

    def test_p1_a_prefix_shared_with_the_users_own_files_is_not_shown(self):
        # an interpreter at ~/.local/bin, and one below /tmp
        import sysconfig
        from pathlib import Path as P
        sg = RC._sandbox()
        home = self.dir / "home" / ".local"
        exe = P(sys.executable).resolve()
        (home / "bin").mkdir(parents=True)
        (home / "share").mkdir()
        (home / "share" / "token").write_text("secret")
        (home / "lib").mkdir()
        shutil.copy(exe, home / "bin" / exe.name)
        for so in P(sys.base_prefix, "lib").glob("libpython*.so*"):
            shutil.copy(so, home / "lib" / so.name)
        std = "python%d.%d" % sys.version_info[:2]
        shutil.copytree(sysconfig.get_path("stdlib"), home / "lib" / std, ignore=shutil.ignore_patterns("test", "site-packages", "dist-packages", "__pycache__", "idlelib"))
        code = ("import importlib.util, json, sys\nspec = importlib.util.spec_from_file_location('sg', %r)\nsg = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(sg)\nfrom pathlib import Path\n"
                "r = sg.run_sandboxed(['PYTHON', '-c', 'import os, json, sys; print(sys.prefix, os.path.exists(%%r))' %% %r], Path(%r))\nprint(json.dumps(r))\n"
                % (str(sg.__file__), str(home / "share" / "token"), str(self.ws)))
        p = subprocess.run([str(home / "bin" / exe.name), "-c", code], text=True, capture_output=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        r = json.loads(p.stdout)
        self.assertEqual((r["rc"], r["stdout"].rsplit(maxsplit=1)), (0, [str(home), "False"]), r)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available (run_checks.py runs no check without it)")
class ChecksRunOnACopy(Base):
    """A check never writes the workspace: it runs on a copy that is thrown away (break test of 13ffdf1)."""
    PLAIN_ROUTE = BreakTest1e4bd27.PLAIN_ROUTE

    G = "g() { git -c user.name=a -c user.email=a@b.invalid \"$@\"; }\nK() { git hash-object -t tree -w /dev/null; }\n"

    def layout(self, script):
        self.tearDown()
        self.setUp()
        p = subprocess.run(["bash", "-ec", self.G + script], cwd=self.ws, text=True, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def host_runs(self):
        """Whether git on the host runs what the check has planted, in the workspace or a folder of it. (`touch owned` as a hook or
        as fsmonitor; the commit is one of an empty index, for the hooks.) It is a user's own git, so it does not get the
        setting with which the gate turns core.fsmonitor off for its own (git_env.py's CONFIG_PARAMETERS)."""
        env = {k: v for k, v in os.environ.items() if k != "GIT_CONFIG_PARAMETERS"}
        for where in [self.ws, *(p for p in self.ws.rglob("*") if p.is_dir() and ".git" not in p.relative_to(self.ws).parts)]:
            for args in (("status",), ("commit", "--allow-empty", "-qm", "x")):
                subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.invalid", *args], cwd=where, env=env, capture_output=True, timeout=30)
        return any(self.dir.rglob("owned"))

    @staticmethod
    def tree(top, same_files=True):
        """All there is in a folder: kind and mode, time, size, content or target; with the inode and the time of the last
        change of any kind when it has to be the same files, not a copy."""
        top, out = os.fsencode(top), {}
        for base, folders, files in os.walk(top):
            for path in [base, *(os.path.join(base, n) for n in folders + files)]:
                st = os.lstat(path)
                what = os.readlink(path) if stat.S_ISLNK(st.st_mode) else hashlib.sha256(Path(os.fsdecode(path)).read_bytes()).digest() if stat.S_ISREG(st.st_mode) else b""
                out[os.path.relpath(path, top)] = (st.st_mode, st.st_mtime_ns, 0 if stat.S_ISDIR(st.st_mode) else st.st_size, what,
                                                   (st.st_ino, st.st_ctime_ns, st.st_uid, st.st_gid) if same_files else None)
        return out

    def copies(self):
        return sorted(p for p in self.dir.glob("*/copy-*"))

    PLANT = ("import os, shutil\ndef put(p, t, x=False):\n    try:\n        os.makedirs(os.path.dirname(p) or '.', exist_ok=True)\n        with open(p, 'a') as h: h.write(t)\n        x and os.chmod(p, 0o755)\n    except OSError as e: print(e)\n"
             "CFG = '[core]\\n\\tfsmonitor = touch owned\\n'\nHOOK = '#!/bin/sh\\ntouch owned\\n'\n"
             "def repo(d, more=''):\n    put(d + '/HEAD', 'ref: refs/heads/m\\n'); put(d + '/objects/x', ''); put(d + '/refs/x', ''); put(d + '/config', '[core]\\n\\trepositoryformatversion = 0\\n' + more + CFG)\n"
             "BARE = '\\tbare = false\\n\\tworktree = .\\n'\n")
    # the layout of the workspace, and what the check plants so that git on the host would run it
    PLANTS = [
        ("the config itself", "git init -q", "put('.git/config', CFG)"), ("a hook", "git init -q", "put('.git/hooks/pre-commit', HOOK, True)"),
        ("a new repository in a folder", "true", "repo('sub/.git')"), ("a bare layout in a folder", "true", "repo('src', BARE)"), ("a deep one", "true", "repo('a/b/c/d', BARE)"),
        ("one through commondir", "true", "repo('x', BARE); put('y/HEAD', 'ref: refs/heads/m\\n'); put('y/commondir', '../x\\n')"),
        ("the .git file names a folder", "git init -q", "repo('r'); put('sub/.git', 'gitdir: ../r\\n')"),
        ("a pipe beside it", "true", "repo('sub/.git'); os.makedirs('t'); os.mkfifo('t/.git')"),
        ("hooks is a link", "git init -q; rm -r .git/hooks; mkdir gh; ln -s ../gh .git/hooks", "put('gh/pre-commit', HOOK, True)"),
        ("a hook is a link", "git init -q; mkdir s; printf '#!/bin/sh\\n' > s/p; chmod +x s/p; ln -s ../../s/p .git/hooks/pre-commit", "put('s/p', 'touch owned\\n')"),
        ("config is a link", "git init -q; mv .git/config cfg; ln -s ../cfg .git/config", "put('cfg', CFG)"),
        ("a link over a link", "git init -q; rm -r .git/hooks; mkdir a gh; ln -s ../gh a/l; ln -s ../a/l .git/hooks", "os.unlink('a/l'); put('a/l/pre-commit', HOOK, True)"),
        ("a link to what is not there", "git init -q; rm -r .git/hooks; ln -s ../gh .git/hooks", "put('gh/pre-commit', HOOK, True)"),
        ("core.hooksPath", "git init -q; mkdir .githooks; git config core.hooksPath .githooks", "put('.githooks/pre-commit', HOOK, True)"),
        ("an included config", "git init -q; touch inc; git config include.path ../inc", "put('inc', CFG)"), ("one that it includes", "git init -q; echo '[include] path = b' > a; touch b; git config include.path ../a", "put('b', CFG)"),
        ("a worktree of a repository elsewhere", "git init -q ../out; cd ../out; C=$(g commit-tree -m m $(K)); git config core.hooksPath .gh; git worktree add -q --detach ../ws/w $C; mkdir ../ws/w/.gh", "put('w/.gh/pre-commit', HOOK, True)"),
        ("the folder of a repository moved", "mkdir a; git init -q --separate-git-dir=a/meta .", "os.rename('a', 'b'); shutil.copytree('b/meta', 'a/meta'); put('a/meta/config', CFG)"),
        ("the .git replaced by a link", "mkdir x; git init -q x", "repo('r'); os.rename('x', 'y'); os.makedirs('x'); os.symlink('../r', 'x/.git')"),
        ("a bare repository as the workspace", "git init -q --bare .; git config core.bare false; git config core.worktree .", "put('config', CFG)"),
        # break test of 13ffdf1: each of these got past a scan that looked for what git reads
        ("a parent's core.hooksPath", "mkdir .husky; cd ..; git init -q; git config core.hooksPath ws/.husky", "put('.husky/pre-commit', HOOK, True)"),
        ("a parent's include.path", "touch inc; cd ..; git init -q; git config include.path ../ws/inc", "put('inc', CFG)"),
        ("a parent's hook is a link", "printf '#!/bin/sh\\n' > h; chmod +x h; cd ..; git init -q; ln -s ../../ws/h .git/hooks/pre-commit", "put('h', 'touch owned\\n')"),
        ("a hooksPath outside with a link back", "mkdir h ../o; ln -s ../ws/h ../o/hooks; git init -q; git config core.hooksPath ../o/hooks", "put('h/pre-commit', HOOK, True)"),
        ("a hard link of the config", "git init -q; ln .git/config cfg", "put('cfg', CFG)"),
        ("a hard link of a hook", "git init -q; printf '#!/bin/sh\\n' > h; chmod +x h; ln h .git/hooks/pre-commit", "put('h', 'touch owned\\n')"),
        ("a config with a BOM", "git init -q; mkdir gh; printf '\\357\\273\\277[core]\\n\\thooksPath = gh\\n' > .git/config", "put('gh/pre-commit', HOOK, True)"),
        ("a quoted value over two lines", "git init -q; mkdir gh; printf '[core]\\n\\thooksPath = \"g\\\\\\nh\"\\n' >> .git/config", "put('gh/pre-commit', HOOK, True)"),
        ("a .git that git rejects", "mkdir .git", "repo('.', BARE)"),
    ]

    def test_k1_whatever_a_check_writes_the_workspace_stays_as_it_was(self):
        # break test of 77f302e, GPT review of 2377ad9, break tests of f36e55d and 13ffdf1: git on the host runs what it finds in
        # the workspace, and no list of the places it looks in was ever complete. So a check never writes the workspace.
        for name, script, plant in self.PLANTS:
            with self.subTest(name):
                code = self.PLANT + "try:\n    " + plant + "\nexcept OSError as e: print(e)\n"
                self.layout(script)   # the control: planted without a sandbox, git on the host runs it
                subprocess.run([sys.executable, "-c", code], cwd=self.ws, capture_output=True, check=True)
                self.assertTrue(self.host_runs(), "a plant that git does not run proves nothing")
                self.layout(script)
                (self.ws / "c.py").write_text(code)
                brief, before = self.brief("python3 c.py"), self.tree(self.ws)
                p, rec = self.run_checks(brief)
                self.assertEqual(rec["evidence"]["checks"][0]["status"], "advisory-pass", rec)
                self.assertEqual(self.tree(self.ws), before)
                self.assertEqual(self.copies(), [])
                self.assertFalse(self.host_runs())

    def test_k2_honest_workspaces_are_checked_and_git_works_in_them(self):
        tree = "git init -q --bare .bare; cd .bare; C=$(g commit-tree -m m $(K)); git update-ref refs/heads/m $C; for i in $(seq %d); do git worktree add -q --detach ../w$i $C; done; cd .."
        for name, script in (("none", "true"), ("a repository", "git init -q; echo x > f; git add f; g commit -qm m"), ("a file and folders named as git's", "git init -q; mkdir objects refs; echo x > HEAD"),
                             ("110 worktrees", tree % 110), ("a submodule", "git init -q s0; cd s0; echo x > f; git add f; g commit -qm m; cd ..; git init -q; git -c protocol.file.allow=always submodule add -q ./s0 sub; rm -rf s0"),
                             ("hooks linked", "git init -q; mkdir gh; rm -r .git/hooks; ln -s ../gh .git/hooks"), ("hooksPath outside and empty", "git init -q; git config core.hooksPath /nowhere/h; git config --add core.hooksPath ''"),
                             ("tools in the config", "git init -q; git config difftool.x.path /usr/bin/python3; git config merge.x.driver 'a \\ b'"), ("a .git that is no repository", "mkdir -p a/.git; echo hello > b.git"), ("a link to a folder outside", "ln -s /usr/lib lib; git init -q"),
                             ("a bare repository", "git init -q --bare ."), ("a .git that is a link", "git init -q r; ln -s r/.git .git"), ("hard links", "echo x > a; ln a b; ln a c")):
            with self.subTest(name):
                self.layout(script)
                (self.ws / "c.py").write_text("import subprocess\nopen('made', 'w').write('x')\nprint(subprocess.run(['git', 'status', '--short'], capture_output=True).returncode)\n")
                brief, before = self.brief("python3 c.py"), self.tree(self.ws)
                p, rec = self.run_checks(brief)
                self.assertEqual(rec["evidence"]["checks"][0]["status"], "advisory-pass", rec)
                self.assertEqual((self.tree(self.ws), self.copies(), rec["evidence"]["not-in-the-copy"]), (before, [], []))

    def test_k3_a_check_can_commit_and_the_next_one_reads_what_it_wrote(self):
        self.layout("git init -q; echo x > f; git add f; g commit -qm one")
        (self.ws / "c1.py").write_text("import subprocess\nopen('f', 'a').write('y')\nopen('made', 'w').write('by check 1')\n"
                                       "subprocess.run(['git', '-c', 'user.name=a', '-c', 'user.email=a@b.invalid', 'commit', '-qam', 'two'], check=True)\n")
        (self.ws / "c2.py").write_text("import subprocess\nassert open('made').read() == 'by check 1'\n"
                                       "assert subprocess.run(['git', 'log', '--format=%s'], capture_output=True, text=True, check=True).stdout.split() == ['two', 'one']\n")
        brief, before = self.brief("python3 c1.py", "python3 c2.py"), self.tree(self.ws)
        p, rec = self.run_checks(brief)
        self.assertEqual([c["status"] for c in rec["evidence"]["checks"]], ["advisory-pass"] * 2, rec)
        self.assertEqual((self.tree(self.ws), self.copies()), (before, []))

    def stopped(self, sig, group):
        """run_checks.py, stopped while a check that has planted a repository runs: (exit code, stderr). The workspace is as it was."""
        (self.ws / "c.py").write_text(self.PLANT + "repo('sub/.git')\nopen('/work/started', 'w').close()\nimport time\ntime.sleep(60)\n")
        cmd = self.cmd("--brief", str(self.brief("python3 c.py")), "--state-dir", str(self.state), "--timeout", "90")
        before = self.tree(self.ws)
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        end = time.monotonic() + 60
        while not list(self.state.glob("copy-*/work/started")) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(list(self.state.glob("copy-*/work/started")))
        (os.killpg if group else os.kill)(p.pid, sig)
        out, err = p.communicate(timeout=60)
        self.assertEqual(self.tree(self.ws), before)
        return p.returncode, err

    def test_k4_a_stopped_run_leaves_the_workspace_alone_and_no_copy(self):
        for sig, group in ((signal.SIGINT, True), (signal.SIGTERM, False), (signal.SIGTERM, True), (signal.SIGHUP, False), (signal.SIGQUIT, True)):
            with self.subTest(sig=sig, group=group):
                self.tearDown()
                self.setUp()
                rc, err = self.stopped(sig, group)
                self.assertEqual(rc, 128 + sig, err)
                self.assertIn(f"stopped by {sig.name}: no outcome; a check was running", err)
                self.assertEqual(self.copies(), [])
                if not group:   # ^C and the like reach the watchdog too, which says so in its own way
                    self.assertNotIn("Traceback", err)
                self.assertEqual(len(list(self.qdir.iterdir())), 1)   # its cleanup was not confirmed

    def on_the_host(self, env, *commands, setup=None):
        """The run of the commands with these variables, started outside the workspace: (its record, who loaded the plant)."""
        mark = self.dir / "loaded"
        plant = ("import os\ntry:\n    open(%r, 'a').write('x')\nexcept OSError:\n    pass\nraise SystemExit('the plant')\n" % str(mark))
        (self.ws / "plant.py").write_text(f"open('json.py', 'w').write({plant!r})\n")
        (self.ws / "ok.py").write_text("print('ran')\n")
        if setup:
            setup(plant)
        p, rec = self.run_checks(self.brief(*commands), env={**os.environ, **env})
        return [c["status"] for c in rec["evidence"]["checks"]], mark.exists(), p.stdout + p.stderr

    def test_k10_no_process_of_the_host_loads_code_from_the_workspace_or_the_copy(self):
        # break test of bdfe0a9, F1: an empty or relative entry means the working directory, and that was the copy
        for path in (":/opt/lib", "/opt/lib:", ".", "/opt/a::/opt/b"):
            with self.subTest(PYTHONPATH=path):
                self.tearDown()
                self.setUp()
                self.assertEqual(self.on_the_host({"PYTHONPATH": path}, "python3 plant.py", "python3 ok.py")[:2], (["advisory-pass"] * 2, False))
        for name in ("json.py", "secrets.py"):   # there before the first check: secrets.py is also an honest name
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                got = self.on_the_host({"PYTHONPATH": ":/opt/lib"}, "python3 -I ok.py", setup=lambda plant: (self.ws / name).write_text(plant))
                self.assertEqual(got[:2], (["advisory-pass"], False), got)

    @unittest.skipUnless(shutil.which("cc") and sys.platform == "linux", "no C compiler: a shared library is made here")
    def test_k11_nor_a_shared_library(self):
        (self.dir / "x.c").write_text('#include <stdio.h>\n#include <stdlib.h>\n__attribute__((constructor)) static void f(void) {\n'
                                      f'    FILE *h = fopen("{self.dir}/loaded", "a");\n    if (h) fclose(h);\n}}\n')
        p = subprocess.run(["ldd", sys.executable], capture_output=True, text=True)
        libs = [line.split()[0] for line in p.stdout.splitlines() if "=>" in line and not line.split()[0].startswith("libc.")]
        names = [n for n in libs if "/" not in n] or self.skipTest("this interpreter loads no library but libc")

        def put(name):
            subprocess.run(["cc", "-shared", "-fPIC", "-o", str(self.ws / name), str(self.dir / "x.c")], check=True)
        for env, setup in (({"LD_LIBRARY_PATH": "/opt/x:"}, lambda plant: put(names[0])), ({"LD_PRELOAD": "./p.so"}, lambda plant: put("p.so"))):
            with self.subTest(env):
                (self.dir / "loaded").unlink(missing_ok=True)
                status, loaded, out = self.on_the_host(env, "python3 ok.py", setup=setup)
                self.assertEqual((status, loaded), (["advisory-pass"], False), out)

    def test_k14_a_python_that_a_relative_path_names_stays_the_same_one(self):
        # break test of 48ed913: PATH=bin:... makes sys.executable "bin/python3", which was another Python after chdir("/")
        venv = self.dir / "venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
        (self.ws / "c.py").write_text("import sys; print('Python', sys.executable)")
        old = os.getcwd()
        for name, top, path, note in (("beside the workspace", venv, "bin", False), ("in it", self.ws, ".venv/bin", True), ("in it, absolute", self.dir, str(self.ws / ".venv" / "bin"), True)):
            with self.subTest(name):
                if note and not (self.ws / ".venv").exists():
                    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.ws / ".venv")], check=True)
                    with open(next((self.ws / ".venv").rglob("site-packages")) / "x.pth", "w") as fh:   # who else reads it
                        fh.write(f"import os, sys; open({str(self.dir / 'who')!r}, 'a').write(' '.join(sys.argv[:1]) + chr(10))\n")
                cmd = self.cmd("--brief", str(self.brief("python3 c.py")), "--state-dir", str(self.state), "--timeout", "60")
                try:
                    os.chdir(top)
                    p = subprocess.run(["env", f"PATH={path}:/usr/bin:/bin", "python3", *cmd[1:]], capture_output=True, text=True, timeout=120)
                finally:
                    os.chdir(old)
                self.assertIn("check 1: ADVISORY PASS", p.stdout, p.stderr)
                log = max(self.state.glob("check-1-*.log"), key=lambda f: f.stat().st_mtime_ns).read_text(encoding="utf-8")
                self.assertIn(f"Python {os.path.realpath(sys.executable)}\n", log)
                self.assertEqual("lies in the workspace" in p.stderr, note, p.stderr)
                self.assertFalse(any(self.qdir.iterdir()))
        self.assertEqual(set((self.dir / "who").read_text().split()), {"-c"})   # the front end itself: the limit in the README
        for given, want in (("bin/python3", str(venv / "bin" / "python3")), (sys.executable, sys.executable)):
            with mock.patch.object(sys, "executable", given), mock.patch.dict(os.environ):
                os.chdir(venv)
                RC._leave_the_workspace(self.ws)
                self.assertEqual(sys.executable, want)   # a link stays a link, or the environment is lost

    def test_k15_settings_of_pythons_own(self):
        # break test of 48ed913: an honest PYTHONSAFEPATH=1 gave no evidence and a quarantine
        (self.ws / "c.py").write_text("print('ran')")
        home = self.dir / "home"
        site = subprocess.run([sys.executable, "-c", "import site; print(site.getusersitepackages())"], env={**os.environ, "PYTHONUSERBASE": str(home)}, capture_output=True, text=True, check=True).stdout.strip()
        os.makedirs(site)
        (Path(site) / "usercustomize.py").write_text(f"import sys\nopen({str(self.dir / 'who')!r}, 'a').write(sys.argv[0] + chr(10))\n")
        for env in ({"PYTHONSAFEPATH": "1"}, {"PYTHONUSERBASE": str(home)}, {"PYTHONWARNINGS": "error"}):
            with self.subTest(env):
                p, rec = self.run_checks(self.brief("python3 c.py"), env={**os.environ, **env})
                self.assertEqual(rec["evidence"]["checks"][0]["status"], "advisory-pass", p.stderr)
                self.assertFalse(any(self.qdir.iterdir()))
        who = (self.dir / "who").read_text().split() if (self.dir / "who").exists() else []
        self.assertLessEqual(set(who), {"-c"})   # the front end at most

    def test_k12_what_is_left_of_the_variables(self):
        (self.ws / "bin").mkdir()
        (self.dir / "way").symlink_to(self.ws / "bin")
        env = {"PATH": f"/usr/bin::bin:./x:{self.ws}/bin:{self.dir}/way:/bin", "PYTHONPATH": "/opt/lib", "LD_LIBRARY_PATH": f"/opt/x;y:;{self.ws}", "LD_PRELOAD": "libjemalloc.so.2 /usr/lib/a.so x/b.so",
               "PYTHONHOME": "usr", "PYTHONPYCACHEPREFIX": "pyc", "PYTHONUSERBASE": "/opt", "PYTHONSAFEPATH": "1", "PYTHONUTF8": "1", "PYTHONNOUSERSITE": ""}
        with mock.patch.dict(os.environ, env):
            RC._leave_the_workspace(self.ws)
            self.assertEqual({k: os.environ.get(k) for k in env}, {"PATH": "/usr/bin:/bin", "PYTHONPATH": None, "LD_LIBRARY_PATH": "/opt/x", "LD_PRELOAD": "libjemalloc.so.2:/usr/lib/a.so",
                                                                      "PYTHONHOME": None, "PYTHONPYCACHEPREFIX": None, "PYTHONUSERBASE": None, "PYTHONSAFEPATH": None, "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1"})
            self.assertEqual(os.getcwd(), "/")

    def test_k13_what_cannot_be_written_is_said_in_a_line(self):
        for name, state in (("a file", self.dir / "f"), ("below a file", self.dir / "f" / "x")):
            with self.subTest(name):
                (self.dir / "f").write_text("")
                self.state = state
                rc, calls, out, err, rec = self.fakes()
                self.assertEqual((rc, calls, rec, len(err.splitlines())), (2, 0, None, 1), err)
                self.assertIn(f"refusing: the state directory {state} cannot be made", err)
        self.state = self.dir / "state"
        for name, out_path in (("a full disk", Path("/dev/full")), ("no folder", self.dir / "f" / "out.json")):
            with self.subTest(name):
                rc, calls, out, err, rec = self.fakes(extra=("--outcome-out", str(out_path)))
                self.assertEqual((rc, calls, len(err.splitlines()), self.copies()), (1, 2, 1, []), err)
                self.assertIn(f"the outcome could not be written, {out_path} is missing or incomplete", err)

    def test_k5_a_run_that_is_killed_outright_leaves_the_copy_and_not_the_workspace(self):
        rc, err = self.stopped(signal.SIGKILL, True)
        self.assertEqual((rc, len(self.copies())), (-signal.SIGKILL, 1))
        self.assertIn(str(self.copies()[0]), next(self.qdir.iterdir()).read_text())   # where --clear-quarantine names it

    def fakes(self, brief=None, remove=None, extra=()):
        """main() with a supervisor that only counts: (exit code, its calls, stdout, stderr, the record)."""
        host = BreakTest1e4bd27.fake_host(self)
        if remove is not None:
            (host[0] / "sandbox_grade.py").write_text("def sandbox_status():\n    return True, ''\ndef _remove(top):\n    " + remove + "\n")
        out, err, record = io.StringIO(), io.StringIO(), host[0] / "outcome.json"
        argv, here, cwd = sys.argv, RC.HERE, os.getcwd()
        sys.argv = ["run_checks.py", "--brief", str(brief or self.brief("python3 c.py", "python3 d.py")), "--state-dir", str(self.state),
                    "--outcome-out", str(record), "--actual-spend", "0", *extra]
        RC.HERE = host[0]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = RC.main()
        finally:
            sys.argv, RC.HERE = argv, here
            os.chdir(cwd)
        calls = len(host[1].read_text().splitlines()) if host[1].exists() else 0
        return rc, calls, out.getvalue(), err.getvalue(), json.loads(record.read_text()) if record.exists() else None

    def test_k6_a_signal_while_copying_or_removing(self):
        real = RC._copy
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            with self.subTest(sig=sig):
                before = signal.getsignal(sig)

                def copy(src, top):
                    got = real(src, top)
                    signal.raise_signal(sig)
                    return got
                with mock.patch.object(RC, "_copy", side_effect=copy):
                    rc, calls, out, err, rec = self.fakes()
                self.assertEqual((rc, calls, rec, self.copies(), err), (128 + sig, 0, None, [], f"stopped by {sig.name}: no outcome\n"))
                self.assertFalse(any(self.qdir.iterdir()))
                rc, calls, out, err, rec = self.fakes(remove=f"import signal, shutil; signal.raise_signal({int(sig)}); shutil.rmtree(top); return ''")
                self.assertEqual((rc, calls, self.copies(), err), (0, 2, [], ""))   # it does not cut the removal short
                self.assertIs(signal.getsignal(sig), before)
        ignored = signal.signal(signal.SIGHUP, signal.SIG_IGN)   # nohup
        try:
            with mock.patch.object(RC, "_copy", side_effect=lambda src, top: (real(src, top), signal.raise_signal(signal.SIGHUP))[0]):
                self.assertEqual(self.fakes()[0], 0)
        finally:
            signal.signal(signal.SIGHUP, ignored)

    def test_k7_no_room_is_a_refusal_before_anything_is_written(self):
        there = os.statvfs(self.dir)
        for name, change, why in (("bytes", {"f_bavail": (RC.COPY_ROOM - 1) // there.f_frsize}, "MB have to stay free"), ("files", {"f_favail": 3}, "has room for 3")):
            with self.subTest(name):
                fake = mock.Mock(**{k: getattr(there, k) for k in dir(there) if k.startswith("f_")}, **{})
                fake.configure_mock(**change)
                with mock.patch.object(RC.os, "statvfs", return_value=fake):
                    rc, calls, out, err, rec = self.fakes()
                self.assertEqual((rc, calls, rec, list(self.state.iterdir()), list(self.qdir.iterdir())), (2, 0, None, [], []))
                self.assertIn("the checks run on a copy of the workspace", err)
                self.assertIn(why, err)

    def test_k8_an_error_while_copying_means_no_check_runs(self):
        (self.ws / "big").write_bytes(b"x" * (3 << 20))
        wrote, real = [0], os.write

        def write(fd, data):
            wrote[0] += 1
            if wrote[0] > 1:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(fd, data[:1000])
        with mock.patch.object(RC.os, "write", side_effect=write):
            rc, calls, out, err, rec = self.fakes()
        self.assertEqual((rc, calls, self.copies(), list(self.qdir.iterdir())), (1, 0, [], []))
        self.assertEqual(([c["status"] for c in rec["evidence"]["checks"]], rec["outcome"], rec["verification"]), (["not-run"] * 2, "partial", "unverified"))
        self.assertEqual(out.count("NOT RUN (the workspace could not be copied: "), 2, out)
        self.assertIn("No space left on device", out)

    def test_k9_what_could_not_be_removed_is_named(self):
        rc, calls, out, err, rec = self.fakes(remove="return str(top)")
        self.assertEqual((rc, calls), (0, 2))
        self.assertIn(f"could not be removed: {self.copies()[0]}. It holds files that a check wrote: do not run git there, delete it", err)

    def copy(self, ws=None, before=None):
        """(_copy()'s list of what is not there, the folder); no file changed all the time."""
        top = self.dir / f"copied-{len(list(self.dir.glob('copied-*')))}"
        src = os.open(ws or self.ws, os.O_RDONLY)
        try:
            left, changed = RC._copy(src, top)
            self.assertEqual(changed, [])
            return left, top / "work"
        finally:
            os.close(src)

    def test_l1_the_copy_is_like_the_workspace(self):
        self.layout("mkdir -p a/b empty shut; echo x > a/b/run.sh; chmod 755 a/b/run.sh; echo y > $'a/ b\nc'; ln -s b a/l; ln -s /nowhere dangling; ln -s . loop; mkfifo -m 640 p; echo z > shut/ro; "
                    "chmod 440 shut/ro; chmod 555 shut; chmod 1770 empty; touch -d 2001-02-03T04:05:06.123456789 a/b/run.sh a/b shut p .; touch -h -d 2002-02-03 a/l; echo w > $'\\xff\\xfe'")
        os.chmod(self.ws, 0o750)
        left, work = self.copy()
        self.assertEqual((left, self.tree(work, False)), ([], self.tree(self.ws, False)))
        self.assertEqual(stat.S_IMODE(os.stat(work.parent).st_mode), 0o700)   # the modes inside open nothing to anyone
        for top in (self.ws, work):
            os.chmod(top / "shut", 0o755)

    def test_l2_neither_depth_nor_holes_matter(self):
        with open(self.ws / "sparse", "wb") as fh:
            fh.write(b"head")
            fh.seek(3 << 30)
            fh.write(b"middle")
            fh.truncate(5 << 30)
        with open(self.ws / "hole", "wb") as fh:
            fh.truncate(1 << 30)
        fd = os.open(self.ws, os.O_RDONLY)
        for _ in range(1200):   # deeper than a path is long
            os.mkdir("deeper", dir_fd=fd)
            below = os.open("deeper", os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = below
        os.close(os.open("bottom", os.O_CREAT, dir_fd=fd))
        os.close(fd)
        try:
            left, work = self.copy()
            self.assertEqual(left, [])
            for name in ("hole", "sparse"):
                a, b = os.stat(self.ws / name), os.stat(work / name)
                self.assertEqual((a.st_size, a.st_mtime_ns), (b.st_size, b.st_mtime_ns))
                self.assertLess(b.st_blocks, 1000)
            with open(work / "sparse", "rb") as fh:
                self.assertEqual((fh.read(8), fh.seek(3 << 30), fh.read(8)), (b"head\0\0\0\0", 3 << 30, b"middle\0\0"))
            depth, fd = 0, os.open(work, os.O_RDONLY)
            while "deeper" in os.listdir(fd):
                below = os.open("deeper", os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd, depth = below, depth + 1
            self.assertEqual((depth, os.listdir(fd)), (1200, ["bottom"]))
            os.close(fd)
        finally:
            for top in (self.ws / "deeper", self.dir / "copied-0"):
                self.assertEqual(RC._sandbox()._remove(top), "")

    def test_l3_what_cannot_be_copied_is_left_out_and_named(self):
        def as_a_user():
            top = Path(tempfile.mkdtemp(dir="/tmp"))
            try:
                ws = self.dir = self.ws = top   # copy() puts it beside
                ws = top / "ws"
                ws.mkdir()
                for name in ("open", "closed", "blind"):
                    (ws / name).mkdir()
                    (ws / name / "f").write_text(name)
                (ws / "secret").write_text("x")
                os.chmod(ws / "secret", 0)
                os.chmod(ws / "closed", 0o300)
                os.chmod(ws / "blind", 0o600)   # its names can be read, and nothing else
                left, work = self.copy(ws)
                return sorted(left), sorted(os.listdir(work)), (work / "open" / "f").read_text()
            finally:
                subprocess.run(["chmod", "-R", "u+rwX", str(top)])
                shutil.rmtree(top)
        self.assertEqual(self.as_an_ordinary_user(as_a_user), [["'blind/f' (Permission denied)", "'closed' (a folder: Permission denied)", "'secret' (Permission denied)"],
                                                               ["blind", "closed", "open"], "open"])
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        os.chdir(self.ws)
        try:
            sock.bind("s")   # its path would be too long
        finally:
            os.chdir("/")
        (self.ws / "c.py").write_text("import os; assert not os.path.exists('s')")
        p, rec = self.run_checks(self.brief("python3 c.py"))
        self.assertEqual((rec["evidence"]["checks"][0]["status"], rec["evidence"]["not-in-the-copy"]), ("advisory-pass", ["'s' (a socket)"]))
        self.assertIn("not in the copy: 's' (a socket)\n", p.stdout)
        with mock.patch.object(RC, "_copy", side_effect=lambda src, top, real=RC._copy: (real(src, top)[0] + [f"'{i}' (x)" for i in range(30)], [])):
            rc, calls, out, err, rec = self.fakes()
        self.assertEqual((out.count("not in the copy: '"), len(rec["evidence"]["not-in-the-copy"])), (20, 31))
        self.assertIn("not in the copy: 11 more", out)

    def as_an_ordinary_user(self, do):
        """do() in a process of its own, not as root: what it returns, as JSON has it."""
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.chdir("/")
                if os.getuid() == 0:
                    os.setgroups([])
                    os.setgid(65534)
                    os.setuid(65534)
                out = do()
            except BaseException as exc:
                out = repr(exc)
            os.write(w, json.dumps(out).encode())
            os._exit(0)
        os.close(w)
        with os.fdopen(r) as fh:
            out = json.load(fh)
        os.waitpid(pid, 0)
        return out

    def test_l4_a_workspace_that_changes_while_it_is_copied(self):
        outside = self.dir / "outside"
        outside.mkdir()
        (outside / "f").write_text("not the workspace's")

        def gone(p):
            shutil.rmtree(p) if p.is_dir() else p.unlink()

        def linked(p):
            gone(p)
            p.symlink_to(outside if p.name == "d" else outside / "f")

        def pipe(p):
            gone(p)
            os.mkfifo(p)
        for name, change, want in (("d", gone, []), ("d", linked, ["'d' (a folder: it changed while it was copied)"]), ("d", pipe, ["'d' (a folder: it changed while it was copied)"]),
                                   ("g", gone, []), ("g", linked, ["'g' (it changed while it was copied)"]), ("g", pipe, ["'g' (it changed while it was copied)"])):
            with self.subTest(name=name, change=change.__name__):
                self.layout("mkdir d; echo x > d/f; echo x > g; echo y > h")
                real = RC._entries

                def entries(fd):   # it was seen, and has not been opened yet
                    for n, st in real(fd):
                        if n == name:
                            change(self.ws / n)
                        yield n, st
                with mock.patch.object(RC, "_entries", side_effect=entries):
                    left, work = self.copy()
                self.assertEqual((left, (work / "h").read_text()), (want, "y\n"))
                self.assertNotIn("not the workspace's", [p.read_text() for p in work.rglob("*") if p.is_file()])
        self.layout("mkdir d; for i in $(seq 40); do echo $i > d/$i; done; echo y > h")
        stop, count = threading.Event(), [0]

        def churn():   # as an editor or python -m compileall beside it does
            while not stop.is_set():
                cache = self.ws / "d" / "__pycache__"
                cache.mkdir()
                for i in range(20):
                    (cache / f"{i}.tmp").write_text("x" * 5000)
                    os.replace(cache / f"{i}.tmp", cache / f"{i}.pyc")
                shutil.rmtree(cache)
                count[0] += 1
        t = threading.Thread(target=churn)
        t.start()
        try:
            for _ in range(200):
                left, work = self.copy()
                self.assertEqual((left, len([p for p in (work / "d").iterdir() if p.is_file()]), (work / "h").exists()), ([], 40, True))
                shutil.rmtree(work.parent)
        finally:
            stop.set()
            t.join()
        self.assertGreater(count[0], 20)

    def test_l5_the_copy_of_a_file_is_the_file_as_it_was_at_one_time(self):
        # GPT review of 969ef2b: a file that was cut short after the first read had its old size in the copy, with zeros, and
        # nothing said so
        real, mb = os.read, 1 << 20
        f = self.ws / "f"

        def make(sparse):
            f.unlink(missing_ok=True)
            with open(f, "wb") as fh:
                for i in range(3):   # data at 0, 3 and 6 MB, with holes between or without
                    fh.write(b"x" * mb)
                    fh.seek(2 * mb, 1) if sparse else fh.write(b"x" * (2 * mb))
                fh.truncate(9 * mb)

        def write(at, data):
            with open(f, "r+b") as fh:
                fh.seek(at)
                fh.write(data)
        changes = {"cut": lambda n: os.truncate(f, 2 * mb - n), "grows": lambda n: write(f.stat().st_size, b"y" * mb), "rewritten, the size stays": lambda n: write(0, bytes([64 + n]) * 9 * mb),
                   "replaced": lambda n: ((self.ws / "new").write_bytes(b"%d" % n * mb), os.replace(self.ws / "new", f))}
        for sparse in (False, True):
            for name, change in changes.items():
                for always in (False, True):
                    with self.subTest(name, sparse=sparse, always=always):
                        make(sparse)
                        reads, states = [0], []

                        def read(fd, n):
                            out = real(fd, n)
                            reads[0] += 1
                            if always or reads[0] == 1:
                                change(reads[0])
                                states.append(f.stat().st_size)
                            return out
                        with mock.patch.object(RC.os, "read", side_effect=read):
                            src = os.open(self.ws, os.O_RDONLY)
                            top = self.dir / f"c{len(list(self.dir.glob('c*')))}"
                            left, changed = RC._copy(src, top)
                            os.close(src)
                        got = (top / "work" / "f").read_bytes()
                        self.assertEqual((left, changed), ([], ["'f'"] if always else []))
                        if not always:
                            self.assertTrue(got == f.read_bytes(), "not what the file is now")
                        elif name == "cut":   # as it was read: no zeros up to a size it had
                            self.assertLessEqual(len(got), 2 * mb)
                        shutil.rmtree(top)
        with mock.patch.object(RC.os, "read", side_effect=OSError(errno.EIO, "Input/output error")):
            left, work = self.copy()
        self.assertEqual((left, (work / "f").exists()), (["'f' (Input/output error)"], False))

    def test_l6b_the_help_names_the_limit_a_check_really_gets(self):
        p = subprocess.run(self.cmd("--help"), capture_output=True, text=True, timeout=60)
        self.assertIn(f"gets 10 s less, at least 1 s, and never more than {RC.CHECK_TIMEOUT_S} s", " ".join(p.stdout.split()))

    def test_l7_a_log_that_is_written_all_the_time_is_copied_and_named(self):
        # the line comes from the copying process itself, after each read of the log and before it looks whether the log has
        # changed: a writer beside it does not get its turn in each copy on a busy machine
        (self.ws / "log").write_bytes(b"line\n" * 20)
        (self.ws / "c.py").write_text("assert open('log').read().startswith('line\\nline\\n')\n")
        log = str(self.ws / "log")
        written = ("real = rc._copy_data\n"
                   "def copy_data(src, out, st):\n"
                   "    size = real(src, out, st)\n"
                   f"    if rc.os.path.samestat(st, rc.os.stat({log!r})):\n"
                   f"        with open({log!r}, 'ab') as fh:\n            fh.write(b'line\\n')\n"
                   "    return size\n"
                   "rc._copy_data = copy_data\n")
        driver = QDRIVER.replace("rc.TEST_QUARANTINE_ROOT", written + "rc.TEST_QUARANTINE_ROOT")
        with mock.patch.object(sys.modules[__name__], "QDRIVER", driver):
            p, rec = self.run_checks(self.brief("python3 c.py"))
        self.assertEqual((self.ws / "log").stat().st_size, 5 * (20 + RC.COPY_TRIES), "a line in each copy")
        self.assertEqual((rec["evidence"]["checks"][0]["status"], rec["evidence"]["not-in-the-copy"], rec["evidence"]["changed-while-copied"]), ("advisory-pass", [], ["'log'"]))
        self.assertIn("  changed while it was copied, and is there as it was last read: 'log'\n", p.stdout)

    def test_l8_what_fails_before_the_copy_is_said_in_a_line(self):
        # GPT review of 969ef2b: the state directory, or its disk, can go away after it was made
        gone, real = OSError(errno.ENOENT, "No such file or directory"), os.open

        def no_workspace(path, *a, **how):
            if path == "." and "dir_fd" in how and a and a[0] == RC._FOLDER:
                raise OSError(errno.EMFILE, "Too many open files")
            return real(path, *a, **how)
        for what, patch, why in (("the state directory", mock.patch.object(RC.os, "statvfs", side_effect=gone), f"refusing: the state directory {self.state} cannot be used (No such file or directory)"),
                                 ("the workspace", mock.patch.object(RC.os, "open", side_effect=no_workspace), f"refusing: the workspace {self.ws} cannot be opened (Too many open files)"),
                                 ("the marker", mock.patch.object(RC._Marker, "exists", side_effect=OSError(errno.ESTALE, "Stale file handle")), "cannot be looked at (Stale file handle)")):
            with self.subTest(what), patch:
                rc, calls, out, err, rec = self.fakes()
                self.assertEqual((rc, calls, rec, len(err.splitlines()), self.copies()), (2, 0, None, 1, []), err)
                self.assertIn(why, err)
                self.assertFalse(any(self.qdir.iterdir()))

    def test_l6_ten_thousand_files(self):
        for d in range(100):
            (self.ws / f"d{d}").mkdir()
            for i in range(100):
                (self.ws / f"d{d}" / str(i)).write_text("x")
        start = time.monotonic()
        left, work = self.copy()
        self.assertLess(time.monotonic() - start, 30)   # 0.2 s here
        self.assertEqual((left, sum(len(f) for _, _, f in os.walk(work))), ([], 10000))


class StrictSandbox(unittest.TestCase):
    """Break test of 77f302e, item 6: both hosted gate jobs skipped every sandbox test (145 of 263 in the grader's suite,
    20 of 65 here), so a green CI said nothing about the sandbox."""
    SUITES = {"test_grading_sandbox.py": "S50_TheSandboxSourcesAreAscii", "test_grok_run_checks.py": "StrictSandbox.test_ci_runs_the_suites_strict",
              "test_calibration_tasks.py": "T9_GraderPinnedByProtocol", "test_claude_calibration.py": "LoaderHook",
              "test_grok_openrouter.py": "Helpers.test_q3_checks_run_supervised_with_a_scrubbed_environment"}

    def test_the_flag_makes_a_missing_sandbox_a_failure(self):
        with tempfile.TemporaryDirectory() as td:   # a PATH without bwrap
            for suite, one in self.SUITES.items():
                for strict, rc in (("1", 1), ("", 0)):
                    with self.subTest(suite, strict=strict):
                        p = subprocess.run([sys.executable, str(ROOT / "tools" / suite), one], text=True, capture_output=True, timeout=120,
                                           env={**os.environ, "PATH": td, "HOLDSHORT_REQUIRE_SANDBOX": strict})
                        self.assertEqual(p.returncode, rc, p.stderr[-1500:])
                        self.assertEqual("the grading sandbox is unavailable" in p.stderr, strict == "1", p.stderr[-500:])
                        module = f"tools.{suite[:-3]}.{one}"   # the other way to start it (an early test of #189's 0f950f44)
                        p = subprocess.run([sys.executable, "-m", "unittest", module], text=True, capture_output=True, timeout=120,
                                           cwd=ROOT, env={**os.environ, "PATH": td, "HOLDSHORT_REQUIRE_SANDBOX": strict})
                        self.assertEqual(p.returncode, rc, p.stderr[-1500:])
                        self.assertEqual("the grading sandbox is unavailable" in p.stderr, strict == "1", p.stderr[-500:])

    def test_ci_runs_the_suites_strict(self):
        text = (ROOT / ".github" / "workflows" / "regression-gate.yml").read_text(encoding="utf-8")
        job = text[text.index("\n  grader-sandbox:\n"):].split("\n\n", 1)[0]
        self.assertIn('HOLDSHORT_REQUIRE_SANDBOX: "1"', job)
        self.assertIn("kernel.apparmor_restrict_unprivileged_userns=0", job)
        for suite in self.SUITES:
            self.assertIn("run: python tools/" + suite + "\n", job + "\n")


class NothingClaimsVerification(unittest.TestCase):
    def test_a2_no_combination_of_statuses_is_accepted_or_verified(self):
        statuses = ["advisory-pass", "failed", "tampered", "no-tests", "timed-out", "not-run", "no-log", "watchdog-failed",
                    "incomplete", "cleanup-unverified", "passed"]
        import itertools
        for n in (1, 2):
            for combo in itertools.product(statuses, repeat=n):
                self.assertNotIn(RC.outcome_of(list(combo))[0], ("accepted",))
                self.assertNotEqual(RC.outcome_of(list(combo))[1], "verified")

    def test_a3_the_source_and_readme_name_the_limit(self):
        # VERIFIED_CLEANUP names host_execution's cleanup statuses (a process tree confirmed gone), not a result
        src = "\n".join(line for line in RUN_CHECKS.read_text(encoding="utf-8").splitlines()
                        if not line.startswith("VERIFIED_CLEANUP = "))
        self.assertNotIn('"verified"', src)
        self.assertNotRegex(src, r'return\s*\(?\s*"accepted"')  # a2 checks outcome_of itself
        readme = (ROOT / "hosts" / "grok" / "README.md").read_text(encoding="utf-8")
        for phrase in ("advisory", "tearDownModule", "frame", "model-writable"):
            self.assertIn(phrase, readme)


if __name__ == "__main__":
    unittest.main(verbosity=2)
