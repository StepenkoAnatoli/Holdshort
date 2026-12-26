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

The policy carries what the Grok host's gates require (hosts/grok/README.md):
  * identity (Gate 2): each profile declares id, harness, provider, model, revision and
    config-revision, and its fingerprint records the same tuple as qualified-identity. The model
    and revision come from the calibration run (the requested model and what OpenRouter reported);
    the harness is the dispatcher that sends (HARNESS); config-revision hashes the request
    parameters, the absence of tools and dispatch.py's OUTPUT_CONTRACT, which is what it sends.
  * verifiers (Gate 3): for every verification name of the granted category, the complete permitted
    invocations (whole-suite unittest runs; no filter or extra argument), matching
    hosts/grok/run_checks.py (python3 commands, run without a shell, pass on exit 0). A completed pass
    is advisory, not independently verified: the tests run in the same interpreter as the workspace
    code, which can forge the result, so a human approves the work (run_checks.py, README).
  * economics (Gate 5): the lead-direct profile that every delegation is compared against. The
    operator chooses it: --lead-model, --lead-input-per-mtok, --lead-output-per-mtok and
    --direct-max-tokens are required, with no defaults. A missing or invalid value, or a lead
    model that is also a calibrated model, refuses with exit 2 before any price fetch or write.
    The lead profile is written without a capability fingerprint (nothing here measured it), so
    Gate 5 finds direct *unavailable* (the lead fails Gates 1-4) and records that on the delegate;
    a lead takes part in the comparison only once the operator adds its own evidence.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import math
import re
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
HARNESS = "holdshort-grok-dispatch (hosts/grok/dispatch.py --real-openrouter, OpenRouter chat completions)"
# Gate 3 contracts: the complete permitted invocations (any extra argument, such as a -k filter, fails Gate 3),
# as hosts/grok/run_checks.py runs a check: shlex-split, python3 only, no shell, pass on exit 0. Each runs the
# whole discovered suite. A completed pass is advisory, not independently verified (see run_checks.py).
VERIFIERS = {"unittest": {"argv": [["python3", "-m", "unittest"],
                                   ["python3", "-m", "unittest", "discover"],
                                   ["python3", "-m", "unittest", "discover", "-s", "tests"],
                                   ["python3", "-m", "unittest", "discover", "-s", "tests", "-v"]],
                          "expect": "exit 0",
                          "note": "hosts/grok/run_checks.py runs python3 commands without a shell; exit 0 passes; "
                                  "only these whole-suite invocations satisfy unittest; a completed pass is advisory, "
                                  "not independently verified: a human approves the work"}}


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


def lead_args_problem(args):
    """Why the operator's lead choice is unusable, or None. Checked before any price fetch or write."""
    m = args.lead_model
    if not isinstance(m, str) or not m.strip() or m != m.strip() or any(c.isspace() for c in m):
        return "--lead-model must be a non-empty model id without spaces"
    for name in ("lead_input_per_mtok", "lead_output_per_mtok"):
        v = getattr(args, name)
        if not (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0):
            return f"--{name.replace('_', '-')} must be a finite price >= 0 (USD per million tokens)"
    d = args.direct_max_tokens
    if not (isinstance(d, int) and not isinstance(d, bool) and d >= 0):
        return "--direct-max-tokens must be an integer >= 0"
    return None


def _config_revision(params: dict) -> str:
    """What the dispatcher sends besides the prompt: request parameters, no tools, the output contract."""
    spec_d = importlib.util.spec_from_file_location("grok_dispatch_for_policy", HERE / "dispatch.py")
    D = importlib.util.module_from_spec(spec_d)
    spec_d.loader.exec_module(D)
    cfg = {"request-params": params, "tools": [], "output-contract": D.OUTPUT_CONTRACT}
    return "sha256:" + hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def identity_fields(pid: str, mid: str, reported, finished: str, params: dict) -> dict:
    """The profile's declared identity and the fingerprint's qualified-identity (the same tuple at generation)."""
    rev = "openrouter-reported " + (",".join(reported) if isinstance(reported, list) and reported else "nothing") \
          + f" at calibration {finished}"
    ident = {"harness": HARNESS, "revision": rev, "config-revision": _config_revision(params)}
    return {**ident, "qualified-identity": {"host-profile-id": pid, "harness": HARNESS, "provider": "xai",
                                            "model-id": mid, "revision": rev,
                                            "config-revision": ident["config-revision"]}}


