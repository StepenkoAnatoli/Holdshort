#!/usr/bin/env python3
"""Claude profiles sent straight to Anthropic's API (hosts/claude-anthropic/), tested OFFLINE.

Nothing here reaches the network. The Anthropic API is a loopback mock (hosts/claude-anthropic/mock_anthropic.py on
127.0.0.1): the adapter's approved endpoint is patched to it for the test only, and the billing qualification is a
SYNTHETIC record written to a temporary folder. OpenRouter (the Grok path) is a recorder in place of its opener.
Keys are dummies set only in the test's own environment, and only their sha256 reaches the mock's record. Real mode's
per-user ledgers go to a temporary directory through TEST_STATE_ROOT, set in-process on the dispatcher's openrouter.py
only (subprocess cases start dispatch.py through LAUNCH); the Anthropic ledger follows it, and every test checks that
the user's real ~/.local/state/holdshort was not created.

  A1. one POST /v1/messages in tools/dispatch_adapter.py's shape (single user message, standard tier, global, no
      stream; no system, cache_control or thinking), x-api-key and anthropic-version headers, reserved then settled
      at tokens x the pinned price on an Anthropic-only ledger, logs redacted; key fallback Antropic_API
  A2. a reply from another model settles at the worst case and is not a success
  A3. cold-cache rule: any cache read or write in usage is refused, settled at the worst case
  A4. thinking: billed inside output_tokens (no undercount); output above max_tokens or thinking above output refuses
  A5. stop_reason refusal is not a success; HTTP errors and prompt tokens above the bound
  A6. refusals before any reservation or request: key, unqualified record, request fields, unmapped model, output
      above the qualified ceiling, policy price below the pinned rate, a foreign ledger, the stop-at
  A7. pinned prices: tools/prices-2.json by sha256, the owner's figures, Haiku's long-context tier
  C7. a brief routed between a Grok and a Claude FAKE profile by price; each dispatched in-process to its own
      transport (OpenRouter recorder vs the Anthropic mock), one ledger per account
  C8. dispatch.py --real refusals for Claude (provider, base URL, destination, key, unqualified, request params)
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GROK = ROOT / "hosts" / "grok"
CLAUDE = ROOT / "hosts" / "claude-anthropic"


def _load_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


T = _load_path("holdshort_test_grok_openrouter_shared_ca", ROOT / "tools" / "test_grok_openrouter.py")
M = _load_path("holdshort_mock_anthropic_t", CLAUDE / "mock_anthropic.py")
DUMMY, Recorder = T.DUMMY, T.Recorder
ADUMMY = "test-dummy-anthropic-value-not-a-credential"
ALT_DUMMY = "test-dummy-alt-spelling-not-a-credential"
SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"
SPRICE = {"input-per-mtok": 2.0, "output-per-mtok": 10.0}
ANTHROPIC_BASE = "https://api.anthropic.com"
MODELS = {"cloud-S": "claude-sonnet-5-5", "cloud-C": "claude-haiku-5-5", "cloud-O": "claude-opus-5-5",
          "cloud-F": "claude-fable-5-1"}
PRICE_MODELS = {"cloud-S": "Claude Sonnet 5.5", "cloud-C": "Claude Haiku 5.5", "cloud-O": "Claude Opus 5.5",
                "cloud-F": "Claude Fable 5.1"}


# dispatch.py main() in a fresh interpreter with TEST_STATE_ROOT set in-process on the dispatcher's openrouter.py only
# (as tools/test_grok_openrouter.py's launcher does): the Anthropic ledger must follow it
LAUNCH = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("grok_dispatch_launch_ca", sys.argv[1])
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)
D._load("grok_openrouter", "openrouter.py").TEST_STATE_ROOT = Path(sys.argv[2])  # the dispatcher's only one
sys.exit(D.main(sys.argv[3:]))
"""


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def load_claude(name="claude_anthropic_t"):
    return _load_path(name, CLAUDE / "claude_anthropic.py")


def synthetic_qualification(directory: Path, endpoint: str, max_output=16000, ceiling=200000) -> Path:
    """A conspicuously SYNTHETIC qualified record for the loopback mock (tools/qualify_billing.py synthetic shape)."""
    import importlib
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        bq = importlib.import_module("billing_qualification")
    finally:
        sys.path.remove(str(ROOT / "tools"))
    directory.mkdir(parents=True, exist_ok=True)
    price_bytes = (ROOT / "tools" / "prices-2.json").read_bytes()
    refs = []
    for kind in sorted(bq.EVIDENCE_KINDS):
        body = ("SYNTHETIC TEST ONLY: no provider qualification or real ceiling established. " + kind).encode()
        (directory / (kind + ".txt")).write_bytes(body)
        refs.append({"kind": kind, "path": kind + ".txt", "sha256": hashlib.sha256(body).hexdigest()})
    now = time.time()
    record = {"schema_version": 1, "qualified": True, "qualification_scope": bq.QUALIFICATION_SCOPE,
              "final_bill_guaranteed": False, "endpoint": endpoint, "request_mode": bq.REQUEST_MODE,
              "price_revision": json.loads(price_bytes)["revision"], "price_sha256": hashlib.sha256(price_bytes).hexdigest(),
              "verified_at": now - 60, "expires_at": now + 3600, "evidence_refs": refs,
              "note": "SYNTHETIC TEST ONLY, never use for live dispatch", "profiles": {}}
    for pid, model in MODELS.items():
        record["profiles"][pid] = {"model_id": model, "price_model": PRICE_MODELS[pid], "input_token_ceiling": ceiling,
                                   "max_output_tokens": max_output, "bound_kind": "provider-enforced-token-ceiling",
                                   "evidence_refs": [dict(r) for r in refs]}
    path = directory / "synthetic-qualification.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


