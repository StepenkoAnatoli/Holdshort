#!/usr/bin/env python3
"""Smoke test for hosts/generic/route.py, and for the Cursor and Grok host skeletons' routes."""
from __future__ import annotations

import json
import subprocess
import importlib.util
import sys
import tempfile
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
        self.assertIn("grok-3", proc.stdout)
        self.assertIn("grok-4", proc.stdout)
        self.assertIn("not eligible", proc.stdout)
        self.assertIn("this file is a template only", proc.stdout)
        self.assertIn("host isolation floor: worktree+branch", proc.stdout)
        self.assertIn("Isolation:         none", proc.stdout)
        self.assertIn("HumanGate:         none", proc.stdout)
        self.assertIn("No dispatch. grok-4 and grok-3 are not eligible.", proc.stdout)
        self.assertNotIn("host_watchdog:", proc.stdout)
        self.assertNotIn("Supervise demo", proc.stdout)

    def test_grok_host_policy_is_json_naming_its_host(self):
        policy = json.loads((ROOT / "hosts" / "grok" / "host-policy.json").read_text(encoding="utf-8"))
        self.assertEqual(policy["host"], "grok")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
