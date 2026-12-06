#!/usr/bin/env python3
"""Run the same neutral scenarios through the Python Grok router (hosts/grok/route.py) and the Node Claude Code router
(hosts/claude-code/route.mjs decide), each given an equivalent FAKE policy and request, and compare route, first failing
gate, isolation, HumanGate and the all-in bound. Offline; no key; both routers only decide (Node writes its trace into a
temp dir). Scenarios use only dimensions BOTH routers have. Dimensions only one has (task scope, workspace paths, secret
scan, per-task cash cap, fingerprint max age; the Node router's 12 h deadline cap, tiers, usage windows, ledger) are
not compared here. Run: env -u OPENROUTER_API_KEY python3 node_vs_python.py [--json out.json]
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIX = ROOT / "tests" / "fixtures" / "grok-FAKE"
PY_POLICY = json.loads((FIX / "policy-FAKE-full.json").read_text())
PY_BRIEF = json.loads((FIX / "brief-general.json").read_text())

NODE_POLICY = {
    "policy-revision": "fake-node-1", "holdshort": {"note": "FAKE translation of tests/fixtures/grok-FAKE/policy-FAKE-full.json"},
    "harness": {"id": "fake-harness"},
    "authorization": {"actor": "FAKE", "granted": "FAKE", "destinations": ["anthropic (FAKE)"],
                      "data-classes-permitted": ["user-workspace"], "data-classes-forbidden": ["secrets", "vault-values", "local-only"],
                      "project-stop-rules": ["red suite", "gate off", "research gate"]},
    "isolation": {"capability": "worktree+branch"},
    "accounting": {"mode": "estimate-only", "strict": {"calls-per-task": 3, "same-profile-repairs-per-task": 1, "deadline-per-task-hours": 12}},
    "prices": {"mock-model": {"input_rate_per_mtok": 1.0, "output_rate_per_mtok": 2.0},
               "lead-model": {"input_rate_per_mtok": 1.0, "output_rate_per_mtok": 2.0}},
    "categories": {"general-coding": {"risk": "normal", "verification": ["unittest"], "required-tools": ["bash", "edit"], "median-tokens": 8000},
                   "read-only": {"risk": "low", "verification": ["summarize"], "required-tools": ["bash"], "median-tokens": 2000}},
    "profiles": [
        {"id": "mock-grok-FAKE", "model": "mock-model", "effort": "medium", "config": "fake@1", "tools": ["bash", "edit"], "vision": False,
         "context-tested": 100000, "headroom-tested": 100000, "qualified-for": ["general-coding", "read-only"], "evidence": ["FAKE"],
         "qualified-at": "2026-12-01", "expires": "2026-12-31"},
        {"id": "lead", "model": "lead-model", "effort": "medium", "config": "fake@1", "tools": True, "vision": True,
         "context-tested": 100000, "headroom-tested": 100000, "qualified-for": ["general-coding"], "evidence": ["FAKE"],
         "qualified-at": "2026-12-01", "expires": "2026-12-31"}],
    "economics": {"lead-direct-profile": "lead", "direct-max-tokens": 0, "delegate-overhead-tokens": 500},
    "host-opt-ins": {"speculative": False, "nested-allowed": False, "max-nesting-depth": 0, "human-gate": "none"},
}
NODE_REQ_KEYS = ("taskId", "objective", "category", "permittedEffects", "sources", "nonGoals", "acceptanceChecks", "estimatedTokens",
                 "requiredTools", "needsVision", "dataClasses", "projectStop", "deadline", "now")


def node_request(b: dict) -> dict:
    r = {k: b[k] for k in NODE_REQ_KEYS if k in b}
    r.update(unit=b["taskId"], candidates=["mock-grok-FAKE"], allowDirect=False)
    if "requiredIsolation" in b:
        r["requiredIsolation"] = b["requiredIsolation"]
    return r


# neutral scenario -> (python mutation, node mutation); each takes (policy, brief-or-request)
def S(py=None, node=None, brief=None):
    """brief: a change to the shared brief dict (applied before both renderings)."""
    return {"py": py or (lambda p: None), "node": node or (lambda p: None), "brief": brief or (lambda b: None)}


def set_profile(pol, **kv):
    pol["profiles"][0].update(kv)


SCENARIOS = {
    "S00 baseline": S(),
    "S01 deadline == now (equality expires)": S(brief=lambda b: b.update(deadline=b["now"])),
    "S02 price of the profile's model unknown": S(py=lambda p: p["prices"].pop("mock-grok-FAKE"),
                                                   node=lambda p: p["prices"].pop("mock-model")),
    "S03 required tool git, profile lacks it": S(brief=lambda b: b.update(requiredTools=["bash", "edit", "git"])),
    "S04 needsVision, profile lacks it": S(brief=lambda b: b.update(needsVision=True)),
    "S05 no acceptance checks": S(brief=lambda b: b.update(acceptanceChecks=[])),
    "S06 only an echo check, no unittest": S(brief=lambda b: b.update(acceptanceChecks=[{"command": "echo ok", "expect": "exit 0"}])),
    "S07 project stop: red suite": S(brief=lambda b: b.update(projectStop={"redSuite": True, "gateOff": False, "researchGateFailing": False})),
    "S08 estimated tokens 200000 > headroom 100000": S(brief=lambda b: b.update(estimatedTokens=200000)),
    "S09 profile qualified only for read-only": S(py=lambda p: set_profile(p, **{"qualified-for": ["read-only"]}),
                                                   node=lambda p: set_profile(p, **{"qualified-for": ["read-only"]})),
    "S10 fingerprint expired the day before": S(py=lambda p: set_profile(p, expires="2026-12-04"), node=lambda p: set_profile(p, expires="2026-12-04")),
    "S11 fingerprint expires == now's date (2026-12-05)": S(py=lambda p: set_profile(p, expires="2026-12-05"), node=lambda p: set_profile(p, expires="2026-12-05")),
    "S12 host isolation capability directory only": S(py=lambda p: p["isolation"].update(capability="directory"),
                                                       node=lambda p: p["isolation"].update(capability="directory")),
    "S13 brief requires ephemeral-container": S(brief=lambda b: b.update(requiredIsolation="ephemeral-container")),
    "S14 brief requires directory only": S(brief=lambda b: b.update(requiredIsolation="directory")),
    "S15 data class local-only": S(brief=lambda b: b.update(dataClasses=["user-workspace", "local-only"])),
    "S16 data class secrets (the risky-wipe class)": S(brief=lambda b: b.update(dataClasses=["secrets", "user-workspace"])),
    "S17 data class not on the permitted list": S(brief=lambda b: b.update(dataClasses=["repo-code"])),
    "S18 no destination authorized": S(py=lambda p: p["authorization"].update(destinations=[]),
                                        node=lambda p: p["authorization"].update(destinations=[])),
    "S19 read-only category brief (2000 tokens, bash only)": S(brief=lambda b: b.update(
        category="read-only", estimatedTokens=2000, requiredTools=["bash"], permittedEffects=[],
        acceptanceChecks=[{"command": "python3 scripts/summarize_csv.py fixtures/transactions.csv", "expect": "12 rows"}])),
    "S20 uncertainty high without the speculative opt-in": S(brief=lambda b: b.update(uncertainty="high")),
}


def run_py(policy: dict, brief: dict):
    with tempfile.TemporaryDirectory() as d:
        pp, bp = Path(d) / "p.json", Path(d) / "b.json"
        pp.write_text(json.dumps(policy))
        bp.write_text(json.dumps(brief))
        r = subprocess.run([sys.executable, str(ROOT / "hosts" / "grok" / "route.py"), "--policy", str(pp), "--brief", str(bp)],
                           capture_output=True, text=True, timeout=120)
    return parse(r.stdout + r.stderr, r.returncode, py=True)


def run_node(policy: dict, req: dict):
    with tempfile.TemporaryDirectory() as d:
        pp, rp, tr = Path(d) / "p.json", Path(d) / "r.json", Path(d) / "trace"
        tr.mkdir()
        pp.write_text(json.dumps(policy))
        rp.write_text(json.dumps(req))
        r = subprocess.run(["node", str(ROOT / "hosts" / "claude-code" / "route.mjs"), "decide", str(rp), "--policy", str(pp), "--trace", str(tr)],
                           capture_output=True, text=True, timeout=120)
    return parse(r.stdout + r.stderr, r.returncode, py=False)


def parse(out: str, rc: int, py: bool) -> dict:
    def f(name):
        m = re.search(rf"^{name}:\s+(.*)$", out, re.M)
        return m.group(1).strip() if m else None
    gate = None
    if py:
        m = re.search(r"^FirstFailingGate:\s+Gate (\d)", out, re.M)
        gate = int(m.group(1)) if m else None
    else:
        m = re.search(r"^\s+\S+\s+delegate\s+gate (\d):", out, re.M)
        gate = int(m.group(1)) if m else None
    bound = re.search(r"\$(\d+\.\d+)", f("Reservations") or "")
    return {"rc": rc, "route": f("Route"), "gate": gate, "isolation": f("Isolation"), "humangate": f("HumanGate"),
            "bound": float(bound.group(1)) if bound else None, "error": None if f("Route") else out.strip().splitlines()[-1][:140]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    rows, diff = [], 0
    for name, sc in SCENARIOS.items():
        b = copy.deepcopy(PY_BRIEF)
        sc["brief"](b)
        pp, np_ = copy.deepcopy(PY_POLICY), copy.deepcopy(NODE_POLICY)
        sc["py"](pp)
        sc["node"](np_)
        py, nd = run_py(pp, b), run_node(np_, node_request(b))
        keys = ("route", "gate", "isolation", "humangate")
        same = all(py[k] == nd[k] for k in keys)
        diff += not same
        rows.append({"scenario": name, "python": py, "node": nd, "agree": same})
        mark = "AGREE   " if same else "DIFFER  "
        extra = "" if not py["bound"] or not nd["bound"] else f" bound py ${py['bound']} node ${nd['bound']}"
        print(f"{mark}{name:55s} py {py['route']}/{py['gate']}/{py['isolation']}   node {nd['route']}/{nd['gate']}/{nd['isolation']}{extra}"
              + (f"   [node error: {nd['error']}]" if nd["error"] else ""))
    print(f"\n{len(rows) - diff} of {len(rows)} scenarios agree on route, first failing gate, isolation and HumanGate")
    if a.json:
        a.json.write_text(json.dumps(rows, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
