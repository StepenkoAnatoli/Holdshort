#!/usr/bin/env python3
"""Smoke test for hosts/generic/route.py, and for the Cursor and Grok host skeletons' routes."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import importlib.util
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUTE = ROOT / "hosts" / "generic" / "route.py"
GROK_ROUTE = ROOT / "hosts" / "grok" / "route.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module



LINUX = sys.platform.startswith("linux")


def _proc_alive(pid: int) -> bool:
    if LINUX:
        try:
            st = Path(f"/proc/{pid}/stat").read_text()
            return st[st.rindex(")") + 2] != "Z"
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class GenericHostSmoke(unittest.TestCase):
    def test_templates_and_qualification_helper_import_without_running(self):
        paths = ("hosts/generic/route.py", "hosts/generic/full_loop.py",
                 "hosts/generic/production_adapter.py", "hosts/cursor/route.py",
                 "hosts/grok/route.py", "tools/qualify_billing.py")
        for path in paths:
            with self.subTest(path=path):
                spec = importlib.util.spec_from_file_location("host_template", ROOT / path)
                spec.loader.exec_module(importlib.util.module_from_spec(spec))

    def test_dry_run_examples_complete(self):
        for name in ("full_loop.py", "production_adapter.py"):
            with self.subTest(name=name):
                proc = subprocess.run([sys.executable, str(ROOT / "hosts" / "generic" / name)],
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("DONE (dry-run)", proc.stdout)

    def test_template_reuses_the_pilots_ledger_between_dispatches(self):
        spec = importlib.util.spec_from_file_location(
            "host_template", ROOT / "hosts/generic/production_adapter.py")
        template = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(template)
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.jsonl"
            results = [template.dispatch("cloud-C", "same-task", "probe",
                                         shadow=True, ledger=ledger) for _ in range(3)]
            self.assertEqual([rc for rc, result in results], [0, 0, 1])
            self.assertEqual(results[-1][1]["decision"], "blocked-repair-cap")

    def test_route_runs(self):
        proc = subprocess.run([sys.executable, str(ROUTE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Generic host adapter skeleton", proc.stdout)

    def test_grok_route_runs(self):
        proc = subprocess.run([sys.executable, str(GROK_ROUTE)], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Grok / xAI host adapter skeleton", proc.stdout)
        self.assertIn("skill(s) validated", proc.stdout)  # it runs the policy check, as the generic one does
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("No dispatch.", proc.stdout)
        self.assertIn("openrouter-x-ai-grok-4.20", proc.stdout)
        self.assertIn("openrouter-x-ai-grok-4.7", proc.stdout)
        self.assertNotIn("xAI API or Grok agent", proc.stdout)
        self.assertIn("dispatch.py --real-openrouter", proc.stdout)
        self.assertIn("not eligible", proc.stdout)
        self.assertIn("this file is a template only", proc.stdout)
        self.assertIn("host isolation floor: worktree+branch", proc.stdout)
        self.assertIn("Isolation:         none", proc.stdout)
        self.assertIn("HumanGate:         none", proc.stdout)
        self.assertIn("No dispatch. openrouter-x-ai-grok-4.20 and openrouter-x-ai-grok-4.7 are not eligible.", proc.stdout)
        self.assertIn(
            "FirstFailingGate:  Gate 1 (permissions/privacy): no authorization in host policy",
            proc.stdout,
        )
        self.assertNotIn("host_watchdog:", proc.stdout)
        self.assertNotIn("Supervise demo", proc.stdout)

    def test_grok_host_policy_is_json_naming_its_host(self):
        policy = json.loads((ROOT / "hosts" / "grok" / "host-policy.json").read_text(encoding="utf-8"))
        self.assertEqual(policy["host"], "grok")

    def test_grok_template_matches_the_openrouter_route(self):
        # The template keeps blocking at Gate 1, names the OpenRouter slugs the real
        # runs used, and carries the isolation key brief_route.py actually reads.
        policy = self._template_policy()
        self.assertEqual([p["model"] for p in policy["profiles"]], ["x-ai/grok-4.20", "x-ai/grok-4.7"])
        self.assertEqual({p["route-via"] for p in policy["profiles"]}, {"openrouter"})
        self.assertNotIn("human_gate", policy)
        br = _load(ROOT / "hosts" / "grok" / "brief_route.py", "grok_brief_route_tpl")
        self.assertEqual(br.host_capability(policy), "worktree+branch")
        readme = (ROOT / "hosts" / "grok" / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("copy and adapt from", readme)
        self.assertNotIn("xAI API / Grok agent", readme)
        self.assertNotIn("`grok-3`", readme)

    def test_grok_template_docs_name_every_real_path_and_gate2_key(self):
        # break test of 6d27ac2 (PR #191). H1: calibrate66.py also sends paid OpenRouter calls without
        # dispatch.py, so "real calls go only through dispatch.py" was false. H2: brief_route Gate 2 also
        # needs headroom-tested (and tools / vision when the brief asks), which the "usable profile" list left out.
        policy = self._template_policy()
        readme = (ROOT / "hosts" / "grok" / "README.md").read_text(encoding="utf-8")
        route_src = GROK_ROUTE.read_text(encoding="utf-8")
        for text in (policy["description"], readme, route_src):
            self.assertIn("calibrate66.py", text)
        self.assertNotIn("real calls go only through `dispatch.py", readme)
        self.assertNotIn("real calls go only through dispatch.py", route_src)
        for key in ("headroom-tested", "tools", "vision"):
            for p in policy["profiles"]:
                self.assertIn(key, p["notes"])
            self.assertIn(f"`{key}`", readme)
        # GPT review of 6d27ac2: human_gate must not read as a supported policy input
        self.assertIn("`human_gate` is not a policy input", readme)
        # Gate 2 really needs headroom-tested: dropping it from the FAKE full policy blocks there
        br = _load(ROOT / "hosts" / "grok" / "brief_route.py", "grok_brief_route_h2")
        full = json.loads((ROOT / "tests" / "fixtures" / "grok-FAKE" / "policy-FAKE-full.json").read_text(encoding="utf-8"))
        brief = br.load_brief(ROOT / "tests" / "fixtures" / "grok-FAKE" / "brief-general.json")
        self.assertNotEqual(br.decide(brief, full)["route"], "blocked")
        for p in full["profiles"]:
            p.pop("headroom-tested", None)
        decision = br.decide(brief, full)
        self.assertEqual(decision["route"], "blocked")
        self.assertEqual(decision["first-failing-gate"]["gate"], 2)
        self.assertIn("context headroom untested", decision["first-failing-gate"]["reason"])
        # GPT review of 6772bbc: calibration is a real path without Gate 1, and the README says so
        self.assertIn("Calibration has no brief and no Gate 1", readme)


    def test_grok_docs_match_what_the_code_reads_and_sends(self):
        # break test of 6903460 (PR #191), hypotheses from a fresh reviewer
        raw = (ROOT / "hosts" / "grok" / "README.md").read_text(encoding="utf-8")
        readme = " ".join(raw.split())  # phrases may wrap across lines
        policy = self._template_policy()
        # H3: openrouter.py only requests provider.only=xai; a reply from another provider is detected, not prevented
        self.assertNotIn("routed to xAI's own endpoints)", readme)
        self.assertIn("requested from xAI's own endpoints only", readme)
        # GPT review of 8b0b1a7: openrouter.settlement() books an identity-mismatched reply at the reserved
        # worst case even when the reply reports a higher cost, so the README must not promise a worst-case bound
        self.assertNotIn("recorded and settled at the worst case", readme)
        self.assertIn("even when the reply reports a higher cost", readme)
        # GPT review of fc9ba10: the Status section's Settlement bullet must say the same
        self.assertNotIn("is not exactly the requested one, settles at the worst case", readme)
        self.assertIn("books the reservation's worst-case amount, even when `usage.cost` reports a higher amount", readme)
        # GPT review of e5cdc19: list only the cases settlement() really books at the worst case. An invalid
        # completion_tokens_details.reasoning_tokens is ignored (the completion count is used), not fail-closed.
        self.assertNotIn("Missing, invalid or contradictory usage", readme)
        self.assertIn("An invalid `completion_tokens_details.reasoning_tokens` is ignored", readme)
        orm = _load(ROOT / "hosts" / "grok" / "openrouter.py", "grok_openrouter_settle")
        price = {"input-per-mtok": 3, "output-per-mtok": 15}
        worst = 10**9
        def booked(usage, identity_ok=True):
            return orm.settlement(200, {"usage": usage}, price, worst, 100, identity_ok)[0]
        # GPT nit on f78b8ae: the exact token-derived cost, not just "not worst": 100 x $3 + 200 x $15 per Mtok
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200,
                                 "completion_tokens_details": {"reasoning_tokens": -50}}), 3300)
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200,
                                 "completion_tokens_details": "x"}), 3300)
        # break test of f78b8ae (H1): reasoning_tokens above completion_tokens are added in full, not the excess
        self.assertEqual(booked({"prompt_tokens": 0, "completion_tokens": 100,
                                 "completion_tokens_details": {"reasoning_tokens": 150}}), 250 * 15)
        self.assertIn("a `reasoning_tokens` larger than `completion_tokens` is added to it in full", readme)
        self.assertNotIn("with reasoning tokens beyond `completion_tokens` added", readme)
        # "the larger of usage.cost and tokens x price"
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200, "cost": 1.0}), 1_000_000)
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200, "cost": 0}), 3300)
        # H3: any status other than 200, and a body that is not a JSON object, book the worst case
        ok_usage = {"usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        self.assertNotEqual(orm.settlement(200, ok_usage, price, worst, 100, True)[0], worst)  # control
        for status in (201, 500, "200", None):  # None is chat()'s transport-error status (break test of 556b8c6, H3)
            self.assertEqual(orm.settlement(status, ok_usage, price, worst, 100, True)[0], worst, status)
        self.assertEqual(orm.settlement(200, [1], price, worst, 100, True)[0], worst)
        self.assertIn("any status other than 200", readme)
        self.assertIn("a reply that is not a JSON object", readme)
        # break test of 556b8c6 (H1): json.loads of a deeply nested body raises RecursionError, which chat()
        # does not catch, so that reply is never settled; the README must say so rather than claim "books"
        with self.assertRaises(RecursionError):
            json.loads("[" * 200000)
        self.assertIn("leaves the reservation unsettled", readme)
        for usage in ({}, {"prompt_tokens": 100}, {"prompt_tokens": -1, "completion_tokens": 1},
                      {"prompt_tokens": 1, "completion_tokens": 1, "cost": "x"}):
            self.assertEqual(booked(usage), worst, usage)
        self.assertEqual(orm.settlement(200, {"usage": None}, price, worst, 100, True)[0], worst)
        self.assertEqual(booked({"prompt_tokens": 1, "completion_tokens": 1, "cost": 5000.0}, identity_ok=False), worst)
        # H2: calibration also sends the key to OpenRouter's GET /key, and reads prices without it.
        # GPT review of 1237f9e: that check is skipped with --allow-no-provider-limit; name the real paths.
        self.assertIn("By default it also uses authenticated `GET /key`", readme)
        self.assertIn("`--allow-no-provider-limit` skips that check", readme)
        self.assertIn("`GET /models/{id}/endpoints`", readme)
        # H4: real mode also needs "FAKE": false, which the shape list must name
        self.assertIn('`"FAKE": false` for real mode', readme)
        # H5: route-via is a label only
        self.assertIn("`route-via` is a label", readme)
        self.assertIn("route-via is a label", policy["notes"])
        # the code facts the docs state, checked in the code rather than only as text. Every module under
        # hosts/grok is parsed and each READ of these keys is collected: x.get/pop/setdefault("k"), x["k"]
        # (load) and "k" in x, with any quoting. Dict-literal keys are writes (route.py prints human_gate
        # "none"; the generator writes all three) and are not reads. Not covered: a key built at run time,
        # getattr, dict.get(p, "k"), operator.itemgetter, match mapping patterns, iteration over the
        # policy, readers outside hosts/grok, and whole-policy hashing (the decision hash; tested below).
        import ast
        keys = ("human_gate", "route-via", "isolation_lower_bound")
        grok = ROOT / "hosts" / "grok"
        reads = {k: set() for k in keys}
        for f in sorted(grok.rglob("*.py")):
            rel = f.relative_to(grok).as_posix()
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"), str(f))):
                hit = None
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in ("get", "pop", "setdefault")
                        and node.args and isinstance(node.args[0], ast.Constant)):
                    hit = node.args[0].value
                elif (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                        and isinstance(node.slice, ast.Constant)):
                    hit = node.slice.value
                elif (isinstance(node, ast.Compare) and isinstance(node.left, ast.Constant)
                        and isinstance(node.ops[0], (ast.In, ast.NotIn))):  # "k" in x, not "k" == a in b
                    hit = node.left.value
                if hit in reads:
                    reads[hit].add(rel)
        self.assertEqual(reads, {"human_gate": set(), "route-via": set(), "isolation_lower_bound": {"route.py"}})


    def test_grok_unread_policy_keys_still_bind_the_decision(self):
        # break test of bf83038 (H2): route-via and human_gate are read by no code, but the decision hash
        # covers the whole policy, so editing either leaves the route alone and invalidates an issued decision
        br = _load(ROOT / "hosts" / "grok" / "brief_route.py", "grok_brief_route_bind")
        full = json.loads((ROOT / "tests" / "fixtures" / "grok-FAKE" / "policy-FAKE-full.json").read_text(encoding="utf-8"))
        brief = br.load_brief(ROOT / "tests" / "fixtures" / "grok-FAKE" / "brief-general.json")
        base = br.decide(brief, full)
        self.assertEqual(base["route"], "delegate")
        edited = json.loads(json.dumps(full))
        edited["human_gate"] = "review-before-merge"
        for p in edited["profiles"]:
            p["route-via"] = "elsewhere"
        after = br.decide(brief, edited)
        self.assertEqual((after["route"], after["profile"], after["human-gate"]),
                         (base["route"], base["profile"], base["human-gate"]))
        self.assertNotEqual(after["decision-sha256"], base["decision-sha256"])
        readme = " ".join((ROOT / "hosts" / "grok" / "README.md").read_text(encoding="utf-8").split())
        self.assertIn("covered by the decision hash", readme)
        self.assertNotIn("it has no effect", readme)
        self.assertIn("decision hash", self._template_policy()["notes"])
        # break test of 179eb20 (H1): the hash covers the policy's parsed values, not its bytes:
        # the same policy reformatted and with its keys reordered gives the same decision hash
        reformatted = json.loads(json.dumps(dict(reversed(list(full.items()))), indent=7))
        self.assertEqual(br.binding_hash(brief, reformatted, base), base["decision-sha256"])
        self.assertNotIn("every byte", readme)
        self.assertNotIn("every policy byte", self._template_policy()["notes"])
        self.assertIn("every value of the policy as parsed", readme)
        self.assertIn("the sending child (mock and real) refuses a policy file whose sha256 differs", readme)

    def test_grok_price_fetches_never_carry_the_key(self):
        # break test of bf83038 (H3): the README says prices come from GET /models and
        # GET /models/{id}/endpoints without the key; check the calls openrouter.live_prices makes
        orm = _load(ROOT / "hosts" / "grok" / "openrouter.py", "grok_openrouter_prices")
        calls = []
        ep = {"tag": "xai", "pricing": {"prompt": "0.000002", "completion": "0.00001"}}

        def fake_get_json(path, auth):
            calls.append((path, auth))
            if path == "/models":
                return {"data": [{"id": "x-ai/m", "pricing": {"prompt": "0.000002", "completion": "0.00001"}}]}
            return {"data": {"endpoints": [ep]}}
        from unittest import mock
        real_get_json = orm._get_json
        with mock.patch.object(orm, "_get_json", fake_get_json):
            orm.live_prices(["x-ai/m"])
        self.assertEqual(calls, [("/models", False), ("/models/x-ai/m/endpoints", False)])
        # break test of 179eb20 (H4): and _get_json itself sends no Authorization header when auth=False.
        # A dummy key is set so that a _get_json which ignored auth would add it; the real key is never read.
        sent = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return b"{}"

        class _Opener:
            def open(self, req, timeout):
                sent.append((req.full_url, dict(req.header_items())))
                return _Resp()
        with mock.patch.object(orm, "OPENER_FACTORY", _Opener), \
                mock.patch.dict(os.environ, {orm.KEY_ENV: "dummy-not-a-key"}):
            real_get_json("/models", auth=False)
            real_get_json("/key", auth=True)
        self.assertEqual([url for url, _ in sent], [orm.OPENROUTER_BASE + "/models", orm.OPENROUTER_BASE + "/key"])
        self.assertNotIn("Authorization", sent[0][1])
        self.assertEqual(sent[1][1].get("Authorization"), "Bearer dummy-not-a-key")
        readme = " ".join((ROOT / "hosts" / "grok" / "README.md").read_text(encoding="utf-8").split())
        # H5 of bf83038 / H2 of 179eb20: for each model, the headroom probe is the first prompt
        self.assertIn("for each model, the headroom probe first", readme)

    def test_grok_supervise_demo_runs_a_local_command_without_dispatching(self):
        proc = subprocess.run(
            [sys.executable, str(GROK_ROUTE), "--supervise-demo"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Supervise demo (local host_watchdog only; not a model dispatch)", proc.stdout)
        self.assertIn("host_watchdog:", proc.stdout)
        self.assertIn("grok-supervise-demo", proc.stdout)
        self.assertIn("supervise rc=0", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("No dispatch.", proc.stdout)
        self.assertNotIn("dispatched", proc.stdout.lower())

    def test_grok_route_missing_policy_is_blocked_and_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "no-such-policy.json"
            proc = subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(missing)],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("host policy missing", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("Execution blocker:", proc.stdout)
        self.assertIn("No dispatch.", proc.stdout)

    def test_grok_route_invalid_policy_is_blocked_and_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            bogus = Path(td) / "bad.json"
            bogus.write_text("not json", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(bogus)],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("not valid JSON", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("No dispatch.", proc.stdout)

    def test_grok_assessment_never_marks_a_profile_eligible(self):
        grok = _load(GROK_ROUTE, "grok_route")
        template = json.loads((ROOT / "hosts" / "grok" / "host-policy.json").read_text(encoding="utf-8"))
        self.assertEqual(
            grok.missing_host_inputs(template),
            ["authorization", "prices", "remaining allowances", "capability fingerprints"],
        )
        for candidate in grok.assess_policy(template)["candidates"]:
            self.assertFalse(candidate["eligible"])
        filled = {
            "host": "grok",
            "authorization": {"destinations": ["example"]},
            "prices": {"grok-4": {"note": "not a real price list"}},
            "usage-windows": {"remaining": "unknown"},
            "profiles": [
                {
                    "id": "grok-4",
                    "model": "grok-4",
                    "evidence": {"note": "not real qualification evidence"},
                    "qualified-for": ["example"],
                }
            ],
        }
        self.assertEqual(grok.missing_host_inputs(filled), [])
        assessment = grok.assess_policy(filled)
        self.assertEqual(assessment["route"], "blocked")
        self.assertTrue(assessment["advisory"])
        self.assertEqual([c["eligible"] for c in assessment["candidates"]], [False])

    def _run_grok_route_with_policy(self, policy: dict):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "policy.json"
            path.write_text(json.dumps(policy), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(path)],
                capture_output=True, text=True, timeout=60)

    def _template_policy(self) -> dict:
        return json.loads((ROOT / "hosts" / "grok" / "host-policy.json").read_text(encoding="utf-8"))

    def test_grok_route_unhashable_human_gate_is_blocked(self):
        policy = self._template_policy()
        policy["human_gate"] = ["x"]
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        self.assertNotIn("TypeError", proc.stdout + proc.stderr)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("HumanGate:         none", proc.stdout)
        self.assertIn("No dispatch.", proc.stdout)

    def test_grok_route_unhashable_isolation_is_blocked(self):
        policy = self._template_policy()
        policy["isolation_lower_bound"] = {"a": 1}
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stdout + proc.stderr)
        self.assertNotIn("TypeError", proc.stdout + proc.stderr)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("Isolation:         none", proc.stdout)
        self.assertNotIn("host isolation floor:", proc.stdout)
        self.assertIn("No dispatch.", proc.stdout)

    def test_grok_assessment_coerces_unhashable_enums_to_none(self):
        grok = _load(GROK_ROUTE, "grok_route")
        policy = self._template_policy()
        policy["human_gate"] = ["x"]
        policy["isolation_lower_bound"] = {"a": 1}
        assessment = grok.assess_policy(policy)
        self.assertEqual(assessment["human_gate"], "none")
        self.assertEqual(assessment["isolation_lower_bound"], "none")
        self.assertEqual(assessment["route"], "blocked")
        self.assertTrue(assessment["advisory"])

    def test_grok_route_invalid_utf8_is_blocked_and_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad-utf8.json"
            path.write_bytes(b'{"host": "grok", "notes": "\xff\xfe not utf-8"}')
            proc = subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(path)],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertNotIn("Traceback", combined)
        self.assertNotIn("UnicodeDecodeError", combined)
        self.assertIn("not valid UTF-8", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("Execution blocker:", proc.stdout)
        self.assertIn("No dispatch. No profile is eligible.", proc.stdout)

    def test_grok_route_human_gate_stays_none_without_user_request(self):
        policy = self._template_policy()
        policy["human_gate"] = "approval-required"
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("HumanGate:         none", proc.stdout)
        self.assertNotIn("HumanGate:         approval-required", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)

    def test_grok_route_isolation_is_none_and_reports_host_floor(self):
        proc = subprocess.run(
            [sys.executable, str(GROK_ROUTE)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("host isolation floor: worktree+branch", proc.stdout)
        self.assertIn("Isolation:         none", proc.stdout)
        self.assertNotIn("Isolation:         worktree+branch", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)

    def test_grok_route_closing_line_uses_listed_profile_ids(self):
        policy = self._template_policy()
        policy["profiles"] = [{"id": "grok-custom", "provider": "xai", "model": "grok-custom"}]
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("candidate grok-custom: not eligible", proc.stdout)
        self.assertIn("No dispatch. grok-custom is not eligible.", proc.stdout)
        self.assertNotIn("grok-3 and grok-4 are not eligible", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)

    def test_grok_ineligible_closing_line_for_empty_and_many_profiles(self):
        grok = _load(GROK_ROUTE, "grok_route")
        self.assertEqual(grok.ineligible_closing_line([]), "No dispatch. No profile is eligible.")
        self.assertEqual(grok.ineligible_closing_line(["grok-custom"]),
                         "No dispatch. grok-custom is not eligible.")
        self.assertEqual(grok.ineligible_closing_line(["grok-4", "grok-3"]),
                         "No dispatch. grok-4 and grok-3 are not eligible.")
        self.assertEqual(grok.ineligible_closing_line(["a", "b", "c"]),
                         "No dispatch. a, b, and c are not eligible.")

    def test_grok_first_failing_gate_is_gate1_when_policy_is_unusable(self):
        grok = _load(GROK_ROUTE, "grok_route")
        self.assertIn(
            "Gate 1 (permissions/privacy): host policy is missing or invalid",
            grok.first_failing_gate_line(None, "host policy missing"),
        )
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nope.json"
            proc = subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(missing)],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn(
            "FirstFailingGate:  Gate 1 (permissions/privacy): host policy is missing or invalid",
            proc.stdout,
        )

    def test_grok_first_failing_gate_is_gate1_when_authorization_is_missing(self):
        policy = self._template_policy()
        grok = _load(GROK_ROUTE, "grok_route")
        line = grok.first_failing_gate_line(policy)
        self.assertIn("Gate 1 (permissions/privacy): no authorization in host policy", line)
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("FirstFailingGate:  Gate 1 (permissions/privacy): no authorization in host policy", proc.stdout)
        self.assertIn("presence check only", proc.stdout)

    def test_grok_first_failing_gate_is_gate2_when_only_fingerprints_are_missing(self):
        policy = self._template_policy()
        policy["authorization"] = {"destinations": ["example"]}
        # prices/allowances also missing; first failing gate must still be Gate 2
        # once authorization is present? NO - user said: if authorization is present
        # but fingerprints/evidence are missing, that is Gate 2.
        # Even if prices also missing, Gate 2 comes first in spec order after Gate 1.
        grok = _load(GROK_ROUTE, "grok_route")
        line = grok.first_failing_gate_line(policy)
        self.assertIn("Gate 2 (capabilities): no capability fingerprints in host policy", line)
        self.assertNotIn("Gate 1 (permissions/privacy)", line)
        self.assertNotIn("Gate 4", line)
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("FirstFailingGate:  Gate 2 (capabilities): no capability fingerprints in host policy", proc.stdout)

    def test_grok_first_failing_gate_is_gate3_when_prices_or_allowances_are_missing(self):
        # GPT review of ebb68a1: this reported Gate 4 although Gate 3 (an acceptance contract and verification checks
        # defined before start) was never established; without a task brief it cannot be, so Gate 3 is first
        grok = _load(GROK_ROUTE, "grok_route")
        base = self._template_policy()
        base["authorization"] = {"destinations": ["example"]}
        base["profiles"] = [{
            "id": "grok-4",
            "model": "grok-4",
            "evidence": {"note": "not real qualification evidence"},
            "qualified-for": ["example"],
        }]
        for missing in ("prices", "allowances"):
            with self.subTest(missing=missing):
                policy = json.loads(json.dumps(base))
                if missing == "prices":
                    policy["usage-windows"] = {"remaining": "unknown"}
                else:
                    policy["prices"] = {"grok-4": {"note": "not a real price list"}}
                line = grok.first_failing_gate_line(policy)
                self.assertIn("Gate 3 (verification): no task brief", line)
                self.assertNotIn("Gate 4", line)
                proc = self._run_grok_route_with_policy(policy)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("FirstFailingGate:  Gate 3 (verification): no task brief", proc.stdout)
                self.assertIn(missing if missing == "prices" else "remaining allowances", proc.stdout)

    def test_grok_first_failing_gate_is_gate3_when_presence_checks_pass(self):
        grok = _load(GROK_ROUTE, "grok_route")
        policy = {
            "host": "grok",
            "authorization": {"destinations": ["example"]},
            "prices": {"grok-4": {"note": "not a real price list"}},
            "usage-windows": {"remaining": "unknown"},
            "profiles": [{
                "id": "grok-4",
                "model": "grok-4",
                "evidence": {"note": "not real qualification evidence"},
                "qualified-for": ["example"],
            }],
        }
        line = grok.first_failing_gate_line(policy)
        self.assertIn("Gate 3 (verification): no task brief", line)
        self.assertIn("presence check only", line)
        assessment = grok.assess_policy(policy)
        self.assertEqual(assessment["route"], "blocked")
        self.assertFalse(assessment["candidates"][0]["eligible"])

    def test_grok_route_oversized_policy_is_blocked_and_nonzero(self):
        grok = _load(GROK_ROUTE, "grok_route")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "huge.json"
            path.write_bytes(b"x" * (grok.POLICY_MAX_BYTES + 1))
            proc = subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(path)],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertNotIn("Traceback", combined)
        self.assertIn("exceeds", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("FirstFailingGate:  Gate 1 (permissions/privacy): host policy is missing or invalid", proc.stdout)
        self.assertIn("No dispatch. No profile is eligible.", proc.stdout)

    def test_grok_route_deeply_nested_policy_is_blocked_and_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "deep.json"
            path.write_text("[" * 20000 + "0" + "]" * 20000, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(path)],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertNotIn("Traceback", combined)
        self.assertNotIn("RecursionError", combined)
        self.assertIn("too deeply nested", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)
        self.assertIn("FirstFailingGate:  Gate 1 (permissions/privacy): host policy is missing or invalid", proc.stdout)
        self.assertIn("No dispatch. No profile is eligible.", proc.stdout)

    def test_grok_route_ambiguous_or_unusable_policy_values_are_blocked(self):
        # break test of 740bc21: each case was accepted (duplicate key, last one silently won), crashed with a
        # traceback (5000-digit integer), or passed the loader and crashed later on Python 3.10 (990 levels deep)
        template = json.loads((ROOT / "hosts" / "grok" / "host-policy.json").read_text(encoding="utf-8"))
        body = json.dumps(template)[1:-1]
        cases = {
            "dup": ('{"host": "grok", ' + body + "}", "duplicate JSON key 'host'"),
            "huge-int": ("{" + body + ', "n": ' + "9" * 5000 + "}", "unusable value"),
            "depth": ("{" + body + ', "n": ' + "[" * 100 + "]" * 100 + "}", "too deeply nested"),
        }
        for name, (text, want) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "p.json"
                path.write_text(text, encoding="utf-8")
                proc = subprocess.run([sys.executable, str(GROK_ROUTE), "--policy", str(path)],
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                self.assertIn(want, proc.stdout)
                self.assertIn("Route:             blocked", proc.stdout)

    def test_grok_policy_integer_limit_is_the_same_on_every_python(self):
        # GPT review of ebb68a1: the 5000-digit case relied on Python's int/str limit, which 3.10.0-3.10.6 lack.
        # With that limit switched off (as on those versions) the loader must still refuse, by its own digit cap.
        grok = _load(GROK_ROUTE, "grok_route")
        body = json.dumps(self._template_policy())[1:-1]
        saved = sys.get_int_max_str_digits() if hasattr(sys, "get_int_max_str_digits") else None
        try:
            if saved is not None:
                sys.set_int_max_str_digits(0)
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "p.json"
                cap = getattr(grok, "POLICY_MAX_INT_DIGITS", 4300)
                for digits, ok in ((cap, True), (cap + 1, False),
                                   (5000, False)):
                    for sign in ("", "-"):
                        with self.subTest(digits=digits, sign=sign):
                            path.write_text("{" + body + ', "n": ' + sign + "9" * digits + "}", encoding="utf-8")
                            policy, err = grok.load_host_policy(path)
                            if ok:
                                self.assertIsNone(err)
                                self.assertEqual(len(str(abs(policy["n"]))), digits)
                            else:
                                self.assertTrue(policy is None, f"a {digits}-digit integer was accepted")
                                self.assertIn("unusable value", err)
                                self.assertIn(f"{digits} digits", err)
        finally:
            if saved is not None:
                sys.set_int_max_str_digits(saved)

    def test_grok_policy_with_a_lone_surrogate_is_blocked_without_a_traceback(self):
        # GPT review of #185 at b80b8e2: an escaped lone surrogate decodes, passed this loader, and later crashed
        # whatever printed or hashed the policy as UTF-8 (here: a profile id printed in the closing line)
        grok = _load(GROK_ROUTE, "grok_route")
        policy = self._template_policy()
        policy["authorization"] = {"destinations": ["example"]}
        cases = {"value": dict(policy, notes="\ud800"),
                 "profile-id": dict(policy, profiles=[{"id": "\ud800", "model": "grok-4"}]),
                 "key": dict(policy, **{"\udfff": 1})}
        for name, pol in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "p.json"
                path.write_text(json.dumps(pol), encoding="utf-8")  # ensure_ascii: the file holds the escape
                self.assertIn("\\ud", path.read_text(encoding="utf-8"))
                loaded, err = grok.load_host_policy(path)
                self.assertIsNone(loaded)
                self.assertIn("lone surrogate", err)
                proc = subprocess.run([sys.executable, str(GROK_ROUTE), "--policy", str(path)],
                                      capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)
                self.assertIn("lone surrogate", proc.stdout)
                self.assertIn("Route:             blocked", proc.stdout)

    def test_grok_policy_loader_boundaries(self):
        # GPT review of ebb68a1 (coverage gaps): the exact size and depth limits, a non-object top level, and an
        # unreadable file
        grok = _load(GROK_ROUTE, "grok_route")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "p.json"
            head = '{"host": "grok", "pad": "'
            for size, ok in ((grok.POLICY_MAX_BYTES, True), (grok.POLICY_MAX_BYTES + 1, False)):
                with self.subTest(size=size):
                    path.write_bytes((head + "x" * (size - len(head) - 2) + '"}').encode("utf-8"))
                    self.assertEqual(path.stat().st_size, size)
                    policy, err = grok.load_host_policy(path)
                    self.assertEqual(err is None, ok, err)
                    if not ok:
                        self.assertIn("exceeds", err)
            for depth, ok in ((grok.POLICY_MAX_DEPTH, True), (grok.POLICY_MAX_DEPTH + 1, False)):
                with self.subTest(depth=depth):  # the top-level object is level 1
                    path.write_text('{"n": ' + "[" * (depth - 1) + "]" * (depth - 1) + "}", encoding="utf-8")
                    policy, err = grok.load_host_policy(path)
                    self.assertEqual(err is None, ok, err)
                    if not ok:
                        self.assertIn("too deeply nested", err)
            for text in ("[]", '"grok"', "1", "null"):
                with self.subTest(top=text):
                    path.write_text(text, encoding="utf-8")
                    policy, err = grok.load_host_policy(path)
                    self.assertIsNone(policy)
                    self.assertIn("must be a JSON object", err)
            with self.subTest(case="unreadable"):
                path.write_text('{"host": "grok"}', encoding="utf-8")
                real = Path.read_text

                def refuse(self_, *a, **k):
                    if self_ == path:
                        raise PermissionError(13, "Permission denied", str(path))
                    return real(self_, *a, **k)
                from unittest import mock
                with mock.patch.object(Path, "read_text", refuse):
                    policy, err = grok.load_host_policy(path)
                self.assertIsNone(policy)
                self.assertIn("unreadable", err)

    @unittest.skipUnless(LINUX, "normal-exit descendant cleanup is verified through the Linux subreaper")
    def test_grok_supervise_cleanup_on_exit_kills_a_background_child(self):
        grok = _load(GROK_ROUTE, "grok_route")
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pidfile = td_path / "child.pid"
            state = td_path / "state.json"
            cmd = ["sh", "-c", f"sleep 317 >/dev/null 2>&1 & echo $! > '{pidfile}'"]
            pid = None
            try:
                rc = grok.supervise(cmd, "grok-cleanup-test", state, timeout=30)
                self.assertEqual(rc, 0)
                self.assertTrue(pidfile.is_file(), "the command did not record the background pid")
                pid = int(pidfile.read_text().strip())
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and _proc_alive(pid):
                    time.sleep(0.05)
                self.assertFalse(_proc_alive(pid), f"background child {pid} still running after supervise()")
            finally:
                if pidfile.is_file():
                    try:
                        pid = int(pidfile.read_text().strip())
                    except ValueError:
                        pid = None
                if pid and _proc_alive(pid):
                    os.kill(pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
