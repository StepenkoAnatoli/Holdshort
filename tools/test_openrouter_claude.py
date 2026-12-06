#!/usr/bin/env python3
"""Claude models through OpenRouter (hosts/openrouter-claude/), tested OFFLINE.

Nothing here reaches the network: the transport's OPENER_FACTORY is replaced by a recorder, live prices by a
fake catalogue, and every subprocess case is refused before a request could be built. The key is a dummy set
only in the test's own environment (tools/test_grok_openrouter.py's Base).

  C1. provider pinning: provider.only ["anthropic"], no fallbacks, usage included, no cache_control, no system
      role, redacted log, reserve then settle
  C2. identity: a reply from another model or provider (Bedrock, Vertex, lower-case slug) settles at the worst
      case and is not a successful call
  C3. cold-cache rule: any nonzero (or unreadable) cache read / write in usage is a contract violation, settled
      at no less than the worst case
  C4. reasoning: the budget must sit inside max_tokens; settlement takes the larger of usage.cost and tokens x
      price; reasoning above completion tokens, or completion above max_tokens, is a violation
  C5. request refusals before any reservation (cache_control, system, tools, caller provider, non-Anthropic or
      variant model ids, temperature with reasoning)
  C6. live prices: Anthropic's own endpoints only, long-context overrides and cache-write rates in the bound
  C7. a brief routed between a Grok and a Claude FAKE profile by price, then dispatched in-process to the
      matching transport; one spend ledger across both
  C8. dispatch.py --real-openrouter refuses a provider with no transport, and a Claude request it cannot send
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
GROK = ROOT / "hosts" / "grok"
CLAUDE = ROOT / "hosts" / "openrouter-claude"


def _load_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


T = _load_path("holdshort_test_grok_openrouter_shared", ROOT / "tools" / "test_grok_openrouter.py")
DUMMY, REAL_BASE, Recorder = T.DUMMY, T.REAL_BASE, T.Recorder

MODEL = "anthropic/claude-sonnet-5.5"
CPRICE = {"input-per-mtok": 3.0, "output-per-mtok": 15.0}
GPRICE = dict(T.PRICE)  # 2.5 / 5.0


def load_claude(name="claude_openrouter_t"):
    return _load_path(name, CLAUDE / "claude_openrouter.py")


def claude_payload(model=MODEL, provider="Anthropic", cost=0.02, pt=700, ct=900, rt=400, details=None, **extra):
    usage = {"prompt_tokens": pt, "completion_tokens": ct, "completion_tokens_details": {"reasoning_tokens": rt},
             "prompt_tokens_details": details if details is not None else {"cached_tokens": 0, "cache_write_tokens": 0}}
    if cost is not None:
        usage["cost"] = cost
    usage.update(extra)
    return {"id": "gen-claude-test", "model": model, "provider": provider, "usage": usage,
            "choices": [{"message": {"content": "=== FILE: txncli/a.py ===\nx = 1\n=== END FILE ==="},
                         "finish_reason": "stop"}]}


class ClaudeTransport(T.Base):
    def setUp(self):
        super().setUp()
        self.CL = load_claude()
        self.ledger, self.log = self.dir / "spend.jsonl", self.dir / "requests.jsonl"

    def body(self, **over):
        b = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 4000}
        b.update(over)
        return b

    def chat(self, rec, body=None, **kw):
        self.CL.OPENER_FACTORY = rec.factory
        return self.CL.chat(body or self.body(), CPRICE, ledger=self.ledger, request_log=self.log, kind="test",
                            label="t", **kw)

    def worst(self, body=None, price=CPRICE):
        b = body or self.body()
        return self.CL.worst_case_micro(self.CL.prompt_tokens_estimate(b), b["max_tokens"], price)

    def assert_not_sent(self, rec, body, want):
        self.CL.OPENER_FACTORY = rec.factory
        with self.assertRaises(self.CL.BudgetError) as cm:
            self.CL.chat(body, CPRICE, ledger=self.ledger, request_log=self.log, kind="test", label="t")
        self.assertIn(want, str(cm.exception))
        self.assertEqual(rec.calls, [])
        self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "a reservation was written")
        self.assertFalse(self.log.exists(), "a request was logged")

    def test_c1_provider_is_pinned_to_anthropic_with_no_fallbacks_and_no_cache_control(self):
        rec = Recorder(payload=claude_payload())
        r = self.chat(rec)
        self.assertEqual((r["status"], r["identity-ok"], r["contract-ok"], r["ok"]), (200, True, True, True))
        self.assertEqual((r["cost-micro"], r["cost-source"]), (20000, "usage.cost"))
        self.assertEqual(len(rec.calls), 1)
        call = rec.calls[0]
        self.assertEqual(call.url, REAL_BASE + "/chat/completions")
        self.assertEqual(call.headers["Authorization"], "Bearer " + DUMMY)
        sent = json.loads(call.data)
        self.assertEqual(sent["provider"], {"only": ["anthropic"], "allow_fallbacks": False})
        self.assertEqual(sent["usage"], {"include": True})
        self.assertEqual(set(sent), {"model", "messages", "max_tokens", "provider", "usage"})
        self.assertNotIn(b"cache_control", call.data)
        self.assertEqual([m["role"] for m in sent["messages"]], ["user"])
        entries = self.CL.read_ledger(self.ledger)
        self.assertEqual([e["entry"] for e in entries], ["reserve", "settle"])
        self.assertEqual(entries[0]["worst-case-micro"], self.worst())
        self.assertEqual(entries[1]["provider-requested"], "anthropic")
        logs = self.log.read_text(encoding="utf-8") + self.ledger.read_text(encoding="utf-8")
        self.assertNotIn(DUMMY, logs)
        self.assertIn("Bearer [REDACTED]", logs)

    def test_c1b_the_grok_transport_still_pins_xai(self):
        OR = T.load("grok_openrouter_c1b", "openrouter.py")
        self.assertEqual((OR.PROVIDER_ONLY, OR.EXPECTED_PROVIDER), (["xai"], "xAI"))
        self.assertIsNot(self.CL.OR, OR)
        self.assertEqual(self.CL.OR.PROVIDER_ONLY, ["xai"], "the Claude host must not mutate the Grok module")

    def test_c2_a_reply_from_another_model_or_provider_settles_at_the_worst_case(self):
        for name, payload in (("bedrock", claude_payload(provider="Amazon Bedrock")),
                              ("vertex", claude_payload(provider="Google")),
                              ("lower-case slug", claude_payload(provider="anthropic")),
                              ("no provider", claude_payload(provider=None)),
                              ("other model", claude_payload(model="anthropic/claude-opus-5.5")),
                              ("dated model id", claude_payload(model=MODEL + "-20260928"))):
            with self.subTest(case=name):
                r = self.chat(Recorder(payload=payload))
                self.assertFalse(r["identity-ok"])
                self.assertFalse(r["ok"])
                self.assertEqual(r["cost-micro"], r["worst-case-micro"])
                self.assertIn("not the requested one", r["cost-source"])

    def test_c3_any_cache_read_or_write_in_usage_is_a_contract_violation(self):
        cases = {
            "cached_tokens (read)": {"details": {"cached_tokens": 512, "cache_write_tokens": 0}},
            "cache_write_tokens (write)": {"details": {"cached_tokens": 0, "cache_write_tokens": 700}},
            "cache_discount positive": {"cache_discount": 0.0004},
            "cache_discount negative": {"cache_discount": -0.0004},
            "anthropic-style read": {"cache_read_input_tokens": 1},
            "anthropic-style write": {"cache_creation_input_tokens": 1},
            "anthropic-style write split": {"cache_creation": {"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 0}},
            "unreadable cached_tokens": {"details": {"cached_tokens": "5"}},
            "unreadable prompt_tokens_details": {"details": ["cached_tokens", 3]},
            "boolean cache field": {"cache_read_input_tokens": True},
        }
        for name, over in cases.items():
            with self.subTest(case=name):
                kw = dict(over)
                r = self.chat(Recorder(payload=claude_payload(**kw)))
                self.assertTrue(r["identity-ok"])
                self.assertFalse(r["contract-ok"])
                self.assertFalse(r["ok"])
                self.assertIn("cache", r["contract-violation"])
                self.assertGreaterEqual(r["cost-micro"], r["worst-case-micro"])
                settle = self.CL.read_ledger(self.ledger)[-1]
                self.assertEqual((settle["entry"], settle["contract-ok"]), ("settle", False))
                self.assertEqual(settle["cost-micro"], r["cost-micro"])
        # zeros (OpenRouter's normal reply) and an absent details block are not violations
        for details in ({"cached_tokens": 0, "cache_write_tokens": 0}, {}):
            r = self.chat(Recorder(payload=claude_payload(details=details, cache_discount=0)))
            self.assertTrue(r["contract-ok"], r["contract-violation"])
        # a reported cost above the worst case is kept: a violation never lowers the settlement
        r = self.chat(Recorder(payload=claude_payload(cost=1.5, details={"cached_tokens": 9})))
        self.assertEqual(r["cost-micro"], 1500000)
        self.assertGreater(r["cost-micro"], r["worst-case-micro"])

    def test_c4_reasoning_budget_stays_inside_max_tokens_and_settlement_never_undercounts(self):
        # the worst case covers max_tokens whatever the reasoning budget inside it
        body = self.body(reasoning={"max_tokens": 2000})
        r = self.chat(Recorder(payload=claude_payload()), body)
        self.assertEqual(r["worst-case-micro"], self.worst(body))
        self.assertTrue(r["ok"])
        # usage.cost lower than tokens x price: tokens x price wins (reasoning is billed inside completion tokens)
        r = self.chat(Recorder(payload=claude_payload(cost=0.001)))
        self.assertEqual((r["cost-micro"], r["cost-source"]), (700 * 3 + 900 * 15, "tokens x bound price (usage.cost was lower)"))
        # no usage.cost: the Claude host does not settle on tokens alone
        r = self.chat(Recorder(payload=claude_payload(cost=None)))
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])
        self.assertIn("usage.cost missing", r["cost-source"])
        # reasoning tokens above completion tokens contradict the documented accounting: violation, never less than
        # (completion + reasoning) x price and never less than the worst case
        r = self.chat(Recorder(payload=claude_payload(ct=100, rt=400, cost=0.0001)))
        self.assertFalse(r["contract-ok"])
        self.assertIn("reasoning", r["contract-violation"])
        self.assertEqual(r["cost-micro"], max(r["worst-case-micro"], 700 * 3 + 500 * 15))
        # completion tokens above the max_tokens we sent: the bound was not honoured; (completion + reasoning) x
        # price above the worst case is what the ledger keeps
        r = self.chat(Recorder(payload=claude_payload(ct=6000, rt=3000, cost=0.0001)))
        self.assertFalse(r["contract-ok"])
        self.assertIn("max_tokens", r["contract-violation"])
        self.assertEqual(r["cost-micro"], 700 * 3 + (6000 + 3000) * 15)
        self.assertGreater(r["cost-micro"], r["worst-case-micro"])
        r = self.chat(Recorder(payload=claude_payload(ct=3000, rt=4001, cost=0.0001)))
        self.assertFalse(r["contract-ok"])
        self.assertGreaterEqual(r["cost-micro"], 700 * 3 + 7001 * 15)
        # prompt tokens above the upper bound the reservation assumed: the bound's premise broke
        est = self.CL.prompt_tokens_estimate(self.body())
        r = self.chat(Recorder(payload=claude_payload(pt=est + 1, cost=0.0001)))
        self.assertFalse(r["contract-ok"])
        self.assertIn("prompt upper bound", r["contract-violation"])
        self.assertGreaterEqual(r["cost-micro"], r["worst-case-micro"])
        r = self.chat(Recorder(payload=claude_payload(pt=est)))
        self.assertTrue(r["contract-ok"], r["contract-violation"])
        # invalid reasoning count: settled at the worst case, not a success
        r = self.chat(Recorder(payload=claude_payload(rt=-1)))
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])
        self.assertFalse(r["ok"])

    def test_c4b_reasoning_shapes_that_could_exceed_max_tokens_are_refused_before_sending(self):
        cases = [
            (self.body(reasoning={"max_tokens": 4000}), "reasoning.max_tokens must be below max_tokens"),
            (self.body(reasoning={"max_tokens": 9000}), "reasoning.max_tokens must be below max_tokens"),
            (self.body(reasoning={"max_tokens": 500}), "at least 1024"),
            (self.body(reasoning={"max_tokens": True}), "reasoning.max_tokens must be an integer"),
            (self.body(max_tokens=1024, reasoning={"effort": "low"}), "max_tokens above 1024"),
            (self.body(reasoning={"effort": "turbo"}), "reasoning.effort"),
            (self.body(reasoning={"effort": "low", "max_tokens": 2000}), "not both"),
            (self.body(reasoning={"enabled": True}), "budget"),
            (self.body(reasoning={"effort": "low", "budget_tokens": 9}), "unsupported reasoning keys"),
            (self.body(reasoning="high"), "reasoning must be an object"),
            (self.body(reasoning={"effort": "low"}, temperature=0), "temperature"),
        ]
        for body, want in cases:
            with self.subTest(want=want, reasoning=body.get("reasoning")):
                self.assert_not_sent(Recorder(payload=claude_payload()), body, want)
        for ok in ({"effort": "low"}, {"effort": "max"}, {"enabled": False}, {"max_tokens": 1024, "exclude": True}):
            with self.subTest(ok=ok):
                body = self.body(max_tokens=1025, reasoning=ok)
                self.assertIsNone(self.CL.request_problem(body))

    def test_c5_requests_the_cold_cache_rule_forbids_are_refused_before_any_reservation(self):
        msgs = [{"role": "user", "content": "hi"}]
        cases = [
            (self.body(cache_control={"type": "ephemeral"}), "unsupported request fields: cache_control"),
            (self.body(messages=[{"role": "user", "content": [{"type": "text", "text": "hi",
                                                               "cache_control": {"type": "ephemeral"}}]}]),
             "plain-text"),
            (self.body(messages=[{"role": "user", "content": "hi", "cache_control": {"type": "ephemeral"}}]),
             "exactly role and content"),
            (self.body(messages=[{"role": "system", "content": "s"}] + msgs), "no system message"),
            (self.body(system="s"), "unsupported request fields: system"),
            (self.body(tools=[]), "unsupported request fields: tools"),
            (self.body(provider={"only": ["amazon-bedrock"]}), "unsupported request fields: provider"),
            (self.body(usage={"include": False}), "unsupported request fields: usage"),
            (self.body(model="x-ai/grok-4.20"), "not an Anthropic model id"),
            (self.body(model=MODEL + ":batch"), "not an Anthropic model id"),
            (self.body(model="anthropic/../x"), "not an Anthropic model id"),
            (self.body(max_tokens=0), "max_tokens must be a positive integer"),
        ]
        for body, want in cases:
            with self.subTest(want=want):
                self.assert_not_sent(Recorder(payload=claude_payload()), body, want)

    def test_c5b_the_shared_stop_at_refuses_before_sending(self):
        x = self.CL.reserve(self.ledger, 4499000, 4.5, {})
        self.CL.settle(self.ledger, x, 4499000, {})
        rec = Recorder(payload=claude_payload())
        self.CL.OPENER_FACTORY = rec.factory
        for stop in (4.5, 50.0):
            with self.subTest(stop=stop):
                with self.assertRaises(self.CL.BudgetError) as cm:
                    self.CL.chat(self.body(), CPRICE, ledger=self.ledger, request_log=self.log, kind="t", label="t",
                                 stop_at=stop)
                self.assertIn("stop-at $4.50", str(cm.exception))
        self.assertEqual(rec.calls, [])
        os.environ.pop("OPENROUTER_API_KEY")
        with self.assertRaises(self.CL.BudgetError):
            self.chat(rec)
        self.assertEqual(rec.calls, [])


def catalogue(model=MODEL, endpoints=None, listed=("0.000003", "0.000015"), extra=None):
    pricing = {"prompt": listed[0], "completion": listed[1], "input_cache_read": "0.0000003",
               "input_cache_write": "0.00000375", "input_cache_write_1h": "0.000006"}
    pricing.update(extra or {})
    eps = endpoints if endpoints is not None else [
        {"tag": "anthropic", "provider_name": "Anthropic", "pricing": dict(pricing)},
        {"tag": "amazon-bedrock", "provider_name": "Amazon Bedrock",
         "pricing": {"prompt": "0.0001", "completion": "0.001"}},
        {"tag": "google-vertex/global", "provider_name": "Google", "pricing": {"prompt": "0.0001", "completion": "0.001"}}]

    def get(path, auth, timeout=30):
        assert auth is False, "live prices must be fetched without the key"
        if path == "/models":
            return {"data": [{"id": model, "pricing": pricing}]}
        assert path == f"/models/{model}/endpoints", path
        return {"data": {"endpoints": eps}}
    return get


class ClaudePrices(T.Base):
    def setUp(self):
        super().setUp()
        self.CL = load_claude("claude_openrouter_prices_t")

    def test_c6_the_bound_is_anthropics_own_endpoints_including_cache_writes_and_overrides(self):
        self.CL._get_json = catalogue()
        p = self.CL.live_prices([MODEL])[MODEL]
        # input bound: the dearest way an input token can be billed there (the 1 h cache write, 2x input)
        self.assertEqual((p["input-per-mtok"], p["output-per-mtok"]), (6.0, 15.0))
        self.assertEqual((p["listed-input-per-mtok"], p["listed-output-per-mtok"]), (3.0, 15.0))
        self.assertEqual(p["anthropic-endpoints"], ["anthropic"])
        # long-context overrides raise the bound
        over = [{"min_prompt_tokens": 100000, "prompt": "0.000005", "completion": "0.000025",
                 "input_cache_write_1h": "0.00001"}]
        self.CL._get_json = catalogue(extra={"overrides": over})
        p = self.CL.live_prices([MODEL])[MODEL]
        self.assertEqual((p["input-per-mtok"], p["output-per-mtok"]), (10.0, 25.0))
        # a variant of the Anthropic slug counts; other providers never do
        self.CL._get_json = catalogue(endpoints=[{"tag": "amazon-bedrock", "pricing": {"prompt": "0.000001", "completion": "0.000001"}}])
        with self.assertRaises(ValueError):
            self.CL.live_prices([MODEL])
        with self.assertRaises(ValueError):
            self.CL.live_prices(["x-ai/grok-4.20"])

    def test_c6b_live_price_above_the_snapshot_or_unreadable_refuses(self):
        self.CL._get_json = catalogue()
        self.assertIsNone(self.CL.live_price_problem(MODEL, {"input-per-mtok": 6.0, "output-per-mtok": 15.0}))
        prob = self.CL.live_price_problem(MODEL, {"input-per-mtok": 3.0, "output-per-mtok": 15.0})
        self.assertIn("live input-per-mtok 6.0 exceeds the policy snapshot 3.0", prob)
        self.CL._get_json = catalogue(listed=("free", "0.000015"))
        self.assertIn("price freshness cannot be established", self.CL.live_price_problem(MODEL, CPRICE))

        def boom(*a, **k):
            raise OSError("offline")
        self.CL._get_json = boom
        self.assertIn("live price fetch failed", self.CL.live_price_problem(MODEL, CPRICE))


CLAUDE_PROFILE = {"id": "claude-sonnet-FAKE", "provider": "anthropic", "model": "anthropic/claude-sonnet-fake",
                  "qualified-for": ["general-coding", "read-only"], "qualified-at": "2026-12-01", "expires": "2026-12-31",
                  "evidence": {"FAKE": "invented fingerprint for tests; no real qualification run"},
                  "tools": ["bash", "edit"], "vision": False, "headroom-tested": 100000,
                  "request-params": {"reasoning": {"max_tokens": 1024}}}


class CrossProviderRouting(T.Base):
    def setUp(self):
        super().setUp()
        self.ledger, self.spend, self.log = self.dir / "used.txt", self.dir / "spend.jsonl", self.dir / "req.jsonl"
        self.br = T.load("grok_brief_route_c7", "brief_route.py")

    def policy(self, claude_price=(1.0, 4.0), destinations=("openrouter (transport)", "xai (provider)", "anthropic (provider)")):
        p = self.real_policy()
        p["profiles"].append(json.loads(json.dumps(CLAUDE_PROFILE)))
        T.live_profile_dates(p, self._today)
        p["prices"][CLAUDE_PROFILE["model"]] = {"input-per-mtok": claude_price[0], "output-per-mtok": claude_price[1]}
        p["profiles"][0]["request-params"] = {"temperature": 0}
        p["authorization"]["destinations"] = list(destinations)
        return p

    def decided(self, brief, policy, tag):
        bp, pp = self.write(f"brief-{tag}.json", brief), self.write(f"policy-{tag}.json", policy)
        dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        return bp, pp, self.write(f"decision-{tag}.json", dec), dec

    def test_c7_the_cheaper_eligible_profile_wins_across_providers(self):
        b = self.brief()
        cheap = self.br.decide(b, self.policy(claude_price=(1.0, 4.0)))
        self.assertEqual((cheap["route"], cheap["profile"], cheap["profile-provider"]),
                         ("delegate", "claude-sonnet-FAKE", "anthropic"))
        self.assertTrue(cheap["candidates"]["mock-grok-FAKE"]["eligible"])
        self.assertLess(cheap["candidates"]["claude-sonnet-FAKE"]["bound"], cheap["candidates"]["mock-grok-FAKE"]["bound"])
        dear = self.br.decide(b, self.policy(claude_price=(3.0, 15.0)))
        self.assertEqual((dear["profile"], dear["profile-provider"]), ("mock-grok-FAKE", "xai"))
        self.assertTrue(dear["candidates"]["claude-sonnet-FAKE"]["eligible"])
        # without the anthropic destination the Claude profile fails Gate 1 and the Grok profile is chosen
        unauth = self.br.decide(b, self.policy(destinations=("openrouter (transport)", "xai (provider)")))
        self.assertEqual(unauth["profile"], "mock-grok-FAKE")
        self.assertEqual(unauth["candidates"]["claude-sonnet-FAKE"]["first-failing-gate"], 1)
        self.assertIn("destination 'anthropic' not covered", unauth["candidates"]["claude-sonnet-FAKE"]["reason"])

    def dispatch_in_process(self, claude_price, grok_payload, claude_payload_, tag):
        D = T.load(f"grok_dispatch_c7_{tag}", "dispatch.py")
        OR, CL = D.transport_for("xai"), D.transport_for("anthropic")
        self.assertIsNot(OR, CL)
        grec, crec = Recorder(payload=grok_payload), Recorder(payload=claude_payload_)
        OR.OPENER_FACTORY, CL.OPENER_FACTORY = grec.factory, crec.factory
        bp, pp, dp, dec = self.decided(self.brief(), self.policy(claude_price=claude_price), tag)
        snapshot = json.loads(pp.read_text())["prices"]
        OR.live_prices = CL.live_prices = lambda ids: snapshot
        args = SimpleNamespace(real_openrouter=True, base_url=REAL_BASE, spend_ledger=self.spend, request_log=self.log,
                               policy=pp, brief=bp, decision=dp, ledger=self.ledger, state_dir=self.dir / f"state-{tag}")
        brief, given, why = D.verify(args)
        self.assertIsNone(why)
        body, price, why = D.real_plan(args, brief, given)
        self.assertIsNone(why)
        self.assertTrue(D._reserve(self.ledger, given["decision-sha256"]))
        auth = D.issue(args, given, body, price)
        rc = D.send_child(["--send-child", str(auth)])
        out = json.loads((auth.parent / "response.json").read_text())
        self.assertNotIn(DUMMY, self.log.read_text() + self.spend.read_text() + json.dumps(out))
        return dec, body, rc, out, grec, crec

    def test_c7b_a_claude_decision_goes_to_the_claude_transport_only(self):
        dec, body, rc, out, grec, crec = self.dispatch_in_process(
            (1.0, 4.0), T.ok_payload(model="mock-grok-FAKE"), claude_payload(model=CLAUDE_PROFILE["model"]), "claude")
        self.assertEqual(dec["profile"], "claude-sonnet-FAKE")
        self.assertEqual((rc, len(grec.calls), len(crec.calls)), (0, 0, 1))
        sent = json.loads(crec.calls[0].data)
        self.assertEqual(sent["provider"], {"only": ["anthropic"], "allow_fallbacks": False})
        self.assertEqual(sent["reasoning"], {"max_tokens": 1024})
        self.assertLess(sent["reasoning"]["max_tokens"], sent["max_tokens"])
        self.assertNotIn(b"cache_control", crec.calls[0].data)
        # the dispatcher's instructions travel in the one user message: no system prompt on a Claude call
        self.assertEqual([m["role"] for m in sent["messages"]], ["user"])
        self.assertIn("=== FILE: <relative path> ===", sent["messages"][0]["content"])
        self.assertIn("Source file fixtures/transactions.csv", sent["messages"][0]["content"])
        self.assertEqual(body, {k: v for k, v in sent.items() if k not in ("provider", "usage")})
        self.assertEqual((out["contract-ok"], out["identity-ok"], out["cost-micro"]), (True, True, 20000))
        est = load_claude("claude_c7b").prompt_tokens_estimate(body)
        self.assertLessEqual(load_claude("claude_c7b2").worst_case_micro(est, body["max_tokens"], {"input-per-mtok": 1.0, "output-per-mtok": 4.0}),
                             round(dec["all-in-bound-usd"] * 1e6))

    def test_c7c_a_grok_decision_still_goes_to_xai_with_its_system_message(self):
        dec, body, rc, out, grec, crec = self.dispatch_in_process(
            (3.0, 15.0), T.ok_payload(model="mock-grok-FAKE"), claude_payload(), "grok")
        self.assertEqual(dec["profile"], "mock-grok-FAKE")
        self.assertEqual((rc, len(grec.calls), len(crec.calls)), (0, 1, 0))
        sent = json.loads(grec.calls[0].data)
        self.assertEqual(sent["provider"], {"only": ["xai"], "allow_fallbacks": False})
        self.assertEqual([m["role"] for m in sent["messages"]], ["system", "user"])

    def test_c7d_one_spend_ledger_across_both_providers_and_a_cache_hit_is_not_a_success(self):
        self.dispatch_in_process((3.0, 15.0), T.ok_payload(model="mock-grok-FAKE"), claude_payload(), "grok")
        _, _, rc, out, _, crec = self.dispatch_in_process(
            (1.0, 4.0), T.ok_payload(model="mock-grok-FAKE"),
            claude_payload(model=CLAUDE_PROFILE["model"], details={"cached_tokens": 800}), "claude")
        self.assertEqual((rc, len(crec.calls), out["contract-ok"]), (5, 1, False))
        entries = load_claude("claude_c7d").read_ledger(self.spend)
        self.assertEqual([(e["entry"], e.get("provider-requested")) for e in entries],
                         [("reserve", None), ("settle", None), ("reserve", "anthropic"), ("settle", "anthropic")])
        self.assertEqual(entries[-1]["cost-micro"], out["worst-case-micro"])


class ClaudeRealDispatchRefusals(T.Base):
    DISPATCH = GROK / "dispatch.py"

    def setUp(self):
        super().setUp()
        self.br = T.load("grok_brief_route_c8", "brief_route.py")
        self.ledger, self.spend, self.log = self.dir / "used.txt", self.dir / "spend.jsonl", self.dir / "req.jsonl"

    def run_dispatch(self, policy):
        bp, pp = self.write("brief.json", self.brief()), self.write("policy.json", policy)
        dp = self.write("decision.json", self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text())))
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        env["OPENROUTER_API_KEY"] = DUMMY
        cmd = [sys.executable, str(self.DISPATCH), "--brief", str(bp), "--policy", str(pp), "--decision", str(dp),
               "--base-url", REAL_BASE, "--ledger", str(self.ledger), "--state-dir", str(self.dir / "state"),
               "--real-openrouter", "--spend-ledger", str(self.spend), "--request-log", str(self.log)]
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
        self.assertNotIn(DUMMY, p.stdout + p.stderr)

    def claude_only(self, **profile_over):
        p = self.real_policy()
        p["profiles"] = [dict(json.loads(json.dumps(CLAUDE_PROFILE)), **profile_over)]
        T.live_profile_dates(p, self._today)
        p["prices"] = {"fetched-at": p["prices"]["fetched-at"], p["profiles"][0]["model"]: dict(CPRICE)}
        p["authorization"]["destinations"] = ["openrouter (transport)", f"{p['profiles'][0]['provider']} (provider)"]
        return p

    def test_c8_a_provider_without_an_openrouter_transport_is_refused(self):
        self.assert_refused(self.run_dispatch(self.claude_only(provider="openai", model="openai/gpt-x")),
                            "real mode has no OpenRouter transport for provider 'openai'")

    def test_c8b_openrouter_and_the_decided_provider_must_both_be_destinations(self):
        p = self.claude_only()
        p["authorization"]["destinations"] = ["anthropic (provider)"]
        self.assert_refused(self.run_dispatch(p), "real mode needs authorization destinations openrouter and anthropic; "
                                                  "missing: openrouter")

    def test_c8c_a_claude_request_the_transport_cannot_send_is_refused_before_anything_is_reserved(self):
        p = self.claude_only(**{"request-params": {"reasoning": {"effort": "low"}, "temperature": 0}})
        self.assert_refused(self.run_dispatch(p), "temperature")
        p = self.claude_only(**{"request-params": {"reasoning": {"max_tokens": 10 ** 9}}})
        self.assert_refused(self.run_dispatch(p), "reasoning.max_tokens must be below max_tokens")


if __name__ == "__main__":
    unittest.main(verbosity=2)
