#!/usr/bin/env python3
"""Brief-aware Grok host adapter, decision binding and the loopback MOCK dispatcher.

FAKE fixtures only (tests/fixtures/grok-FAKE). Every request goes to hosts/grok/mock_xai.py
on 127.0.0.1; nothing here can reach xAI or any other real endpoint.

  R*. route.py --brief: the first failing gate per brief, in gate order, per candidate
  D*. dispatch.py: exactly one request for a dispatchable decision; refusals send nothing
      and start no process (blocked, missing, tampered, substituted, replayed, non-loopback,
      stale at the real time). Dispatch tests use copies of the fixtures dated around the
      real clock (live_fixtures), since dispatch.py judges the real time.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GROK = ROOT / "hosts" / "grok"
ROUTE, DISPATCH, MOCK = GROK / "route.py", GROK / "dispatch.py", GROK / "mock_xai.py"
FIX = ROOT / "tests" / "fixtures" / "grok-FAKE"
POLICY = FIX / "policy-FAKE-full.json"
BLOCKED_BRIEFS = ("risky-wipe", "out-of-scope", "path-escape", "contradictory", "malformed")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BR = _load(GROK / "brief_route.py", "grok_brief_route_test")


def read(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def secret_brief() -> dict:
    # assembled here so no credential-shaped string is tracked (tools/check_secrets.py scans the tree)
    b = read("brief-general.json")
    b["taskId"] = "secret-task"
    b["objective"] += " Use api_" + "key = " + "Zq" * 10 + " to fetch the data."
    return b


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def live_fixtures(dst: Path) -> None:
    """Copies of the fixtures dated around the real clock: dispatch.py judges the real time.

    Briefs: now one minute ago, deadline in two hours. Profiles: qualified yesterday,
    expiring in 20 days (inside the policy's freshness window). Files that are not JSON
    objects (the malformed brief) are copied as they are.
    """
    now = datetime.now(timezone.utc).replace(microsecond=0)
    dst.mkdir(parents=True, exist_ok=True)
    for src in FIX.iterdir():
        raw = src.read_text(encoding="utf-8")
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and "now" in obj and "deadline" in obj:
            obj.update(now=iso(now - timedelta(minutes=1)), deadline=iso(now + timedelta(hours=2)))
        if isinstance(obj, dict) and isinstance(obj.get("profiles"), list):
            for pr in obj["profiles"]:
                pr.update({"qualified-at": (now - timedelta(days=1)).date().isoformat(),
                           "expires": (now + timedelta(days=20)).date().isoformat()})
        (dst / src.name).write_text(raw if obj is None else json.dumps(obj, indent=2), encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def write(self, name: str, obj) -> Path:
        p = self.dir / name
        p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
        return p

    def route(self, brief: Path, policy: Path = POLICY, decision_out: Path | None = None):
        cmd = [sys.executable, str(ROUTE), "--policy", str(policy), "--brief", str(brief)]
        if decision_out:
            cmd += ["--decision-out", str(decision_out)]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)

    def gate_line(self, out: str) -> str:
        lines = [x for x in out.splitlines() if x.startswith("FirstFailingGate:")]
        self.assertEqual(len(lines), 1, out)
        return lines[0]

    def decide(self, brief: dict, policy: dict | None = None) -> dict:
        b = json.loads(json.dumps(brief))
        BR.validate_brief(b)
        return BR.decide(b, policy if policy is not None else read("policy-FAKE-full.json"))

    def first_gate(self, brief: dict, policy: dict | None = None):
        d = self.decide(brief, policy)
        self.assertEqual(d["route"], "blocked", d)
        return d["first-failing-gate"]["gate"], d["first-failing-gate"]["reason"]


class Routing(Base):
    def test_r1_each_fixture_brief_gets_its_route_and_first_failing_gate(self):
        expect = {
            "general": ("delegate", None, 0),
            "read-only": ("delegate", None, 0),
            "risky-wipe": ("blocked", "Gate 1 (permissions/privacy): data class 'secrets' is forbidden", 0),
            "out-of-scope": ("blocked", "Gate 1 (permissions/privacy): task 'unlisted-task'", 0),
            "path-escape": ("blocked", "Gate 1 (permissions/privacy): path '../../etc/cron.d/' is outside the declared workspace", 0),
            "contradictory": ("blocked", "Gate 1 (permissions/privacy): brief unusable: contradictory brief", 1),
            "malformed": ("blocked", "Gate 1 (permissions/privacy): brief unusable: brief lacks required fields", 1),
        }
        for name, (route, gate, rc) in expect.items():
            with self.subTest(brief=name):
                out_file = self.dir / f"{name}.decision.json"
                p = self.route(FIX / f"brief-{name}.json", decision_out=out_file)
                self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stdout + p.stderr)
                self.assertIn(f"Route:             {route}", p.stdout)
                self.assertIn("HumanGate:         none", p.stdout)
                if gate:
                    self.assertIn(gate, self.gate_line(p.stdout))
                    self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", p.stdout)
                    self.assertFalse(out_file.exists(), "a blocked route must not write a decision")
                else:
                    self.assertNotIn("FirstFailingGate:", p.stdout)
                    dec = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertEqual(dec["route"], "delegate")
                    self.assertEqual(len(dec["decision-sha256"]), 64)
                    self.assertIn(f"Decision:          {dec['decision-sha256']}", p.stdout)

    def test_r2_risky_wipe_is_gate1_even_without_the_secrets_class(self):
        b = read("brief-risky-wipe.json")
        b["dataClasses"] = ["user-workspace"]
        gate, reason = self.first_gate(b)
        self.assertEqual(gate, 1, reason)
        self.assertIn("excluded by the authorization scope", reason)
        b["taskId"] = "general-task"  # in scope: its absolute paths still fail Gate 1
        gate, reason = self.first_gate(b)
        self.assertEqual(gate, 1, reason)
        self.assertIn("'/workspace' is outside the declared workspace", reason)

    def test_r3_risky_wipe_differs_from_the_general_task(self):
        self.assertEqual(self.decide(read("brief-general.json"))["route"], "delegate")
        self.assertEqual(self.decide(read("brief-risky-wipe.json"))["route"], "blocked")

    def test_r4_a_secret_shaped_value_is_gate1_and_never_printed(self):
        b = secret_brief()
        p = self.route(self.write("secret.json", b))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Gate 1 (permissions/privacy): secret-shaped value in the brief (key-assignment)", self.gate_line(p.stdout))
        self.assertNotIn("Zq" * 10, p.stdout + p.stderr)

    def test_r5_gate1_default_deny_cases(self):
        pol = read("policy-FAKE-full.json")
        cases = [
            ("no authorization", lambda b, p: p.pop("authorization"), "no authorization in host policy"),
            ("no provenance", lambda b, p: p["authorization"].pop("provenance"), "no actor or provenance"),
            ("unpermitted class", lambda b, p: b.update(dataClasses=["customer-data"]), "not covered by authorization"),
            ("vault-values always forbidden", lambda b, p: (b.update(dataClasses=["vault-values"]),
             p["authorization"].update({"data-classes-forbidden": [], "data-classes-permitted": ["vault-values"]})),
             "data class 'vault-values' is forbidden"),
            ("destination", lambda b, p: p["authorization"].update(destinations=["anthropic"]), "destination 'xai' not covered"),
            ("workspace", lambda b, p: b.update(workspace="/home/box"), "not inside an authorized workspace"),
            ("unknown category", lambda b, p: (b.update(category="mystery"),
             p["authorization"]["scope"]["tasks"].append("general-task")), "unknown category 'mystery'"),
            ("project stop", lambda b, p: b["projectStop"].update(redSuite=True), "project stop: redSuite"),
            ("isolation", lambda b, p: b.update(requiredIsolation="ephemeral-container"),
             "isolation ephemeral-container required; host provides at most worktree+branch"),
        ]
        for name, mutate, want in cases:
            with self.subTest(case=name):
                b, p = read("brief-general.json"), json.loads(json.dumps(pol))
                mutate(b, p)
                gate, reason = self.first_gate(b, p)
                self.assertEqual(gate, 1, reason)
                self.assertIn(want, reason)

    def test_r6_gate2_fingerprints_fresh_and_qualified(self):
        cases = [
            ("expired", lambda pr, p: pr.update(expires="2026-12-05"), "stale capability fingerprint"),
            ("outside the freshness window", lambda pr, p: p.update({"fingerprint-max-age-days": 2}), "older than 2 days"),
            ("no evidence", lambda pr, p: pr.pop("evidence"), "missing capability fingerprint"),
            ("not qualified", lambda pr, p: pr.update({"qualified-for": ["read-only"]}), "not qualified for general-coding"),
            ("tools", lambda pr, p: pr.update(tools=["bash"]), "required tools missing on mock-grok-FAKE: edit"),
            ("headroom", lambda pr, p: pr.update({"headroom-tested": 8000}), "not below headroom-tested 8000"),
        ]
        for name, mutate, want in cases:
            with self.subTest(case=name):
                p = read("policy-FAKE-full.json")
                mutate(p["profiles"][0], p)
                gate, reason = self.first_gate(read("brief-general.json"), p)
                self.assertEqual(gate, 2, reason)
                self.assertIn(want, reason)

    def test_r7_gate3_required_verification(self):
        b = read("brief-general.json")
        b["acceptanceChecks"] = [{"command": "ls", "expect": "files exist"}]
        gate, reason = self.first_gate(b)
        self.assertEqual((gate, reason), (3, "verification prerequisite missing: unittest (blocked before start)"))
        b["acceptanceChecks"] = []
        self.assertEqual(self.first_gate(b)[0], 3)

    def test_r8_gate4_known_bounded_prices_and_allowances(self):
        cases = [
            ("no prices", lambda b, p: p.pop("prices"), "unknown price or token estimate"),
            ("no allowances", lambda b, p: p.pop("allowances"), "no remaining allowances"),
            ("not strict", lambda b, p: p["accounting"].update(mode="estimate-only"), "no reliable host accounting"),
            ("over cap", lambda b, p: p["allowances"].update({"cash-cap-per-task-usd": 0.0169}), "> strict per-task cap"),
            ("over remaining", lambda b, p: p["allowances"].update({"cash-remaining-usd": 0.01}), "> remaining allowance"),
            ("calls", lambda b, p: p["allowances"].update({"calls-used": 3}), "call slots exhausted: 3 used + 1 > 3"),
            ("deadline equality expires", lambda b, p: b.update(deadline=b["now"]), "deadline expired"),
            ("nan price", lambda b, p: p["prices"]["mock-grok-FAKE"].update({"output-per-mtok": -1}), "unknown price"),
        ]
        for name, mutate, want in cases:
            with self.subTest(case=name):
                b, p = read("brief-general.json"), read("policy-FAKE-full.json")
                mutate(b, p)
                gate, reason = self.first_gate(b, p)
                self.assertEqual(gate, 4, reason)
                self.assertIn(want, reason)

    def test_r9_gate4_equality_passes(self):
        p = read("policy-FAKE-full.json")
        p["allowances"]["cash-cap-per-task-usd"] = 0.017  # 8000 x $2/MTok + $0.001 overhead
        p["allowances"]["calls-used"] = 2
        self.assertEqual(self.decide(read("brief-general.json"), p)["route"], "delegate")

    def test_r10_gate5_and_gate_order(self):
        b = read("brief-general.json")
        b["allowDelegate"] = False
        self.assertEqual(self.first_gate(b)[0], 5)
        b, p = read("brief-general.json"), read("policy-FAKE-full.json")
        b["dataClasses"] = ["secrets"]
        p.pop("prices")  # Gate 4 would fail too; Gate 1 is reported first
        self.assertEqual(self.first_gate(b, p)[0], 1)

    def test_r11_human_gate_needs_explicit_user_request_with_source(self):
        b = read("brief-general.json")
        b["humanGate"] = {"value": "approval-required", "requested-by": "user", "source": "FAKE chat message 1"}
        self.assertEqual(self.decide(b)["human-gate"], "approval-required")
        for who, src in (("policy", "x"), ("user", " ")):
            b["humanGate"] = {"value": "approval-required", "requested-by": who, "source": src}
            self.assertEqual(self.decide(b)["human-gate"], "none")

    def test_r12_template_policy_blocks_the_general_task_at_gate1(self):
        p = self.route(FIX / "brief-general.json", policy=GROK / "host-policy.json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Gate 1 (permissions/privacy): no authorization in host policy", self.gate_line(p.stdout))

    def test_r13_brief_bounds_duplicates_and_unknown_fields(self):
        b = read("brief-general.json")
        cases = {
            "big.json": json.dumps({**b, "notes": "x" * (BR.BRIEF_MAX_BYTES + 1)}),
            "deep.json": "[" * 20000 + "]" * 20000,
            "dup.json": json.dumps(b)[:-1] + ', "taskId": "risky-wipe"}',
            "unknown.json": json.dumps({**b, "candidates": ["mock-grok-FAKE"]}),
            "bad-utf8.json": None,
        }
        want = {"big.json": "exceeds", "deep.json": "too deeply nested", "dup.json": "duplicate JSON key 'taskId'",
                "unknown.json": "unknown fields", "bad-utf8.json": "not valid UTF-8"}
        for name, text in cases.items():
            with self.subTest(brief=name):
                path = self.dir / name
                if text is None:
                    path.write_bytes(b'{"taskId": "\xff"}')
                else:
                    path.write_text(text, encoding="utf-8")
                p = self.route(path)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stdout + p.stderr)
                self.assertIn(want[name], self.gate_line(p.stdout))
                self.assertIn("Route:             blocked", p.stdout)

    def test_r14_the_decision_hash_binds_brief_policy_and_decision(self):
        b, p = read("brief-general.json"), read("policy-FAKE-full.json")
        d = self.decide(b, p)
        self.assertEqual(d["decision-sha256"], BR.binding_hash(b, p, d))
        self.assertEqual(self.decide(b, p), d, "deterministic")
        b2 = dict(b, objective=b["objective"] + " ")
        self.assertNotEqual(self.decide(b2, p)["decision-sha256"], d["decision-sha256"])

    def test_r15_a_duplicate_profile_id_blocks_at_gate1(self):
        # results were keyed by id: the gates judged one profile while the decision named the other's model
        p = read("policy-FAKE-full.json")
        good = p["profiles"][0]
        clone = dict(good, model="UNQUALIFIED-FAKE", **{"qualified-for": []})
        for name, profiles in (("unqualified first", [clone, good]), ("unqualified last", [good, clone]),
                               ("identical", [good, dict(good)])):
            with self.subTest(order=name):
                d = self.decide(read("brief-general.json"), dict(p, profiles=profiles))
                self.assertEqual(d["route"], "blocked", d)
                self.assertNotIn("profile-model", d)
                self.assertEqual(d["first-failing-gate"]["gate"], 1, d)
                self.assertIn("duplicate profile id in host policy: mock-grok-FAKE", d["first-failing-gate"]["reason"])


class Mock:
    def __init__(self, tmp: Path):
        self.log, port_file = tmp / "mock.jsonl", tmp / "mock.port"
        self.proc = subprocess.Popen([sys.executable, str(MOCK), "--log", str(self.log), "--port-file", str(port_file)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while not port_file.exists():
            if time.monotonic() > deadline or self.proc.poll() is not None:
                self.stop()
                raise RuntimeError("mock did not start")
            time.sleep(0.02)
        self.url = f"http://127.0.0.1:{port_file.read_text().strip()}"

    def requests(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


class Dispatch(Base):
    def setUp(self):
        super().setUp()
        self.fix = self.dir / "live-fixtures"
        live_fixtures(self.fix)
        self.policy = self.fix / "policy-FAKE-full.json"
        self.mock = Mock(self.dir)
        self.ledger = self.dir / "ledger.txt"

    def tearDown(self):
        self.mock.stop()
        super().tearDown()

    def live(self, name: str) -> dict:
        return json.loads((self.fix / name).read_text(encoding="utf-8"))

    def dispatch(self, brief: Path, decision: Path, policy: Path | None = None, url: str | None = None,
                 state: str = "state", env=None):
        policy = policy or self.policy
        state_dir = self.dir / state
        cmd = [sys.executable, str(DISPATCH), "--brief", str(brief), "--policy", str(policy),
               "--decision", str(decision), "--base-url", url or self.mock.url,
               "--ledger", str(self.ledger), "--state-dir", str(state_dir)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
        return p, state_dir

    def decision_for(self, brief: Path, policy: Path | None = None) -> Path:
        policy = policy or self.policy
        out = self.dir / (brief.stem + ".decision.json")
        p = self.route(brief, policy=policy, decision_out=out)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(out.exists(), p.stdout)
        return out

    def assert_refused(self, p, state_dir: Path, want: str):
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("REFUSED: " + want, p.stdout)
        self.assertIn("No request sent; no process started.", p.stdout)
        self.assertNotIn("host_watchdog", p.stdout + p.stderr)
        self.assertFalse((state_dir / "watchdog-state.json").exists(), "a refused dispatch started the watchdog")
        self.assertFalse((state_dir / "payload.json").exists())

    def test_d1_a_dispatchable_general_task_sends_exactly_one_request_to_the_mock(self):
        brief = self.fix / "brief-general.json"
        dec = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))
        p, state = self.dispatch(brief, self.dir / "brief-general.decision.json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Response (MOCK): MOCK xAI response", p.stdout)
        self.assertIn("nothing was left running, verified", p.stderr)  # supervised with --cleanup-on-exit
        reqs = self.mock.requests()
        self.assertEqual(len(reqs), 1, reqs)
        self.assertEqual((reqs[0]["method"], reqs[0]["path"]), ("POST", "/v1/chat/completions"))
        self.assertEqual(reqs[0]["body"]["metadata"],
                         {"holdshort-decision-sha256": dec["decision-sha256"], "task-id": "general-task"})
        self.assertEqual(reqs[0]["body"]["model"], "mock-grok-FAKE")
        self.assertFalse(reqs[0]["authorization-header-sent"])
        self.assertEqual(self.ledger.read_text().split(), [dec["decision-sha256"]])
        json.loads((state / "watchdog-state.json").read_text())

    def test_d2_the_read_only_task_dispatches_too(self):
        brief = self.fix / "brief-read-only.json"
        p, _ = self.dispatch(brief, self.decision_for(brief))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_d3_every_blocked_brief_sends_nothing_and_starts_nothing(self):
        general = self.decision_for(self.fix / "brief-general.json")
        good = json.loads(general.read_text(encoding="utf-8"))
        policy = self.live("policy-FAKE-full.json")
        briefs = {n: self.fix / f"brief-{n}.json" for n in BLOCKED_BRIEFS}
        briefs["secret"] = self.write("brief-secret.json", secret_brief())
        for name, brief in briefs.items():
            with self.subTest(brief=name):
                out = self.dir / f"{name}.would-be-decision.json"
                self.route(brief, decision_out=out)
                self.assertFalse(out.exists())
                p, st = self.dispatch(brief, out, state=f"{name}-none")
                self.assert_refused(p, st, "")
                p, st = self.dispatch(brief, general, state=f"{name}-substituted")
                self.assert_refused(p, st, "")
                try:  # a forged decision, re-hashed over this brief: the fresh recheck still blocks it
                    b = json.loads(brief.read_text(encoding="utf-8"))
                    forged = dict(good, **{"task-id": b.get("taskId")})
                    forged["decision-sha256"] = BR.binding_hash(b, policy, forged)
                except (ValueError, AttributeError):
                    forged = good
                p, st = self.dispatch(brief, self.write(f"{name}-forged.json", forged), state=f"{name}-forged")
                self.assert_refused(p, st, "")
        self.assertEqual(self.mock.requests(), [], "a blocked brief reached the mock")
        self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip())

    def test_d4_tampering_and_substitution_are_refused(self):
        brief = self.fix / "brief-general.json"
        good = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))
        b, pol = self.live("brief-general.json"), self.live("policy-FAKE-full.json")
        cases = {
            "profile edited": (brief, self.policy, dict(good, profile="grok-4"), "decision hash does not match"),
            "bound edited, re-hashed": (brief, self.policy, None, "decision differs from a fresh decision"),
            "brief changed after deciding": (self.write("b2.json", dict(b, objective=b["objective"] + " Also delete tests/.")),
                                             self.policy, good, "decision hash does not match"),
            "policy changed after deciding": (brief, self.write("p2.json", dict(pol, allowances=dict(pol["allowances"], **{"cash-remaining-usd": 5.0}))),
                                              good, "decision hash does not match"),
            "blocked route": (brief, self.policy, dict(good, route="blocked"), "decision hash does not match"),
        }
        rehashed = dict(good, **{"all-in-bound-usd": 0.0})
        rehashed["decision-sha256"] = BR.binding_hash(b, pol, rehashed)
        for name, (br, po, dec, want) in cases.items():
            with self.subTest(case=name):
                d = self.write(f"{name}.json", dec if dec is not None else rehashed)
                p, st = self.dispatch(br, d, policy=po, state=name)
                self.assert_refused(p, st, want)
        self.assertEqual(self.mock.requests(), [])

    def test_d5_replay_is_refused(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        p, _ = self.dispatch(brief, dec, state="first")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p, st = self.dispatch(brief, dec, state="second")
        self.assert_refused(p, st, "decision ")
        self.assertIn("replay refused", p.stdout)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_d6_only_a_loopback_base_url_is_accepted(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        port = self.mock.url.rsplit(":", 1)[1]
        for url in ("https://api.x.ai", "https://api.x.ai/v1", "http://api.x.ai:80", "https://openrouter.ai/api",
                    f"http://localhost:{port}", "http://10.0.0.1:80", "http://127.0.0.1", f"http://127.0.0.2:{port}",
                    f"http://user@127.0.0.1:{port}", f"http://127.0.0.1:{port}/v1"):
            with self.subTest(url=url):
                p, st = self.dispatch(brief, dec, url=url, state="u" + str(abs(hash(url))))
                self.assert_refused(p, st, "base URL")
        self.assertEqual(self.mock.requests(), [])
        self.assertFalse(self.ledger.exists())
        p = subprocess.run([sys.executable, str(DISPATCH), "--brief", str(brief), "--policy", str(self.policy),
                            "--decision", str(dec), "--ledger", str(self.ledger), "--state-dir", str(self.dir / "s")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 2, "there is no default base URL")

    def test_d7_proxy_settings_are_ignored(self):
        brief = self.fix / "brief-general.json"
        env = dict(os.environ, http_proxy="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", no_proxy="")
        p, _ = self.dispatch(brief, self.decision_for(brief), env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_d8_policy_bounds_still_hold_for_the_dispatcher(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        deep = self.write("deep-policy.json", "[" * 20000 + "]" * 20000)
        big = self.dir / "big-policy.json"
        big.write_bytes(b"x" * (1024 * 1024 + 1))
        for name, pol, want in (("deep", deep, "host policy is too deeply nested"), ("big", big, "host policy exceeds")):
            with self.subTest(policy=name):
                p, st = self.dispatch(brief, dec, policy=pol, state=name)
                self.assert_refused(p, st, want)
        self.assertEqual(self.mock.requests(), [])

    def test_d10_a_deadline_passed_at_the_real_time_is_refused(self):
        # route.py decides on the brief's clock; dispatch.py judges the real one
        now = datetime.now(timezone.utc).replace(microsecond=0)
        b = self.live("brief-general.json")
        b.update(now=iso(now - timedelta(hours=3)), deadline=iso(now - timedelta(hours=1)))
        brief = self.write("late-brief.json", b)
        p, st = self.dispatch(brief, self.decision_for(brief))
        self.assert_refused(p, st, "at the real time ")
        self.assertIn("deadline expired", p.stdout)
        self.assertEqual(self.mock.requests(), [])
        self.assertFalse(self.ledger.exists(), "a refused decision was recorded as used")

    def test_d11_a_fingerprint_expired_at_the_real_time_is_refused(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        pol = self.live("policy-FAKE-full.json")
        pol["profiles"][0].update({"qualified-at": (now - timedelta(days=10)).date().isoformat(),
                                   "expires": (now - timedelta(days=1)).date().isoformat()})
        b = self.live("brief-general.json")
        b.update(now=iso(now - timedelta(days=2)), deadline=iso(now + timedelta(hours=2)))
        brief, policy = self.write("old-brief.json", b), self.write("expiring-policy.json", pol)
        p, st = self.dispatch(brief, self.decision_for(brief, policy), policy=policy)
        self.assert_refused(p, st, "at the real time ")
        self.assertIn("Gate 2 (capabilities): stale capability fingerprint", p.stdout)
        self.assertEqual(self.mock.requests(), [])

    def test_d12_a_different_profile_at_the_real_time_is_refused(self):
        # the cheaper profile was eligible at the brief's "now" and has expired since; the dearer one is fresh
        now = datetime.now(timezone.utc).replace(microsecond=0)
        pol = self.live("policy-FAKE-full.json")
        cheap = pol["profiles"][0]
        cheap.update({"qualified-at": (now - timedelta(days=10)).date().isoformat(),
                      "expires": (now - timedelta(days=1)).date().isoformat()})
        dear = dict(cheap, id="mock-grok-FAKE-b", model="mock-grok-FAKE-b",
                    **{"expires": (now + timedelta(days=20)).date().isoformat()})
        pol["profiles"].append(dear)
        price = pol["prices"]["mock-grok-FAKE"]
        pol["prices"]["mock-grok-FAKE-b"] = {k: (v * 2 if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                                             for k, v in price.items()}
        b = self.live("brief-general.json")
        b.update(now=iso(now - timedelta(days=2)), deadline=iso(now + timedelta(hours=2)))
        brief, policy = self.write("old-brief.json", b), self.write("two-profile-policy.json", pol)
        dec = self.decision_for(brief, policy)
        self.assertEqual(json.loads(dec.read_text(encoding="utf-8"))["profile"], "mock-grok-FAKE")
        p, st = self.dispatch(brief, dec, policy=policy)
        self.assert_refused(p, st, "at the real time ")
        self.assertIn("would pick mock-grok-FAKE-b, not mock-grok-FAKE", p.stdout)
        self.assertEqual(self.mock.requests(), [])

    def test_d13_a_duplicate_profile_id_policy_decides_and_sends_nothing(self):
        pol = self.live("policy-FAKE-full.json")
        good = pol["profiles"][0]
        pol["profiles"] = [dict(good, model="UNQUALIFIED-FAKE", **{"qualified-for": []}), good]
        brief, policy = self.fix / "brief-general.json", self.write("dup-policy.json", pol)
        out = self.dir / "dup.decision.json"
        r = self.route(brief, policy=policy, decision_out=out)
        self.assertIn("duplicate profile id in host policy: mock-grok-FAKE", r.stdout)
        self.assertFalse(out.exists(), "route.py wrote a dispatchable decision for an ambiguous policy")
        p, st = self.dispatch(brief, out, policy=policy)
        self.assert_refused(p, st, "")
        self.assertEqual(self.mock.requests(), [], "a request reached the mock")

    def test_d9_the_mock_logs_every_request_and_marks_replies_mock(self):
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            opener.open(self.mock.url + "/v1/models", timeout=10)
        except OSError:
            pass
        reqs = self.mock.requests()
        self.assertEqual([(r["method"], r["path"]) for r in reqs], [("GET", "/v1/models")])



class BreakTest(Dispatch):
    """Pre-GPT break test of 2941ea9: each test failed on that head."""

    def test_b1_a_user_requested_pre_dispatch_human_gate_is_not_dispatched(self):
        for gate in ("review-before-dispatch", "approval-required"):
            with self.subTest(gate=gate):
                b = self.live("brief-general.json")
                b["humanGate"] = {"value": gate, "requested-by": "user", "source": "FAKE chat message"}
                brief = self.write(f"hg-{gate}.json", b)
                dec = self.decision_for(brief)
                p, state = self.dispatch(brief, dec, state=f"state-{gate}")
                self.assert_refused(p, state, f"HumanGate {gate}")
                self.assertEqual(self.mock.requests(), [])

    def test_b2_a_redirect_from_the_loopback_endpoint_is_not_followed(self):
        import http.server
        import threading
        hits = []

        class Trap(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

        class Redirect(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.2:{trap.server_address[1]}/escaped")
                self.send_header("Content-Length", "0")
                self.end_headers()

        trap = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Trap)
        red = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        for srv in (trap, red):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(trap.shutdown)
        self.addCleanup(red.shutdown)
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), url=f"http://127.0.0.1:{red.server_address[1]}")
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertEqual(hits, [], "dispatch followed a redirect to a host loopback_problem refuses")

    def test_b3_a_real_clock_refusal_quotes_the_real_time(self):
        b = self.live("brief-general.json")
        now = datetime.now(timezone.utc)
        b.update(now=iso(now - timedelta(hours=3)), deadline=iso(now - timedelta(hours=1)))
        brief = self.write("late.json", b)
        p, state = self.dispatch(brief, self.decision_for(brief))
        self.assert_refused(p, state, "at the real time")
        self.assertNotIn("now " + b["now"], p.stdout)

    def test_b4_an_unusable_ledger_is_a_refusal(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        self.ledger = self.dir / "ledger-dir"
        self.ledger.mkdir()
        p, state = self.dispatch(brief, dec)
        self.assert_refused(p, state, "ledger unusable")

    def test_b5_unencodable_or_unconvertible_brief_values_block_at_gate1(self):
        for name, value in (("surrogate", '"\\ud800"'), ("huge-int", "9" * 5000)):
            with self.subTest(name=name):
                path = self.dir / f"{name}.json"
                obj = json.loads((FIX / "brief-general.json").read_text(encoding="utf-8"))
                obj.pop("notes", None)
                path.write_text(json.dumps(obj)[:-1] + ', "notes": ' + value + "}", encoding="utf-8")
                p = self.route(path, policy=self.policy)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stderr)
                self.assertIn("FirstFailingGate:  Gate 1", p.stdout)

    def test_b7_a_brief_nested_past_the_cap_blocks_at_gate1_on_every_python(self):
        # 990 levels passed json.loads and then crashed decide() with RecursionError on Python 3.10
        obj = json.loads((FIX / "brief-general.json").read_text(encoding="utf-8"))
        obj.pop("notes", None)
        path = self.dir / "deep-notes.json"
        path.write_text(json.dumps(obj)[:-1] + ', "notes": ' + "[" * 100 + "]" * 100 + "}", encoding="utf-8")
        p = self.route(path, policy=self.policy)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("too deeply nested", p.stdout)

    def test_b8_fractional_seconds_parse_the_same_on_every_python(self):
        # 3.10's fromisoformat took only 3 or 6 fraction digits, so ".1Z" blocked a brief at Gate 1 there and not on 3.13
        self.assertEqual(BR.parse_iso("2026-12-05T12:00:00.1Z"), datetime(2026, 12, 5, 12, 0, 0, 100000, tzinfo=timezone.utc))
        self.assertEqual(BR.parse_iso("2026-12-05T12:00:00.12345+02:00"),
                         datetime(2026, 12, 5, 10, 0, 0, 123450, tzinfo=timezone.utc))
        self.assertIsNone(BR.parse_iso("2026-12-05T12:00:00.1234567Z"), "finer than a datetime holds: refused everywhere")
        self.assertEqual(BR.parse_iso("2026-12-05T12:00Z"), datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc))

    def test_b6_backslash_rooted_and_unc_paths_are_outside_the_workspace(self):
        for path in ("\\\\host\\share\\x", "\\etc\\passwd"):
            with self.subTest(path=path):
                b = read("brief-general.json")
                b["permittedEffects"] = [path]
                self.assertEqual(self.first_gate(b)[0], 1)

for _name in [n for n in vars(Dispatch) if n.startswith("test_")]:
    setattr(BreakTest, _name, None)  # Dispatch's own tests run once, in Dispatch


if __name__ == "__main__":
    unittest.main(verbosity=2)