def build(args) -> dict:
    cal = args.calibration
    results = json.loads((cal / "results.json").read_text(encoding="utf-8"))
    protocol = json.loads((cal / "protocol.json").read_text(encoding="utf-8"))
    # a run cut short (its budget, ^C, an error) keeps its results but qualifies no model, one it finished included
    # (break test of 77f302e, item 5). Every results.json of the pinned calibration code says so itself
    if results.get("complete") is not True or "stopped" in results:
        raise SystemExit("refusing: results.json is of an incomplete run (it does not say complete: true), which qualifies no model")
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
    # the request settings the calibration used: PROTOCOL-66 keeps them under "request" (temperature with them); an
    # older protocol kept reasoning in its pass-rule and sent temperature 0 (Codex on ba7a119, P2)
    # a request block is taken only whole and well formed: a reasoning object, a finite number as temperature, and no
    # pass-rule.reasoning that contradicts it (break test of 81b2419, K5)
    request = protocol.get("request")
    if request is not None:
        if not isinstance(request, dict) or not isinstance(request.get("reasoning"), dict):
            raise SystemExit("refusing: protocol.json's request block has no reasoning object")
        temp = request.get("temperature")
        if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not math.isfinite(temp):
            raise SystemExit("refusing: protocol.json's request temperature is not a finite number")
        if "reasoning" in rule and rule["reasoning"] != request["reasoning"]:
            raise SystemExit("refusing: protocol.json's request.reasoning and pass-rule.reasoning differ")
        req_params = {"reasoning": request["reasoning"], "temperature": temp}
    elif isinstance(rule.get("reasoning"), dict):
        req_params = {"reasoning": rule["reasoning"], "temperature": 0}
    else:
        raise SystemExit("refusing: protocol.json names no reasoning setting (request.reasoning or pass-rule.reasoning)")
    finished = datetime.datetime.strptime(results["finished-at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    models = list(results["models"])
    if args.lead_model in models:
        print(f"refusing: --lead-model {args.lead_model} is also a calibrated model; the lead works direct only and "
              "its operator price would replace the live one", file=sys.stderr)
        raise SystemExit(2)
    prices = OR.live_prices(models)
    profiles = []
    for mid, r in results["models"].items():
        head = r.get("headroom") or {}
        legacy = "status" not in r
        smoke = (r.get("status") == "smoke-qualified" or (legacy and r.get("qualified") is True)) \
            and r.get("reported-models") == [mid] and r.get("identity-ok") is True
        level = "smoke-qualified" if smoke else "not-qualified"
        pid = "openrouter-" + mid.replace("/", "-")
        params = dict(req_params)
        profiles.append({
            "id": pid,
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
                "calibration-label": r.get("status"),   # needs-review is no qualification either
                "results-format": "legacy (qualified: true read as smoke-qualified)" if legacy else "status label",
            },
            "tools": [],
            "vision": False,
            "headroom-tested": ((head.get("prompt-tokens") or 0) + (head.get("completion-tokens") or 0)) if head.get("passed") else 0,
            "request-params": params,
            **identity_fields(pid, mid, r.get("reported-models"), results["finished-at"], params),
            "notes": "text-only chat completion; the host applies returned files inside permitted effects",
        })
    lead_id = "lead-" + re.sub(r"[^A-Za-z0-9._-]+", "-", args.lead_model)
    profiles.append({"id": lead_id, "provider": args.lead_model.split("/")[0] if "/" in args.lead_model else "operator",
                     "model": args.lead_model,
                     "notes": "lead-direct profile chosen by the operator (Gate 5 compares every delegation against "
                              "direct in it); never a delegate candidate, never dispatched"})
    prices[args.lead_model] = {"input-per-mtok": args.lead_input_per_mtok, "output-per-mtok": args.lead_output_per_mtok,
                               "source": "operator: --lead-input-per-mtok / --lead-output-per-mtok"}
    generated = OR.now_iso()   # before the ledger is read: what is spent from here on counts against the policy (policy_problem)
    spent = OR.spent_usd(args.spend_ledger)
    stop = OR.STOP_AT_USD
    verify_execution_path(res_pins)   # again, immediately before the policy is produced (TOCTOU, review 8)
    return {
        "host": "grok",
        "FAKE": False,
        "description": "Generated run policy for one REAL OpenRouter test run (untracked). See hosts/grok/README.md.",
        "generated-at": generated,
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
        "verifiers": VERIFIERS,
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
        "economics": {"delegate-overhead-usd": 0.0, "lead-direct-profile": lead_id,
                      "direct-max-tokens": args.direct_max_tokens},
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
    # Gate 5's lead: the operator's choice at run time, no defaults (exit 2 when missing or invalid)
    ap.add_argument("--lead-model", required=True, help="model id of the lead that would work direct")
    ap.add_argument("--lead-input-per-mtok", type=float, required=True, help="the lead's input price, USD per MTok")
    ap.add_argument("--lead-output-per-mtok", type=float, required=True, help="the lead's output price, USD per MTok")
    ap.add_argument("--direct-max-tokens", type=int, required=True,
                    help="tokens up to which direct in the lead is suitable (Gate 5)")
    args = ap.parse_args()
    prob = lead_args_problem(args)
    if prob:
        print(f"refusing: {prob}", file=sys.stderr)
        return 2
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
        if p["id"] == doc["economics"]["lead-direct-profile"]:
            print(f"  {p['id']}: lead-direct ({p['model']}), operator price in/out ${args.lead_input_per_mtok}/"
                  f"${args.lead_output_per_mtok} per MTok, direct-max-tokens {args.direct_max_tokens}")
            continue
        print(f"  {p['id']}: {p['qualification-level']} for {p['qualified-for']}, headroom-tested {p['headroom-tested']}, "
              f"price in/out ${doc['prices'][p['model']]['input-per-mtok']}/${doc['prices'][p['model']]['output-per-mtok']} per MTok (bound)")
    print(f"  allowance: ${doc['allowances']['cash-remaining-usd']} remaining of stop-at ${doc['allowances']['stop-at-usd']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
