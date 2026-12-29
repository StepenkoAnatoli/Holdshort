#!/usr/bin/env python3
"""REAL-mode guards of the Grok host adapter, tested OFFLINE.

Nothing here reaches the network: every subprocess case is refused before a request could be
built, and the positive paths run in-process with hosts/grok/openrouter.py's OPENER_FACTORY
replaced by a recorder. The key used is a dummy set only in the test's own environment.
Real mode's per-user ledgers go to a temporary directory through openrouter.TEST_STATE_ROOT, set
in-process (the subprocess cases start dispatch.py through LAUNCH); the user's state is never touched.

  O*. openrouter.py: reservation then settlement, cost from usage.cost or tokens, the stop-at,
      a redacted request log, xAI-only provider routing
  P*. dispatch.py --real-openrouter refusals (default off, URL, FAKE policy, destinations, key,
      one spend and one replay ledger per user, budget, reservation, blocked briefs, replay) and an in-process issue + child send
  Q*. run policy generator (Q6: one spend ledger per user), apply_files and run_checks guards (checks run only inside the bubblewrap sandbox;
      without one they are NOT RUN, so the positive halves of Q3 / Q4 / Q5 need bubblewrap: without it those tests are
      reported as skipped, with the reason, and with HOLDSHORT_REQUIRE_SANDBOX set they fail)
  SpendGuard: review 8 A-E (outstanding reservation, over-reservation settlement, ledger deletion limit,
      concurrent reservations); ported from #186 1e485e8
"""
from __future__ import annotations

import contextlib
import datetime
import importlib.util
import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
GROK = ROOT / "hosts" / "grok"
FIX = ROOT / "tests" / "fixtures" / "grok-FAKE"
DUMMY = "test-dummy-value-not-a-credential"
REAL_BASE = "https://openrouter.ai/api/v1"


_STATE_ROOT: list = [None]   # the running test's stand-in for ~/.local/state (set in Base.setUp)


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, GROK / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    if file == "openrouter.py":
        m.TEST_STATE_ROOT = _STATE_ROOT[0]   # the per-user spend ledger lives under the test's temporary root
    return m


class FakeResp:
    def __init__(self, status, payload):
        self.status, self._data = status, json.dumps(payload).encode()

    def read(self, n=-1):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Recorder:
    def __init__(self, status=200, payload=None, error=None):
        self.calls, self.status, self.payload, self.error = [], status, payload, error

    def factory(self):
        return self

    def open(self, req, timeout=None):
        self.calls.append(SimpleNamespace(url=req.full_url, headers=dict(req.header_items()), data=req.data))
        if self.error:
            raise self.error
        return FakeResp(self.status, self.payload)


def ok_payload(cost=0.0123, model="x-ai/grok-4.20"):
    usage = {"prompt_tokens": 700, "completion_tokens": 900, "completion_tokens_details": {"reasoning_tokens": 400}}
    if cost is not None:
        usage["cost"] = cost
    return {"id": "gen-test", "model": model, "provider": "xAI", "usage": usage,
            "choices": [{"message": {"content": "=== FILE: txncli/a.py ===\nx = 1\n=== END FILE ==="}, "finish_reason": "stop"}]}


PRICE = {"input-per-mtok": 2.5, "output-per-mtok": 5.0}
# the operator's Gate 5 lead for a generated run policy (FAKE values; required arguments, no defaults)
LEAD_ARGS = {"lead_model": "x-ai/lead-FAKE", "lead_input_per_mtok": 3.0, "lead_output_per_mtok": 15.0,
             "direct_max_tokens": 4000}
LEAD_ARGV = ["--lead-model", "x-ai/lead-FAKE", "--lead-input-per-mtok", "3.0", "--lead-output-per-mtok", "15.0",
             "--direct-max-tokens", "4000"]


