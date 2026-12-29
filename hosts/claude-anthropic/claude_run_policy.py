#!/usr/bin/env python3
"""A run policy for dispatch.py from finished Claude smoke calibrations, one or several (calibrate66_claude.py policy; offline).

The counterpart of hosts/grok/openrouter_run_policy.py, whose verifiers and lead rules it takes from that file's verified source
(loading the module would read and run openrouter.py from disk). It refuses
a run that is not complete, or that was made under another protocol or other code than the launcher has verified now. Only the
label "smoke-qualified" puts the category in a profile's qualified-for; needs-review, not-qualified and invalid-run never do.
Prices are the pinned ones (tools/prices-3.json), the allowance is what this user's Anthropic spend ledger leaves of the
stop-at, and the authorization is what the operator states. The policy is written to a new file outside the repository.
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import json
import math
import re
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_VERIFIED = globals().get("HOLDSHORT_VERIFIED_SOURCES")  # set by calibrate66_claude.py
HARNESS = "holdshort-grok-dispatch (hosts/grok/dispatch.py --real-openrouter, Anthropic Messages API)"
TIME = "%Y-%m-%dT%H:%M:%SZ"


def _load(rel: str):
    mod = types.ModuleType("claude_policy_" + Path(rel).stem)
    mod.__file__ = str(ROOT / rel)
    mod.HOLDSHORT_VERIFIED_SOURCES = _VERIFIED
    exec(compile(_VERIFIED[rel], mod.__file__, "exec"), mod.__dict__)
    return mod


def _refuse(why: str):
    raise SystemExit(f"refusing: {why}")


def grok_rules() -> types.SimpleNamespace:
    """VERIFIERS and lead_args_problem of openrouter_run_policy.py: these two definitions of the verified source, nothing else
    of it, are run."""
    names = ("VERIFIERS", "lead_args_problem")
    tree = ast.parse(_VERIFIED["hosts/grok/openrouter_run_policy.py"])
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names
                 or isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)]
    found = {"math": math}
    exec(compile(tree, "openrouter_run_policy.py (verified)", "exec"), found)
    return types.SimpleNamespace(**{n: found[n] for n in names})


def config_revision() -> str:
    """openrouter_run_policy._config_revision({}): what dispatch.py sends besides the prompt. dispatch.py is not pinned, so it is
    read as data and never run: its OUTPUT_CONTRACT must be one plain string constant, bound once."""
    try:
        tree = ast.parse((ROOT / "hosts/grok/dispatch.py").read_bytes())
    except (OSError, SyntaxError, ValueError) as exc:
        _refuse(f"hosts/grok/dispatch.py cannot be read ({exc})")
    bound = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "OUTPUT_CONTRACT" and not isinstance(n.ctx, ast.Load)]
    given = [n.value for n in tree.body if isinstance(n, ast.Assign) and n.targets == bound]
    if len(given) != 1 or not isinstance(given[0], ast.Constant) or type(given[0].value) is not str:
        _refuse("OUTPUT_CONTRACT in hosts/grok/dispatch.py is not one plain string constant")
    cfg = {"request-params": {}, "tools": [], "output-contract": given[0].value}
    return "sha256:" + hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def read_run(cal: Path, launch: dict) -> tuple[dict, str]:
    """(results, their sha256) of a complete run under the pinned protocol."""
    try:
        raw, protocol = (cal / "results.json").read_bytes(), (cal / "protocol.json").read_bytes()
        results = json.loads(raw)
    except (OSError, ValueError, RecursionError) as exc:
        _refuse(f"the run in {cal} cannot be read ({exc})")
    if not isinstance(results, dict) or results.get("complete") is not True or "stopped" in results:
        _refuse("results.json is of an incomplete run (it does not say complete: true), which qualifies no model")
    if protocol != launch["protocol-bytes"] or results.get("protocol-sha256") != launch["protocol-sha256"]:
        _refuse("the run was not made under the pinned PROTOCOL-66-CLAUDE")
    if results.get("execution-path-sha256") != launch["protocol"]["execution-path-sha256"]:
        _refuse("the run was not made with the pinned execution path")
    models = results.get("models")
    if not isinstance(models, dict) or not models or set(models) - set(launch["protocol"]["models"]) or not all(
            isinstance(r, dict) and isinstance(r.get("headroom"), dict) for r in models.values()):
        _refuse("results.json does not hold the protocol's models")
    return results, hashlib.sha256(raw).hexdigest()


def profile(model: str, r: dict, results: dict, results_sha: str, rule: dict, config: str) -> dict:
    finished = datetime.datetime.strptime(results["finished-at"], TIME)
    smoke = (r.get("status") == "smoke-qualified" and r.get("label") == "smoke-qualified" and r.get("complete") is True
             and r.get("reported-models") == [model] and r.get("identity-ok") is True and r["headroom"].get("passed") is True)
    level = "smoke-qualified" if smoke else "not-qualified"
    pid = "anthropic-" + model
    identity = {"harness": HARNESS, "revision": f"anthropic-reported {','.join(r['reported-models'])} at calibration "
                f"{results['finished-at']}", "config-revision": config}
    head = r["headroom"]
    return {"id": pid, "provider": "anthropic", "route-via": "anthropic-api", "model": model,
            "qualified-for": [rule["category"]] if smoke else [], "qualification-level": level,
            "qualified-at": finished.strftime(TIME),
            "expires": (finished + datetime.timedelta(days=rule["validity-days"])).strftime(TIME),
            "evidence": {"kind": "measured smoke calibration (hosts/claude-anthropic/calibrate66_claude.py), not the "
                                 "tools/calibration kit",
                         "protocol-sha256": results["protocol-sha256"], "results-sha256": results_sha,
                         "coding": f"{r['passed']}/{r['total']} public-smoke tasks passed, by category {r['by-category']}; "
                                   f"repeat panel {r['repeat-matching']}/{r['repeat-total']}",
                         "headroom-probe": "pass" if head.get("passed") is True else "fail",
                         "reported-models": r["reported-models"], "identity-ok": r["identity-ok"], "tokens": r["tokens"],
                         "cost-usd": r["cost-usd"], "qualification-level": level, "calibration-label": r.get("status"),
                         "replies-cut-at-max-tokens": r["cut-replies"], "replies-refused": r["refused-replies"]},
            "tools": [], "vision": False,
            "headroom-tested": head["prompt-tokens"] + head["completion-tokens"] if smoke else 0,
            "request-params": {},   # a Claude call carries none
            **identity, "qualified-identity": {"host-profile-id": pid, "provider": "anthropic", "model-id": model, **identity},
            "notes": "text-only message; the host applies returned files inside permitted effects"}


def build(args, launch: dict, G, CA) -> dict:
    runs, models = [read_run(cal, launch) for cal in args.calibration], []
    for results, _sha in runs:
        for m in results["models"]:
            if m in models:
                _refuse(f"{m} is in more than one of the runs; a policy takes one result per model, so name the one that counts")
            models.append(m)
    if args.lead_model in models:
        _refuse(f"--lead-model {args.lead_model} is also a calibrated model; the lead works direct only")
    rule = launch["protocol"]["pass-rule"]
    try:
        config = config_revision()
        profiles = [profile(m, r, results, results_sha, rule, config) for results, results_sha in runs
                    for m, r in results["models"].items()]
    except (KeyError, TypeError, ValueError) as exc:
        _refuse(f"results.json is malformed ({type(exc).__name__}: {exc})")
    prices = {m: {**CA.pinned_rates(m, 0), "source": "tools/prices-3.json"} for m in models}
    lead = "lead-" + re.sub(r"[^A-Za-z0-9._-]+", "-", args.lead_model)
    profiles.append({"id": lead, "provider": "operator", "model": args.lead_model,
                     "notes": "lead-direct profile chosen by the operator (Gate 5 compares every delegation against direct in "
                              "it); never a delegate candidate, never dispatched"})
    prices[args.lead_model] = {"input-per-mtok": args.lead_input_per_mtok, "output-per-mtok": args.lead_output_per_mtok,
                               "source": "operator: --lead-input-per-mtok / --lead-output-per-mtok"}
    generated = CA.now_iso()   # before the ledger is read: what is spent from here on counts against the policy
    prices["fetched-at"] = generated
    ledger, why = CA.spend_ledger_problem(args.spend_ledger)
    why = why or CA.ledger_account_problem(ledger)
    if why:
        _refuse(why)
    spent = CA.spent_usd(ledger)
    cost = sum(r["cost-usd"] for results, _sha in runs for r in results["models"].values())
    if round(cost * CA.MICRO) > round(spent * CA.MICRO):
        print(f"WARNING: the runs cost ${cost:.6f}, more than the ${spent:.6f} in this ledger. It is not the one they were paid "
              "from, or it is not whole.")
    return {
        "host": "grok", "FAKE": False,
        "description": "Generated run policy for one REAL test run of Claude profiles on Anthropic's API (untracked). See "
                       "hosts/claude-anthropic/README.md.",
        "generated-at": generated,
        "authorization": {"actor": args.actor, "granted": args.granted, "provenance": args.provenance,
                          "destinations": ["anthropic (https://api.anthropic.com, model provider, direct API)"],
                          "data-classes-permitted": ["user-workspace"],
                          "data-classes-forbidden": ["secrets", "vault-values", "local-only"],
                          "scope": {"tasks": args.tasks, "excluded-tasks": args.excluded,
                                    "workspaces": [str(w) for w in args.workspace]}},
        "isolation": {"capability": "directory"},
        "categories": {rule["category"]: {"risk": "low", "verification": ["unittest"], "median-tokens": 12000}},
        "verifiers": G.VERIFIERS, "profiles": profiles, "prices": prices,
        "accounting": {"mode": "strict", "note": "tokens x the pinned price (Anthropic reports no cost), reserved at worst case "
                                                 f"before the call, in the spend ledger {ledger}"},
        "allowances": {"hard-cap-usd": CA.HARD_CAP_USD, "stop-at-usd": CA.STOP_AT_USD, "spent-at-generation-usd": spent,
                       "cash-cap-per-task-usd": args.per_task_cap,
                       "cash-remaining-usd": round(max(0.0, CA.STOP_AT_USD - spent), 6),
                       "calls-limit": args.calls_limit, "calls-used": 0},
        "economics": {"delegate-overhead-usd": 0.0, "lead-direct-profile": lead, "direct-max-tokens": args.direct_max_tokens},
        "fingerprint-max-age-days": rule["validity-days"], "human_gate": "none", "isolation_lower_bound": "directory",
        "calibration-source": [str(cal) for cal in args.calibration]}


def main(argv, launch: dict | None = None) -> int:
    if launch is None or _VERIFIED is None:
        raise SystemExit("refusing: start this with hosts/claude-anthropic/calibrate66_claude.py, the trusted launcher")
    ap = argparse.ArgumentParser(prog="calibrate66_claude.py policy")
    ap.add_argument("--calibration", type=Path, nargs="+", required=True, help="the --out folders of the runs")
    ap.add_argument("--spend-ledger", type=Path, help="this user's Anthropic spend ledger (the default; no other is taken)")
    ap.add_argument("--workspace", type=Path, nargs="+", required=True)
    ap.add_argument("--tasks", nargs="+", required=True)
    ap.add_argument("--excluded", nargs="*", default=[])
    for name in ("--actor", "--granted", "--provenance"):
        ap.add_argument(name, required=True)
    ap.add_argument("--per-task-cap", type=float, default=0.50)
    ap.add_argument("--calls-limit", type=int, default=3)
    ap.add_argument("--out", type=Path, required=True, help="a new file outside the repository")
    ap.add_argument("--lead-model", required=True, help="model id of the lead that would work direct (Gate 5)")
    ap.add_argument("--lead-input-per-mtok", type=float, required=True)
    ap.add_argument("--lead-output-per-mtok", type=float, required=True)
    ap.add_argument("--direct-max-tokens", type=int, required=True)
    args = ap.parse_args(argv[1:])
    G, CA = grok_rules(), _load("hosts/claude-anthropic/claude_anthropic.py")
    why = G.lead_args_problem(args)
    if why:
        _refuse(why)
    if args.out.resolve().is_relative_to(ROOT):
        _refuse("a run policy stays outside the repository, untracked")
    try:
        text = json.dumps(build(args, launch, G, CA), indent=2) + "\n"
        with open(args.out, "x", encoding="utf-8") as fh:   # never over a file, or through a link, that is there already
            fh.write(text)
    except (CA.BudgetError, OSError) as exc:
        _refuse(str(exc))
    doc = json.loads(text)
    print(f"run policy written: {args.out} (sha256 {hashlib.sha256(text.encode()).hexdigest()})")
    for p in doc["profiles"][:-1]:
        print(f"  {p['id']}: {p['qualification-level']} for {p['qualified-for']}, headroom-tested {p['headroom-tested']}")
    print(f"  allowance: ${doc['allowances']['cash-remaining-usd']} left of the stop-at ${doc['allowances']['stop-at-usd']}")
    return 0