REAL_STATE = Path(os.path.expanduser("~")) / ".local" / "state" / "holdshort"


class Base(T.Base):
    def setUp(self):
        super().setUp()
        self._real_state_existed = REAL_STATE.exists()
        self._aenv = {k: os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "Antropic_API")}
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY
        os.environ.pop("Antropic_API", None)

    def tearDown(self):
        if not self._real_state_existed:
            self.assertFalse(REAL_STATE.exists(), "a test created the user's real ~/.local/state/holdshort")
        for k, v in self._aenv.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()


class ClaudeTransport(Base):
    def setUp(self):
        super().setUp()
        self.CA = load_claude()
        self.ledger, self.log = self.dir / "anthropic-spend.jsonl", self.dir / "anthropic-requests.jsonl"

    def body(self, **over):
        b = {"model": SONNET, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 4000}
        b.update(over)
        return b

    def run_chat(self, script, body=None, price=SPRICE, qual=None, **kw):
        with M.MockAnthropic(script) as mk, mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            q = qual if qual is not None else synthetic_qualification(self.dir / "qual", mk.endpoint)
            try:
                r = self.CA.chat(body or self.body(), price, ledger=self.ledger, request_log=self.log, kind="test",
                                 label="t", qualification_path=q, **kw)
            finally:
                self.requests = list(mk.requests)
        return r

    def worst(self, body=None, price=SPRICE):
        b = body or self.body()
        return self.CA.worst_case_micro(self.CA.prompt_tokens_estimate(b), b["max_tokens"], price)

    def assert_refused_before_anything(self, want, script=(), **kw):
        with self.assertRaises(self.CA.BudgetError) as cm:
            self.run_chat(list(script) or [{"body": M.reply()}], **kw)
        self.assertIn(want, str(cm.exception))
        self.assertEqual(self.requests, [], "a request reached the API")
        self.assertFalse(self.log.exists(), "a request was logged")
        self.assertNotIn(ADUMMY, str(cm.exception))
        return cm.exception

    def test_a1_one_messages_request_in_the_adapter_shape_settled_on_tokens(self):
        r = self.run_chat([{"body": M.reply()}])
        self.assertEqual((r["status"], r["identity-ok"], r["contract-ok"], r["ok"]), (200, True, True, True))
        self.assertEqual((r["cost-micro"], r["prompt-tokens"], r["completion-tokens"]), (700 * 2 + 900 * 10, 700, 900))
        self.assertIn("tokens x pinned price", r["cost-source"])
        self.assertEqual(len(self.requests), 1)
        req = self.requests[0]
        self.assertEqual((req["path"], req["anthropic-version"], req["x-api-key-sha256"], req["authorization-present"]),
                         ("/v1/messages", "2023-06-01", sha(ADUMMY), False))
        self.assertEqual(req["body"], {"model": SONNET, "max_tokens": 4000, "messages": [{"role": "user", "content": "hi"}],
                                       "service_tier": "standard_only", "inference_geo": "global", "stream": False})
        entries = self.CA.read_ledger(self.ledger)
        self.assertEqual([(e["entry"], e.get("account")) for e in entries],
                         [("reserve", "anthropic-api"), ("settle", "anthropic-api")])
        self.assertEqual(entries[0]["worst-case-micro"], self.worst())
        logs = self.log.read_text() + self.ledger.read_text()
        self.assertNotIn(ADUMMY, logs)
        self.assertIn('"x-api-key": "[REDACTED]"', logs)
        self.assertEqual(self.CA.content_of(r["response"]), M.MOCK_TEXT)
        self.assertEqual((r["http-status"], r["response-headers"]),
                         (200, {"request-id": "req_mock_1", "anthropic-ratelimit-requests-remaining": "49"}))
        self.assertEqual(r["usage"]["cache_read_input_tokens"], 0)

    def test_a1b_the_owners_variable_name_is_the_fallback(self):
        os.environ.pop("ANTHROPIC_API_KEY")
        os.environ["Antropic_API"] = ALT_DUMMY
        self.run_chat([{"body": M.reply()}])
        self.assertEqual(self.requests[0]["x-api-key-sha256"], sha(ALT_DUMMY))
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY
        self.run_chat([{"body": M.reply()}])
        self.assertEqual(self.requests[0]["x-api-key-sha256"], sha(ADUMMY))
        self.assertNotIn(ALT_DUMMY, self.log.read_text() + self.ledger.read_text())

    def test_a2_a_reply_from_another_model_settles_at_the_worst_case(self):
        r = self.run_chat([{"body": M.reply(model="claude-opus-5-5")}])
        self.assertEqual((r["ok"], r["identity-ok"], r["cost-micro"]), (False, False, self.worst()))
        self.assertIn("model identity", r["contract-violation"])

    def test_a3_any_cache_read_or_write_is_refused_and_settled_at_the_worst_case(self):
        for usage in ({"cache_read_input_tokens": 512}, {"cache_creation_input_tokens": 64},
                      {"cache_creation": {"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 0}},
                      {"cache_creation": {"ephemeral_1h_input_tokens": 1}}, {"cache_read_input_tokens": None}):
            with self.subTest(usage=usage):
                r = self.run_chat([{"body": M.reply(**usage)}])
                self.assertFalse(r["ok"])
                self.assertEqual(r["cost-micro"], self.worst())
                self.assertRegex(r["contract-violation"], "cached-token|feature usage")
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["contract-ok"], False)
        r = self.run_chat([{"body": M.reply(cache_creation={"ephemeral_5m_input_tokens": 0})}])
        self.assertTrue(r["ok"], r["contract-violation"])

    def test_a4_thinking_is_billed_inside_output_and_cannot_pass_max_tokens(self):
        r = self.run_chat([{"body": M.reply(output_tokens=3000, output_tokens_details={"thinking_tokens": 2500})}])
        self.assertTrue(r["ok"])
        self.assertEqual((r["cost-micro"], r["reasoning-tokens"]), (700 * 2 + 3000 * 10, 2500))
        self.assertLessEqual(r["cost-micro"], r["worst-case-micro"])
        for usage in ({"output_tokens": 4001}, {"output_tokens": 100, "output_tokens_details": {"thinking_tokens": 101}}):
            with self.subTest(usage=usage):
                r = self.run_chat([{"body": M.reply(**usage)}])
                self.assertEqual((r["ok"], r["cost-micro"]), (False, self.worst()))

    def test_a5_refusal_http_errors_and_an_overlong_prompt_are_not_successes(self):
        r = self.run_chat([{"body": M.reply(stop_reason="refusal", output_tokens=20)}])
        self.assertEqual((r["ok"], r["stop-reason"], r["cost-micro"]), (False, "refusal", 700 * 2 + 20 * 10))
        self.assertIn("refusal", r["contract-violation"])
        r = self.run_chat([{"status": 529, "body": {"type": "error", "error": {"type": "overloaded_error"}}}])
        self.assertEqual((r["ok"], r["status"], r["cost-micro"]), (False, 529, self.worst()))
        self.assertEqual((r["http-status"], r["response-headers"]["request-id"]), (529, "req_mock_1"))
        est = self.CA.prompt_tokens_estimate(self.body())
        r = self.run_chat([{"body": M.reply(input_tokens=est + 1)}])
        self.assertFalse(r["ok"])
        self.assertIn("prompt upper bound", r["contract-violation"])
        self.assertEqual(r["cost-micro"], self.worst())

    def test_a5b_break_test_h1_http_client_errors_after_the_reservation_are_settled(self):
        # break test of #192, H-1: IncompleteRead, BadStatusLine and LineTooLong are not OSError; they escaped chat()
        # after reserve(), leaving the reservation unsettled and the child without a response
        import http.client

        class Stub:
            def __init__(self, exc):
                self.exc, self.calls = exc, 0

            def open(self, req, timeout=None):
                self.calls += 1
                exc = self.exc

                class R:
                    status, headers = 200, {}

                    def read(self, *a):
                        if exc is None:
                            return json.dumps(M.reply()).encode()
                        raise exc

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False
                return R()

        for exc in (http.client.IncompleteRead(b""), http.client.BadStatusLine("x"), http.client.LineTooLong("header"), None):
            with self.subTest(exc=type(exc).__name__):
                stub, real = Stub(exc), self.CA.DA._HTTP_OPENER
                self.CA.DA._HTTP_OPENER = stub
                try:
                    r = self.run_chat([{"body": M.reply()}])
                finally:
                    self.CA.DA._HTTP_OPENER = real
                self.assertEqual(stub.calls, 1)
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["entry"], "settle")
                if exc is None:  # control: the same stub with no error is an ordinary success
                    self.assertTrue(r["ok"])
                    continue
                self.assertEqual((r["ok"], r["cost-micro"]), (False, r["worst-case-micro"]))
                self.assertIn(type(exc).__name__, r["error"])

    def test_a5c_break_test_h2_a_malformed_key_is_refused_unechoed_before_anything_is_reserved(self):
        # break test of #192, H-2: http.client's "Invalid header value b'...'" carried the key into the ledger, the
        # request log and the result; a non-latin-1 key was settled at the worst case as "not valid JSON"
        for key in ("test-dummy-KEYMARK\nsecond", "test-dummy-KEYMARK\r\nx", "test-dummy-KEYMARK\u00e9", "a KEYMARK b"):  # (an environment value cannot hold NUL)
            with self.subTest(key=repr(key)):
                os.environ["ANTHROPIC_API_KEY"] = key
                exc = self.assert_refused_before_anything("malformed")
                self.assertNotIn("KEYMARK", str(exc))
                self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "a reservation was written")
                self.assertIn("malformed", self.CA.preflight_problem(self.body()) or "")
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY  # control: a well-formed dummy key is sent
        self.assertTrue(self.run_chat([{"body": M.reply()}])["ok"])

    def test_a5d_break_test_h8_status_and_provider_are_what_was_observed(self):
        # break test of #192, H-8: status was 200 whenever a document existed and None on an HTTP error, and
        # provider-reported was a constant label; Anthropic's API reports no provider
        r = self.run_chat([{"body": M.reply()}])
        self.assertEqual((r["status"], r["http-status"], r["provider-reported"], r["transport"]),
                         (200, 200, None, "api.anthropic.com"))
        r = self.run_chat([{"status": 529, "body": {"type": "error", "error": {"type": "overloaded_error"}}}])
        self.assertEqual((r["status"], r["http-status"], r["ok"]), (529, 529, False))

    def test_a5e_owner_decision_a_reply_cut_at_max_tokens_is_incomplete_but_settled_at_its_true_cost(self):
        # owner's decision (2026-12-06): stop_reason "max_tokens" is not a success; record and settle its true cost
        r = self.run_chat([{"body": M.reply(stop_reason="max_tokens", output_tokens=4000)}])
        self.assertEqual((r["ok"], r["contract-ok"], r["contract-violation"]), (False, True, None))
        self.assertIn("max_tokens", r["incomplete"])
        self.assertEqual(r["cost-micro"], 700 * 2 + 4000 * 10)
        self.assertLess(r["cost-micro"], r["worst-case-micro"])
        self.assertFalse(self.CA.success(r))
        settle = self.CA.read_ledger(self.ledger)[-1]
        self.assertEqual((settle["entry"], settle["cost-micro"]), ("settle", 700 * 2 + 4000 * 10))
        self.assertIn("max_tokens", settle["incomplete"])
        r = self.run_chat([{"body": M.reply()}])  # control: end_turn is complete
        self.assertEqual((r["ok"], r["incomplete"]), (True, None))
        self.assertTrue(self.CA.success(r))

    def test_a6_refusals_before_any_reservation_or_request(self):
        os.environ.pop("ANTHROPIC_API_KEY")
        self.assert_refused_before_anything("ANTHROPIC_API_KEY (or Antropic_API) is not set")
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY
        tracked = ROOT / "tools" / "live_billing_qualification.json"
        self.assert_refused_before_anything("billing qualification is not established", qual=tracked)
        msgs = [{"role": "user", "content": "hi"}]
        for over, want in (
                ({"reasoning": {"effort": "low"}}, "unsupported request fields: reasoning"),
                ({"thinking": {"type": "enabled", "budget_tokens": 1024}}, "unsupported request fields: thinking"),
                ({"temperature": 0}, "unsupported request fields: temperature"),
                ({"system": "s"}, "unsupported request fields: system"),
                ({"cache_control": {"type": "ephemeral"}}, "unsupported request fields: cache_control"),
                ({"tools": []}, "unsupported request fields: tools"),
                ({"messages": [{"role": "system", "content": "s"}] + msgs}, "exactly one plain-text user message"),
                ({"messages": [{"role": "user", "content": [{"type": "text", "text": "hi",
                                                             "cache_control": {"type": "ephemeral"}}]}]},
                 "exactly one plain-text user message"),
                ({"model": "claude-sonnet-4-6"}, "no approved Anthropic profile mapping"),
                ({"model": "anthropic/claude-sonnet-5.5"}, "no approved Anthropic profile mapping"),
                ({"max_tokens": 16001}, "output ceiling lacks matching billing qualification")):
            with self.subTest(want=want):
                self.assert_refused_before_anything(want, body=self.body(**over))
        self.assert_refused_before_anything("below the pinned Anthropic rate",
                                            price={"input-per-mtok": 2.0, "output-per-mtok": 9.99})
        OR = T.load("grok_openrouter_a6", "openrouter.py")
        foreign = self.dir / "openrouter-spend.jsonl"
        OR.reserve(foreign, 1000, 4.5, {})
        self.ledger = foreign
        self.assert_refused_before_anything("another account")
        self.ledger = self.dir / "full.jsonl"
        x = self.CA.OR.reserve(self.ledger, 4499000, 4.5, {"account": "anthropic-api"})
        self.CA.settle(self.ledger, x, 4499000, {})
        for stop in (4.5, 50.0):
            self.assert_refused_before_anything("stop-at $4.50", stop_at=stop)

    def test_a7_prices_are_pinned_and_match_the_owners_figures(self):
        raw = (ROOT / "tools" / "prices-2.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), self.CA.PRICES_SHA256)
        owner = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.1, 0.5)}
        for model, (i, o) in owner.items():
            with self.subTest(model=model):
                self.assertEqual(self.CA.pinned_rates(model, 1000), {"input-per-mtok": i, "output-per-mtok": o})
        self.assertEqual(self.CA.pinned_rates(HAIKU, 100000), {"input-per-mtok": 0.1, "output-per-mtok": 0.5})
        self.assertEqual(self.CA.pinned_rates(HAIKU, 100001), {"input-per-mtok": 0.5, "output-per-mtok": 2.5})
        self.assertIsNone(self.CA.snapshot_problem({SONNET: SPRICE}, SONNET))
        self.assertIn("below the pinned", self.CA.snapshot_problem({SONNET: {"input-per-mtok": 1.0, "output-per-mtok": 10.0}}, SONNET))
        with mock.patch.object(self.CA, "PRICES_SHA256", "0" * 64):
            self.assertIn("not the pinned revision", self.CA.live_price_problem(SONNET, SPRICE))


    def test_a8_operator_cli_plans_offline_and_smoke_refuses_without_the_owners_terms(self):
        import contextlib
        import io

        def run(argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = self.CA.main(argv)
            return rc, out.getvalue()

        p = self.CA.plan(HAIKU, 512)
        self.assertEqual(p["worst-case-micro"], self.CA.worst_case_micro(p["prompt-upper-bound-tokens"], 512,
                                                                         {"input-per-mtok": 0.1, "output-per-mtok": 0.5}))
        rc, out = run(["plan", "--model", HAIKU, "--max-tokens", "512"])
        self.assertEqual(rc, 0)
        self.assertIn('"worst-case-usd"', out)
        self.CA.OR.TEST_STATE_ROOT = self.dir / "state-root"  # the per-user ledger lives here for this test
        canon = self.CA.spend_ledger_path()
        self.assertEqual(canon, self.dir / "state-root" / "holdshort" / "anthropic" / "spend.jsonl")
        common = ["smoke", "--model", HAIKU, "--max-tokens", "512", "--request-log", str(self.log)]
        with M.MockAnthropic([{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=2, text="OK")}]) as mk, \
                mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            qual = synthetic_qualification(self.dir / "qual-cli", mk.endpoint)
            rc, out = run(["smoke", "--model", HAIKU, "--max-tokens", "512", "--request-log", str(ROOT / "inside.jsonl"),
                           "--qualification", str(qual), "--approved-worst-case-usd", "1"])
            self.assertEqual(rc, 3)
            self.assertIn("outside the repository", out)
            rc, out = run(common + ["--ledger", str(self.dir / "other.jsonl"), "--qualification", str(qual),
                                    "--approved-worst-case-usd", "1"])
            self.assertEqual(rc, 3)
            self.assertIn("real mode keeps one spend ledger per user", out)
            rc, out = run(common + ["--qualification", str(qual), "--approved-worst-case-usd", str(p["worst-case-usd"] / 2)])
            self.assertEqual(rc, 3)
            self.assertIn("below the computed", out)
            rc, out = run(common + ["--approved-worst-case-usd", "1",
                                    "--qualification", str(ROOT / "tools" / "live_billing_qualification.json")])
            self.assertEqual(rc, 3)
            self.assertIn("billing qualification is not established", out)
            self.assertEqual(mk.requests, [])
            rc, out = run(common + ["--ledger", str(canon), "--qualification", str(qual),
                                    "--approved-worst-case-usd", str(p["worst-case-usd"])])
            self.assertEqual((rc, len(mk.requests)), (0, 1))
        self.assertIn("content: OK", out)
        report = json.loads(out[:out.index("\ncontent:")].split("\n}\n", 1)[1])
        self.assertEqual((report["ledger-before-micro"], report["ledger-after-micro"]), (0, report["cost-micro"]))
        self.assertEqual(report["cost-micro"], 20 * 0.1 + 2 * 0.5)  # 2 + 1 microdollars
        self.assertEqual(report["response-headers"]["request-id"], "req_mock_1")
        with M.MockAnthropic([{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=512, stop_reason="max_tokens")}]) as mk, \
                mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            qual = synthetic_qualification(self.dir / "qual-cli2", mk.endpoint)
            rc, out = run(common + ["--qualification", str(qual), "--approved-worst-case-usd", str(p["worst-case-usd"])])
        self.assertEqual(rc, 4)
        self.assertIn("STOP: stop_reason 'max_tokens' is not end_turn", out)
        self.assertNotIn(ADUMMY, out + self.log.read_text() + canon.read_text())
        self.assertEqual(len(self.CA.read_ledger(canon)), 4)
        self.assertFalse((ROOT / "inside.jsonl").exists())
        self.assertFalse((self.dir / "other.jsonl").exists())


