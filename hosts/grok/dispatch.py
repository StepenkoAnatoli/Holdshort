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
  * Gates 1-5 walked again at the real time (not the brief's "now") still pass and pick the
    same profile (a passed deadline or an expired fingerprint is refused);
  * the decision hash is not already in the replay ledger (replay is refused; the hash is
    recorded before the send, so a failed send still consumes it). The mock takes the replay
    ledger from --ledger; real mode uses one per user (see REAL mode).
The send runs as a child under hosts/grok/route.py supervise() (tools/host_watchdog.py
--cleanup-on-exit) and ignores proxy settings. Exit 0 sent, 3 refused, 7 (real mode, Claude) the reply was cut at
max_tokens (settled at its true cost, not a success; the owner's decision of 2026-12-06), other non-zero the
supervised send failed.

The child (--send-child) trusts nothing it is handed. The parent writes the payload, the price
and a dispatch authorization into a fresh private directory (0700; files O_EXCL, 0600) and
issues the authorization in <ledger>.auth under a lock. The child accepts exactly
`--send-child <auth.json>`, opens everything without following symlinks, checks ownership and
modes, consumes the authorization once (single use, expiring), and then decides again itself:
it reloads brief, policy and decision, re-verifies the binding, rebuilds the payload from them
and requires it to equal the authorized payload (sha256), and takes the price and stop-at from
the policy, never from an argument or a file it did not verify. A direct or replayed child
invocation therefore sends nothing.

REAL mode (off by default) needs --real-openrouter (alias --real) and a policy with "FAKE": false (exactly).
The transport is chosen by the decided profile's provider (TRANSPORTS):
  * "xai": hosts/grok/openrouter.py, base URL exactly https://openrouter.ai/api/v1, destinations openrouter AND
    xai, OPENROUTER_API_KEY in the environment;
  * "anthropic": hosts/claude-anthropic/claude_anthropic.py, straight to Anthropic's API (no OpenRouter hop), base
    URL exactly https://api.anthropic.com, destination anthropic, ANTHROPIC_API_KEY (or Antropic_API), and a host-
    reviewed billing qualification (--anthropic-qualification; tools/dispatch_adapter.py refuses without one);
  * any other provider is refused.
Ledgers are this user's (break test of #187, BT4): one replay ledger, <home>/.local/state/holdshort/grok/
decisions-used.txt, for every provider, and one spend ledger per account: grok/spend.jsonl for OpenRouter and
anthropic/spend.jsonl for Anthropic (the two accounts are funded separately; each holds only its own account's
entries). Directories 0700, files 0600. --spend-ledger and --ledger may be left out in real mode; when given they must
name those same files (the spend ledger: the decided provider's), and a symlink (given, or in the directory) is
refused, before any request or process, in the parent and again in the child. --request-log defaults to
requests.jsonl beside the spend ledger and may be any path (it carries no guarantee).
It keeps every check above and adds the money check: max_tokens is set so the worst case
(conservative prompt estimate x input price + max_tokens x output price, at the dearest endpoint
of the pinned provider) stays within the decision's reservation, and the call is refused when that worst case
plus the spend ledger would pass the policy's stop-at (never above hosts/grok/openrouter.py
STOP_AT_USD / HARD_CAP_USD). The price snapshot must be fresh and a live price fetched just
before dispatch must not exceed it. A reply whose model or provider is not the requested one is
not a successful dispatch (for Claude, neither is a reply that reports cache usage). Key from env only.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import secrets
import stat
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
MOCK_TIMEOUT_S = 30
REFUSED = 3
INCOMPLETE = 7  # real mode: the reply was cut at max_tokens (settled at its true cost, not a success)
AUTH_SCHEMA = "holdshort-grok-dispatch-auth/1"
AUTH_TTL_S = 600
REPLAY_LEDGER_NAME = "decisions-used.txt"  # real mode: in openrouter.state_dir(), with .lock, .auth, .auth.lock
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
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


# provider -> (module name, file relative to hosts/grok/, label). Each module offers the hosts/grok/openrouter.py
# interface (chat, live_price_problem, snapshot_problem, prompt_tokens_estimate, max_tokens_within, worst_case_micro,
# budget_problem, spent_usd, content_of, BudgetError, MICRO, PRICE_MARGIN).
TRANSPORTS = {
    "xai": ("grok_openrouter", "openrouter.py", "xAI via OpenRouter"),
    "anthropic": ("claude_anthropic", "../claude-anthropic/claude_anthropic.py", "Anthropic (direct API)"),
}


def transport_for(provider):
    """The OpenRouter transport module for a profile's provider, or None (real mode then refuses)."""
    entry = TRANSPORTS.get(provider) if isinstance(provider, str) else None
    return _load(entry[0], entry[1]) if entry else None


def real_success(provider, r) -> bool:
    """HTTP 200 from the requested model and provider; for Claude also no contract violation (cache usage etc.)."""
    if not (isinstance(r, dict) and r.get("status") == 200 and r.get("identity-ok") is True):
        return False
    return provider != "anthropic" or transport_for(provider).success(r)


def _base_of(T) -> str:
    return getattr(T, "BASE_URL", None) or T.OPENROUTER_BASE


def _destinations_of(T, provider) -> tuple:
    return getattr(T, "DESTINATIONS", None) or ("openrouter", provider)


def real_provider_problem(policy: dict, dec: dict, args):
    """Real mode sends only to a provider with a transport, at that transport's base URL, to authorized destinations,
    with that transport's key present."""
    provider = dec.get("profile-provider")
    T = transport_for(provider)
    if T is None:
        return f"real mode has no transport for provider {provider!r} (supported: {', '.join(sorted(TRANSPORTS))})"
    base, base_url = _base_of(T), args.base_url
    if base_url not in (base, base + "/"):
        return f"real mode for provider {provider} accepts only the base URL {base}"
    auth = policy.get("authorization")
    dests = auth.get("destinations") if isinstance(auth, dict) else None
    firsts = {d.split()[0].lower() for d in dests if isinstance(d, str) and d.split()} if isinstance(dests, list) else set()
    need = _destinations_of(T, provider)
    missing = [d for d in need if d not in firsts]
    if missing:
        return f"real mode needs authorization destinations {' and '.join(need)}; missing: {', '.join(missing)}"
    if not T.has_key():
        return f"{T.KEY_ENV} is not set"
    return real_spend_problem(args, T)


def ledger_account_problem(T, ledger: Path):
    """A spend ledger belongs to one account: OpenRouter entries carry no account, Anthropic's carry "anthropic-api"."""
    want = getattr(T, "ACCOUNT", None)
    try:
        entries = T.read_ledger(ledger)
    except T.BudgetError as exc:
        return str(exc)
    foreign = [e for e in entries if e.get("entry") == "reserve" and e.get("account") != want]
    if foreign:
        return (f"spend ledger {ledger} holds {len(foreign)} reservation(s) of another account than "
                f"{want or 'OpenRouter'}; use one ledger per account")
    return None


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


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@contextlib.contextmanager
def _flocked(path: Path):
    try:
        import fcntl
    except ImportError as exc:
        raise OSError("cross-process locking (fcntl.flock) is unavailable; refusing") from exc
    fd = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT | O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _ledger_lines(path: Path) -> list[list[str]]:
    try:
        fd = os.open(path, os.O_RDONLY | O_NOFOLLOW)  # never through a symlink (OSError)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, "rb") as fh:
        text = fh.read().decode("utf-8")
    return [line.split() for line in text.splitlines() if line.strip()]


def _ledger_has(path: Path, h: str) -> bool:
    return any(parts[:1] == [h] for parts in _ledger_lines(path))


def _append_line(path: Path, line: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _reserve(path: Path, h: str) -> bool:
    """Atomically check and record the decision hash. False when it was already used."""
    with _flocked(path):
        if _ledger_has(path, h):
            return False
        _append_line(path, h)
    return True


def real_timeout_problem(args):
    """A watchdog shorter than chat()'s own wait kills a paid call: its reply is lost and its reservation stays at the
    worst case (break test of #187, BT5). Real mode therefore needs --timeout >= CHAT_TIMEOUT_S + 30."""
    need = _load("grok_openrouter", "openrouter.py").CHAT_TIMEOUT_S + 30
    if args.timeout < need:
        return f"real mode needs --timeout of at least {need} s (chat waits up to {need - 30} s)"
    return None


def real_paths_problem(args):
    """Point args at this user's one spend ledger and one replay ledger, or say why not (BT4).

    A given --spend-ledger or --ledger must be that same file (resolved), not a symlink; the existing ledger files
    must not be symlinks either. Without this, a second path was a second $4.50 and a second chance to send.
    The replay ledger is one per user for every provider. The spend ledger is one per user and account: a given
    --spend-ledger must be one of those files here, and real_spend_problem() binds it to the decided provider's."""
    OR = _load("grok_openrouter", "openrouter.py")
    try:
        used = OR.ensure_state_dir() / REPLAY_LEDGER_NAME
    except OR.LedgerError as exc:
        return str(exc)
    prob = OR.fixed_path_problem(args.ledger, used, "replay ledger")
    for f in (used, used.with_name(used.name + ".lock"), used.with_name(used.name + ".auth"),
              used.with_name(used.name + ".auth.lock")):
        prob = prob or OR.own_file_problem(f)
    if prob:
        return prob
    if args.spend_ledger is not None:
        whys = [_spend_ledger(transport_for(p), args.spend_ledger)[1] for p in sorted(TRANSPORTS)]
        if all(whys):
            symlinked = [w for w in whys if "symlink" in w]
            canon = ", ".join(str(_spend_ledger_path(transport_for(p))) for p in sorted(TRANSPORTS))
            return symlinked[0] if symlinked else (
                f"real mode keeps one spend ledger per user and account ({canon}); {args.spend_ledger} is another "
                "file (pass that path or leave the option out)")
    args.ledger = used
    return None


def _spend_ledger(T, given):
    """(path, problem) for T's per-user spend ledger. The Anthropic one sits beside the OpenRouter state directory as
    this dispatcher's own openrouter.py instance computes it, so one state root governs both."""
    if getattr(T, "ACCOUNT", None) is None:
        return T.spend_ledger_problem(given)
    OR = _load("grok_openrouter", "openrouter.py")
    try:
        grok_dir = OR.ensure_state_dir()
    except OR.LedgerError as exc:
        return None, str(exc)
    return T.spend_ledger_problem(given, beside=grok_dir)


def _spend_ledger_path(T) -> Path:
    if getattr(T, "ACCOUNT", None) is None:
        return T.spend_ledger_path()
    return T.spend_ledger_path(beside=_load("grok_openrouter", "openrouter.py").state_dir())


def real_spend_problem(args, T):
    """Bind args.spend_ledger to the decided provider's per-user ledger (a given path must be that file)."""
    spend, prob = _spend_ledger(T, args.spend_ledger)
    if prob:
        return prob
    args.spend_ledger = spend
    if args.request_log is None:
        args.request_log = spend.parent / _load("grok_openrouter", "openrouter.py").REQUEST_LOG_NAME
    return None


def real_policy_problem(policy: dict):
    OR = _load("grok_openrouter", "openrouter.py")
    if policy.get("FAKE") is not False:
        return 'real mode requires the policy to say "FAKE": false exactly (missing, null, true or a string is refused)'
    al = policy.get("allowances") if isinstance(policy.get("allowances"), dict) else {}
    stop = al.get("stop-at-usd")
    if not (isinstance(stop, (int, float)) and not isinstance(stop, bool) and 0 < stop <= OR.STOP_AT_USD):
        return f"real mode needs allowances.stop-at-usd in (0, {OR.STOP_AT_USD}]"
    return None


def verify(args, child: bool = False) -> tuple[dict | None, dict | None, str | None]:
    """Return (brief, decision, None) when dispatch may proceed, else (None, None, reason).

    The child runs the same checks; for it the decision must already be recorded as used (by
    the parent that issued its authorization) instead of being unused.
    """
    route, br = _load("grok_route", "route.py"), _load("grok_brief_route", "brief_route.py")
    if args.real_openrouter:
        OR = _load("grok_openrouter", "openrouter.py")
        bases = [_base_of(transport_for(p)) for p in sorted(TRANSPORTS)]
        if args.base_url not in [b + tail for b in bases for tail in ("", "/")]:
            return None, None, (f"real mode accepts only the base URLs {OR.OPENROUTER_BASE} (OpenRouter) or "
                                f"{_base_of(transport_for('anthropic'))} (Claude, direct)")
        prob = real_paths_problem(args)
        if prob:
            return None, None, prob
    else:
        prob = loopback_problem(args.base_url)
        if prob:
            return None, None, prob
        if args.ledger is None:
            return None, None, "the mock needs --ledger (the used decision hashes)"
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
    if given.get("human-gate") in ("review-before-dispatch", "approval-required"):
        return None, None, (f"HumanGate {given['human-gate']} was requested by the user: a human must approve "
                            "before dispatch, and this dispatcher has no approval step")
    # the brief's "now" keeps the decision deterministic; freshness and the deadline are judged at the real time
    real_now = datetime.datetime.now(datetime.timezone.utc)
    live = br.decide(brief, policy, now=real_now)
    stamp = real_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if live["route"] == "blocked":
        f = live["first-failing-gate"]
        return None, None, f"at the real time {stamp} the brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if live["profile"] != given["profile"]:
        return None, None, f"at the real time {stamp} the decision would pick {live['profile']}, not {given['profile']} (stale)"
    if args.real_openrouter:
        prob = real_provider_problem(policy, given, args)
        if prob:
            return None, None, prob
    try:
        used = _ledger_has(args.ledger, given["decision-sha256"])
    except (OSError, UnicodeError) as exc:
        return None, None, f"ledger unusable: {args.ledger}: {exc}"
    if used and not child:
        return None, None, f"decision {given['decision-sha256']} was already used (replay refused)"
    if child and not used:
        return None, None, "decision was not recorded by an issuing parent"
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
    if real and dec.get("profile-provider") == "anthropic":
        # no system prompt on a Claude call (CLAUDE.md cold-cache rule): the same text leads the one user message
        messages = [{"role": "user", "content": system + "\n\n" + user}]
    else:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    body = {"model": dec["profile-model"], "messages": messages}
    if real:
        params = (profile or {}).get("request-params")
        if isinstance(params, dict):
            body.update({k: v for k, v in params.items() if k in ("reasoning", "temperature")})
    else:
        body["metadata"] = {"holdshort-decision-sha256": dec["decision-sha256"], "task-id": dec["task-id"]}
    return body


def real_plan(args, brief: dict, dec: dict, live_check: bool = True):
    """(body, price, None) with max_tokens fitted to the reservation and the spend ledger, else (None, None, reason)."""
    OR = transport_for(dec.get("profile-provider"))
    if OR is None:
        return None, None, f"real mode has no OpenRouter transport for provider {dec.get('profile-provider')!r}"
    policy = args.policy_doc
    model = dec["profile-model"]
    profile = next((p for p in policy.get("profiles", []) if isinstance(p, dict) and p.get("id") == dec["profile"]), None)
    prices = policy.get("prices")
    price = prices.get(model) if isinstance(prices, dict) else None
    if profile is None or not isinstance(price, dict):
        return None, None, "no profile or price for the decided model"
    prob = OR.snapshot_problem(prices, model)
    if prob:
        return None, None, prob
    try:
        body = payload_for(brief, dec, real=True, profile=profile)
        est = OR.prompt_tokens_estimate(body)
    except (OSError, ValueError) as exc:
        return None, None, str(exc)
    overhead = (policy.get("economics") or {}).get("delegate-overhead-usd", 0)
    from decimal import ROUND_FLOOR, Decimal
    reservation = int((Decimal(str(dec["all-in-bound-usd"])) - Decimal(str(overhead))).scaleb(6).to_integral_value(rounding=ROUND_FLOOR))
    try:
        body["max_tokens"] = OR.max_tokens_within(reservation, est, price)
        if hasattr(OR, "max_tokens_cap"):  # Claude: never above the billing qualification's output ceiling
            cap = OR.max_tokens_cap(model, getattr(args, "anthropic_qualification", None))
            if cap is not None:
                body["max_tokens"] = min(body["max_tokens"], cap)
        if body["max_tokens"] < MIN_COMPLETION_TOKENS:
            return None, None, (f"reservation ${reservation / OR.MICRO:.6f} leaves {body['max_tokens']} completion tokens "
                                f"after a {est}-token prompt upper bound (< {MIN_COMPLETION_TOKENS})")
        prob = OR.request_problem(body) if hasattr(OR, "request_problem") else None
        if prob is None and hasattr(OR, "preflight_problem"):
            prob = OR.preflight_problem(body, getattr(args, "anthropic_qualification", None), price)
        if prob is None:
            prob = ledger_account_problem(OR, args.spend_ledger)
        if prob:
            return None, None, prob
        worst = OR.worst_case_micro(est, body["max_tokens"], price)
        prob = OR.budget_problem(args.spend_ledger, worst, policy["allowances"]["stop-at-usd"])
    except OR.BudgetError as exc:
        return None, None, str(exc)
    if prob:
        return None, None, prob
    if live_check:
        prob = OR.live_price_problem(model, price)
        if prob:
            return None, None, prob
    args.plan_note = (f"max_tokens {body['max_tokens']} (prompt upper bound {est}); worst case ${worst / OR.MICRO:.6f} "
                      f"(prices x{OR.PRICE_MARGIN}) within the reservation ${reservation / OR.MICRO:.6f}; spent so far "
                      f"${OR.spent_usd(args.spend_ledger):.6f}")
    return body, price, None


# ---- private hand-off between parent and child ---------------------------------------------

def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _read_private(path: Path, limit: int = 4 * 1024 * 1024) -> bytes:
    fd = os.open(path, os.O_RDONLY | O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
            raise OSError(f"{path.name} is not a private regular file (0600, owned by this user)")
        data = os.read(fd, limit + 1)
        if len(data) > limit:
            raise OSError(f"{path.name} is too large")
        return data
    finally:
        os.close(fd)


def _private_dir_problem(d: Path):
    try:
        st = os.lstat(d)
    except OSError as exc:
        return f"authorization directory unusable: {exc}"
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        return "authorization directory is not a private directory (0700, owned by this user, not a symlink)"
    return None


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def issue(args, dec: dict, body: dict, price: dict | None) -> Path:
    """Create the private directory, the hashed hand-off files and an issued, single-use authorization."""
    args.state_dir.mkdir(parents=True, exist_ok=True)
    nonce = secrets.token_hex(16)
    priv = args.state_dir / f"dispatch-{nonce}"
    os.mkdir(priv, 0o700)
    os.chmod(priv, 0o700)
    payload_bytes = _canon(body)
    _write_private(priv / "payload.json", payload_bytes)
    doc = {"schema": AUTH_SCHEMA, "nonce": nonce, "mode": "real" if args.real_openrouter else "mock",
           "created-at": datetime.datetime.now(datetime.timezone.utc).timestamp(), "ttl-s": AUTH_TTL_S,
           "base-url": args.base_url, "brief": str(args.brief.resolve()), "policy": str(args.policy.resolve()),
           "decision": str(args.decision.resolve()), "ledger": str(args.ledger.resolve()),
           "brief-file-sha256": _sha(args.brief.read_bytes()), "policy-file-sha256": _sha(args.policy.read_bytes()),
           "decision-sha256": dec["decision-sha256"], "payload-sha256": _sha(payload_bytes)}
    if args.real_openrouter:
        price_bytes = _canon(price)
        _write_private(priv / "price.json", price_bytes)
        qual = getattr(args, "anthropic_qualification", None)
        doc.update({"anthropic-qualification": str(Path(qual).resolve()) if qual else None})
        doc.update({"price-sha256": _sha(price_bytes), "spend-ledger": str(args.spend_ledger.resolve()),
                    "request-log": str(args.request_log.resolve()),
                    "stop-at-usd": args.policy_doc["allowances"]["stop-at-usd"], "max-tokens": body["max_tokens"]})
    auth_bytes = _canon(doc)
    _write_private(priv / "auth.json", auth_bytes)
    auth_ledger = args.ledger.with_name(args.ledger.name + ".auth")
    with _flocked(auth_ledger):
        _append_line(auth_ledger, f"issued {nonce} {dec['decision-sha256']} {_sha(auth_bytes)}")
    return priv / "auth.json"


def _consume(auth_ledger: Path, nonce: str, decision: str, auth_sha: str):
    with _flocked(auth_ledger):
        lines = _ledger_lines(auth_ledger)
        if ["issued", nonce, decision, auth_sha] not in lines:
            return "authorization was not issued by a dispatching parent"
        if ["consumed", nonce] in lines:
            return "authorization already used (single use)"
        _append_line(auth_ledger, f"consumed {nonce}")
    return None


def child_verify(auth_path: Path):
    """(args, brief, dec, body, price, None) when the child may send, else (..., reason)."""
    none = (None,) * 5
    priv = auth_path.parent
    prob = _private_dir_problem(priv)
    if prob:
        return (*none, prob)
    try:
        auth_bytes = _read_private(auth_path, 64 * 1024)
        auth = json.loads(auth_bytes)
        if not isinstance(auth, dict) or auth.get("schema") != AUTH_SCHEMA or priv.name != f"dispatch-{auth.get('nonce')}":
            return (*none, "not a dispatch authorization for this directory")
        ledger = Path(auth["ledger"])
        prob = _consume(ledger.with_name(ledger.name + ".auth"), auth["nonce"], auth["decision-sha256"], _sha(auth_bytes))
        if prob:
            return (*none, prob)
        age = datetime.datetime.now(datetime.timezone.utc).timestamp() - float(auth["created-at"])
        if not (0 <= age <= min(float(auth["ttl-s"]), AUTH_TTL_S)):
            return (*none, "authorization expired")
        real = auth["mode"] == "real"
        args = argparse.Namespace(real_openrouter=real, base_url=auth["base-url"], brief=Path(auth["brief"]),
                                  policy=Path(auth["policy"]), decision=Path(auth["decision"]), ledger=ledger,
                                  spend_ledger=Path(auth["spend-ledger"]) if real else None,
                                  anthropic_qualification=Path(auth["anthropic-qualification"])
                                  if real and auth.get("anthropic-qualification") else None,
                                  request_log=Path(auth["request-log"]) if real else None)
        if _sha(args.brief.read_bytes()) != auth["brief-file-sha256"] or _sha(args.policy.read_bytes()) != auth["policy-file-sha256"]:
            return (*none, "brief or policy changed after the parent verified them")
        brief, dec, why = verify(args, child=True)
        if why:
            return (*none, why)
        if dec["decision-sha256"] != auth["decision-sha256"]:
            return (*none, "decision differs from the authorized one")
        payload_bytes = _read_private(priv / "payload.json")
        if _sha(payload_bytes) != auth["payload-sha256"]:
            return (*none, "payload changed after authorization")
        price = None
        if real:
            body, price, why = real_plan(args, brief, dec, live_check=False)
            if why:
                return (*none, why)
            if body["max_tokens"] != auth["max-tokens"] or auth["stop-at-usd"] != args.policy_doc["allowances"]["stop-at-usd"]:
                return (*none, "max_tokens or stop-at differ from what the policy gives now")
            price_bytes = _read_private(priv / "price.json")
            if _sha(price_bytes) != auth["price-sha256"] or json.loads(price_bytes) != price:
                return (*none, "price file changed or differs from the policy price")
        else:
            body = payload_for(brief, dec)
        if _canon(body) != payload_bytes:
            return (*none, "payload differs from the one rebuilt from the verified brief, policy and decision")
        return args, brief, dec, body, price, None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return (*none, f"authorization unusable: {type(exc).__name__}: {exc}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never follow a redirect: the next hop would bypass loopback_problem()


def send_child(argv) -> int:
    if len(argv) != 2 or argv[0] != "--send-child":
        print("REFUSED in child: the child accepts exactly --send-child <auth.json> from a dispatching parent", file=sys.stderr)
        return REFUSED
    auth_path = Path(argv[1])
    args, brief, dec, body, price, why = child_verify(auth_path)
    if why:
        print(f"REFUSED in child: {why}; nothing sent", file=sys.stderr)
        return REFUSED
    response = auth_path.parent / "response.json"
    if args.real_openrouter:
        OR = transport_for(dec["profile-provider"])
        try:
            extra = ({"qualification_path": args.anthropic_qualification}
                     if dec["profile-provider"] == "anthropic" and args.anthropic_qualification else {})
            r = OR.chat(body, price, ledger=args.spend_ledger, request_log=args.request_log, kind="dispatch",
                        label=dec["task-id"], stop_at=args.policy_doc["allowances"]["stop-at-usd"], **extra)
        except OR.BudgetError as exc:
            _write_private(response, json.dumps({"refused": str(exc)}).encode())
            return 6
        _write_private(response, json.dumps(r).encode())
        if r.get("incomplete"):
            return INCOMPLETE  # owner's decision: a reply cut at max_tokens is settled but not a success
        return 0 if real_success(dec["profile-provider"], r) else 5
    req = urllib.request.Request(args.base_url.rstrip("/") + "/v1/chat/completions", data=_canon(body),
                                 headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)  # never via a proxy
    try:
        with opener.open(req, timeout=10) as resp:
            data = resp.read(1024 * 1024)
            status = resp.status
    except OSError as exc:
        _write_private(response, json.dumps({"error": str(exc)}).encode())
        return 5
    _write_private(response, data)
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
    ap.add_argument("--ledger", type=Path,
                    help="used decision hashes, one per line (required for the mock; real mode uses this user's one "
                         "replay ledger, and a given path must be that file)")
    ap.add_argument("--state-dir", type=Path, required=True, help="watchdog state and the private hand-off directories")
    ap.add_argument("--timeout", type=int, default=None,
                    help=f"watchdog seconds (default {MOCK_TIMEOUT_S} for the mock; real mode defaults to, and needs at least, "
                         "openrouter.CHAT_TIMEOUT_S + 30)")
    ap.add_argument("--real-openrouter", "--real", dest="real_openrouter", action="store_true",
                    help="REAL mode: one paid call, to OpenRouter (xai) or straight to Anthropic (anthropic); off by default, "
                         "see the module doc")
    ap.add_argument("--spend-ledger", type=Path,
                    help="real mode: this user's one spend ledger for the decided provider's account (the default; a "
                         "given path must be that file)")
    ap.add_argument("--request-log", type=Path,
                    help="real mode: redacted request log (JSON lines; default requests.jsonl beside the spend ledger)")
    ap.add_argument("--anthropic-qualification", type=Path, default=None,
                    help="real mode, Claude profiles: the host-reviewed billing qualification record "
                         "(default tools/live_billing_qualification.json, which is unqualified and refuses)")
    args = ap.parse_args(argv)
    if args.timeout is None:
        args.timeout = (_load("grok_openrouter", "openrouter.py").CHAT_TIMEOUT_S + 30) if args.real_openrouter else MOCK_TIMEOUT_S

    try:
        brief = dec = None
        why = real_timeout_problem(args) if args.real_openrouter else None
        if why is None:
            brief, dec, why = verify(args)
        body = price = None
        if why is None and args.real_openrouter:
            body, price, why = real_plan(args, brief, dec)
        if why is None and not _reserve(args.ledger, dec["decision-sha256"]):
            why = f"decision {dec['decision-sha256']} was already used (replay refused)"
    except OSError as exc:
        why = f"{type(exc).__name__}: {exc}"
    if why is not None:
        print(f"REFUSED: {why}")
        print("No request sent; no process started.")
        return REFUSED

    route = _load("grok_route", "route.py")
    if body is None:
        body = payload_for(brief, dec)
    auth = issue(args, dec, body, price)
    label = TRANSPORTS.get(dec.get("profile-provider"), (None, None, "?"))[2]
    mode = f"REAL, model {dec['profile-model']}, provider {label} only; {args.plan_note}" if args.real_openrouter else "MOCK only"
    print(f"Dispatching decision {dec['decision-sha256']} for {dec['task-id']} to {args.base_url} ({mode})", flush=True)
    rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--send-child", str(auth)],
                         f"grok-dispatch-{dec['task-id']}", args.state_dir / "watchdog-state.json", args.timeout)
    response = auth.parent / "response.json"
    if args.real_openrouter:
        return report_real(args, rc, response, dec.get("profile-provider"))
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


def report_real(args, rc: int, response: Path, provider: str = "xai") -> int:
    try:
        r = json.loads(response.read_text(encoding="utf-8"))
        if not isinstance(r, dict):
            raise ValueError("response file is not a JSON object")
    except (OSError, ValueError) as exc:
        print(f"Supervised real send failed: rc={rc}; no response ({type(exc).__name__}); see the spend ledger")
        return rc or 4
    if "refused" in r:
        print(f"REFUSED in child (budget): {r['refused']}")
        return rc or 6
    content = transport_for(provider).content_of(r.get("response"))
    content = content if isinstance(content, str) else ""  # any reply shape: the paid call is already settled
    ok = rc == 0 and real_success(provider, r)
    incomplete = r.get("incomplete")
    out = args.state_dir / ("response-content.txt" if ok else
                            "response-content.INCOMPLETE.txt" if incomplete else "response-content.UNVERIFIED.txt")
    out.write_text(content, encoding="utf-8")
    transport = "Anthropic API" if provider == "anthropic" else "OpenRouter"  # GPT review of e781db9; break test H-8
    reported = (r.get("provider-reported") or "not reported (the Anthropic API names none)") if provider == "anthropic" \
        else r.get("provider-reported")
    print(f"Response (REAL {transport}): HTTP {r['status']}, model {r['model-reported']}, provider {reported}, "
          f"identity {'ok' if r.get('identity-ok') else 'NOT the requested model/provider'}, tokens {r['prompt-tokens']}+"
          f"{r['completion-tokens']} (reasoning {r['reasoning-tokens']}), cost ${r['cost-usd']:.6f} ({r['cost-source']}); "
          f"content {len(content)} chars -> {out}")
    if r.get("error"):
        print(f"Error: {r['error']}")
    if r.get("contract-violation"):
        print(f"Contract violation: {r['contract-violation']}")
    if incomplete:
        print(f"INCOMPLETE: {incomplete}. Settled at its true cost; not a successful dispatch.")
        return rc or INCOMPLETE
    if not ok:
        print("NOT an authorized successful dispatch (the reservation is kept at its worst case).")
        return rc or 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
