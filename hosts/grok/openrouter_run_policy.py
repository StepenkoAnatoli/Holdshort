#!/usr/bin/env python3
"""Generate an UNTRACKED run policy for one real OpenRouter test run of the Grok host adapter.

Live prices come from GET https://openrouter.ai/api/v1/models (no key) with a fetched-at stamp.
Profiles come only from a measured calibration (hosts/grok/openrouter_calibrate.py results.json):
a model gets the category only when that run labelled it "smoke-qualified" (older results with
"qualified": true are read as that label) and every reply reported exactly the requested model;
its fingerprint is the run's own measurements and file hashes. The label stays "smoke-qualified":
this is never a full qualification. The cash allowance is the stop-at minus this user's one spend
ledger (openrouter.spend_ledger_path(), the one dispatch.py --real-openrouter uses) at generation
time; --spend-ledger may be left out, and a given path must be that file. Authorization text is
supplied on the command line by the operator (it records the user's grant); nothing here invents
it. Write the output outside the repository.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SELF = Path(__file__).resolve()
# review 8: the bytes this generator consumes are read once and verified against the calibration's pins in
# build(): openrouter.py is executed from _OR_BYTES (never re-read), and this file's bytes are captured here
_SELF_BYTES = SELF.read_bytes()
_OR_BYTES = (HERE / "openrouter.py").read_bytes()
spec = importlib.util.spec_from_file_location("grok_openrouter", HERE / "openrouter.py")
OR = importlib.util.module_from_spec(spec)
exec(compile(_OR_BYTES, str(HERE / "openrouter.py"), "exec"), OR.__dict__)
ROOT = HERE.parents[1]
EXECUTION_PATH = ("openrouter_calibrate.py", "openrouter.py", "sandbox_grade.py", "calibration_store.py",
                  "openrouter_run_policy.py")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_execution_path(pins: dict) -> None:
    """Review 8: the pinned dicts agreeing with each other is not enough. Hash the actual execution-path files
    independently and refuse on any mismatch. For the two files this process executes (this file and
    openrouter.py) the bytes checked are the bytes consumed, and the file on disk must still be those bytes."""
    consumed = {"openrouter_run_policy.py": _SELF_BYTES, "openrouter.py": _OR_BYTES}
    bad = []
    for name in EXECUTION_PATH:
        try:
            disk = (HERE / name).read_bytes()
        except OSError:
            bad.append(name)
            continue
        data = consumed.get(name, disk)
        if hashlib.sha256(data).hexdigest() != pins.get(name) or data != disk:
            bad.append(name)
    if bad:
        raise SystemExit(f"refusing: {', '.join(bad)} not the file(s) pinned by the calibration's protocol "
                         "(execution-path-sha256), or changed since verification")


def build(args) -> dict:
    cal = args.calibration
    results = json.loads((cal / "results.json").read_text(encoding="utf-8"))
    protocol = json.loads((cal / "protocol.json").read_text(encoding="utf-8"))
    if results.get("protocol-sha256") != sha(cal / "protocol.json"):
        raise SystemExit("calibration results do not match protocol.json (hash differs)")
    res_pins = results.get("execution-path-sha256")
    proto_pins = protocol.get("execution-path-sha256")
    # review 7: exact equality of the two hash dicts, the exact expected file set, and no missing entry
    if not isinstance(res_pins, dict) or not isinstance(proto_pins, dict):
        raise SystemExit("refusing: execution-path-sha256 is missing from results.json or protocol.json")
    expected = set(EXECUTION_PATH)
    if set(res_pins) != expected or set(proto_pins) != expected:
        raise SystemExit("refusing: execution-path-sha256 does not have the exact expected file set "
                         f"{sorted(expected)}")
    if any(not isinstance(res_pins.get(n), str) or not res_pins.get(n) for n in EXECUTION_PATH):
        raise SystemExit("refusing: execution-path-sha256 has a missing or empty entry")
    if res_pins != proto_pins:
        raise SystemExit("refusing: results.json and protocol.json execution-path-sha256 differ")
    verify_execution_path(res_pins)
    rule = protocol["pass-rule"]
    finished = datetime.datetime.strptime(results["finished-at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    models = list(results["models"])
    prices = OR.live_prices(models)
    profiles = []
    for mid, r in results["models"].items():
        head = r.get("headroom") or {}
        legacy = "status" not in r
        smoke = (r.get("status") == "smoke-qualified" or (legacy and r.get("qualified") is True)) \
            and r.get("reported-models") == [mid] and r.get("identity-ok") is True
        level = "smoke-qualified" if smoke else "not-qualified"
        profiles.append({
            "id": "openrouter-" + mid.replace("/", "-"),
            "provider": "xai",
            "route-via": "openrouter",
            "model": mid,
            "qualified-for": [rule["category"]] if smoke else [],
            "qualification-level": level,
            "qualified-at": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expires": (finished + datetime.timedelta(days=rule["validity-days"])).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evidence": {
                "kind": "measured smoke calibration (hosts/grok/openrouter_calibrate.py), not the tools/calibration kit",
                "protocol-sha256": results["protocol-sha256"],
                "results-sha256": sha(cal / "results.json"),
                "coding": (f"{r['coding-passed']}/{r['coding-total']} hidden unit tests passed (rule: >= {rule['coding-min-pass']})"
                           if "coding-passed" in r else
                           f"{r['passed']}/{r['total']} public-smoke tasks passed, by category {r.get('by-category')}; "
                           f"repeat panel {r.get('repeat-matching')}/{r.get('repeat-total')}"),
                "headroom-probe": "pass" if head.get("passed") else "fail",
                **({"extra-tasks": f"{r['extra-passed']}/{r['extra-total']} user-supplied tasks passed, by category "
                                   f"{r.get('extra-by-category')}"} if r.get("extra-total") else {}),
                "reported-models": r["reported-models"],
                "identity-ok": r["identity-ok"],
                "tokens": r["tokens"],
                "cost-usd": r["cost-usd"],
                "qualification-level": level,
                "results-format": "legacy (qualified: true read as smoke-qualified)" if legacy else "status label",
            },
            "tools": [],
            "vision": False,
            "headroom-tested": ((head.get("prompt-tokens") or 0) + (head.get("completion-tokens") or 0)) if head.get("passed") else 0,
            "request-params": {"reasoning": rule["reasoning"], "temperature": 0},
            "notes": "text-only chat completion; the host applies returned files inside permitted effects",
        })
    spent = OR.spent_usd(args.spend_ledger)
    stop = OR.STOP_AT_USD
    verify_execution_path(res_pins)   # again, immediately before the policy is produced (TOCTOU, review 8)
    return {
        "host": "grok",
        "FAKE": False,
        "description": "Generated run policy for one REAL OpenRouter test run (untracked). See hosts/grok/README.md.",
        "generated-at": OR.now_iso(),
        "authorization": {
            "actor": args.actor,
            "granted": args.granted,
            "provenance": args.provenance,
            "destinations": ["openrouter (https://openrouter.ai/api/v1, transport)", "xai (model provider, via OpenRouter, xAI endpoints only)"],
            "data-classes-permitted": ["user-workspace"],
            "data-classes-forbidden": ["secrets", "vault-values", "local-only"],
            "scope": {"tasks": args.tasks, "excluded-tasks": args.excluded,  # by task only: a category grant would admit any task
                      "workspaces": [str(w) for w in args.workspace]},
        },
        "isolation": {"capability": "directory"},
        "categories": {rule["category"]: {"risk": "low", "verification": ["unittest"], "median-tokens": 12000}},
        "profiles": profiles,
        "prices": prices,
        "accounting": {"mode": "strict", "note": "usage.cost from every OpenRouter response, reserved at worst case "
                                                 "before the call, in the spend ledger " + str(args.spend_ledger)},
        "allowances": {
            "hard-cap-usd": OR.HARD_CAP_USD,
            "stop-at-usd": stop,
            "spent-at-generation-usd": spent,
            "cash-cap-per-task-usd": args.per_task_cap,
            "cash-remaining-usd": round(max(0.0, stop - spent), 6),
            "calls-limit": args.calls_limit,
            "calls-used": 0,
        },
        "economics": {"delegate-overhead-usd": 0.0},
        "fingerprint-max-age-days": rule["validity-days"],
        "human_gate": "none",
        "isolation_lower_bound": "directory",
        "calibration-source": str(cal),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--calibration", type=Path, required=True)
    ap.add_argument("--spend-ledger", type=Path, help="this user's one spend ledger (the default; a given path must be it)")
    ap.add_argument("--workspace", type=Path, nargs="+", required=True)
    ap.add_argument("--tasks", nargs="+", required=True)
    ap.add_argument("--excluded", nargs="*", default=[])
    ap.add_argument("--actor", required=True)
    ap.add_argument("--granted", required=True)
    ap.add_argument("--provenance", required=True)
    ap.add_argument("--per-task-cap", type=float, default=0.50)
    ap.add_argument("--calls-limit", type=int, default=3)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    if args.out.resolve().is_relative_to(ROOT):
        print("refusing to write a run policy inside the repository; keep it untracked elsewhere", file=sys.stderr)
        return 2
    args.spend_ledger, prob = OR.spend_ledger_problem(args.spend_ledger)
    if prob:
        print(f"refusing: {prob}", file=sys.stderr)
        return 2
    doc = build(args)
    args.out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"run policy written: {args.out} (sha256 {sha(args.out)})")
    for p in doc["profiles"]:
        print(f"  {p['id']}: {p['qualification-level']} for {p['qualified-for']}, headroom-tested {p['headroom-tested']}, "
              f"price in/out ${doc['prices'][p['model']]['input-per-mtok']}/${doc['prices'][p['model']]['output-per-mtok']} per MTok (bound)")
    print(f"  allowance: ${doc['allowances']['cash-remaining-usd']} remaining of stop-at ${doc['allowances']['stop-at-usd']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