CLAUDE_PROFILE = {"id": "claude-haiku-FAKE", "provider": "anthropic", "model": HAIKU,
                  "qualified-for": ["general-coding", "read-only"], "qualified-at": "2026-12-01", "expires": "2026-12-31",
                  "evidence": {"FAKE": "invented fingerprint for tests; no real qualification run"},
                  "tools": ["bash", "edit"], "vision": False, "headroom-tested": 100000}


class CrossProviderRouting(Base):
    def setUp(self):
        super().setUp()
        self.state_root = self.dir / "state-root"  # stands in for ~/.local/state
        self.ledger = None  # real mode: this user's one replay ledger
        self.br = T.load("grok_brief_route_ca", "brief_route.py")

    def policy(self, claude_price=(0.1, 0.5), destinations=("openrouter (transport)", "xai (provider)",
                                                             "anthropic (provider, direct API)")):
        p = self.real_policy()
        p["profiles"].append(json.loads(json.dumps(CLAUDE_PROFILE)))
        T.live_profile_dates(p, self._today)
        p["prices"][HAIKU] = {"input-per-mtok": claude_price[0], "output-per-mtok": claude_price[1]}
        p["profiles"][0]["request-params"] = {"temperature": 0}
        p["authorization"]["destinations"] = list(destinations)
        return p

    def test_c7_the_cheaper_eligible_profile_wins_across_providers(self):
        b = self.brief()
        cheap = self.br.decide(b, self.policy(claude_price=(0.1, 0.5)))
        self.assertEqual((cheap["route"], cheap["profile"], cheap["profile-provider"]), ("delegate", "claude-haiku-FAKE", "anthropic"))
        self.assertTrue(cheap["candidates"]["mock-grok-FAKE"]["eligible"])
        dear = self.br.decide(b, self.policy(claude_price=(2.0, 10.0)))
        self.assertEqual((dear["profile"], dear["profile-provider"]), ("mock-grok-FAKE", "xai"))
        self.assertTrue(dear["candidates"]["claude-haiku-FAKE"]["eligible"])
        unauth = self.br.decide(b, self.policy(destinations=("openrouter (transport)", "xai (provider)")))
        self.assertEqual(unauth["profile"], "mock-grok-FAKE")
        self.assertIn("destination 'anthropic' not covered", unauth["candidates"]["claude-haiku-FAKE"]["reason"])

    def dispatch(self, claude_price, tag, spend=None, claude_reply=None, expect_refusal=None):
        D = T.load(f"grok_dispatch_ca_{tag}", "dispatch.py")
        OR, CA = D.transport_for("xai"), D.transport_for("anthropic")
        OR.TEST_STATE_ROOT = self.state_root  # only the dispatcher's: the Anthropic ledger must follow it
        grec = Recorder(payload=T.ok_payload(model="mock-grok-FAKE"))
        OR.OPENER_FACTORY = grec.factory
        bp = self.write(f"brief-{tag}.json", self.brief())
        pp = self.write(f"policy-{tag}.json", self.policy(claude_price=claude_price))
        dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        dp = self.write(f"decision-{tag}.json", dec)
        OR.live_prices = lambda ids: json.loads(pp.read_text())["prices"]
        claude = dec["profile-provider"] == "anthropic"
        with M.MockAnthropic([{"body": claude_reply or M.reply(model=HAIKU)}]) as mk, \
                mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            qual = synthetic_qualification(self.dir / f"qual-{tag}", mk.endpoint)
            args = SimpleNamespace(real_openrouter=True, base_url=ANTHROPIC_BASE if claude else T.REAL_BASE,
                                   spend_ledger=spend, request_log=self.dir / f"req-{tag}.jsonl", policy=pp, brief=bp,
                                   decision=dp, ledger=self.ledger, state_dir=self.dir / f"state-{tag}",
                                   anthropic_qualification=qual)
            brief, given, why = D.verify(args)
            if expect_refusal:
                self.assertIn(expect_refusal, why or "")
                self.assertEqual((mk.requests, grec.calls), ([], []))
                return dec, None, None, None, grec, mk.requests
            self.assertIsNone(why)
            self.assertEqual(args.spend_ledger, self.state_root / "holdshort" / ("anthropic" if claude else "grok") / "spend.jsonl")
            body, price, why = D.real_plan(args, brief, given)
            self.assertIsNone(why)
            self.assertTrue(D._reserve(args.ledger, given["decision-sha256"]))
            auth = D.issue(args, given, body, price)
            rc = D.send_child(["--send-child", str(auth)])
            out = json.loads((auth.parent / "response.json").read_text())
            requests = list(mk.requests)
        logs = args.request_log.read_text() + args.spend_ledger.read_text() + json.dumps(out)
        self.assertNotIn(DUMMY, logs)
        self.assertNotIn(ADUMMY, logs)
        return dec, body, rc, out, grec, requests

    def test_c7b_a_claude_decision_goes_straight_to_anthropic(self):
        dec, body, rc, out, grec, reqs = self.dispatch((0.1, 0.5), "claude")
        spend = self.state_root / "holdshort" / "anthropic" / "spend.jsonl"
        self.assertEqual(dec["profile"], "claude-haiku-FAKE")
        self.assertEqual((rc, len(grec.calls), len(reqs)), (0, 0, 1))
        sent = reqs[0]["body"]
        self.assertEqual(set(sent), {"model", "max_tokens", "messages", "service_tier", "inference_geo", "stream"})
        self.assertEqual([m["role"] for m in sent["messages"]], ["user"])
        self.assertIn("=== FILE: <relative path> ===", sent["messages"][0]["content"])
        self.assertIn("Source file fixtures/transactions.csv", sent["messages"][0]["content"])
        self.assertLessEqual(sent["max_tokens"], 16000)
        self.assertEqual(reqs[0]["x-api-key-sha256"], sha(ADUMMY))
        self.assertTrue(out["contract-ok"])
        self.assertEqual(out["cost-micro"], 700 * 0.1 + 900 * 0.5)  # 70 + 450 microdollars
        self.assertEqual({e.get("account") for e in load_claude("ca_c7b").read_ledger(spend)}, {"anthropic-api"})

    def test_c7e_break_test_h4_a_long_haiku_prompt_is_priced_at_its_tier_before_the_decision_is_used(self):
        # break test of #192, H-4: the parent's preflight compared the policy price with Haiku's base tier only, so a
        # prompt above 100,000 tokens passed the parent, consumed the decision, and was refused in the child
        for name in ("a.txt", "b.txt"):
            (self.ws / "fixtures" / name).write_text("lorem ipsum dolor sit amet\n" * 2200, encoding="utf-8")
        brief = self.brief(sources=["fixtures/a.txt", "fixtures/b.txt"], estimatedTokens=60000)

        def plan(tag, policy):
            D = T.load(f"grok_dispatch_ca_h4_{tag}", "dispatch.py")
            D.transport_for("xai").TEST_STATE_ROOT = self.state_root
            CA = D.transport_for("anthropic")
            bp, pp = self.write(f"brief-{tag}.json", brief), self.write(f"policy-{tag}.json", policy)
            dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
            self.assertEqual(dec["profile"], "claude-haiku-FAKE")
            dp = self.write(f"decision-{tag}.json", dec)
            with M.MockAnthropic([]) as mk, mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
                qual = synthetic_qualification(self.dir / f"qual-{tag}", mk.endpoint)
                args = SimpleNamespace(real_openrouter=True, base_url=ANTHROPIC_BASE, spend_ledger=None, request_log=None,
                                       policy=pp, brief=bp, decision=dp, ledger=None, state_dir=self.dir / f"state-{tag}",
                                       anthropic_qualification=qual)
                brief_v, given, why = D.verify(args)
                self.assertIsNone(why)
                body, _, why = D.real_plan(args, brief_v, given, live_check=False)
                self.assertEqual(mk.requests, [])
            self.assertFalse(args.ledger.exists() and args.ledger.read_text().strip(), "the decision was consumed")
            return body, why

        claude_only = lambda price: {**self.policy(claude_price=price), "profiles": [self.policy()["profiles"][1]]}
        body, why = plan("base-tier", claude_only((0.1, 0.5)))
        self.assertIn("below the pinned Anthropic rate", why or "", "the parent passed a request the child refuses")
        body, why = plan("long-tier", claude_only((0.5, 2.5)))  # control: priced at the long tier, the parent passes
        self.assertIsNone(why)
        self.assertGreater(load_claude("ca_h4").prompt_tokens_estimate(body), 100000)

    def test_c7f_break_test_h8_the_real_report_names_the_transport_used(self):
        # GPT review of e781db9 (nit) and break test H-8: report_real printed "Response (REAL OpenRouter)" for Claude
        import contextlib
        import io
        D = T.load("grok_dispatch_ca_h8", "dispatch.py")
        cases = {"anthropic": ({"status": 200, "identity-ok": True, "contract-ok": True, "model-reported": HAIKU,
                                "provider-reported": None, "transport": "api.anthropic.com", "prompt-tokens": 25,
                                "completion-tokens": 4, "reasoning-tokens": 0, "cost-usd": 5e-06,
                                "cost-source": "tokens x pinned price", "error": None,
                                "response": M.reply(model=HAIKU, text="OK")}, "Response (REAL Anthropic API)"),
                 "xai": ({**T.ok_payload(model="mock-grok-FAKE"), "status": 200, "identity-ok": True,
                          "model-reported": "mock-grok-FAKE", "provider-reported": "xAI", "prompt-tokens": 700,
                          "completion-tokens": 900, "reasoning-tokens": 400, "cost-usd": 0.0123,
                          "cost-source": "usage.cost", "error": None,
                          "response": T.ok_payload(model="mock-grok-FAKE")}, "Response (REAL OpenRouter)")}
        for provider, (doc, want) in cases.items():
            with self.subTest(provider=provider):
                state = self.dir / f"state-h8-{provider}"
                state.mkdir()
                resp = state / "response.json"
                resp.write_text(json.dumps(doc))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc = D.report_real(SimpleNamespace(state_dir=state), 0, resp, provider)
                self.assertEqual(rc, 0, out.getvalue())
                self.assertIn(want, out.getvalue())
                other = "OpenRouter" if provider == "anthropic" else "Anthropic"
                self.assertNotIn(other, out.getvalue())

    def test_c7g_owner_decision_a_truncated_claude_dispatch_is_incomplete_and_exits_non_zero(self):
        # owner's decision (2026-12-06): in dispatch real mode a reply cut at max_tokens is incomplete: the child's
        # result and the parent's report say so, and the exit code is not 0; its true cost is settled
        import contextlib
        import io
        dec, body, rc, out, grec, reqs = self.dispatch(
            (0.1, 0.5), "claude-trunc", claude_reply=M.reply(model=HAIKU, stop_reason="max_tokens", output_tokens=900))
        self.assertEqual(dec["profile"], "claude-haiku-FAKE")
        self.assertEqual(len(reqs), 1)
        self.assertNotEqual(rc, 0)
        self.assertIn("max_tokens", out["incomplete"])
        self.assertEqual(out["cost-micro"], 700 * 0.1 + 900 * 0.5)
        D = T.load("grok_dispatch_ca_trunc_report", "dispatch.py")
        state = self.dir / "state-trunc-report"
        state.mkdir()
        resp = state / "response.json"
        resp.write_text(json.dumps(out))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            prc = D.report_real(SimpleNamespace(state_dir=state), rc, resp, "anthropic")
        self.assertNotEqual(prc, 0)
        self.assertIn("INCOMPLETE", buf.getvalue())
        self.assertFalse((state / "response-content.txt").exists(), "a truncated reply was filed as verified content")

    def test_c7c_a_grok_decision_still_goes_to_openrouter(self):
        dec, body, rc, out, grec, reqs = self.dispatch((2.0, 10.0), "grok")
        self.assertEqual((dec["profile"], rc, len(grec.calls), len(reqs)), ("mock-grok-FAKE", 0, 1, 0))
        sent = json.loads(grec.calls[0].data)
        self.assertEqual(sent["provider"], {"only": ["xai"], "allow_fallbacks": False})
        self.assertEqual([m["role"] for m in sent["messages"]], ["system", "user"])

    def test_c7d_one_ledger_per_account_and_a_cache_hit_is_not_a_success(self):
        orl = self.state_root / "holdshort" / "grok" / "spend.jsonl"
        anl = self.state_root / "holdshort" / "anthropic" / "spend.jsonl"
        self.dispatch((2.0, 10.0), "grok")
        # the other account's per-user ledger, or any other file, is refused for the decided provider
        self.dispatch((0.1, 0.5), "claude-into-openrouter", spend=orl, expect_refusal="real mode keeps one spend ledger per user")
        self.dispatch((0.1, 0.5), "claude-elsewhere", spend=self.dir / "x.jsonl",
                      expect_refusal="real mode keeps one spend ledger per user and account")
        dec, _, rc, out, _, reqs = self.dispatch((0.1, 0.5), "claude", spend=anl,
                                                 claude_reply=M.reply(model=HAIKU, cache_read_input_tokens=800))
        self.assertEqual((rc, len(reqs), out["contract-ok"]), (5, 1, False))
        self.assertEqual(out["cost-micro"], out["worst-case-micro"])
        self.dispatch((2.0, 10.0), "grok-into-anthropic", spend=anl, expect_refusal="real mode keeps one spend ledger per user")
        CA = load_claude("ca_c7d")
        self.assertEqual({e.get("account") for e in CA.read_ledger(anl)}, {"anthropic-api"})
        self.assertEqual({e.get("account") for e in CA.read_ledger(orl)}, {None})
        # one replay ledger for both providers
        used = (self.state_root / "holdshort" / "grok" / "decisions-used.txt").read_text().split()
        self.assertEqual(len(used), 2)


