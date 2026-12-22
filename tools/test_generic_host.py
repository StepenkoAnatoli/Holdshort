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
        self.assertIn('No dispatch. "openrouter-x-ai-grok-4.20" and "openrouter-x-ai-grok-4.7" are not eligible.', proc.stdout)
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

    def test_grok_docs_name_both_real_routes_by_provider(self):
        # the port of #192 onto #188 (the coordinator): Claude profiles go straight to Anthropic's API, so "real calls go
        # only through OpenRouter" (route.py's docstring and printed line, the template's description, the README's
        # route.py entry, all from #189) became false. Each names both routes: Grok through OpenRouter, Claude direct
        policy = self._template_policy()
        readme = (ROOT / "hosts" / "grok" / "README.md").read_text(encoding="utf-8")
        entry = readme[readme.index("- `route.py`"):readme.index("- `host-policy.json`")]
        route_src = GROK_ROUTE.read_text(encoding="utf-8")
        route_doc = route_src[:route_src.index('"""', route_src.index('"""') + 3)]
        printed = subprocess.run([sys.executable, str(GROK_ROUTE)], capture_output=True, text=True, timeout=60).stdout
        printed = next(line for line in printed.splitlines() if line.startswith("No model call here"))
        for name, text in (("description", policy["description"]), ("README route.py entry", entry),
                           ("route.py docstring", route_doc), ("route.py's printed line", printed)):
            with self.subTest(name):
                flat = " ".join(text.split())
                self.assertNotIn("go only through openrouter", flat.lower())
                self.assertIn("OpenRouter", flat)
                self.assertIn("api.anthropic.com", flat)
                self.assertIn("Claude", flat)
                self.assertIn("Grok", flat)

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
        # Settlement as #188's openrouter.settlement() books it (the newer reviewed code; #187's owner invariant:
        # never below what the reply proves). #191's earlier wording (worst case "even when the reply reports a
        # higher cost"; an invalid reasoning_tokens "ignored"; an uncaught error "leaves the reservation
        # unsettled") described the code before that and must not come back.
        self.assertNotIn("even when the reply reports a higher cost", readme)
        self.assertNotIn("books the reservation's worst-case amount, even when `usage.cost` reports a higher amount", readme)
        self.assertNotIn("An invalid `completion_tokens_details.reasoning_tokens` is ignored", readme)
        self.assertNotIn("leaves the reservation unsettled", readme)
        self.assertNotIn("recorded and settled at the worst case", readme)
        self.assertNotIn("Missing, invalid or contradictory usage", readme)
        self.assertIn("books it at the larger of the reservation's worst case (computed from xAI prices) and what "
                      "the reply's own usage proves", readme)
        self.assertIn("settles at the larger of the worst case and what its readable usage proves", readme)
        self.assertIn("with reasoning tokens added on top of `completion_tokens` unless a `total_tokens` of exactly "
                      "prompt + completion proves they are inside it", readme)
        orm = _load(ROOT / "hosts" / "grok" / "openrouter.py", "grok_openrouter_settle")
        price = {"input-per-mtok": 3, "output-per-mtok": 15}
        worst = 10**9
        def booked(usage, identity_ok=True):
            return orm.settlement(200, {"usage": usage}, price, worst, 100, identity_ok)[0]
        # partly unreadable usage: no less than the worst case
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200,
                                 "completion_tokens_details": {"reasoning_tokens": -50}}), worst)
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200,
                                 "completion_tokens_details": "x"}), worst)
        # reasoning tokens with no total_tokens are added on top of completion_tokens: (100 + 150) x $15 per Mtok
        self.assertEqual(booked({"prompt_tokens": 0, "completion_tokens": 100,
                                 "completion_tokens_details": {"reasoning_tokens": 150}}), 250 * 15)
        # "the larger of usage.cost and tokens x price": 100 x $3 + 200 x $15 per Mtok = 3300 microdollars
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200, "cost": 1.0}), 1_000_000)
        self.assertEqual(booked({"prompt_tokens": 100, "completion_tokens": 200, "cost": 0}), 3300)
        # any status other than 200, and a body that is not a JSON object, book the worst case
        ok_usage = {"usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        self.assertNotEqual(orm.settlement(200, ok_usage, price, worst, 100, True)[0], worst)  # control
        for status in (201, 500, "200", None):  # None is chat()'s transport-error status
            self.assertEqual(orm.settlement(status, ok_usage, price, worst, 100, True)[0], worst, status)
        self.assertEqual(orm.settlement(200, [1], price, worst, 100, True)[0], worst)
        for usage in ({}, {"prompt_tokens": 100}, {"prompt_tokens": -1, "completion_tokens": 1},
                      {"prompt_tokens": 1, "completion_tokens": 1, "cost": "x"}):
            self.assertEqual(booked(usage), worst, usage)
        self.assertEqual(orm.settlement(200, {"usage": None}, price, worst, 100, True)[0], worst)
        # an identity mismatch is never below the worst case, nor below what it proves ($5,000 = 5e9 microdollars)
        self.assertEqual(booked({"prompt_tokens": 1, "completion_tokens": 1, "cost": 5000.0}, identity_ok=False),
                         5_000_000_000)
        self.assertEqual(booked({"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.5}, identity_ok=False), worst)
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
        self.assertIn('candidate "grok-custom": not eligible', proc.stdout)
        self.assertIn('No dispatch. "grok-custom" is not eligible.', proc.stdout)
        self.assertNotIn('"grok-4" and "grok-3" are not eligible', proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", proc.stdout)

    def test_grok_ineligible_closing_line_for_empty_and_many_profiles(self):
        grok = _load(GROK_ROUTE, "grok_route")
        self.assertEqual(grok.ineligible_closing_line([]), "No dispatch. No profile is eligible.")
        self.assertEqual(grok.ineligible_closing_line(["grok-custom"]),
                         'No dispatch. "grok-custom" is not eligible.')
        self.assertEqual(grok.ineligible_closing_line(["grok-4", "grok-3"]),
                         'No dispatch. "grok-4" and "grok-3" are not eligible.')
        self.assertEqual(grok.ineligible_closing_line(["a", "b", "c"]),
                         'No dispatch. "a", "b", and "c" are not eligible.')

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

    def test_grok_first_failing_gate_names_gate2_failing_but_not_as_first_when_only_authorization_is_present(self):
        # GPT review of a4da684: a present authorization is not shown to be valid, so Gate 1 is not established and
        # Gate 2 cannot be called the FIRST failing gate; the line says Gate 2 fails and that the first is undetermined
        policy = self._template_policy()
        policy["authorization"] = {"destinations": ["example"]}
        grok = _load(GROK_ROUTE, "grok_route")
        line = grok.first_failing_gate_line(policy)
        self.assertIn("FirstFailingGate:  not determined", line)
        self.assertIn("Gate 2 (capabilities) fails: no capability fingerprints in host policy", line)
        self.assertIn("Gate 1 is not established", line)
        self.assertNotIn("Gate 4", line)
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("FirstFailingGate:  not determined", proc.stdout)
        self.assertIn("Gate 2 (capabilities) fails", proc.stdout)

    def test_grok_first_failing_gate_is_not_determined_when_prices_or_allowances_are_missing(self):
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
                self.assertIn("FirstFailingGate:  not determined", line)
                self.assertIn("Gate 3 (verification) fails: no task brief", line)
                self.assertIn("Gates 1-2 are not established", line)
                self.assertNotIn("Gate 4", line)
                proc = self._run_grok_route_with_policy(policy)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("FirstFailingGate:  not determined", proc.stdout)
                self.assertIn("Gate 3 (verification) fails: no task brief", proc.stdout)
                self.assertIn(missing if missing == "prices" else "remaining allowances", proc.stdout)

    def test_grok_first_failing_gate_is_not_determined_when_presence_checks_pass(self):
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
        self.assertIn("not determined", line)
        self.assertIn("Gate 3 (verification) fails: no task brief", line)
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
                real = os.open

                def refuse(file, *a, **k):  # the loader opens the policy with os.open (O_NONBLOCK)
                    if Path(file) == path:
                        raise PermissionError(13, "Permission denied", str(path))
                    return real(file, *a, **k)
                from unittest import mock
                with mock.patch.object(os, "open", refuse):
                    policy, err = grok.load_host_policy(path)
                self.assertIsNone(policy)
                self.assertIn("unreadable", err)

    def test_grok_policy_strings_cannot_forge_output_lines(self):
        # GPT review of a4da684: a profile id (or note) with a newline printed a forged "Route: delegate" line after
        # the real blocked decision; terminal escape sequences passed through as well
        policy = self._template_policy()
        policy["authorization"] = {"destinations": ["example"]}
        policy["notes"] = "n\nHumanGate:         none\x1b[2J"
        policy["profiles"] = [{"id": "grok-4\nRoute:             delegate", "model": "grok-4",
                               "notes": "x\rProfile:           grok-4\u2028Owner: me"},
                              {"id": "grok-3\x1b[31m", "model": "grok-3"}]
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertEqual([l for l in lines if l.startswith("Route:")], ["Route:             blocked"])
        self.assertEqual([l for l in lines if l.startswith("Profile:")], ["Profile:           none — blocked"])
        self.assertEqual([l for l in lines if l.startswith("HumanGate:")], ["HumanGate:         none"])
        self.assertFalse(any(l.startswith("Owner: me") for l in lines))
        self.assertNotIn("\x1b", proc.stdout)
        self.assertNotIn("\r", proc.stdout)
        self.assertNotIn("\u2028", proc.stdout)
        self.assertIn("grok-4\\nRoute:", proc.stdout)  # shown as an escape, inert
        self.assertIn("grok-3\\x1b[31m", proc.stdout)

    def test_grok_policy_read_is_bounded_even_if_the_file_grows_after_stat(self):
        # GPT review of a4da684: stat() then an unbounded read let a file that grew in between past the size limit
        grok = _load(GROK_ROUTE, "grok_route")
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "p.json"
            path.write_text('{"host": "grok", "pad": "' + "x" * (grok.POLICY_MAX_BYTES + 10) + '"}', encoding="utf-8")
            real_stat = Path.stat

            class Small:
                def __init__(self, st):
                    self.st = st
                st_size = 10

                def __getattr__(self, name):
                    return getattr(self.st, name)

            def small_stat(self_, *a, **k):
                st = real_stat(self_, *a, **k)
                return Small(st) if self_ == path else st
            with mock.patch.object(Path, "stat", small_stat):
                policy, err = grok.load_host_policy(path)
            self.assertIsNone(policy)
            self.assertIn("exceeds", err)

    def test_grok_shown_escapes_backslashes_so_a_literal_escape_stays_distinct(self):
        # break test of ccfa8ef (residual 2): a literal backslash-n in policy text printed exactly like an escaped
        # newline; the backslash is now escaped as well, so the two read differently
        grok = _load(GROK_ROUTE, "grok_route")
        self.assertNotEqual(grok.shown("a\\nb"), grok.shown("a\nb"))
        self.assertEqual(grok.shown("a\nb"), "a\\nb")
        self.assertEqual(grok.shown("a\\nb"), "a\\\\nb")
        self.assertEqual(grok.shown("C:\\x"), "C:\\\\x")

    def test_grok_junk_authorization_counts_as_missing(self):
        # break test of ccfa8ef (residual 3): "authorization": false / 0 / " " counted as present, so Gate 1 was not
        # named; a bare boolean or number, or a blank string, is not an authorization
        grok = _load(GROK_ROUTE, "grok_route")
        for value in (False, True, 0, 1, 2.5, " ", "\t"):
            with self.subTest(value=value):
                policy = self._template_policy()
                policy["authorization"] = value
                self.assertIn("authorization", grok.missing_host_inputs(policy))
                self.assertIn("Gate 1 (permissions/privacy): no authorization", grok.first_failing_gate_line(policy))
        policy = self._template_policy()
        policy["authorization"] = {"destinations": ["example"]}
        self.assertNotIn("authorization", grok.missing_host_inputs(policy))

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
    def test_grok_route_unstatable_policy_path_is_blocked_without_a_traceback(self):
        # break-test of ccfa8ef: Path.is_file() re-raises OSErrors other than ENOENT/ENOTDIR/EBADF/ELOOP (here
        # ENAMETOOLONG), so a traceback replaced the blocked decision block
        proc = subprocess.run(
            [sys.executable, str(GROK_ROUTE), "--policy", "p" * 300 + ".json"],
            capture_output=True, text=True, timeout=60)
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1, combined)
        self.assertNotIn("Traceback", combined)
        self.assertIn("host policy unreadable", proc.stdout)
        self.assertIn("Route:             blocked", proc.stdout)
        self.assertIn("Execution blocker:", proc.stdout)
        self.assertIn("No dispatch. No profile is eligible.", proc.stdout)

    def test_grok_policy_loader_reports_a_stat_permission_error_as_unreadable(self):
        # break-test of ccfa8ef: EACCES on a parent directory takes the same is_file() branch (as a non-root user)
        grok = _load(GROK_ROUTE, "grok_route")
        from unittest import mock

        def denied(self_, *a, **k):
            raise PermissionError(13, "Permission denied", str(self_))
        with mock.patch.object(Path, "stat", denied):
            policy, err = grok.load_host_policy(Path("some-dir") / "policy.json")
        self.assertIsNone(policy)
        self.assertIn("host policy unreadable", err)

    def test_grok_route_survives_policy_text_the_stdout_encoding_cannot_encode(self):
        # break-test of ccfa8ef: shown() keeps printable non-ASCII characters, and a piped stdout on Windows without
        # PYTHONUTF8 is cp1252, so a note or profile id in another script raised UnicodeEncodeError mid-block
        policy = self._template_policy()
        policy["notes"] = "template → 中文 ✓"
        policy["profiles"] = [{"id": "模型", "model": "grok-4"}]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "policy.json"
            path.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
            env = dict(os.environ, PYTHONIOENCODING="cp1252")
            env.pop("PYTHONUTF8", None)
            proc = subprocess.run(
                [sys.executable, str(GROK_ROUTE), "--policy", str(path)],
                capture_output=True, timeout=60, env=env)
        out = proc.stdout.decode("cp1252")
        combined = out + proc.stderr.decode("cp1252", "replace")
        self.assertEqual(proc.returncode, 0, combined)
        self.assertNotIn("Traceback", combined)
        self.assertIn("Route:             blocked", out)
        self.assertIn('No dispatch. "\\u6a21\\u578b" is not eligible.', out)
        self.assertIn("\\u2192", out)

    def test_grok_supervise_demo_output_keeps_its_order_when_stdout_is_buffered(self):
        # break-test of ccfa8ef: with a block-buffered stdout (a pipe, no PYTHONUNBUFFERED) the decision block and the
        # demo header were still in the buffer when host_watchdog wrote, so its line came out before "Host policy:"
        env = dict(os.environ)
        env.pop("PYTHONUNBUFFERED", None)
        proc = subprocess.run(
            [sys.executable, str(GROK_ROUTE), "--supervise-demo"],
            capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = proc.stdout
        policy = out.index("Host policy:")
        header = out.index("Supervise demo (local host_watchdog only; not a model dispatch)")
        watchdog = out.index("host_watchdog: task grok-supervise-demo")
        self.assertLess(policy, header, out)
        self.assertLess(header, watchdog, out)
        self.assertLess(watchdog, out.index("supervise rc=0"), out)

    def test_grok_policy_host_field_is_shown_inert(self):
        # GPT review of ccfa8ef (P3): the host field is printed through shown(), like the other policy text
        policy = self._template_policy()
        policy["host"] = "grok\nRoute:             delegate Owner: me\x1b[2J"
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertIn("  host: grok\\nRoute:             delegate\\u2028Owner: me\\x1b[2J", lines)
        self.assertEqual([l for l in lines if l.startswith("Route:")], ["Route:             blocked"])
        self.assertFalse(any(l.startswith("Owner: me") for l in lines))
        self.assertNotIn("\x1b", proc.stdout)
        self.assertNotIn(" ", proc.stdout)

    def test_grok_profile_ids_are_quoted_so_they_cannot_reword_a_line(self):
        # break-test follow-up on ccfa8ef: an id could change what the closing line says without starting a new line
        grok = _load(GROK_ROUTE, "grok_route")
        self.assertEqual(grok.ineligible_closing_line(["x is eligible. Dispatch to y", "z"]),
                         'No dispatch. "x is eligible. Dispatch to y" and "z" are not eligible.')
        self.assertEqual(grok.ineligible_closing_line(['a" and "b']),
                         'No dispatch. "a\\" and \\"b" is not eligible.')
        policy = self._template_policy()
        policy["profiles"] = [{"id": "grok-4: eligible — dispatched", "model": "grok-4"}]
        proc = self._run_grok_route_with_policy(policy)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('  candidate "grok-4: eligible — dispatched": not eligible — ', proc.stdout)
        self.assertIn('No dispatch. "grok-4: eligible — dispatched" is not eligible.', proc.stdout)

    def test_grok_containers_without_content_count_as_missing(self):
        # break-test follow-up on ccfa8ef: {"x": null}, [null, " "] or {"a": {"b": false}} still counted as a provided
        # authorization (only bare values were missing), so Gate 1 was not named
        grok = _load(GROK_ROUTE, "grok_route")
        template = self._template_policy()
        for empty in ({"x": None}, [None, " "], {"a": {"b": False}}, {"n": float("nan")}, [[], {}]):
            policy = dict(template, authorization=empty)
            self.assertIn("authorization", grok.missing_host_inputs(policy), repr(empty))
            self.assertIn("FirstFailingGate:  Gate 1 (permissions/privacy): no authorization in host policy",
                          grok.first_failing_gate_line(policy), repr(empty))
        for real in ({"destinations": ["example"]}, ["example"], {"limit": 5}, {"n": 10 ** 400}, {"p": 0.5}):
            policy = dict(template, authorization=real)
            self.assertNotIn("authorization", grok.missing_host_inputs(policy), repr(real))
        filled = dict(template, authorization={"destinations": ["example"]}, prices={"grok-4": 0.5},
                      allowances={"grok-4": {"remaining": 3}},
                      profiles=[{"id": "grok-4", "evidence": {"run": "r1"}, "qualified-for": ["example"]}])
        self.assertEqual(grok.missing_host_inputs(filled), [])
        filled["profiles"] = [{"id": "grok-4", "evidence": {"run": None}, "qualified-for": [" "]}]
        self.assertEqual(grok.missing_host_inputs(filled), ["capability fingerprints"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_grok_policy_swapped_for_a_fifo_after_the_check_does_not_hang(self):
        # break-test follow-up on ccfa8ef: stat() then open() is check-then-act; a FIFO there made open() wait for a
        # writer forever. stat() is made to report a regular file to stand in for the swap.
        script = (
            "import importlib.util, sys\n"
            "from pathlib import Path\n"
            "from unittest import mock\n"
            "spec = importlib.util.spec_from_file_location('grok_route', sys.argv[1])\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "real = Path.stat\n"
            "regular = real(Path(sys.argv[3]))\n"
            "with mock.patch.object(Path, 'stat', lambda self, *a, **k: regular):\n"
            "    policy, err = m.load_host_policy(Path(sys.argv[2]))\n"
            "print(policy is None, err)\n"
        )
        with tempfile.TemporaryDirectory() as td:
            fifo = Path(td) / "policy.json"
            os.mkfifo(fifo)
            try:
                proc = subprocess.run([sys.executable, "-c", script, str(GROK_ROUTE), str(fifo), str(GROK_ROUTE)],
                                      capture_output=True, text=True, timeout=20)
            except subprocess.TimeoutExpired:
                self.fail("load_host_policy() blocked opening a FIFO")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.startswith("True host policy is not a regular file"), proc.stdout + proc.stderr)

    def test_grok_supervise_demo_rc_line_does_not_claim_verified_cleanup(self):
        # break-test follow-up on ccfa8ef: "supervise rc=0" read as success of the cleanup too, but host_watchdog returns
        # 0 for a completed command whatever its exit cleanup could verify (it says that on stderr)
        proc = subprocess.run(
            [sys.executable, str(GROK_ROUTE), "--supervise-demo"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("  supervise rc=0 (the command completed; host_watchdog's \"after the command exited\" line "
                      "on stderr says whether its cleanup was verified)", proc.stdout)
        self.assertIn("host_watchdog: after the command exited", proc.stderr)

    @unittest.skipUnless(Path("/proc/self/fd").is_dir(), "counts descriptors through /proc/self/fd")
    def test_grok_policy_swapped_for_a_directory_is_refused_without_leaking_a_descriptor(self):
        # break-test of 76c3100: a directory opened after the stat() check made os.fdopen() raise, which left the
        # descriptor open and reported "unreadable ... Is a directory: 3" instead of "not a regular file"
        grok = _load(GROK_ROUTE, "grok_route")
        from unittest import mock
        regular = Path.stat(GROK_ROUTE)
        with tempfile.TemporaryDirectory() as td:
            before = len(os.listdir("/proc/self/fd"))
            with mock.patch.object(Path, "stat", lambda self_, *a, **k: regular):
                policy, err = grok.load_host_policy(Path(td))
            after = len(os.listdir("/proc/self/fd"))
        self.assertIsNone(policy)
        self.assertIn("not a regular file", err)
        self.assertEqual(before, after, "load_host_policy() left a descriptor open")

    def test_grok_policy_read_that_would_block_is_unreadable_not_a_traceback(self):
        # break-test of 76c3100: the policy is opened O_NONBLOCK, and a regular file whose read would block (a FUSE or
        # /proc file that honours O_NONBLOCK) gave no data, which ended in an uncaught TypeError. The loader reads the
        # descriptor with os.read, which raises BlockingIOError (EAGAIN) there.
        import errno
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")

        def would_block(fd, n):
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
        with mock.patch.object(os, "read", would_block):
            policy, err = grok.load_host_policy(ROOT / "hosts" / "grok" / "host-policy.json")
        self.assertIsNone(policy)
        self.assertIn("host policy unreadable", err)
        self.assertIn("the open or read would block", err)

    def test_grok_supervise_runs_when_there_is_no_stdout(self):
        # break-test of 76c3100: supervise() flushed sys.stdout unguarded; with no stdout (pythonw, or fd 1 closed at
        # start) sys.stdout is None, so `route.py --supervise-demo >&-` ended in AttributeError
        grok = _load(GROK_ROUTE, "grok_route")
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(sys, "stdout", None):
                rc = grok.supervise([sys.executable, "-c", "pass"], "grok-no-stdout-test", Path(td) / "state.json")
        self.assertEqual(rc, 0)

    def test_grok_numeric_profile_ids_are_reported_not_unknown(self):
        # break-test of 76c3100: 81d4016 made _present() reject numbers (right for required inputs), and the profile id
        # used it too, so ids 4 and 0 were both reported as "unknown"
        grok = _load(GROK_ROUTE, "grok_route")
        policy = self._template_policy()
        policy["profiles"] = [{"id": 4}, {"id": 0}, {"id": " "}, {}]
        ids = [c["id"] for c in grok.assess_policy(policy)["candidates"]]
        self.assertEqual(ids, ["4", "0", "unknown", "unknown"])

    def test_grok_policy_loader_does_not_swallow_an_interrupt_while_reading(self):
        # break-test of 39dfc8a: an interrupt while the policy descriptor was being read ran a second close on it; the
        # EBADF from that close replaced the KeyboardInterrupt ("unreadable ... Bad file descriptor")
        grok = _load(GROK_ROUTE, "grok_route")
        from unittest import mock

        def interrupted(fd, n):
            raise KeyboardInterrupt
        with mock.patch.object(os, "read", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                grok.load_host_policy(ROOT / "hosts" / "grok" / "host-policy.json")

    def test_grok_policy_that_exists_but_is_not_a_regular_file_says_so(self):
        # break-test of 39dfc8a: a directory or /dev/null was reported as "host policy missing" although it exists,
        # while the same object swapped in after the check was reported as "not a regular file"
        grok = _load(GROK_ROUTE, "grok_route")
        paths = [ROOT / "hosts" / "grok"] + ([Path(os.devnull)] if os.name == "posix" else [])
        for path in paths:
            with self.subTest(path=str(path)):
                policy, err = grok.load_host_policy(path)
                self.assertIsNone(policy)
                self.assertIn("host policy is not a regular file", err)

    def test_grok_policy_descriptor_is_closed_exactly_once_whatever_fails(self):
        # GPT review of 3c37d25 (P2): os.fdopen() failing before it returned an owner left the descriptor open. The
        # loader now reads the descriptor itself (os.read); every failure after os.open() must close it exactly once,
        # and let the failure through.
        import errno
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        policy_path = ROOT / "hosts" / "grok" / "host-policy.json"
        real_open, real_close, real_fstat = os.open, os.close, os.fstat
        cases = {
            "read raises MemoryError": (MemoryError, None),
            "read raises KeyboardInterrupt": (KeyboardInterrupt, None),
            "fstat fails": (None, OSError(errno.EIO, "I/O error")),
        }
        for name, (raised, fstat_error) in cases.items():
            with self.subTest(name):
                opened, closes = [], []

                def spy_open(*a, **k):
                    fd = real_open(*a, **k)
                    opened.append(fd)
                    return fd

                def spy_close(fd):
                    closes.append(fd)
                    return real_close(fd)

                def fail(*a, **k):
                    raise raised()

                def fstat(fd):
                    if fstat_error is not None and opened and fd == opened[0]:
                        raise fstat_error
                    return real_fstat(fd)
                patches = [mock.patch.object(os, "open", spy_open), mock.patch.object(os, "close", spy_close),
                           mock.patch.object(os, "fstat", fstat)]
                if raised is not None:
                    patches += [mock.patch.object(os, "read", fail)]
                for p in patches:
                    p.start()
                try:
                    if raised is not None:
                        with self.assertRaises(raised):
                            grok.load_host_policy(policy_path)
                    else:
                        policy, err = grok.load_host_policy(policy_path)
                        self.assertIsNone(policy)
                        self.assertIn("host policy unreadable", err)
                finally:
                    for p in reversed(patches):
                        p.stop()
                self.assertEqual(len(opened), 1)
                self.assertEqual(closes, opened, f"closes {closes} for opened {opened}")  # one close, none of -1

    def test_grok_policy_read_takes_at_most_the_bound_from_the_file(self):
        # break-test of 39dfc8a: a buffered read took 1 MiB + 4 KiB from a large file for a 1 MiB + 1 byte bound; the
        # loader reads the descriptor itself and asks for no more than the bound
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        real_read, taken = os.read, []

        def spy_read(fd, n):
            data = real_read(fd, n)
            taken.append(len(data))
            return data
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "big.json"
            path.write_bytes(b" " * (3 * grok.POLICY_MAX_BYTES))
            real_stat = Path.stat
            small = real_stat(GROK_ROUTE)  # a regular file under the bound: stands in for a stale stat()
            with mock.patch.object(Path, "stat", lambda self_, *a, **k: small if self_ == path else real_stat(self_)), \
                    mock.patch.object(os, "read", spy_read):
                policy, err = grok.load_host_policy(path)
        self.assertIsNone(policy)
        self.assertIn("exceeds", err)
        self.assertEqual(sum(taken), grok.POLICY_MAX_BYTES + 1)

    def test_grok_policy_descriptor_is_closed_on_an_interrupt_right_after_it_is_acquired(self):
        # GPT review of 81c2b3c (P2): os.open() ran before the try whose finally closes the descriptor, so an interrupt
        # at the first line after the descriptor was acquired, before that try was entered, leaked it. A line tracer
        # raises KeyboardInterrupt at the first line load_host_policy reaches after os.open() returned.
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        real_open, real_close = os.open, os.close
        opened, closes, fired = [], [], []

        def spy_open(*a, **k):
            fd = real_open(*a, **k)
            opened.append(fd)
            return fd

        def spy_close(fd):
            closes.append(fd)
            return real_close(fd)

        def tracer(frame, event, arg):
            if frame.f_code is not grok.load_host_policy.__code__:
                return None

            def local(frame, event, arg):
                if event == "line" and opened and not fired:
                    fired.append(frame.f_lineno)
                    raise KeyboardInterrupt
                return local
            return local
        old = sys.gettrace()
        try:
            with mock.patch.object(os, "open", spy_open), mock.patch.object(os, "close", spy_close):
                sys.settrace(tracer)
                try:
                    with self.assertRaises(KeyboardInterrupt):
                        grok.load_host_policy(ROOT / "hosts" / "grok" / "host-policy.json")
                finally:
                    sys.settrace(old)
        finally:
            for fd in opened:
                if fd not in closes:
                    try:
                        real_close(fd)
                    except OSError:
                        pass
        self.assertEqual(len(opened), 1)
        self.assertTrue(fired, "the interrupt was never injected")
        self.assertEqual(closes, opened,  # the whole list: one close, of that descriptor, and no close of -1
                         f"closes {closes} for opened {opened} after an interrupt at line {fired[0]}")

    def test_grok_policy_open_that_would_block_is_not_reported_as_a_read(self):
        # break-test of 67ee531: os.open() is inside the try since 67ee531, and an O_NONBLOCK open can itself fail with
        # EWOULDBLOCK (Linux: another process holds a write lease on the file); that was reported as "the read would
        # block". The message must not say which of the two it was when it cannot know.
        import errno
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")

        def lease_held(*a, **k):
            raise BlockingIOError(errno.EWOULDBLOCK, "Resource temporarily unavailable")
        with mock.patch.object(os, "open", lease_held):
            policy, err = grok.load_host_policy(ROOT / "hosts" / "grok" / "host-policy.json")
        self.assertIsNone(policy)
        self.assertIn("host policy unreadable", err)
        self.assertIn("the open or read would block", err)

    def test_grok_policy_close_failure_does_not_hide_the_original_exception(self):
        # break-test of 02dda0b: when os.read raised (an interrupt) and the close in the finally then failed (EIO on a
        # network or FUSE file system), the close's OSError replaced the interrupt and the loader reported "unreadable
        # ... I/O error". The original exception must go on, and the descriptor is still closed once. A failed close on
        # its own is still reported.
        import errno
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        policy_path = ROOT / "hosts" / "grok" / "host-policy.json"
        real_close, closes = os.close, []

        def failing_close(fd):
            closes.append(fd)
            real_close(fd)
            raise OSError(errno.EIO, "Input/output error")

        def interrupted(fd, n):
            raise KeyboardInterrupt
        with mock.patch.object(os, "read", interrupted), mock.patch.object(os, "close", failing_close):
            with self.assertRaises(KeyboardInterrupt):
                grok.load_host_policy(policy_path)
        self.assertEqual(len(closes), 1)
        closes.clear()
        with mock.patch.object(os, "close", failing_close):
            policy, err = grok.load_host_policy(policy_path)
        self.assertIsNone(policy)
        self.assertIn("host policy unreadable", err)
        self.assertEqual(len(closes), 1)

    def test_grok_profiles_in_an_unusable_shape_are_not_reported_as_none_listed(self):
        # break-test of 02dda0b: profiles written as names (["grok-4", "grok-3"]) or as a mapping keyed by id printed
        # "no profiles listed; none are eligible", although the policy lists profiles; they are just not assessable
        policy = self._template_policy()
        for profiles, expected in ((["grok-4", "grok-3"], "2 listed profile entries are not objects; not assessed"),
                                   ({"grok-4": {"model": "grok-4"}}, "profiles is not a list; not assessed"),
                                   ([{"id": "grok-4"}, "grok-3"], "1 listed profile entry is not an object; not assessed")):
            with self.subTest(profiles=profiles):
                policy["profiles"] = profiles
                proc = self._run_grok_route_with_policy(policy)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertNotIn("no profiles listed", proc.stdout)
                self.assertIn(expected, proc.stdout)
                self.assertIn("Route:             blocked", proc.stdout)
        policy.pop("profiles")
        proc = self._run_grok_route_with_policy(policy)
        self.assertIn("no profiles listed; none are eligible", proc.stdout)

    def test_grok_policy_would_block_result_survives_a_failing_close(self):
        # GPT review of e83f55d (P2): the BlockingIOError branch returned through the finally, so a close that failed
        # there (EIO) replaced "the open or read would block" with "unreadable ... I/O error". The descriptor is closed
        # once and the would-block result stands; an open that would block closes nothing.
        import errno
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        policy_path = ROOT / "hosts" / "grok" / "host-policy.json"
        real_open, real_close, opened, closes = os.open, os.close, [], []

        def spy_open(*a, **k):
            fd = real_open(*a, **k)
            opened.append(fd)
            return fd

        def failing_close(fd):
            closes.append(fd)
            real_close(fd)
            raise OSError(errno.EIO, "Input/output error")

        def would_block(*a, **k):
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
        with mock.patch.object(os, "open", spy_open), mock.patch.object(os, "read", would_block), \
                mock.patch.object(os, "close", failing_close):
            policy, err = grok.load_host_policy(policy_path)
        self.assertIsNone(policy)
        self.assertIn("the open or read would block", err)
        self.assertEqual(closes, opened)
        closes.clear()
        with mock.patch.object(os, "open", would_block), mock.patch.object(os, "close", failing_close):
            policy, err = grok.load_host_policy(policy_path)
        self.assertIn("the open or read would block", err)
        self.assertEqual(closes, [])

    def test_grok_explicit_null_profiles_are_not_reported_as_none_listed(self):
        # GPT review of e83f55d (P2): "profiles": null was treated like a missing key and printed "no profiles listed";
        # the policy names the field, so its unusable value is reported. A missing key or an empty list is unchanged.
        grok = _load(GROK_ROUTE, "grok_route")
        policy = self._template_policy()
        policy["profiles"] = None
        self.assertEqual(grok.assess_policy(policy)["profile_problem"], "profiles is not a list; not assessed")
        proc = self._run_grok_route_with_policy(policy)
        self.assertNotIn("no profiles listed", proc.stdout)
        self.assertIn("profiles is not a list; not assessed", proc.stdout)
        for absent in ("missing", []):
            with self.subTest(profiles=absent):
                policy = self._template_policy()
                if absent == "missing":
                    policy.pop("profiles")
                else:
                    policy["profiles"] = absent
                self.assertIsNone(grok.assess_policy(policy)["profile_problem"])

    def test_grok_not_a_regular_file_result_survives_a_failing_close(self):
        # break-test of 38e7e6b: the "not a regular file" return (a directory swapped in after stat()) ran through the
        # finally, so a close that failed there (EIO) replaced it with "unreadable ... I/O error", the pattern 7dc39fb
        # fixed for the would-block result. The result stands and the descriptor is closed exactly once. A real
        # regular file is opened and fstat() reports a directory (GPT review of bcd711a, P3: Windows refuses to open a
        # directory at all, so the test must not depend on that).
        import errno
        import stat
        import types
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        real_open, real_close, opened, closes = os.open, os.close, [], []

        def spy_open(*a, **k):
            fd = real_open(*a, **k)
            opened.append(fd)
            return fd

        def failing_close(fd):
            closes.append(fd)
            real_close(fd)
            raise OSError(errno.EIO, "Input/output error")
        def directory_mode(fd):
            return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755)
        with mock.patch.object(os, "open", spy_open), mock.patch.object(os, "fstat", directory_mode), \
                mock.patch.object(os, "close", failing_close):
            policy, err = grok.load_host_policy(ROOT / "hosts" / "grok" / "host-policy.json")
        self.assertIsNone(policy)
        self.assertIn("host policy is not a regular file", err)
        self.assertEqual(closes, opened)
        self.assertEqual(len(opened), 1)

    def test_grok_policy_descriptor_is_closed_once_wherever_an_interrupt_lands(self):
        # GPT review of bcd711a (P2): the not-a-regular-file branch set fd to -1 before closing it, so an interrupt
        # between the two left the descriptor open and nothing closed it. A line tracer raises KeyboardInterrupt at
        # every line load_host_policy reaches after os.open() returned, one run per line, for each result path, and
        # the descriptor must then be closed exactly once. Lines inside the inner finally, up to its close, are the
        # documented pure-Python window and are not injected.
        import errno
        import inspect
        import types
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        func = grok.load_host_policy
        lines, first = inspect.getsourcelines(func)
        fin = next(first + i for i, l in enumerate(lines) if l.strip() == "finally:")
        close_line = max(first + i for i, l in enumerate(lines)  # the last close call of the inner finally
                         if first + i > fin and "close" in l.split("#")[0] and "(" in l.split("#")[0]
                         and all(x.strip() == "" or x.startswith(" " * 12) or x.strip().startswith("#")
                                 for x in lines[fin - first + 1:i + 1]))
        window = set(range(fin, close_line + 1))
        policy_path = ROOT / "hosts" / "grok" / "host-policy.json"
        real_open, real_close, real_fstat, real_read = os.open, os.close, os.fstat, os.read

        def directory_mode(fd):
            return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755)

        def would_block(fd, n):
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")

        def read_error(fd, n):
            raise OSError(errno.EIO, "Input/output error")
        import stat
        scenarios = {"read": {}, "not a regular file": {"fstat": directory_mode},
                     "would block": {"read": would_block}, "read error": {"read": read_error}}
        for name, patched in scenarios.items():
            for k in range(200):
                opened, closes, fired = [], [], []

                def spy_open(*a, **kw):
                    fd = real_open(*a, **kw)
                    opened.append(fd)
                    return fd

                def spy_close(fd):
                    closes.append(fd)
                    return real_close(fd)
                seen = [0]

                def tracer(frame, event, arg):
                    if frame.f_code is not func.__code__:
                        return None

                    def local(frame, event, arg):
                        if event == "line" and opened and not fired and frame.f_lineno not in window:
                            if seen[0] == k:
                                fired.append(frame.f_lineno)
                                raise KeyboardInterrupt
                            seen[0] += 1
                        return local
                    return local
                patches = [mock.patch.object(os, "open", spy_open), mock.patch.object(os, "close", spy_close)]
                if "fstat" in patched:
                    patches.append(mock.patch.object(os, "fstat", patched["fstat"]))
                if "read" in patched:
                    patches.append(mock.patch.object(os, "read", patched["read"]))
                old = sys.gettrace()
                for p in patches:
                    p.start()
                try:
                    sys.settrace(tracer)
                    try:
                        func(policy_path)
                        interrupted = False
                    except KeyboardInterrupt:
                        interrupted = True
                    finally:
                        sys.settrace(old)
                finally:
                    for p in reversed(patches):
                        p.stop()
                    for fd in opened:
                        if fd not in closes:
                            try:
                                real_close(fd)
                            except OSError:
                                pass
                if not fired:
                    self.assertGreater(k, 0, f"{name}: no line after os.open() was reached")
                    break
                with self.subTest(path=name, line=fired[0]):
                    self.assertTrue(interrupted)
                    self.assertEqual(len(opened), 1)
                    self.assertEqual(closes, opened,  # the whole list: one close, of that descriptor, no close of -1
                                     f"{name}: an interrupt at line {fired[0]} gave closes {closes} for opened {opened}")
            else:
                self.fail(f"{name}: more than 200 lines")

    def test_grok_supervise_demo_setup_failure_keeps_exit_code_precedence(self):
        # GPT review of bcd711a (P2): an OSError while setting up the demo (ENOSPC creating the temporary directory)
        # escaped main() as a traceback, so a validation failure (rc 7 here) was never returned. It is now a supervise
        # failure, reported and ranked after validation and policy.
        import contextlib
        import errno
        import io
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")

        def no_space(*a, **k):
            raise OSError(errno.ENOSPC, "No space left on device")
        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "no-such-policy.json")
            for check_rc, argv, expected in ((7, ["--supervise-demo"], 7),
                                             (0, ["--supervise-demo", "--policy", missing], 1),
                                             (0, ["--supervise-demo"], 1)):
                with self.subTest(check_rc=check_rc, argv=argv):
                    out = io.StringIO()
                    with mock.patch.object(grok, "run_policy_check", lambda: check_rc), \
                            mock.patch.object(grok.tempfile, "TemporaryDirectory", no_space), \
                            contextlib.redirect_stdout(out):
                        rc = grok.main(argv)
                    self.assertEqual(rc, expected, out.getvalue())
                    self.assertIn("supervise demo could not run or clean up", out.getvalue())
                    self.assertIn("No space left on device", out.getvalue())
                    self.assertIn("Route:             blocked", out.getvalue())
        # distinct codes, so the order is visible: validation, then policy, then supervise (GPT review of f8662ea, P3)
        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "no-such-policy.json")
            for check_rc, argv, expected in ((0, ["--supervise-demo", "--policy", missing], 1),
                                             (0, ["--supervise-demo"], 5),
                                             (7, ["--supervise-demo", "--policy", missing], 7)):
                with self.subTest(check_rc=check_rc, argv=argv, demo_rc=5):
                    out = io.StringIO()
                    with mock.patch.object(grok, "run_policy_check", lambda: check_rc), \
                            mock.patch.object(grok, "run_supervise_demo", lambda: 5), contextlib.redirect_stdout(out):
                        rc = grok.main(argv)
                    self.assertEqual(rc, expected, out.getvalue())

    def test_grok_oversized_result_survives_a_failing_close(self):
        # GPT review of f8662ea (P2): a policy that grew past the bound after stat() was read up to the cap, then
        # `quiet` turned off, so a close that failed (EIO) replaced "exceeds" with "unreadable ... I/O error". The
        # refusal stands and the descriptor is closed exactly once.
        import errno
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")
        real_open, real_close, opened, closes = os.open, os.close, [], []

        def spy_open(*a, **k):
            fd = real_open(*a, **k)
            opened.append(fd)
            return fd

        def failing_close(fd):
            closes.append(fd)
            real_close(fd)
            raise OSError(errno.EIO, "Input/output error")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "grown.json"
            path.write_bytes(b" " * (2 * grok.POLICY_MAX_BYTES))
            real_stat = Path.stat
            small = real_stat(GROK_ROUTE)  # a stale stat() from before the file grew
            with mock.patch.object(Path, "stat", lambda self_, *a, **k: small if self_ == path else real_stat(self_)), \
                    mock.patch.object(os, "open", spy_open), mock.patch.object(os, "close", failing_close):
                policy, err = grok.load_host_policy(path)
        self.assertIsNone(policy)
        self.assertIn(f"host policy exceeds {grok.POLICY_MAX_BYTES} bytes", err)
        self.assertEqual(closes, opened)
        self.assertEqual(len(opened), 1)

    def test_grok_validator_that_cannot_start_is_a_failed_check_not_a_traceback(self):
        # GPT review of f8662ea (P2): an OSError starting tools/validate_skills.py (EAGAIN from fork, a missing
        # interpreter) escaped main() before the blocked assessment or any exit code. It is a failed validation: an
        # escaped diagnostic, the blocked decision, and a nonzero status that still takes precedence over supervise.
        import contextlib
        import errno
        import io
        from unittest import mock
        grok = _load(GROK_ROUTE, "grok_route")

        def cannot_start(*a, **k):
            raise OSError(errno.EAGAIN, "Resource temporarily unavailable\nRoute:             delegate")
        for demo_rc, argv in ((None, []), (5, ["--supervise-demo"])):
            with self.subTest(demo_rc=demo_rc):
                out = io.StringIO()
                patches = [mock.patch.object(grok.subprocess, "call", cannot_start), contextlib.redirect_stdout(out)]
                if demo_rc is not None:
                    patches.append(mock.patch.object(grok, "run_supervise_demo", lambda: demo_rc))
                with contextlib.ExitStack() as stack:
                    for p in patches:
                        stack.enter_context(p)
                    rc = grok.main(argv)
                text = out.getvalue()
                self.assertEqual(rc, 1, text)
                self.assertIn("skill validation could not start:", text)
                self.assertIn("Resource temporarily unavailable\\nRoute:", text)  # the newline is escaped, inert
                self.assertEqual([l for l in text.splitlines() if l.startswith("Route:")], ["Route:             blocked"])



if __name__ == "__main__":
    unittest.main(verbosity=2)
