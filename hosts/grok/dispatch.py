#!/usr/bin/env python3
"""Bound dispatcher for the Grok host adapter: sends one request to a LOOPBACK MOCK only.

It refuses, before any request leaves and before any process starts, unless:
  * --base-url is plain http on 127.0.0.1 or [::1] (there is no default, and no real
    xAI or OpenRouter URL is ever accepted);
  * the brief and policy load (same bounds as route.py) and, decided again now, give a
    route other than blocked (gates.md binding item 3: recheck immediately before dispatch);
  * the decision file equals that fresh decision, including its decision-sha256 over
    brief + policy + decision (a changed brief, policy or decision is refused);
  * Gates 1-5 walked again at the real time (not the brief's "now") still pass and pick the
    same profile (a passed deadline or an expired fingerprint is refused);
  * the decision hash is not already in --ledger (replay is refused; the hash is
    recorded before the send, so a failed send still consumes it).
The send runs as a child under hosts/grok/route.py supervise() (tools/host_watchdog.py
--cleanup-on-exit) and ignores proxy settings. The sending child loads the brief, policy
and decision again and repeats every check above but the ledger, at the real time,
immediately before its POST, and builds the payload itself from what it checked: time
spent between the parent's check and the send cannot carry a passed deadline or an
expired fingerprint through. Exit 0 sent, 3 refused, other non-zero the supervised send
failed.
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
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DECISION_MAX_BYTES = 64 * 1024
REFUSED = 3


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def recheck(brief_path: Path, policy_path: Path, decision_path: Path, base_url: str):
    """Every pre-send check but the ledger. Returns (brief, decision, None) or (None, None, reason).

    Run by the parent before it reserves the decision hash, and by the sending child
    immediately before its POST (gates.md binding item 3: recheck immediately before dispatch).
    """
    route, br = _load("grok_route", "route.py"), _load("grok_brief_route", "brief_route.py")
    prob = loopback_problem(base_url)
    if prob:
        return None, None, prob
    policy, err = route.load_host_policy(policy_path)  # the one policy loader (route.py, shared with #184)
    if policy is None:
        return None, None, err
    try:
        brief = br.load_brief(brief_path)
    except br.BriefError as exc:
        return None, None, f"brief unusable (Gate 1): {exc}"
    try:
        given = br.load_json_bounded(decision_path, "decision", DECISION_MAX_BYTES)
    except br.BriefError as exc:
        return None, None, f"no valid decision: {exc}"
    fresh = br.decide(brief, policy)  # blocks at Gate 1 (never raises) on a policy that cannot be hashed
    if fresh["route"] == "blocked":
        f = fresh["first-failing-gate"]
        return None, None, f"the current brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if given.get("route") == "blocked" or given.get("decision-sha256") != br.binding_hash(brief, policy, given):
        return None, None, "decision hash does not match the current brief, policy and decision (tampered, substituted or stale)"
    if br.canonical(given) != br.canonical(fresh):
        return None, None, "decision differs from a fresh decision on the current brief and policy (stale or tampered)"
    if given.get("human-gate") in ("review-before-dispatch", "approval-required"):
        return None, None, (f"HumanGate {given['human-gate']} was requested by the user: a human must approve "
                            "before dispatch, and this dispatcher has no approval step")
    # the brief's "now" keeps the decision deterministic; freshness and the deadline are judged at the real time
    real_now = datetime.now(timezone.utc)
    live = br.decide(brief, policy, now=real_now)
    stamp = real_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if live["route"] == "blocked":
        f = live["first-failing-gate"]
        return None, None, f"at the real time {stamp} the brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if live["profile"] != given["profile"]:
        return None, None, f"at the real time {stamp} the decision would pick {live['profile']}, not {given['profile']} (stale)"
    return brief, given, None


def verify(args) -> tuple[dict | None, dict | None, str | None]:
    """Return (brief, decision, None) when dispatch may proceed, else (None, None, reason)."""
    brief, given, why = recheck(args.brief, args.policy, args.decision, args.base_url)
    if why is not None:
        return None, None, why
    try:
        used = _ledger_has(args.ledger, given["decision-sha256"])
    except (OSError, UnicodeError) as exc:
        return None, None, f"ledger unusable: {args.ledger}: {exc}"
    if used:
        return None, None, f"decision {given['decision-sha256']} was already used (replay refused)"
    return brief, given, None


def payload_for(brief: dict, dec: dict) -> dict:
    checks = "\n".join(f"- {c['command']}  => {c['expect']}" for c in brief["acceptanceChecks"])
    return {
        "model": dec["profile-model"],
        "messages": [
            {"role": "system", "content": f"Holdshort-routed task {dec['task-id']} (decision {dec['decision-sha256']}). "
                                          "Work only inside the declared workspace."},
            {"role": "user", "content": f"{brief['objective']}\n\nAcceptance checks:\n{checks}"},
        ],
        "metadata": {"holdshort-decision-sha256": dec["decision-sha256"], "task-id": dec["task-id"]},
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never follow a redirect: the next hop would bypass loopback_problem()


def send_child(argv) -> int:
    """The sending step. It re-decides at the real time on the same brief, policy and decision
    immediately before the POST and sends only the payload it builds from what it checked."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--send-child", action="store_true", required=True)
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--policy", type=Path, required=True)
    ap.add_argument("--decision", type=Path, required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--response-out", type=Path, required=True)
    a = ap.parse_args(argv)
    brief, dec, why = recheck(a.brief, a.policy, a.decision, a.base_url)
    if why is not None:
        print(f"REFUSED in child: {why}", flush=True)
        print("No request sent.", flush=True)
        # the supervisor does not pass the child's exit code or output through: the response file carries it
        a.response_out.write_text(json.dumps({"refused-in-child": why}), encoding="utf-8")
        return REFUSED
    data = json.dumps(payload_for(brief, dec), indent=2).encode("utf-8")
    req = urllib.request.Request(a.base_url.rstrip("/") + "/v1/chat/completions", data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)  # never via a proxy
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
    ap = argparse.ArgumentParser(description="Dispatch one bound decision to a loopback MOCK endpoint.")
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--policy", type=Path, required=True)
    ap.add_argument("--decision", type=Path, required=True)
    ap.add_argument("--base-url", required=True, help="http://127.0.0.1:<port> of hosts/grok/mock_xai.py (no default)")
    ap.add_argument("--ledger", type=Path, required=True, help="used decision hashes, one per line")
    ap.add_argument("--state-dir", type=Path, required=True, help="watchdog state, payload and response files")
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args(argv)

    brief, dec, why = verify(args)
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
    payload.write_text(json.dumps(payload_for(brief, dec), indent=2), encoding="utf-8")  # the record; the child rebuilds it
    response.unlink(missing_ok=True)  # a stale response from an earlier run must not be read as this one's
    print(f"Dispatching decision {dec['decision-sha256']} for {dec['task-id']} to {args.base_url} (MOCK only)", flush=True)
    rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--send-child",
                          "--brief", str(args.brief.absolute()), "--policy", str(args.policy.absolute()),
                          "--decision", str(args.decision.absolute()),
                          "--base-url", args.base_url, "--response-out", str(response)],
                         f"grok-dispatch-{dec['task-id']}", args.state_dir / "watchdog-state.json", args.timeout)
    if rc != 0:
        try:
            refused = json.loads(response.read_text(encoding="utf-8")).get("refused-in-child")
        except (OSError, ValueError, AttributeError):
            refused = None
        if isinstance(refused, str):
            print(f"REFUSED in the sending child, immediately before the send: {refused}")
            print("No request sent (the decision hash stays recorded as used).")
            return REFUSED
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


if __name__ == "__main__":
    raise SystemExit(main())