class ClaudeRealDispatchRefusals(Base):
    DISPATCH = GROK / "dispatch.py"

    def setUp(self):
        super().setUp()
        self.br = T.load("grok_brief_route_ca8", "brief_route.py")
        self.state_root = self.dir / "state-root"
        base = self.state_root / "holdshort"
        self.ledger, self.spend = base / "grok" / "decisions-used.txt", base / "anthropic" / "spend.jsonl"
        self.log = base / "anthropic" / "requests.jsonl"

    def run_dispatch(self, policy, base=ANTHROPIC_BASE, akey=True):
        bp, pp = self.write("brief.json", self.brief()), self.write("policy.json", policy)
        dp = self.write("decision.json", self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text())))
        env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "Antropic_API")}
        if akey:
            env["ANTHROPIC_API_KEY"] = ADUMMY
        cmd = [sys.executable, "-c", LAUNCH, str(self.DISPATCH), str(self.state_root), "--brief", str(bp),
               "--policy", str(pp), "--decision", str(dp), "--base-url", base, "--state-dir", str(self.dir / "state"),
               "--real"]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)

    def assert_refused(self, p, want):
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        refused = [line for line in p.stdout.splitlines() if line.startswith("REFUSED: ")]
        self.assertEqual(len(refused), 1, p.stdout)
        self.assertIn(want, refused[0])
        self.assertFalse((self.dir / "state" / "watchdog-state.json").exists())
        self.assertFalse(self.log.exists(), "a request was logged")
        self.assertFalse(self.spend.exists() and self.spend.read_text().strip(), "spend was reserved")
        self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "the decision was consumed")
        self.assertNotIn(ADUMMY, p.stdout + p.stderr)

    def claude_only(self, **profile_over):
        p = self.real_policy()
        p["profiles"] = [dict(json.loads(json.dumps(CLAUDE_PROFILE)), **profile_over)]
        T.live_profile_dates(p, self._today)
        model = p["profiles"][0]["model"]
        p["prices"] = {"fetched-at": p["prices"]["fetched-at"], model: {"input-per-mtok": 0.1, "output-per-mtok": 0.5}}
        p["authorization"]["destinations"] = [f"{p['profiles'][0]['provider']} (provider)"]
        return p

    def test_c8_unsupported_provider_wrong_base_url_and_missing_key(self):
        self.assert_refused(self.run_dispatch(self.claude_only(provider="openai", model="openai/gpt-x")),
                            "real mode has no transport for provider 'openai'")
        self.assert_refused(self.run_dispatch(self.claude_only(), base=T.REAL_BASE),
                            "real mode for provider anthropic accepts only the base URL https://api.anthropic.com")
        self.assert_refused(self.run_dispatch(self.claude_only(), base="https://api.anthropic.com/v1"),
                            "real mode accepts only the base URLs")
        self.assert_refused(self.run_dispatch(self.claude_only(), akey=False), "ANTHROPIC_API_KEY (or Antropic_API) is not set")

    def test_c8b_the_unqualified_tracked_record_refuses_before_the_decision_is_used(self):
        self.assert_refused(self.run_dispatch(self.claude_only()),
                            "Anthropic dispatch adapter refused: live modeled-token billing qualification is not established")

    def test_c8c_claude_request_params_are_refused(self):
        p = self.claude_only(**{"request-params": {"reasoning": {"effort": "low"}}})
        self.assert_refused(self.run_dispatch(p), "unsupported request fields: reasoning")
        p = self.claude_only(**{"request-params": {"temperature": 0}})
        self.assert_refused(self.run_dispatch(p), "unsupported request fields: temperature")


if __name__ == "__main__":
    unittest.main(verbosity=2)
