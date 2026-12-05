#!/usr/bin/env python3
"""Bound dispatcher for the Grok host adapter: one request to a LOOPBACK MOCK by default,
or, only with --real-openrouter (see REAL mode below), one request to OpenRouter.

It refuses, before any request leaves and before any process starts, unless:
  * --base-url is plain http on 127.0.0.1 or [::1] (there is no default; without
    --real-openrouter no real xAI or OpenRouter URL is accepted);
  * the brief and policy load (same bounds as route.py) and, decided again now, give a
    route other than blocked (gates.md binding item 3: recheck immediately before dispatch);
  * the decision file equals that fresh decision, including its decision-sha256 over
    brief + policy + decision (a changed brief, policy or decision is refused);
  * the decision hash is not already in --ledger (replay is refused; the hash is
    recorded before the send, so a failed send still consumes it).
The send runs as a child under hosts/grok/route.py supervise() (tools/host_watchdog.py
--cleanup-on-exit) and ignores proxy settings. Exit 0 sent, 3 refused, other non-zero
the supervised send failed.

REAL mode (off by default) needs --real-openrouter, the exact base URL
https://openrouter.ai/api/v1, a non-FAKE policy whose authorization names destinations
openrouter AND xai, OPENROUTER_API_KEY in the environment, --spend-ledger and --request-log.
It keeps every check above and adds the money check: max_tokens is set so the worst case
(conservative prompt estimate x input price + max_tokens x output price, at the dearest xAI
endpoint) stays within the decision's reservation, and the call is refused when that worst case
plus the spend ledger would pass the policy's stop-at (never above hosts/grok/openrouter.py
STOP_AT_USD / HARD_CAP_USD). The transport is hosts/grok/openrouter.py (key from env only).
"""
from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DECISION_MAX_BYTES = 64 * 1024
SOURCE_MAX_BYTES = 64 * 1024
MIN_COMPLETION_TOKENS = 2000
REFUSED = 3
OUTPUT_CONTRACT = (
    "Return every file you create in this exact form, one block per file:\n"
    "=== FILE: <relative path> ===\n<full file content>\n=== END FILE ===\n"
    "Use only these relative paths or directories: {effects}. Files outside them are discarded. "
    "Standard library only; the code must not use the network or credentials. "
    "After the blocks, add at most three lines of summary.")


_MODULES: dict = {}