def live_brief_dates() -> dict:
    """dispatch.py judges the real clock: a brief decided a minute ago, due in two hours."""
    now = datetime.datetime.now(datetime.timezone.utc)
    return {"now": (now - datetime.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "deadline": (now + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")}


def live_profile_dates(policy: dict, today: datetime.date) -> None:
    """Fingerprints qualified the day before today, expiring in 20 days (inside the policy's freshness window)."""
    for pr in policy["profiles"]:
        pr.update({"qualified-at": (today - datetime.timedelta(days=1)).isoformat(),
                   "expires": (today + datetime.timedelta(days=20)).isoformat()})


_SANDBOX: list = []


def sandbox_status() -> tuple:
    """hosts/grok/sandbox_grade.py's sandbox_status() (cached): whether its bubblewrap sandbox works here, and why not."""
    if not _SANDBOX:
        _SANDBOX.append(load("grok_sandbox_t", "sandbox_grade.py").sandbox_status())
    return _SANDBOX[0]


def sandbox_ok() -> bool:
    return bool(sandbox_status()[0])


def skip_without_sandbox(test, unchecked: str) -> None:
    """At the end of a test whose sandbox half could not run: a named skip, never a silent pass (it passed on every
    hosted CI run, which has no bubblewrap). With HOLDSHORT_REQUIRE_SANDBOX (CI's grader-sandbox job) a failure, however
    the suite is started."""
    if not sandbox_ok():
        if os.environ.get("HOLDSHORT_REQUIRE_SANDBOX"):
            test.fail(f"HOLDSHORT_REQUIRE_SANDBOX is set and the grading sandbox is unavailable: {sandbox_status()[1]}")
        test.skipTest(f"bubblewrap sandbox not available: {unchecked}")


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.ws = self.dir / "ws"
        (self.ws / "fixtures").mkdir(parents=True)
        (self.ws / "fixtures" / "transactions.csv").write_text("id,category,amount\nt1,food,1.00\n", encoding="utf-8")
        self._env = os.environ.get("OPENROUTER_API_KEY")
        os.environ["OPENROUTER_API_KEY"] = DUMMY
        # real mode's one spend ledger per user lives here (openrouter.TEST_STATE_ROOT), never in ~/.local/state
        self.state_root = self.dir / "state-root"
        _STATE_ROOT[0] = self.state_root
        self.user_ledger = self.state_root / "holdshort" / "grok" / "spend.jsonl"
        # the real-clock dates are taken once per test: every brief a test builds must be identical (a brief built
        # a second later would hash differently and fail the decision binding)
        self._brief_dates = live_brief_dates()
        self._today = datetime.datetime.now(datetime.timezone.utc).date()

    def tearDown(self):
        if self._env is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = self._env
        self._td.cleanup()

    def real_policy(self, **over) -> dict:
        p = json.loads((FIX / "policy-FAKE-full.json").read_text(encoding="utf-8"))
        p["FAKE"] = False
        live_profile_dates(p, self._today)
        p["authorization"]["destinations"] = ["openrouter (transport)", "xai (provider)"]
        p["authorization"]["scope"]["workspaces"] = [str(self.ws)]
        p["prices"]["mock-grok-FAKE"] = dict(PRICE)
        p["prices"]["fetched-at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        p["allowances"].update({"stop-at-usd": 4.5, "cash-cap-per-task-usd": 0.5})
        p["profiles"][0]["request-params"] = {"reasoning": {"effort": "low"}, "temperature": 0}
        p.update(over)
        return p

    def brief(self, **over) -> dict:
        b = json.loads((FIX / "brief-general.json").read_text(encoding="utf-8"))
        b.update(self._brief_dates)
        b.update(workspace=str(self.ws), sources=["fixtures/transactions.csv"])
        b["estimatedTokens"] = 16000
        b.update(over)
        return b

    def write(self, name, obj) -> Path:
        p = self.dir / name
        p.write_text(json.dumps(obj), encoding="utf-8")
        return p


class OpenRouterTransport(Base):
    def setUp(self):
        super().setUp()
        self.OR = load("grok_openrouter_t", "openrouter.py")
        self.ledger, self.log = self.user_ledger, self.dir / "requests.jsonl"

    def chat(self, rec, **kw):
        self.OR.OPENER_FACTORY = rec.factory
        body = {"model": "x-ai/grok-4.20", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000}
        return self.OR.chat(body, PRICE, ledger=self.ledger, request_log=self.log, kind="test", label="t", **kw)

    def test_o1_reserve_then_settle_with_reported_cost_and_redacted_log(self):
        rec = Recorder(payload=ok_payload())
        r = self.chat(rec)
        self.assertEqual((r["status"], r["cost-micro"], r["cost-source"], r["identity-ok"]), (200, 12300, "usage.cost", True))
        self.assertEqual(len(rec.calls), 1)
        call = rec.calls[0]
        self.assertEqual(call.url, REAL_BASE + "/chat/completions")
        self.assertEqual(call.headers["Authorization"], "Bearer " + DUMMY)  # sent on the wire only
        sent = json.loads(call.data)
        self.assertEqual(sent["usage"], {"include": True})
        self.assertEqual(sent["provider"], {"only": ["xai"], "allow_fallbacks": False})
        entries = self.OR.read_ledger(self.ledger)
        self.assertEqual([e["entry"] for e in entries], ["reserve", "settle"])
        self.assertEqual(entries[0]["worst-case-micro"], self.OR.worst_case_micro(entries[0]["prompt-estimate"], 1000, PRICE))
        self.assertEqual(self.OR.spent_usd(self.ledger), 0.0123)
        logs = self.log.read_text(encoding="utf-8") + self.ledger.read_text(encoding="utf-8")
        self.assertNotIn(DUMMY, logs)
        self.assertIn("Bearer [REDACTED]", logs)

    def test_o2_cost_falls_back_to_tokens_x_price_then_to_the_worst_case(self):
        r = self.chat(Recorder(payload=ok_payload(cost=None)))
        # with no usage.cost the 400 reasoning tokens are added on top of the 900 completion tokens (an upper bound
        # under either billing convention; break test of 5f57d23, H5): 1750 + 6500 microdollars
        self.assertEqual(r["cost-micro"], 700 * 25 // 10 + (900 + 400) * 5)
        self.assertEqual(r["cost-source"], "tokens x bound price (no usage.cost)")
        r = self.chat(Recorder(error=OSError("connection reset")))
        self.assertIn("kept at worst case", r["cost-source"])
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])

    def test_o3_an_unsettled_reservation_counts_at_its_worst_case(self):
        self.OR.reserve(self.ledger, 500000, 4.5, {})
        b = self.OR.reserve(self.ledger, 400000, 4.5, {})
        self.OR.settle(self.ledger, b, 100000, {})
        self.assertEqual(self.OR.spent_micro(self.ledger), 600000)

    def test_o4_the_stop_at_refuses_before_sending(self):
        x = self.OR.reserve(self.ledger, 4499000, 4.5, {})
        self.OR.settle(self.ledger, x, 4499000, {})
        rec = Recorder(payload=ok_payload())
        with self.assertRaises(self.OR.BudgetError) as cm:
            self.chat(rec)
        self.assertIn("stop-at $4.50", str(cm.exception))
        self.assertEqual(rec.calls, [])
        # the log is opened before reserving (break test of 5f57d23, H2), so it may now exist, but holds no line
        self.assertEqual(self.log.read_text(encoding="utf-8") if self.log.exists() else "", "")
        with self.assertRaises(self.OR.BudgetError):  # a policy cannot raise the ceiling
            self.chat(rec, stop_at=50.0)
        self.assertEqual(rec.calls, [])

    def test_o5_no_key_or_no_max_tokens_refuses(self):
        rec = Recorder(payload=ok_payload())
        self.OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(self.OR.BudgetError):
            self.OR.chat({"model": "m", "messages": []}, PRICE, ledger=self.ledger, request_log=self.log, kind="t", label="t")
        os.environ.pop("OPENROUTER_API_KEY")
        with self.assertRaises(self.OR.BudgetError):
            self.chat(rec)
        self.assertEqual(rec.calls, [])

    def test_o6_max_tokens_fits_the_budget(self):
        est = 800
        mt = self.OR.max_tokens_within(80000, est, PRICE)
        self.assertLessEqual(self.OR.worst_case_micro(est, mt, PRICE), 80000)
        self.assertGreater(self.OR.worst_case_micro(est, mt + 1, PRICE), 80000)


    def test_o9_a_ledger_reader_that_runs_first_creates_a_private_state_directory(self):
        # a reader on a fresh machine made <state>/holdshort/grok 0755 (default mkdir mode under umask 022), and
        # spend_ledger_problem() then refused it as "not private"
        for name, first in (("spent_usd", lambda m: m.spent_usd(m.spend_ledger_path())),
                            ("read_ledger", lambda m: m.read_ledger(m.spend_ledger_path())),
                            ("request log", lambda m: m._log(m.state_dir() / m.REQUEST_LOG_NAME, {"x": 1}))):
            with self.subTest(first=name):
                m = load(f"grok_openrouter_o9_{name.replace(' ', '_')}", "openrouter.py")
                m.TEST_STATE_ROOT = self.dir / f"fresh-{name.replace(' ', '-')}"
                old = os.umask(0o022)
                try:
                    first(m)
                finally:
                    os.umask(old)
                self.assertEqual(stat.S_IMODE(os.lstat(m.state_dir()).st_mode), 0o700)
                path, prob = m.spend_ledger_problem()
                self.assertIsNone(prob)
                self.assertEqual(path, m.spend_ledger_path())

    def test_o7_review5_n03_settlements_and_reservations_must_be_exact_non_negative_integers(self):
        OR = self.OR
        # the review's reproducer: a negative settlement must not lower the spend so that more can be reserved
        a = OR.reserve(self.ledger, 1000000, 4.5, {})
        for bad in (-4000000, -1, True, False, 1.5, 0.0, "5", None, 10 ** 400 * -1):
            with self.subTest(settle=bad):
                with self.assertRaises(OR.LedgerError):
                    OR.settle(self.ledger, a, bad, {})
        self.assertEqual([e["entry"] for e in OR.read_ledger(self.ledger)], ["reserve"])
        self.assertEqual(OR.spent_micro(self.ledger), 1000000)
        with self.assertRaises(OR.BudgetError):
            OR.reserve(self.ledger, 4500000, 4.5, {})
        for bad in (0, -5, True, 1.0, "1", None):
            with self.subTest(reserve=bad):
                with self.assertRaises(OR.BudgetError):
                    OR.reserve(self.ledger, bad, 4.5, {})
        OR.settle(self.ledger, a, 0, {})          # zero is a valid settlement
        self.assertEqual(OR.spent_micro(self.ledger), 0)

    def test_o8_review5_n03_a_persisted_ledger_with_a_bad_amount_fails_verification(self):
        OR = self.OR
        cases = {"negative settlement": ("settle", {"cost-micro": -4000000}),
                 "bool settlement": ("settle", {"cost-micro": True}),
                 "float settlement": ("settle", {"cost-micro": 2.5}),
                 "missing settlement amount": ("settle", {}),
                 "negative reservation": ("reserve", {"worst-case-micro": -1}),
                 "zero reservation": ("reserve", {"worst-case-micro": 0}),
                 "bool reservation": ("reserve", {"worst-case-micro": True})}
        for name, (kind, fields) in cases.items():
            with self.subTest(case=name):
                led = self.dir / ("l-" + name.replace(" ", "-") + ".jsonl")
                entries = []
                if kind == "settle":
                    OR._append(led, entries, {"entry": "reserve", "call-id": "c1", "ts": "t", "worst-case-micro": 1000000})
                    OR._append(led, entries, {"entry": "settle", "call-id": "c1", "ts": "t", **fields})
                else:
                    OR._append(led, entries, {"entry": "reserve", "call-id": "c1", "ts": "t", **fields})
                with self.assertRaises(OR.LedgerError):   # correct hash chain and head: only the amount is bad
                    OR.read_ledger(led)
                with self.assertRaises(OR.LedgerError):
                    OR.reserve(led, 1000, 4.5, {})


# Runs dispatch.py main() in a fresh interpreter with openrouter.TEST_STATE_ROOT set in-process: real mode's per-user
# ledgers then live under a temporary directory, never in the user's ~/.local/state. The hook has no flag or variable.
LAUNCH = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("grok_dispatch_launch", sys.argv[1])
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)
D._load("grok_openrouter", "openrouter.py").TEST_STATE_ROOT = Path(sys.argv[2])
sys.exit(D.main(sys.argv[3:]))
"""


class SpendGuard(Base):
    """Review 8 section 13, offline: A-E spend-guard cases on the local ledger (hosts/grok/openrouter.py)."""
    chat = OpenRouterTransport.chat

    def setUp(self):
        super().setUp()
        self.OR = load("grok_openrouter_sg", "openrouter.py")
        self.ledger, self.log = self.user_ledger, self.dir / "requests.jsonl"
    CHILD = ("import importlib.util, sys, time\n"
             "spec = importlib.util.spec_from_file_location('o', sys.argv[1]); OR = importlib.util.module_from_spec(spec)\n"
             "spec.loader.exec_module(OR)\n"
             "OR.TEST_STATE_ROOT = OR.Path(sys.argv[5])\n"
             "t0 = float(sys.argv[4])\n"
             "while time.time() < t0: time.sleep(0.001)\n"
             "try:\n    OR.reserve(OR.Path(sys.argv[2]), int(sys.argv[3]), 4.5, {'kind': 'child'})\n    print('reserved')\n"
             "except OR.BudgetError as e:\n    print('refused', type(e).__name__)\n")

    def child(self, micro, start=0.0):
        return subprocess.Popen([sys.executable, "-c", self.CHILD, str(GROK / "openrouter.py"), str(self.ledger),
                                 str(micro), str(start), str(self.state_root)], stdout=subprocess.PIPE, text=True)

    def test_a_an_unsettled_reservation_of_a_previous_process_blocks_the_next(self):
        p = self.child(self.OR.STOP_AT_MICRO)
        self.assertEqual(p.communicate(timeout=60)[0].strip(), "reserved")   # the process exits without settling
        with self.assertRaises(self.OR.BudgetError):
            self.OR.reserve(self.ledger, 1, 4.5, {"kind": "t"})
        rec = Recorder(payload=ok_payload())
        with self.assertRaises(self.OR.BudgetError):
            self.chat(rec)
        self.assertEqual(rec.calls, [])

    def test_b_a_settlement_above_the_reservation_is_recorded_and_refuses_the_next_request(self):
        r = self.chat(Recorder(payload=ok_payload(cost=4.499)))
        self.assertGreater(r["cost-micro"], r["worst-case-micro"])
        settle = [e for e in self.OR.read_ledger(self.ledger) if e["entry"] == "settle"][0]
        self.assertEqual(settle["cost-micro"], 4_499_000)
        self.assertEqual(self.OR.spent_micro(self.ledger), 4_499_000)
        rec = Recorder(payload=ok_payload())
        with self.assertRaises(self.OR.BudgetError):
            self.chat(rec)
        self.assertEqual(rec.calls, [])

    def test_d_deleting_ledger_and_head_starts_a_fresh_ledger_documented_same_user_limit(self):
        self.chat(Recorder(payload=ok_payload(cost=1.0)))
        self.assertEqual(self.OR.spent_micro(self.ledger), 1_000_000)
        self.ledger.unlink()
        with self.assertRaises(self.OR.LedgerError):          # one file gone: detected
            self.OR.spent_micro(self.ledger)
        Path(str(self.ledger) + ".head").unlink()
        # both gone: indistinguishable from a first run. A same-user tampering limit (the candidate executor
        # cannot reach these files); the OpenRouter key limit set by the operator is the external ceiling.
        self.assertEqual(self.OR.spent_micro(self.ledger), 0)

    def test_e_concurrent_reservations_that_jointly_exceed_the_budget_at_most_one_succeeds(self):
        for _ in range(3):
            if self.ledger.exists():
                self.ledger.unlink()
                Path(str(self.ledger) + ".head").unlink()
            start = __import__("time").time() + 1.0
            procs = [self.child(3_000_000, start) for _ in range(2)]
            outs = [q.communicate(timeout=60)[0].strip() for q in procs]
            self.assertEqual(sorted(outs), ["refused BudgetError", "reserved"], outs)
            self.assertLessEqual(self.OR.spent_micro(self.ledger), self.OR.STOP_AT_MICRO)


class RealDispatch(Base):
    DISPATCH = GROK / "dispatch.py"

    def setUp(self):
        super().setUp()
        self.route = load("grok_route_t", "route.py")
        self.br = load("grok_brief_route_t", "brief_route.py")
        canon = self.state_root / "holdshort" / "grok"   # self.state_root (Base) stands in for ~/.local/state
        self.ledger, self.spend, self.log = canon / "decisions-used.txt", canon / "spend.jsonl", canon / "requests.jsonl"

    def decided(self, brief: dict, policy: dict):
        bp, pp = self.write("brief.json", brief), self.write("policy.json", policy)
        dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        return bp, pp, self.write("decision.json", dec), dec

    def run_dispatch(self, bp, pp, dp, url=REAL_BASE, real=True, extra=(), env_key=True, ledgers=True):
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        if env_key:
            env["OPENROUTER_API_KEY"] = DUMMY
        cmd = [sys.executable, "-c", LAUNCH, str(self.DISPATCH), str(self.state_root), "--brief", str(bp),
               "--policy", str(pp), "--decision", str(dp), "--base-url", url, "--state-dir", str(self.dir / "state")]
        if real:
            cmd.append("--real-openrouter")
        if ledgers:
            cmd += ["--ledger", str(self.ledger), "--spend-ledger", str(self.spend), "--request-log", str(self.log)]
        elif not real:
            cmd += ["--ledger", str(self.ledger)]
        p = subprocess.run(cmd + list(extra), capture_output=True, text=True, timeout=60, env=env)
        return p

    def assert_refused(self, p, want):
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("REFUSED: " + want, p.stdout)
        self.assertFalse((self.dir / "state" / "watchdog-state.json").exists())
        self.assertFalse(self.log.exists(), "a request was logged")
        self.assertFalse(self.spend.exists() and self.spend.read_text().strip(), "spend was reserved")
        self.assertNotIn(DUMMY, p.stdout + p.stderr)

    def test_p1_real_mode_is_off_by_default(self):
        bp, pp, dp, _ = self.decided(self.brief(), self.real_policy())
        self.assert_refused(self.run_dispatch(bp, pp, dp, real=False), "base URL must be plain http to a loopback mock")

    def test_p2_only_the_openrouter_base_url(self):
        bp, pp, dp, _ = self.decided(self.brief(), self.real_policy())
        for url in ("https://api.x.ai/v1", "http://openrouter.ai/api/v1", "https://openrouter.ai/api/v2",
                    "https://openrouter.ai.evil.example/api/v1", "http://127.0.0.1:9", "https://openrouter.ai/api/v1?x=1"):
            with self.subTest(url=url):
                self.assert_refused(self.run_dispatch(bp, pp, dp, url=url), "real mode accepts only the base URL")

    def test_p3_policy_must_be_real_and_name_both_destinations(self):
        cases = [
            ({"FAKE": True}, 'real mode requires the policy to say "FAKE": false exactly'),
            ({}, "real mode needs authorization destinations openrouter and xai; missing: openrouter"),
            ({"stop": 9.0}, "real mode needs allowances.stop-at-usd"),
        ]
        for over, want in cases:
            with self.subTest(want=want):
                pol = self.real_policy()
                if over == {}:
                    pol["authorization"]["destinations"] = ["xai"]
                elif "stop" in over:
                    pol["allowances"]["stop-at-usd"] = over["stop"]
                else:
                    pol.update(over)
                bp, pp, dp, _ = self.decided(self.brief(), pol)
                self.assert_refused(self.run_dispatch(bp, pp, dp), want)

    def test_p4_key_required_and_the_ledgers_are_this_users_one_pair(self):
        bp, pp, dp, _ = self.decided(self.brief(), self.real_policy())
        self.assert_refused(self.run_dispatch(bp, pp, dp, env_key=False), "OPENROUTER_API_KEY is not set")
        canon = self.spend.parent
        self.assertEqual(os.stat(canon).st_mode & 0o777, 0o700, "the per-user state directory is private")
        # without the options real mode uses the per-user ledgers: a spend recorded there refuses the call
        OR = load("grok_openrouter_p4", "openrouter.py")
        x = OR.reserve(self.spend, 4490000, 4.5, {})
        OR.settle(self.spend, x, 4490000, {})
        p = self.run_dispatch(bp, pp, dp, ledgers=False)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("> stop-at $4.50", p.stdout)
        self.assertFalse(self.log.exists() or (self.dir / "state" / "watchdog-state.json").exists())
        # any other path is refused before the policy is even read
        for flag, want in (("--spend-ledger", "real mode keeps one spend ledger per user"),
                           ("--ledger", "real mode keeps one replay ledger per user")):
            with self.subTest(flag=flag):
                q = self.run_dispatch(bp, pp, dp, ledgers=False, extra=(flag, str(self.dir / "other.txt")))
                self.assertEqual(q.returncode, 3, q.stdout + q.stderr)
                self.assertIn("REFUSED: " + want, q.stdout)
                self.assertFalse((self.dir / "other.txt").exists())

    def test_p5_budget_and_reservation_refuse_before_sending(self):
        bp, pp, dp, _ = self.decided(self.brief(), self.real_policy())
        OR = load("grok_openrouter_p5", "openrouter.py")
        private_folders(self.spend.parent)
        x = OR.reserve(self.spend, 4450000, 4.5, {})
        OR.settle(self.spend, x, 4450000, {})
        p = self.run_dispatch(bp, pp, dp)
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertIn("> stop-at $4.50", p.stdout)
        self.assertEqual(len(self.spend.read_text().splitlines()), 2)
        self.assertFalse(self.log.exists())
        for f in self.spend.parent.glob("spend.jsonl*"):
            f.unlink()
        bp, pp, dp, _ = self.decided(self.brief(estimatedTokens=600), self.real_policy())
        self.assert_refused(self.run_dispatch(bp, pp, dp), "reservation $")

    def test_p6_blocked_briefs_tampering_and_replay_refuse_in_real_mode(self):
        pol = self.real_policy()
        _, pp, good, dec = self.decided(self.brief(), pol)
        for name, b in (("secrets", self.brief(dataClasses=["secrets"])), ("scope", self.brief(taskId="unlisted")),
                        ("path", self.brief(sources=["../../etc/passwd"]))):
            with self.subTest(brief=name):
                bp = self.write(f"b-{name}.json", b)
                self.assert_refused(self.run_dispatch(bp, pp, good), "the current brief and policy decide blocked: Gate 1")
        bp = self.write("brief.json", self.brief())
        self.assert_refused(self.run_dispatch(bp, pp, self.write("t.json", dict(dec, profile="other"))), "decision hash does not match")
        self.ledger.write_text(dec["decision-sha256"] + "\n")  # the per-user replay ledger (created by the runs above)
        os.chmod(self.ledger, 0o600)  # as real mode creates it; a ledger others can read is refused (GPT review F4)
        self.assert_refused(self.run_dispatch(bp, pp, good), f"decision {dec['decision-sha256']} was already used")

    def test_p7_secret_in_a_source_file_is_not_sent(self):
        (self.ws / "fixtures" / "transactions.csv").write_text("api_" + "key = " + "Zq" * 10 + "\n", encoding="utf-8")
        bp, pp, dp, _ = self.decided(self.brief(), self.real_policy())
        p = self.run_dispatch(bp, pp, dp)
        self.assert_refused(p, "source fixtures/transactions.csv holds a secret-shaped value")
        self.assertNotIn("Zq" * 10, p.stdout)

    def test_p8_in_process_send_reserves_settles_and_writes_the_reply(self):
        D = load("grok_dispatch_t", "dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        rec = Recorder(payload=ok_payload(model="mock-grok-FAKE"))
        OR.OPENER_FACTORY = rec.factory
        bp, pp, dp, dec = self.decided(self.brief(), self.real_policy())
        snapshot = json.loads(pp.read_text())["prices"]
        OR.live_prices = lambda ids: snapshot
        args = SimpleNamespace(real_openrouter=True, base_url=REAL_BASE, spend_ledger=self.spend, request_log=self.log,
                               policy=pp, brief=bp, decision=dp, ledger=self.ledger, state_dir=self.dir / "state")
        brief, given, why = D.verify(args)
        self.assertIsNone(why)
        body, price, why = D.real_plan(args, brief, given)
        self.assertIsNone(why)
        self.assertEqual(body["reasoning"], {"effort": "low"})
        self.assertIn("Source file fixtures/transactions.csv", body["messages"][1]["content"])
        self.assertIn("=== FILE: <relative path> ===", body["messages"][0]["content"])
        self.assertNotIn("metadata", body)
        est = OR.prompt_tokens_estimate(body)
        self.assertLessEqual(OR.worst_case_micro(est, body["max_tokens"], price), round(dec["all-in-bound-usd"] * 1e6))
        # #185: the pair's generation; real=True, real mode's own pair (GPT round 28 on #187, R28-F1)
        gen = D._reserve(self.ledger, given["decision-sha256"], given["task-id"], real=True)
        self.assertTrue(gen)
        auth = D.issue(args, given, body, price, generation=gen).auth  # #185: issue() returns the issued identity
        self.assertEqual(D.send_child(["--send-child", str(auth)]), 0)
        self.assertEqual(len(rec.calls), 1)
        out = auth.parent / "response.json"
        self.assertEqual(json.loads(out.read_text())["cost-micro"], 12300)
        self.assertNotIn(DUMMY, self.log.read_text() + self.spend.read_text() + out.read_text())
        self.assertEqual(D.send_child(["--send-child", str(auth)]), 3, "single use")
        self.assertEqual(len(rec.calls), 1)

    def test_p9_the_real_child_rechecks_at_the_real_time_and_sends_nothing_when_stale(self):
        # GPT round 1 on #185, item 5, ported to the real-mode child: the parent's check passed earlier (skipped here),
        # the deadline has passed since; the child alone must refuse before chat(): no request, no reservation
        D = load("grok_dispatch_t9", "dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        private_folders(self.ledger.parent)  # this user's private state directory, as the parent's verify() makes it
        rec = Recorder(payload=ok_payload(model="mock-grok-FAKE"))
        OR.OPENER_FACTORY = rec.factory
        now = datetime.datetime.now(datetime.timezone.utc)
        stamp = lambda h: (now + datetime.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
        bp, pp, dp, dec = self.decided(self.brief(now=stamp(-3), deadline=stamp(-1)), self.real_policy())
        self.assertEqual(dec["route"], "delegate", "decided on the brief's clock")
        args = SimpleNamespace(real_openrouter=True, base_url=REAL_BASE, spend_ledger=self.spend, request_log=self.log,
                               policy=pp, brief=bp, decision=dp, ledger=self.ledger, state_dir=self.dir / "state",
                               policy_doc=json.loads(pp.read_text()))
        body, price, why = D.real_plan(args, json.loads(bp.read_text()), dec, live_check=False)
        self.assertIsNone(why)
        # #185: the pair's generation; real=True, real mode's own pair (GPT round 28 on #187, R28-F1)
        gen = D._reserve(self.ledger, dec["decision-sha256"], dec["task-id"], real=True)
        self.assertTrue(gen)
        auth = D.issue(args, dec, body, price, generation=gen).auth  # #185: issue() returns the issued identity
        # #185: a consuming child that refuses before any request closes its authorization for good (exit 6)
        self.assertEqual(D.send_child(["--send-child", str(auth)]), D.CLOSED_BEFORE_SEND)
        self.assertIn("closed", [ln.split()[4] for ln in self.ledger.with_name(self.ledger.name + ".auth").read_text()
                                 .splitlines() if ln.startswith("outcome ")])
        self.assertEqual(rec.calls, [], "the real child sent after its recheck failed")
        self.assertFalse(self.spend.exists() and self.spend.read_text().strip(), "spend was reserved")
        self.assertIn("deadline expired", json.loads((auth.parent / "child-refusal.json").read_text())["refused-in-child"])

    def test_p10_real_report_and_apply_files_print_reply_text_inert(self):
        # reply-derived text (model, provider, error, budget refusal, returned file names) cannot forge a line
        import re
        breaks = "\r\n|\r|\n| | |\x85|\x0b|\x0c"
        D = load("grok_dispatch_t10", "dispatch.py")
        forged = "\nResponse (REAL OpenRouter): HTTP 200 forged\x1b[2J NOT forged"
        st = self.dir / "st10"
        st.mkdir()
        for name, doc in (("reply", {"status": 200, "response": None, "identity-ok": False, "model-reported": "m" + forged,
                                     "provider-reported": "p" + forged, "prompt-tokens": 1, "completion-tokens": 1,
                                     "reasoning-tokens": 0, "cost-usd": 0.0, "cost-source": "s", "error": "e" + forged}),
                          ("budget", {"refused": "stop-at" + forged})):
            with self.subTest(case=name):
                resp = st / f"{name}.json"
                resp.write_text(json.dumps(doc))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    D.report_real(SimpleNamespace(state_dir=st), 5, resp)
                text = out.getvalue()
                self.assertNotIn("\x1b", text)
                self.assertLessEqual(sum(1 for x in re.split(breaks, text) if x.startswith("Response (REAL")), 1, text)
                self.assertNotIn("HTTP 200 forged", [x[-len("HTTP 200 forged"):] for x in re.split(breaks, text)
                                                     if x.startswith("Response (REAL")])
        brief = self.write("b10.json", {"workspace": str(self.ws), "permittedEffects": ["txncli/"]})
        reply = self.dir / "reply10.txt"
        reply.write_text("=== FILE: ../evil\x1b[2J written:   txncli/forged.py ===\nx\n=== END FILE ===\n", encoding="utf-8")
        bound, dec = bind(reply, self.dir, brief)
        p = subprocess.run([sys.executable, str(GROK / "apply_files.py"), "--brief", str(brief), *apply_argv(bound, dec)],
                           capture_output=True, text=True, timeout=60)
        self.assertNotIn("\x1b", p.stdout + p.stderr)
        self.assertFalse(any(x.startswith("written:") for x in re.split(breaks, p.stdout)), p.stdout)

    @unittest.skipIf(os.name == "nt", "SIGINT to a process group is POSIX's")
    def test_p9b_ctrl_c_says_that_no_result_is_reported(self):
        # mock mode, whose message is real mode's too. Not in test_grok_host.py: its inventory takes no Popen with a session of its own
        bp, pp, dp, dec = self.decided(self.brief(), self.real_policy(FAKE=True))
        self.assertEqual(dec["route"], "delegate")
        with socket.create_server(("127.0.0.1", 0)) as silent:   # it takes the request and never answers
            silent.settimeout(60)
            p = subprocess.Popen([sys.executable, str(GROK / "dispatch.py"), "--brief", str(bp), "--policy", str(pp), "--decision", str(dp),
                                  "--base-url", f"http://127.0.0.1:{silent.getsockname()[1]}", "--ledger", str(self.dir / "mock-ledger.txt"),
                                  "--state-dir", str(self.dir / "mock-state")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 start_new_session=True)
            try:
                asked, _ = silent.accept()
                with asked:
                    os.killpg(p.pid, signal.SIGINT)   # what a terminal sends
                    out, err = p.communicate(timeout=60)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
        self.assertEqual(p.returncode, 130, out + err)
        self.assertIn("interrupted: no result is reported.", err)
        self.assertNotIn("dispatch.py\", line", err)   # no traceback of its own; the supervisor's is host_watchdog.py's

    def test_p10b_apply_files_says_that_a_reply_has_no_file_block(self):
        brief = self.write("b10b.json", {"workspace": str(self.ws), "permittedEffects": ["txncli/"]})
        reply = self.dir / "reply10b.txt"
        reply.write_text("Here is what I would change.\n", encoding="utf-8")
        bound, dec = bind(reply, self.dir, brief)
        p = subprocess.run([sys.executable, str(GROK / "apply_files.py"), "--brief", str(brief), *apply_argv(bound, dec)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (1, "", "nothing applied: the reply has no FILE block\n"))

    def test_p11_apply_files_is_console_safe_and_doubles_backslashes(self):
        # as #184 (81d4016): cp1252 consoles get escapes, never UnicodeEncodeError; a backslash is doubled
        A = load("grok_apply_t11", "apply_files.py")
        self.assertEqual(A.shown("a\\nb"), "a\\\\nb")
        brief = self.write("b11.json", {"workspace": str(self.ws), "permittedEffects": ["txncli/"]})
        reply = self.dir / "reply11.txt"
        reply.write_text("=== FILE: ../中\\evil ===\nx\n=== END FILE ===\n", encoding="utf-8")
        env = dict(os.environ, PYTHONIOENCODING="cp1252:strict")
        bound, dec = bind(reply, self.dir, brief)
        p = subprocess.run([sys.executable, str(GROK / "apply_files.py"), "--brief", str(brief), *apply_argv(bound, dec)],
                           capture_output=True, text=True, timeout=60, env=env, encoding="cp1252", errors="replace")
        self.assertNotIn("UnicodeEncodeError", p.stdout + p.stderr)
        self.assertIn("discarded: ../\\u4e2d\\\\evil", p.stdout)


def private_folders(path: Path) -> None:
    """path and its missing parents, each 0700: mkdir(parents=True) gives the parents the umask's mode, and under 002 (the
    default of some distributions) the state directory above the ledger is then writable by the group, which is refused."""
    if not path.exists():
        private_folders(path.parent)
        path.mkdir(mode=0o700)


def bind(reply: Path, where: Path, brief: Path):
    """(the bundled reply, a decision file): the reply's bytes published as dispatch.py publishes a verified success, in
    an attempt directory with its authorization record and binding (decision, attempt, brief and content digests)."""
    import hashlib
    sha, attempt = "ab" * 32, "0" * 32
    brief_sha = hashlib.sha256(json.dumps(json.loads(brief.read_text(encoding="utf-8")), sort_keys=True,
                                          separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    state = where / f"state-{reply.stem}"
    bundle = state / f"dispatch-{attempt}"
    bundle.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = bundle / "reply.txt"
    out.write_bytes(reply.read_bytes())
    (bundle / "auth.json").write_text(json.dumps({"nonce": attempt, "decision-sha256": sha}), encoding="utf-8")
    (bundle / "publish.lock").write_bytes(b"")
    dec = where / f"bound-decision-{reply.name}.json"
    dec.write_text(json.dumps({"decision-sha256": sha, "brief-sha256": brief_sha}), encoding="utf-8")
    (bundle / "reply.txt.binding.json").write_text(json.dumps(
        {"schema": "holdshort.grok.reply-binding.v2", "decision-sha256": sha, "attempt": attempt,
         "brief-sha256": brief_sha, "content-sha256": hashlib.sha256(out.read_bytes()).hexdigest()}), encoding="utf-8")
    return out, dec


def apply_argv(reply: Path, decision: Path) -> list:
    """apply_files.py's bundle arguments for a reply path <state>/dispatch-<attempt>/reply.txt."""
    name = reply.parent.name
    attempt = name[len("dispatch-"):] if name.startswith("dispatch-") else "not-an-attempt"
    return ["--state-dir", str(reply.parent.parent), "--attempt", attempt, "--decision", str(decision)]


# run_checks.py with its quarantine root moved for the test (its namespace has no flag or variable; see
# tools/test_grok_run_checks.py QDRIVER)
QDRIVER = ("import importlib.util, sys\n"
           "spec = importlib.util.spec_from_file_location('run_checks_qdriver', sys.argv[1])\n"
           "rc = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(rc)\n"
           "rc.TEST_QUARANTINE_ROOT = sys.argv[2]\nsys.argv = [sys.argv[1], *sys.argv[3:]]\nsys.exit(rc.main())\n")


class Helpers(Base):
    def quarantine_root(self) -> Path:
        root = Path(os.path.realpath(self.dir)) / "quarantine-root"  # resolved: the walk refuses a symlinked temp base
        root.mkdir(mode=0o700, exist_ok=True)   # also under a umask of 002: one that others may write is refused
        return root

    def test_q1_run_policy_refuses_the_repo_and_qualifies_only_measured_passes(self):
        G = load("grok_run_policy_t", "openrouter_run_policy.py")
        cal = self.dir / "cal"
        cal.mkdir()
        rule = {"category": "general-coding", "coding-min-pass": 5, "validity-days": 30, "reasoning": {"effort": "low"}}
        import hashlib
        # the grader and calibration files arrive in the grader PR (#188); until then their pins are placeholders
        # (run_policy checks the exact file set and its own hash, not the others)
        pins = {n: hashlib.sha256((GROK / n).read_bytes()).hexdigest() if (GROK / n).exists() else "0" * 64
                for n in G.EXECUTION_PATH}
        (cal / "protocol.json").write_text(json.dumps({"pass-rule": rule, "execution-path-sha256": pins}))
        psha = hashlib.sha256((cal / "protocol.json").read_bytes()).hexdigest()
        res = {"protocol-sha256": psha, "execution-path-sha256": pins, "complete": True, "finished-at": "2026-12-05T05:00:00Z", "models": {
            "x-ai/a": {"qualified": True, "coding-passed": 6, "coding-total": 6, "reported-models": ["x-ai/a"],
                       "identity-ok": True, "tokens": 10, "cost-usd": 0.01, "headroom": {"passed": True, "prompt-tokens": 20000, "completion-tokens": 100}},
            "x-ai/b": {"qualified": False, "coding-passed": 3, "coding-total": 6, "reported-models": ["x-ai/b"],
                       "identity-ok": True, "tokens": 10, "cost-usd": 0.01, "headroom": {"passed": False}}}}
        (cal / "results.json").write_text(json.dumps(res))
        G.OR.live_prices = lambda ids: {"fetched-at": "t", **{i: dict(PRICE) for i in ids}}
        args = SimpleNamespace(calibration=cal, spend_ledger=self.dir / "s.jsonl", workspace=[self.ws], tasks=["general-task"],
                               excluded=[], actor="a", granted="g", provenance="p", per_task_cap=0.5, calls_limit=3,
                               **LEAD_ARGS)
        doc = G.build(args)
        prof = {p["model"]: p for p in doc["profiles"]}
        self.assertEqual(prof["x-ai/a"]["qualified-for"], ["general-coding"])
        self.assertEqual(prof["x-ai/a"]["headroom-tested"], 20100)
        self.assertEqual(prof["x-ai/b"]["qualified-for"], [])
        self.assertEqual(prof["x-ai/b"]["headroom-tested"], 0)
        self.assertNotIn("categories", doc["authorization"]["scope"])
        self.assertEqual(doc["allowances"]["cash-remaining-usd"], 4.5)
        (cal / "protocol.json").write_text(json.dumps({"pass-rule": rule, "x": 1}))
        with self.assertRaises(SystemExit):
            G.build(args)
        p = subprocess.run([sys.executable, str(GROK / "openrouter_run_policy.py"), "--calibration", str(cal), "--spend-ledger", "s",
                            "--workspace", "w", "--tasks", "t", "--actor", "a", "--granted", "g", "--provenance", "p",
                            "--out", str(ROOT / "run-policy.json"), *LEAD_ARGV],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 2)
        # the repository guard itself refused, not argparse (GPT review round 14, F4)
        self.assertIn("inside the repository", p.stderr)
        self.assertFalse((ROOT / "run-policy.json").exists())

    def test_q4_calibration_extra_tasks_rule_and_prompt_only_loading(self):
        C = load("grok_calibrate_t", "openrouter_calibrate.py")
        rule = dict(C.PASS_RULE, **C.EXTRA_RULE)
        ok = {"passed": True, "model-reported": "x-ai/a", "provider-reported": "xAI"}
        recs, probe = [ok] * 6, ok
        cats = ["basic"] * 8 + ["debugging"] * 4 + ["edge-cases"] * 4 + ["adversarial"] * 4
        extra = [dict(ok, category=c) for c in cats]
        self.assertEqual(C.classify("x-ai/a", recs, probe, extra, rule)["status"], "smoke-qualified")
        two_basic = [dict(x, passed=not (i in (0, 1))) for i, x in enumerate(extra)]
        self.assertEqual(C.classify("x-ai/a", recs, probe, two_basic, rule)["status"], "smoke-qualified")  # 18/20
        three_basic = [dict(x, passed=not (i in (0, 1, 2))) for i, x in enumerate(extra)]
        self.assertEqual(C.classify("x-ai/a", recs, probe, three_basic, rule)["status"], "not-qualified")  # 17/20
        two_adv = [dict(x, passed=not (i in (16, 17))) for i, x in enumerate(extra)]
        self.assertEqual(C.classify("x-ai/a", recs, probe, two_adv, rule)["status"], "not-qualified")  # adversarial 2/4
        self.assertEqual(C.classify("x-ai/a", recs, probe, extra[:19], rule)["status"], "not-qualified")
        tasks = self.dir / "tasks.json"
        tasks.write_text(json.dumps([{"id": "add", "category": "basic", "prompt": "Implement add(a, b).",
                                      "reference": "def add(a, b):\n    return a + b",
                                      "tests": "import unittest\nclass T(unittest.TestCase):\n"
                                               "    def test(self): self.assertEqual(add(2, 3), 5)\n"}]))
        loaded = C.load_extra_tasks(tasks)
        self.assertNotIn("reference", loaded[0])
        if sandbox_ok():  # grading is sandboxed; without bubblewrap it fails closed (never passes)
            self.assertTrue(C.run_prepended_tests("def add(a, b):\n    return a + b", loaded[0]["tests"])[0])
        self.assertFalse(C.run_prepended_tests("def add(a, b):\n    return a - b", loaded[0]["tests"])[0])
        tasks.write_text(json.dumps([{"id": "s", "category": "basic", "prompt": "use api_" + "key = " + "Zq" * 10,
                                      "tests": "x"}]))
        with self.assertRaises(SystemExit):
            C.load_extra_tasks(tasks)
        skip_without_sandbox(self, "that a right answer is graded as a pass (the rest of this test passed)")

    def test_q6_run_policy_reads_only_this_users_one_spend_ledger(self):
        G = load("grok_run_policy_t5", "openrouter_run_policy.py")
        G.OR.TEST_STATE_ROOT = self.dir / "state-root"
        G.OR.live_prices = lambda ids: self.fail("refused before any price fetch")
        out = self.dir / "run-policy.json"
        argv = ["openrouter_run_policy.py", "--calibration", str(self.dir), "--workspace", str(self.ws), "--tasks", "t",
                "--actor", "a", "--granted", "g", "--provenance", "p", "--out", str(out), *LEAD_ARGV]
        for extra in (["--spend-ledger", str(self.dir / "s.jsonl")], ["--spend-ledger", str(self.dir / "link.jsonl")]):
            with self.subTest(extra=extra[1]):
                if extra[1].endswith("link.jsonl"):
                    (self.dir / "link.jsonl").symlink_to(G.OR.spend_ledger_path())
                err = io.StringIO()
                saved, sys.argv = sys.argv, argv + extra
                try:
                    with contextlib.redirect_stderr(err):
                        rc = G.main()
                finally:
                    sys.argv = saved
                self.assertEqual(rc, 2, err.getvalue())
                self.assertIn("one spend ledger per user" if "s.jsonl" in extra[1] else "symlink", err.getvalue())
                self.assertFalse(out.exists())

    def _calibration(self, G):
        """A FAKE calibration directory: x-ai/a smoke-qualified, x-ai/b not (as test_q1)."""
        import hashlib
        cal = self.dir / "cal"
        cal.mkdir()
        rule = {"category": "general-coding", "coding-min-pass": 5, "validity-days": 30, "reasoning": {"effort": "low"}}
        pins = {n: hashlib.sha256((GROK / n).read_bytes()).hexdigest() if (GROK / n).exists() else "0" * 64
                for n in G.EXECUTION_PATH}
        (cal / "protocol.json").write_text(json.dumps({"pass-rule": rule, "execution-path-sha256": pins}))
        psha = hashlib.sha256((cal / "protocol.json").read_bytes()).hexdigest()
        res = {"protocol-sha256": psha, "execution-path-sha256": pins, "complete": True, "finished-at": "2026-12-05T05:00:00Z", "models": {
            "x-ai/a": {"status": "smoke-qualified", "coding-passed": 6, "coding-total": 6, "reported-models": ["x-ai/a"],
                       "identity-ok": True, "tokens": 10, "cost-usd": 0.01,
                       "headroom": {"passed": True, "prompt-tokens": 20000, "completion-tokens": 100}},
            "x-ai/b": {"status": "not-qualified", "coding-passed": 3, "coding-total": 6, "reported-models": ["x-ai/b"],
                       "identity-ok": True, "tokens": 10, "cost-usd": 0.01, "headroom": {"passed": False}}}}
        (cal / "results.json").write_text(json.dumps(res))
        G.OR.live_prices = lambda ids: {"fetched-at": "t", **{i: dict(PRICE) for i in ids}}
        return cal

    def test_q6_the_run_policy_carries_identity_verifiers_and_the_operators_lead(self):
        # GPT round 1 on #185 (items 1-3): a generated real policy must satisfy the new Gates 2, 3 and 5
        G = load("grok_run_policy_t6", "openrouter_run_policy.py")
        br = load("grok_brief_route_t6", "brief_route.py")
        cal = self._calibration(G)
        args = SimpleNamespace(calibration=cal, spend_ledger=self.dir / "s.jsonl", workspace=[self.ws], tasks=["general-task"],
                               excluded=[], actor="a", granted="g", provenance="p", per_task_cap=0.5, calls_limit=3,
                               **LEAD_ARGS)
        doc = G.build(args)
        prof = {p["id"]: p for p in doc["profiles"]}
        a = prof["openrouter-x-ai-a"]
        self.assertEqual(a["qualified-identity"], {"host-profile-id": a["id"], "harness": a["harness"], "provider": "xai",
                                                   "model-id": "x-ai/a", "revision": a["revision"],
                                                   "config-revision": a["config-revision"]})
        self.assertEqual(a["harness"], G.HARNESS)
        self.assertIn("x-ai/a", a["revision"])
        self.assertTrue(a["config-revision"].startswith("sha256:"))
        self.assertIn(["python3", "-m", "unittest", "discover", "-s", "tests"], doc["verifiers"]["unittest"]["argv"])
        self.assertNotIn("argv-prefix", doc["verifiers"]["unittest"])
        self.assertEqual(doc["economics"], {"delegate-overhead-usd": 0.0, "lead-direct-profile": "lead-x-ai-lead-FAKE",
                                            "direct-max-tokens": 4000})
        self.assertEqual(prof["lead-x-ai-lead-FAKE"]["model"], "x-ai/lead-FAKE")
        self.assertEqual((doc["prices"]["x-ai/lead-FAKE"]["input-per-mtok"], doc["prices"]["x-ai/lead-FAKE"]["output-per-mtok"]),
                         (3.0, 15.0))
        brief = {"taskId": "general-task", "objective": "FAKE task", "category": "general-coding", "workspace": str(self.ws),
                 "permittedEffects": ["txncli/"], "sources": [], "nonGoals": ["No network"], "dataClasses": ["user-workspace"],
                 "acceptanceChecks": [{"command": "python3 -m unittest discover -s tests", "expect": "exit 0"}],
                 "needsVision": False, "projectStop": {"redSuite": False, "gateOff": False, "researchGateFailing": False},
                 "deadline": "2026-12-06T12:00:00Z", "now": "2026-12-06T00:00:00Z", "estimatedTokens": 8000,
                 "requiredIsolation": "directory"}
        br.validate_brief(brief)
        d = br.decide(brief, doc)
        self.assertEqual((d["route"], d["profile"]), ("delegate", "openrouter-x-ai-a"), d.get("first-failing-gate"))
        self.assertNotIn("lead-x-ai-lead-FAKE", d["candidates"])
        self.assertIn("direct unsuitable: 8000 tokens > direct-max-tokens 4000", d["candidates"]["openrouter-x-ai-a"]["direct"])
        # direct suitable and cheaper, but the generated lead has no fingerprint: direct is unavailable, so it is
        # not compared, and the delegate proceeds with the reason recorded
        cheap = json.loads(json.dumps(doc))
        cheap["economics"]["direct-max-tokens"] = 10000
        cheap["prices"]["x-ai/lead-FAKE"].update({"input-per-mtok": 0.1, "output-per-mtok": 0.2})
        d = br.decide(brief, cheap)
        self.assertEqual(d["route"], "delegate", "an unavailable lead is not compared")
        self.assertIn("direct unavailable: lead-x-ai-lead-FAKE fails Gate", d["candidates"]["openrouter-x-ai-a"]["direct"])
        filtered = dict(brief, acceptanceChecks=[{"command": "python3 -m unittest discover -s tests -k nothing",
                                                  "expect": "exit 0"}])
        br.validate_brief(filtered)
        self.assertEqual(br.decide(filtered, doc)["candidates"]["openrouter-x-ai-a"]["first-failing-gate"], 3,
                         "a filtered run is not the verifier")

    def test_q7_the_lead_is_the_operators_choice_with_no_defaults(self):
        G = load("grok_run_policy_t7", "openrouter_run_policy.py")
        G.OR.TEST_STATE_ROOT = self.dir / "state-root"
        G.OR.live_prices = lambda ids: self.fail("refused before any price fetch")
        out = self.dir / "run-policy.json"
        base = ["openrouter_run_policy.py", "--calibration", str(self.dir), "--workspace", str(self.ws), "--tasks", "t",
                "--actor", "a", "--granted", "g", "--provenance", "p", "--out", str(out)]
        lead = dict(zip(LEAD_ARGV[::2], LEAD_ARGV[1::2]))
        cases = {f"missing {k}": [x for kv in lead.items() if kv[0] != k for x in kv] for k in lead}
        bad = {"--lead-input-per-mtok": ["-1", "nan", "inf"], "--lead-output-per-mtok": ["-0.5", "nan"],
               "--direct-max-tokens": ["-1", "1.5"], "--lead-model": ["", " x", "a b"]}
        for k, values in bad.items():
            for v in values:
                cases[f"{k}={v!r}"] = [x for kv in {**lead, k: v}.items() for x in kv]
        for name, extra in cases.items():
            with self.subTest(case=name):
                err = io.StringIO()
                saved, sys.argv = sys.argv, base + extra
                try:
                    with contextlib.redirect_stderr(err):
                        try:
                            rc = G.main()
                        except SystemExit as exc:
                            rc = exc.code
                finally:
                    sys.argv = saved
                self.assertEqual(rc, 2, err.getvalue())
                self.assertFalse(out.exists())
        G2 = load("grok_run_policy_t7b", "openrouter_run_policy.py")
        cal = self._calibration(G2)
        args = SimpleNamespace(calibration=cal, spend_ledger=self.dir / "s.jsonl", workspace=[self.ws], tasks=["t"],
                               excluded=[], actor="a", granted="g", provenance="p", per_task_cap=0.5, calls_limit=3,
                               **dict(LEAD_ARGS, lead_model="x-ai/a"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            G2.build(args)
        self.assertEqual(cm.exception.code, 2, "a lead that is also a calibrated model is refused")

    def test_q2_apply_files_writes_only_inside_permitted_effects(self):
        A = load("grok_apply_t", "apply_files.py")
        (self.dir / "outside").mkdir()
        (self.ws / "tests").symlink_to(self.dir / "outside")
        reply = "".join(f"=== FILE: {p} ===\nx = 1\n=== END FILE ===\n" for p in (
            "txncli/a.py", "../evil.py", "/etc/evil", "txncli/../../evil.py", "notes.txt", "tests/t.py", "~/.bashrc"))
        written, discarded = A.apply(self.brief(), reply)
        self.assertEqual(written, ["txncli/a.py"])
        self.assertEqual(len(discarded), 6)
        self.assertEqual(list((self.dir / "outside").iterdir()), [])
        self.assertFalse((self.dir / "evil.py").exists())

    def test_q3_checks_run_supervised_with_a_scrubbed_environment(self):
        b = self.brief(acceptanceChecks=[
            {"command": "python3 -c \"import os,sys; sys.exit(1 if 'OPENROUTER_API_KEY' in os.environ else 0)\"", "expect": "no key"},
            {"command": "bash -c true", "expect": "not run"}])
        bp = self.write("b.json", b)
        env = dict(os.environ, OPENROUTER_API_KEY=DUMMY)
        p = subprocess.run([sys.executable, "-c", QDRIVER, str(GROK / "run_checks.py"), str(self.quarantine_root()),
                            "--brief", str(bp), "--state-dir", str(self.dir / "st")],
                           capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("check 2: NOT RUN", p.stdout)
        if sandbox_ok():
            self.assertIn("check 1: ADVISORY PASS", p.stdout)
            self.assertIn("nothing was left running, verified", p.stderr)
        else:
            self.assertIn("check 1: NOT RUN (no sandbox", p.stdout)
        skip_without_sandbox(self, "that a check runs, without the key (only that it is not run without the sandbox)")

    def test_q5_checks_cannot_read_or_write_outside_the_workspace_or_reach_the_network(self):
        # review of PR #186, finding 2: the checks run model-written code; before the fix they ran unsandboxed
        secret, escaped = self.dir / "outside-secret.txt", self.dir / "ESCAPED"
        secret.write_text("outside the workspace", encoding="utf-8")
        (self.ws / "probe.py").write_text(
            "import socket, sys\nbad = []\n"
            f"try:\n    open({str(secret)!r}).read()\n    bad.append('read')\nexcept OSError:\n    pass\n"
            f"try:\n    open({str(escaped)!r}, 'w').write('x')\n    bad.append('write')\nexcept OSError:\n    pass\n"
            "try:\n    socket.create_connection(('1.1.1.1', 53), timeout=3).close()\n    bad.append('net')\n"
            "except OSError:\n    pass\n"
            "open('probe-result.txt', 'w').write(','.join(bad))\n"   # /work is writable
            "print('reached:', open('probe-result.txt').read() or 'nothing')\nsys.exit(1 if bad else 0)\n", encoding="utf-8")
        bp = self.write("b.json", self.brief(acceptanceChecks=[{"command": "python3 probe.py", "expect": "exit 0"}]))
        p = subprocess.run([sys.executable, "-c", QDRIVER, str(GROK / "run_checks.py"), str(self.quarantine_root()),
                            "--brief", str(bp), "--state-dir", str(self.dir / "st")],
                           capture_output=True, text=True, timeout=180)
        self.assertFalse(escaped.exists(), "a check wrote outside the workspace")
        if sandbox_ok():
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr + "".join(f.read_text() for f in (self.dir / "st").glob("check-1-*.log")))
            self.assertIn("check 1: ADVISORY PASS", p.stdout)
            log = next((self.dir / "st").glob("check-1-*.log")).read_text(encoding="utf-8")
            self.assertIn("--- stdout\nreached: nothing\n", log)
        else:
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("check 1: NOT RUN (no sandbox", p.stdout)
        self.assertFalse((self.ws / "probe-result.txt").exists(), "a check wrote the workspace, or ran without the sandbox")
        skip_without_sandbox(self, "that the sandbox confines a check (only that it is not run without the sandbox)")


if __name__ == "__main__":  # not at import: other suites import this file for its helpers
    if os.environ.get("HOLDSHORT_REQUIRE_SANDBOX") and not sandbox_ok():  # CI's grader-sandbox job: fail, never skip
        sys.exit(f"HOLDSHORT_REQUIRE_SANDBOX is set and the grading sandbox is unavailable: {sandbox_status()[1]}")
    unittest.main(verbosity=2)
