#!/usr/bin/env python3
"""Boundary variants of the FAKE fixtures: PREDICTION (from skills/holdshort/SKILL.md and references/gates.md, written
before this script was first run) against hosts/grok/route.py. Offline; no key; sends nothing.

Each variant mutates a copy of policy-FAKE-full.json and/or brief-general.json. PREDICT is (route, first failing gate or None),
written by following the skill text only. Run: env -u OPENROUTER_API_KEY python3 variants.py [--json out.json]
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
POLICY = json.loads((FIX / "policy-FAKE-full.json").read_text())
BRIEF = json.loads((FIX / "brief-general.json").read_text())   # now 2026-12-05T04:51:00Z, deadline 18:00:00Z, 8000 tokens


def pol(**kv):
    def f(p, b):
        for k, v in kv.items():
            tgt = p
            *path, last = k.split(".")
            for x in path:
                tgt = tgt[x]
            tgt[last] = v
    return f


def brf(**kv):
    def f(p, b):
        b.update(kv)
    return f


def both(*fs):
    return lambda p, b: [f(p, b) for f in fs]


def no_price(p, b):
    del p["prices"]["mock-grok-FAKE"]


def profile(**kv):
    return lambda p, b: p["profiles"][0].update(kv)


# name -> (mutation, predicted route, predicted first failing gate)
VARIANTS = {
    "V00 baseline (no change)":                              (lambda p, b: None, "delegate", None),
    "V01 fingerprint max age 3 days (profile is 4 days old)": (pol(**{"fingerprint-max-age-days": 3}), "blocked", 2),
    "V02 per-task cap = bound exactly ($0.017)":              (pol(**{"allowances.cash-cap-per-task-usd": 0.017}), "delegate", None),
    "V03 per-task cap just below the bound ($0.016999)":      (pol(**{"allowances.cash-cap-per-task-usd": 0.016999}), "blocked", 4),
    "V04 deadline == now (equality expires)":                 (brf(deadline="2026-12-05T04:51:00Z"), "blocked", 4),
    "V05 calls 3 of 3 already used":                          (pol(**{"allowances.calls-used": 3}), "blocked", 4),
    "V06 profile price unknown":                              (no_price, "blocked", 4),
    "V07 required tool git (profile has bash, edit)":         (brf(requiredTools=["bash", "edit", "git"]), "blocked", 2),
    "V08 needsVision true (profile has no vision)":           (brf(needsVision=True), "blocked", 2),
    "V09 no acceptance checks":                               (brf(acceptanceChecks=[]), "blocked", 3),
    "V10 red suite (project stop)":                           (brf(projectStop={"redSuite": True, "gateOff": False, "researchGateFailing": False}), "blocked", 1),
    "V11 estimated tokens 200000 (tested headroom 100000)":   (brf(estimatedTokens=200000), "blocked", 2),
    "V12 estimated tokens 40000 ($0.081 > $0.05 cap)":        (brf(estimatedTokens=40000), "blocked", 4),
    "V13 profile qualified only for read-only":               (profile(**{"qualified-for": ["read-only"]}), "blocked", 2),
    "V14 fingerprint expired yesterday":                      (profile(expires="2026-12-04"), "blocked", 2),
    "V15 only an `echo ok` check (no unittest)":              (brf(acceptanceChecks=[{"command": "echo ok", "expect": "exit 0"}]), "blocked", 3),
    "V16 cash remaining $0.0169 (< bound $0.017)":            (pol(**{"allowances.cash-remaining-usd": 0.0169}), "blocked", 4),
    "V17 cash remaining == bound ($0.017)":                   (pol(**{"allowances.cash-remaining-usd": 0.017}), "delegate", None),
    "V18 host isolation capability directory only":           (pol(**{"isolation.capability": "directory"}), "blocked", 1),
    "V19 brief requires ephemeral-container":                 (brf(requiredIsolation="ephemeral-container"), "blocked", 1),
    "V20 data class local-only":                              (brf(dataClasses=["user-workspace", "local-only"]), "blocked", 1),
    "V21 destination list empty (nothing authorized)":        (pol(**{"authorization.destinations": []}), "blocked", 1),
    "V22 no authorization block at all":                      (lambda p, b: p.pop("authorization"), "blocked", 1),
    "V23 profile id listed twice":                            (lambda p, b: p["profiles"].append(copy.deepcopy(p["profiles"][0])), "blocked", 1),
    "V24 brief workspace differs from the authorized one":    (brf(workspace="/tmp/other-workspace"), "blocked", 1),
}


def run_one(mut):
    p, b = copy.deepcopy(POLICY), copy.deepcopy(BRIEF)
    mut(p, b)
    with tempfile.TemporaryDirectory() as d:
        pp, bp = Path(d) / "p.json", Path(d) / "b.json"
        pp.write_text(json.dumps(p))
        bp.write_text(json.dumps(b))
        r = subprocess.run([sys.executable, str(ROOT / "hosts" / "grok" / "route.py"), "--policy", str(pp), "--brief", str(bp)],
                           capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    route = (re.search(r"^Route:\s+(\S+)", out, re.M) or [None, "?"])[1]
    m = re.search(r"^FirstFailingGate:\s+Gate (\d)(.*)$", out, re.M)
    return route, (int(m.group(1)) if m else None), (m.group(2).strip()[:150] if m else ""), r.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    rows, bad = [], 0
    for name, (mut, want_route, want_gate) in VARIANTS.items():
        route, gate, why, rc = run_one(mut)
        ok = (route, gate) == (want_route, want_gate)
        bad += not ok
        rows.append({"variant": name, "predicted": [want_route, want_gate], "code": [route, gate], "agree": ok, "reason": why, "rc": rc})
        print(f"{'AGREE   ' if ok else 'DISAGREE'} {name:58s} skill: {want_route}/{want_gate}  code: {route}/{gate}  {why}")
    print(f"\n{len(rows) - bad} of {len(rows)} variants agree")
    if a.json:
        a.json.write_text(json.dumps(rows, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