def _load(name: str, file: str):
    if name not in _MODULES:
        spec = importlib.util.spec_from_file_location(name, HERE / file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MODULES[name] = module
    return _MODULES[name]


def loopback_problem(url: str):
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError as exc:
        return f"base URL is not a URL: {exc}"
    if u.scheme != "http":
        return "base URL must be plain http to a loopback mock (real endpoints are out of scope)"
    if u.username or u.password or u.query or u.fragment or u.path not in ("", "/"):
        return "base URL must be http://127.0.0.1:<port> with nothing else"
    try:
        ip = ipaddress.ip_address(u.hostname or "")
    except ValueError:
        return f"base URL host {u.hostname!r} is not a loopback IP literal (names are refused)"
    if not ip.is_loopback or str(ip) not in ("127.0.0.1", "::1"):
        return f"base URL host {u.hostname} is not 127.0.0.1 or ::1"
    if port is None:
        return "base URL needs an explicit port"
    return None


def _ledger_has(path: Path, h: str) -> bool:
    if not path.exists():
        return False
    return h in {line.strip() for line in path.read_text(encoding="utf-8").splitlines()}


def _reserve(path: Path, h: str) -> bool:
    """Atomically check and record the decision hash. False when it was already used."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as fh:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
        except ImportError:  # no flock on this platform: check-then-append, not atomic
            pass
        fh.seek(0)
        if h in {line.strip() for line in fh.read().splitlines()}:
            return False
        fh.write(h + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return True


def real_policy_problem(policy: dict):
    OR = _load("grok_openrouter", "openrouter.py")
    if policy.get("FAKE") is not False and policy.get("FAKE") is not None:
        return "a FAKE policy cannot authorize a real dispatch"
    auth = policy.get("authorization")
    dests = auth.get("destinations") if isinstance(auth, dict) else None
    firsts = {d.split()[0].lower() for d in dests if isinstance(d, str) and d.split()} if isinstance(dests, list) else set()
    missing = [d for d in ("openrouter", "xai") if d not in firsts]
    if missing:
        return f"real mode needs authorization destinations openrouter and xai; missing: {', '.join(missing)}"
    al = policy.get("allowances") if isinstance(policy.get("allowances"), dict) else {}
    stop = al.get("stop-at-usd")
    if not (isinstance(stop, (int, float)) and not isinstance(stop, bool) and 0 < stop <= OR.STOP_AT_USD):
        return f"real mode needs allowances.stop-at-usd in (0, {OR.STOP_AT_USD}]"
    if not OR.has_key():
        return f"{OR.KEY_ENV} is not set"
    return None


def verify(args) -> tuple[dict | None, dict | None, str | None]:
    """Return (brief, decision, None) when dispatch may proceed, else (None, None, reason)."""
    route, br = _load("grok_route", "route.py"), _load("grok_brief_route", "brief_route.py")
    if args.real_openrouter:
        OR = _load("grok_openrouter", "openrouter.py")
        if args.base_url.rstrip("/") != OR.OPENROUTER_BASE:
            return None, None, f"real mode accepts only the base URL {OR.OPENROUTER_BASE}"
        if args.spend_ledger is None or args.request_log is None:
            return None, None, "real mode needs --spend-ledger and --request-log"
    else:
        prob = loopback_problem(args.base_url)
        if prob:
            return None, None, prob
    policy, err = route.load_host_policy(args.policy)
    if policy is None:
        return None, None, err
    if args.real_openrouter:
        prob = real_policy_problem(policy)
        if prob:
            return None, None, prob
    try:
        brief = br.load_brief(args.brief)
    except br.BriefError as exc:
        return None, None, f"brief unusable (Gate 1): {exc}"
    try:
        given = br.load_json_bounded(args.decision, "decision", DECISION_MAX_BYTES)
    except br.BriefError as exc:
        return None, None, f"no valid decision: {exc}"
    fresh = br.decide(brief, policy)
    if fresh["route"] == "blocked":
        f = fresh["first-failing-gate"]
        return None, None, f"the current brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if given.get("route") == "blocked" or given.get("decision-sha256") != br.binding_hash(brief, policy, given):
        return None, None, "decision hash does not match the current brief, policy and decision (tampered, substituted or stale)"
    if br.canonical(given) != br.canonical(fresh):
        return None, None, "decision differs from a fresh decision on the current brief and policy (stale or tampered)"
    if _ledger_has(args.ledger, given["decision-sha256"]):
        return None, None, f"decision {given['decision-sha256']} was already used (replay refused)"
    args.policy_doc = policy
    return brief, given, None


def source_attachments(brief: dict) -> list[tuple[str, str]]:
    """Text of each brief source that is a file inside the workspace (bounded, secret-scanned)."""
    br = _load("grok_brief_route", "brief_route.py")
    ws = Path(brief["workspace"]).resolve()
    out = []
    for s in brief["sources"]:
        if br.path_problem(brief["workspace"], s):
            continue
        p = (ws / s).resolve()
        if not (p.is_relative_to(ws) and p.is_file()) or p.stat().st_size > SOURCE_MAX_BYTES:
            continue
        text = p.read_text(encoding="utf-8", errors="strict")
        found = br.secret_classes({"content": text})
        if found:
            raise ValueError(f"source {s} holds a secret-shaped value ({', '.join(found)}); not sent")
        out.append((s, text))
    return out


def payload_for(brief: dict, dec: dict, real: bool = False, profile: dict | None = None) -> dict:
    checks = "\n".join(f"- {c['command']}  => {c['expect']}" for c in brief["acceptanceChecks"])
    user = f"{brief['objective']}\n\nAcceptance checks:\n{checks}"
    if brief.get("nonGoals"):
        user += "\n\nNon-goals:\n" + "\n".join(f"- {g}" for g in brief["nonGoals"])
    for name, text in source_attachments(brief):
        user += f"\n\nSource file {name}:\n```\n{text}\n```"
    system = (f"Holdshort-routed task {dec['task-id']} (decision {dec['decision-sha256']}). "
              "Work only inside the declared workspace.")
    if real:
        system += "\n" + OUTPUT_CONTRACT.format(effects=", ".join(brief["permittedEffects"]))
    body = {"model": dec["profile-model"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if real:
        params = (profile or {}).get("request-params")
        if isinstance(params, dict):
            body.update({k: v for k, v in params.items() if k in ("reasoning", "temperature")})
    else:
        body["metadata"] = {"holdshort-decision-sha256": dec["decision-sha256"], "task-id": dec["task-id"]}
    return body


def real_plan(args, brief: dict, dec: dict):
    """(body, price, None) with max_tokens fitted to the reservation and the spend ledger, else (None, None, reason)."""
    OR = _load("grok_openrouter", "openrouter.py")
    policy = args.policy_doc
    profile = next((p for p in policy.get("profiles", []) if isinstance(p, dict) and p.get("id") == dec["profile"]), None)
    price = (policy.get("prices") or {}).get(dec["profile-model"])
    if profile is None or not isinstance(price, dict):
        return None, None, "no profile or live price for the decided model"
    try:
        body = payload_for(brief, dec, real=True, profile=profile)
    except (OSError, ValueError) as exc:
        return None, None, str(exc)
    overhead = (policy.get("economics") or {}).get("delegate-overhead-usd", 0)
    reservation = dec["all-in-bound-usd"] - overhead
    est = OR.prompt_tokens_estimate(body)
    body["max_tokens"] = OR.max_tokens_within(reservation, est, price)
    if body["max_tokens"] < MIN_COMPLETION_TOKENS:
        return None, None, (f"reservation ${reservation:.6f} leaves {body['max_tokens']} completion tokens after a "
                            f"{est}-token prompt estimate (< {MIN_COMPLETION_TOKENS})")
    worst = OR.worst_case_usd(est, body["max_tokens"], price)
    prob = OR.budget_problem(args.spend_ledger, worst, policy["allowances"]["stop-at-usd"])
    if prob:
        return None, None, prob
    args.plan_note = (f"max_tokens {body['max_tokens']} (prompt estimate {est}); worst case ${worst:.6f} within the "
                      f"reservation ${reservation:.6f}; spent so far ${OR.spent_usd(args.spend_ledger):.6f}")
    return body, price, None


def send_child_real(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--send-child", type=Path, required=True)
    ap.add_argument("--real-openrouter", action="store_true", required=True)
    ap.add_argument("--price", type=Path, required=True)
    ap.add_argument("--stop-at", type=float, required=True)
    ap.add_argument("--spend-ledger", type=Path, required=True)
    ap.add_argument("--request-log", type=Path, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--response-out", type=Path, required=True)
    a = ap.parse_args(argv)
    OR = _load("grok_openrouter", "openrouter.py")
    body = json.loads(a.send_child.read_text(encoding="utf-8"))
    price = json.loads(a.price.read_text(encoding="utf-8"))
    try:
        r = OR.chat(body, price, ledger=a.spend_ledger, request_log=a.request_log, kind="dispatch",
                    label=a.label, stop_at=a.stop_at)
    except OR.BudgetError as exc:
        a.response_out.write_text(json.dumps({"refused": str(exc)}), encoding="utf-8")
        return 6
    a.response_out.write_text(json.dumps(r), encoding="utf-8")
    return 0 if r["status"] == 200 else 5


def send_child(argv) -> int:
    if "--real-openrouter" in argv:
        return send_child_real(argv)
    ap = argparse.ArgumentParser()
    ap.add_argument("--send-child", type=Path, required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--response-out", type=Path, required=True)
    a = ap.parse_args(argv)
    prob = loopback_problem(a.base_url)
    if prob:
        print(f"REFUSED in child: {prob}", file=sys.stderr)
        return REFUSED
    data = a.send_child.read_bytes()
    req = urllib.request.Request(a.base_url.rstrip("/") + "/v1/chat/completions", data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
    try:
        with opener.open(req, timeout=10) as resp:
            body = resp.read(1024 * 1024)
            status = resp.status
    except OSError as exc:
        a.response_out.write_text(json.dumps({"error": str(exc)}), encoding="utf-8")
        return 5
    a.response_out.write_bytes(body)
    return 0 if status == 200 else 5


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--send-child"]:
        return send_child(argv)
    ap = argparse.ArgumentParser(description="Dispatch one bound decision to a loopback MOCK endpoint (default) or, with --real-openrouter, to OpenRouter.")
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--policy", type=Path, required=True)
    ap.add_argument("--decision", type=Path, required=True)
    ap.add_argument("--base-url", required=True, help="http://127.0.0.1:<port> of hosts/grok/mock_xai.py (no default)")
    ap.add_argument("--ledger", type=Path, required=True, help="used decision hashes, one per line")
    ap.add_argument("--state-dir", type=Path, required=True, help="watchdog state, payload and response files")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--real-openrouter", action="store_true",
                    help="REAL mode: one call to https://openrouter.ai/api/v1 (off by default; see the module doc)")
    ap.add_argument("--spend-ledger", type=Path, help="real mode: spend ledger (JSON lines)")
    ap.add_argument("--request-log", type=Path, help="real mode: redacted request log (JSON lines)")
    args = ap.parse_args(argv)

    brief, dec, why = verify(args)
    body = price = None
    if why is None and args.real_openrouter:
        body, price, why = real_plan(args, brief, dec)
    if why is None and not _reserve(args.ledger, dec["decision-sha256"]):
        why = f"decision {dec['decision-sha256']} was already used (replay refused)"
    if why is not None:
        print(f"REFUSED: {why}")
        print("No request sent; no process started.")
        return REFUSED

    route = _load("grok_route", "route.py")
    args.state_dir.mkdir(parents=True, exist_ok=True)
    payload = args.state_dir / "payload.json"
    response = args.state_dir / "response.json"
    if args.real_openrouter:
        return dispatch_real(args, route, dec, body, price, payload, response)
    payload.write_text(json.dumps(payload_for(brief, dec), indent=2), encoding="utf-8")
    print(f"Dispatching decision {dec['decision-sha256']} for {dec['task-id']} to {args.base_url} (MOCK only)", flush=True)
    rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--send-child", str(payload),
                          "--base-url", args.base_url, "--response-out", str(response)],
                         f"grok-dispatch-{dec['task-id']}", args.state_dir / "watchdog-state.json", args.timeout)
    if rc != 0:
        print(f"Supervised send failed: rc={rc}")
        return rc
    try:
        reply = json.loads(response.read_text(encoding="utf-8"))
        content = reply["choices"][0]["message"]["content"]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        print(f"Response unreadable: {exc}")
        return 4
    print(f"Response ({'MOCK' if reply.get('mock') is True else 'NOT marked MOCK'}): {content}")
    return 0 if reply.get("mock") is True else 4


def dispatch_real(args, route, dec, body, price, payload: Path, response: Path) -> int:
    payload.write_text(json.dumps(body, indent=2), encoding="utf-8")
    price_file = args.state_dir / "price.json"
    price_file.write_text(json.dumps(price), encoding="utf-8")
    print(f"Dispatching decision {dec['decision-sha256']} for {dec['task-id']} to {args.base_url} "
          f"(REAL, model {dec['profile-model']}, provider xAI only); {args.plan_note}", flush=True)
    rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--send-child", str(payload), "--real-openrouter",
                          "--price", str(price_file), "--stop-at", str(args.policy_doc["allowances"]["stop-at-usd"]),
                          "--spend-ledger", str(args.spend_ledger.resolve()), "--request-log", str(args.request_log.resolve()),
                          "--label", dec["task-id"], "--response-out", str(response)],
                         f"grok-dispatch-{dec['task-id']}", args.state_dir / "watchdog-state.json", args.timeout)
    try:
        r = json.loads(response.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"Supervised real send failed: rc={rc}; response unreadable: {exc}")
        return rc or 4
    if "refused" in r:
        print(f"REFUSED in child (budget): {r['refused']}")
        return rc or 6
    content = ((r.get("response") or {}).get("choices") or [{}])[0].get("message", {}).get("content") or ""
    (args.state_dir / "response-content.txt").write_text(content, encoding="utf-8")
    print(f"Response (REAL OpenRouter): HTTP {r['status']}, model {r['model-reported']}, provider {r['provider-reported']}, "
          f"tokens {r['prompt-tokens']}+{r['completion-tokens']} (reasoning {r['reasoning-tokens']}), "
          f"cost ${r['cost-usd']} ({r['cost-source']}); content {len(content)} chars -> "
          f"{args.state_dir / 'response-content.txt'}")
    if r.get("error"):
        print(f"Error: {r['error']}")
    return 0 if rc == 0 and r["status"] == 200 else (rc or 5)


if __name__ == "__main__":
    raise SystemExit(main())
