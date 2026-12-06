#!/usr/bin/env python3
"""Direct Anthropic API transport for Claude profiles (api.anthropic.com only), with its own spend ledger.

The owner's routing decision (2026-12-06): Claude calls go straight to Anthropic's API; Grok and every other model
stay on OpenRouter (hosts/grok/openrouter.py). hosts/grok/dispatch.py picks this module for a profile whose provider
is "anthropic".

What it reuses, unchanged:
  * tools/dispatch_adapter.py (Row-4 contract): api.anthropic.com only, stdlib urllib, redirects refused, the one
    request shape (a single plain-text user message, max_tokens, service_tier standard_only, inference_geo global,
    stream false; no system, no cache_control, no thinking), the model identity check, and the usage checks:
    nonzero cache_creation_input_tokens / cache_read_input_tokens / cache_creation, server tool use, another service
    tier or region, output above max_tokens or thinking above output all refuse the reply ("usage is unknown").
    A real send needs a fresh, host-reviewed billing qualification (tools/billing_qualification.py); the tracked
    tools/live_billing_qualification.json is unqualified, so a real send is refused until the owner supplies one.
  * hosts/grok/openrouter.py, loaded as a private module instance and never mutated: integer microdollars, the
    prompt upper bound, PRICE_MARGIN, the hash-chained flocked ledger and STOP_AT_USD / HARD_CAP_USD.

What this module adds:
  * Its own account. Every reservation is tagged "account": "anthropic-api". The Anthropic account is not the
    OpenRouter account, so a ledger that holds any other entry is refused (and hosts/grok/dispatch.py refuses to put
    an OpenRouter call into an Anthropic ledger).
  * Pinned prices: tools/prices-2.json, sha256-pinned below (the billing qualification binds the same bytes). The
    policy price used for routing and for the reservation must not be below the pinned rate; Haiku's long-context
    tier (whole request above 100,000 input tokens) applies when the prompt upper bound passes the threshold.
  * Spend: the worst case (prompt upper bound x input + max_tokens x output, x PRICE_MARGIN, at the policy price) is
    reserved before the call. Thinking (Opus 5.5 thinks adaptively by default) is billed as output tokens inside
    output_tokens, which the adapter keeps at or below max_tokens, so the worst case covers it. Anthropic reports no
    cost, so a settled call costs its tokens x the pinned rate; any refusal, transport error or unreadable usage
    settles at the worst case.
  * stop_reason "refusal" is not a successful dispatch (its tokens are still billed and settled).
  * stop_reason "max_tokens" is incomplete, not a successful dispatch (the owner's decision of 2026-12-06): its true cost
    is settled and the result carries "incomplete".

The key: ANTHROPIC_API_KEY, else Antropic_API (the owner's spelling), read only inside chat(); never printed, logged,
written or passed anywhere but the adapter. Request logs carry "x-api-key: [REDACTED]".
"""
from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOOLS = ROOT / "tools"
GROK_OPENROUTER = ROOT / "hosts" / "grok" / "openrouter.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(TOOLS))  # dispatch_adapter imports its siblings by bare name
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(TOOLS))
    return module


OR = _load("holdshort_claude_anthropic_money", GROK_OPENROUTER)   # money + ledger, never mutated
DA = _load("holdshort_claude_anthropic_adapter", TOOLS / "dispatch_adapter.py")

MICRO, HARD_CAP_USD, STOP_AT_USD, PRICE_MARGIN = OR.MICRO, OR.HARD_CAP_USD, OR.STOP_AT_USD, OR.PRICE_MARGIN
CHAT_TIMEOUT_S = OR.CHAT_TIMEOUT_S
BudgetError, LedgerError = OR.BudgetError, OR.LedgerError
now_iso, prompt_tokens_estimate, worst_case_micro = OR.now_iso, OR.prompt_tokens_estimate, OR.worst_case_micro
max_tokens_within, micro_to_usd, budget_problem = OR.max_tokens_within, OR.micro_to_usd, OR.budget_problem
read_ledger, spent_micro, spent_usd, settle = OR.read_ledger, OR.spent_micro, OR.spent_usd, OR.settle

PROVIDER = "anthropic"
PROVIDER_LABEL = "Anthropic (direct API)"
BASE_URL = DA.APPROVED_ENDPOINT          # https://api.anthropic.com, from tools/profiles/anthropic.json
DESTINATIONS = ("anthropic",)            # no OpenRouter hop for Claude
ACCOUNT = "anthropic-api"
KEY_ENVS = ("ANTHROPIC_API_KEY", "Antropic_API")
KEY_ENV = "ANTHROPIC_API_KEY (or Antropic_API)"
BODY_KEYS = frozenset({"model", "messages", "max_tokens"})
PRICES_PATH = DA.PRICES_PATH
PRICES_SHA256 = "8373519c39e6075bd9d223648c058785c302e9fffa728e153e58bd10ad2e96c4"  # tools/prices-2.json (revision prices-2); the billing qualification binds the same bytes
MODEL_TO_PROFILE = {m: p for p, m in DA.MODEL_FOR_PROFILE.items()}
_NO_KEY = "preflight-" + "placeholder"  # stands in for the key when nothing is sent


def _key():
    for name in KEY_ENVS:
        v = os.environ.get(name, "").strip()
        if v:
            return v
    return None


def has_key() -> bool:
    return _key() is not None


KEY_SHAPE = re.compile(r"^[!-~]+$")  # visible ASCII, no whitespace or control character


def key_problem():
    """Why the key cannot be sent as a header, or None; the value is never part of the message (break test of #192,
    H-2: http.client's "Invalid header value b'...'" quoted it into the ledger and the request log)."""
    key = _key()
    if key is not None and not KEY_SHAPE.match(key):
        return (f"the key in {KEY_ENV} is malformed (whitespace, control or non-ASCII characters); refused before "
                "anything is reserved or sent (value not shown)")
    return None


# ---- prices -------------------------------------------------------------------------------------

def pinned_prices() -> dict:
    """tools/prices-2.json, refused unless its bytes are the pinned ones."""
    raw = Path(PRICES_PATH).read_bytes()
    if hashlib.sha256(raw).hexdigest() != PRICES_SHA256:
        raise BudgetError("tools/prices-2.json is not the pinned revision (a price change needs a new pin and a new "
                          "billing qualification)")
    return json.loads(raw)


def pinned_rates(model: str, input_tokens: int, prices: dict | None = None) -> dict:
    """{"input-per-mtok", "output-per-mtok"} for the model at this many input tokens (Haiku's long-context tier)."""
    pid = MODEL_TO_PROFILE.get(model)
    if pid is None:
        raise BudgetError(f"{model!r} has no approved Anthropic profile mapping (tools/profiles/anthropic.json)")
    row = (prices or pinned_prices())["profiles"].get(pid)
    if not isinstance(row, dict):
        raise BudgetError(f"{model} ({pid}) is not priced in tools/prices-2.json")
    tier = row.get("long_context")
    if isinstance(tier, dict) and input_tokens > tier["threshold_input_tokens"]:
        return {"input-per-mtok": tier["input_rate_per_mtok"], "output-per-mtok": tier["output_rate_per_mtok"]}
    return {"input-per-mtok": row["input_rate_per_mtok"], "output-per-mtok": row["output_rate_per_mtok"]}


def _price_below(price: dict, pinned: dict):
    for k in ("input-per-mtok", "output-per-mtok"):
        try:
            if OR._rate(price, k) < OR._rate(pinned, k):
                return f"policy {k} {price.get(k)} is below the pinned Anthropic rate {pinned[k]} (tools/prices-2.json)"
        except BudgetError as exc:
            return f"price unusable: {exc}"
    return None


def snapshot_problem(prices: dict, model: str, now=None):
    """The policy price must exist and not be below the pinned base rate (no live fetch: Anthropic prices are pinned)."""
    if not isinstance(prices, dict) or not isinstance(prices.get(model), dict):
        return f"no policy price for {model}"
    try:
        return _price_below(prices[model], pinned_rates(model, 0))
    except BudgetError as exc:
        return str(exc)


def live_price_problem(model: str, snapshot_price: dict):
    """Re-read the pinned price file just before dispatch: it must be the pinned bytes, and not above the policy."""
    try:
        return _price_below(snapshot_price, pinned_rates(model, 0))
    except (OSError, ValueError, BudgetError) as exc:
        return f"pinned Anthropic prices unusable: {exc}"


# ---- request contract ---------------------------------------------------------------------------

def request_problem(body) -> str | None:
    """Why this body may not be sent (cold-cache rule, adapter's one request shape), or None."""
    if not isinstance(body, dict):
        return "request body must be an object"
    extra = sorted(set(body) - BODY_KEYS)
    if extra:
        return (f"unsupported request fields: {', '.join(extra)} (cold-cache rule: model, one user message and "
                "max_tokens only; no system, cache_control, thinking, temperature or tools)")
    model = body.get("model")
    if model not in MODEL_TO_PROFILE:
        return f"{model!r} has no approved Anthropic profile mapping (tools/profiles/anthropic.json)"
    mt = body.get("max_tokens")
    if type(mt) is not int or mt <= 0:
        return "max_tokens must be a positive integer"
    msgs = body.get("messages")
    if (not isinstance(msgs, list) or len(msgs) != 1 or not isinstance(msgs[0], dict)
            or set(msgs[0]) != {"role", "content"} or msgs[0]["role"] != "user"
            or not isinstance(msgs[0]["content"], str) or not msgs[0]["content"]):
        return "exactly one plain-text user message is allowed (no system message, content blocks or cache_control)"
    return None


def ledger_account_problem(ledger: Path):
    """An Anthropic ledger holds only Anthropic-account entries (the two accounts are funded separately)."""
    foreign = [e for e in read_ledger(ledger) if e["entry"] == "reserve" and e.get("account") != ACCOUNT]
    if foreign:
        return f"spend ledger {ledger} holds {len(foreign)} reservation(s) from another account; use a separate Anthropic ledger"
    return None


def max_tokens_cap(model: str, qualification_path=None):
    """The qualified max_output_tokens for this model, or None when the qualification refuses (preflight reports why)."""
    try:
        snap = DA.bq.load_qualification(Path(qualification_path or DA.QUALIFICATION_PATH), DA.PRICES_PATH,
                                        endpoint=DA.APPROVED_ENDPOINT, models=DA.MODEL_FOR_PROFILE,
                                        price_models=DA.PRICE_MODEL_FOR_PROFILE)
        return snap["profiles"][MODEL_TO_PROFILE[model]]["max_output_tokens"]
    except (DA.bq.BillingQualificationError, KeyError, TypeError):
        return None


def preflight_problem(body: dict, qualification_path=None, price: dict | None = None):
    """What chat() would refuse before sending, checked without the key (a placeholder never leaves this process):
    the request contract, the pinned prices, the policy price at the tier of this prompt's upper bound (Haiku above
    100,000 tokens; break test of #192, H-4), and the billing qualification for this model and max_tokens."""
    prob = key_problem() or request_problem(body)
    if prob:
        return prob
    try:
        if price is not None:
            prob = _price_below(price, pinned_rates(body["model"], prompt_tokens_estimate(body)))
            if prob:
                return prob
        pinned_prices()
        fn = DA.build_dispatch_fn(api_key=_NO_KEY, endpoint=DA.APPROVED_ENDPOINT,
                                  max_tokens=body["max_tokens"],
                                  qualification_path=Path(qualification_path or DA.QUALIFICATION_PATH))
        fn.input_token_ceiling(MODEL_TO_PROFILE[body["model"]])
        if fn.price_sha256 != PRICES_SHA256:
            return "the billing qualification is bound to another price file than the pinned tools/prices-2.json"
    except DA.DispatchRefused as exc:
        return f"Anthropic dispatch adapter refused: {exc}"
    except (OSError, ValueError, BudgetError) as exc:
        return f"Anthropic preflight failed: {exc}"
    return None


# ---- this user's Anthropic spend ledger (break test of #187, BT4) --------------------------------

SPEND_LEDGER_NAME = "spend.jsonl"


def state_dir(beside: Path | None = None) -> Path:
    """<home>/.local/state/holdshort/anthropic, beside the OpenRouter ledgers' grok/ directory.

    `beside` is that grok/ directory as the caller's own hosts/grok/openrouter.py instance computed it
    (hosts/grok/dispatch.py passes it, so both ledgers follow one state root, the offline tests' TEST_STATE_ROOT
    included); without it, this module's private instance computes it."""
    return Path(beside if beside is not None else OR.state_dir()).parent / "anthropic"


def spend_ledger_path(beside: Path | None = None) -> Path:
    return state_dir(beside) / SPEND_LEDGER_NAME


def ensure_state_dir(beside: Path | None = None) -> Path:
    """Create state_dir() (0700) if needed and check it as OR.ensure_state_dir() checks grok/. A given `beside` must
    already be ensured by the caller (its parent, holdshort/, then is too)."""
    if beside is None:
        OR.ensure_state_dir()  # creates and checks <home>/.local/state/holdshort
    d = state_dir(beside)
    try:
        try:
            os.mkdir(d, 0o700)
            os.chmod(d, 0o700)
        except FileExistsError:
            pass
        prob = OR._own_dir_problem(d, True)
    except OSError as exc:
        raise LedgerError(f"per-user state directory {d} unusable: {exc}; real mode fails closed") from exc
    if prob:
        raise LedgerError(f"per-user state directory unusable: {prob}; real mode fails closed")
    return d


def spend_ledger_problem(given=None, beside: Path | None = None):
    """(path, None) with this user's one Anthropic spend ledger (given must be it, or None), else (None, reason)."""
    try:
        led = ensure_state_dir(beside) / SPEND_LEDGER_NAME
    except LedgerError as exc:
        return None, str(exc)
    prob = OR.fixed_path_problem(given, led, "spend ledger")
    for f in (led, OR._head_path(led), led.with_name(led.name + ".lock")):
        prob = prob or OR.own_file_problem(f)
    return (None, prob) if prob else (led, None)


# ---- the call -----------------------------------------------------------------------------------

def content_of(response) -> str:
    try:
        return "".join(b["text"] for b in response["content"] if isinstance(b, dict) and b.get("type") == "text")
    except (KeyError, TypeError):
        return ""


class _HeaderRecorder:
    """Wraps the adapter's opener for one call: records the HTTP status and the response's anthropic-ratelimit-* and
    request-id headers (never a request header, so never the key). Redirect refusal stays the adapter's."""

    def __init__(self, inner):
        self.inner, self.seen = inner, {}

    def _keep(self, status, headers):
        self.seen = {"http-status": status, "headers": {k.lower(): v for k, v in (headers or {}).items()
                                                        if k.lower().startswith("anthropic-ratelimit") or k.lower() == "request-id"}}

    def open(self, req, *a, **k):
        try:
            resp = self.inner.open(req, *a, **k)
        except DA.urllib.error.HTTPError as exc:
            self._keep(exc.code, dict(exc.headers.items()) if exc.headers else {})
            raise
        self._keep(getattr(resp, "status", None), dict(resp.headers.items()) if getattr(resp, "headers", None) else {})
        return resp


def _log(path: Path, entry: dict) -> None:
    OR._log(path, entry)


def chat(body: dict, price: dict, *, ledger: Path, request_log: Path, kind: str, label: str,
         stop_at: float = STOP_AT_USD, timeout: float = CHAT_TIMEOUT_S, qualification_path: Path | None = None) -> dict:
    """One real POST /v1/messages through tools/dispatch_adapter.py, reserved first and settled after.

    Raises BudgetError (or LedgerError) before anything is reserved or sent when the key is missing, the body breaks
    the request contract, the billing qualification refuses, the policy price is below the pinned rate, the ledger
    is foreign or broken, or the worst case would pass stop_at.
    """
    key = _key()
    if key is None:
        raise BudgetError(f"{KEY_ENV} is not set")
    prob = key_problem() or request_problem(body)
    if prob:
        raise BudgetError(prob)
    model, mt = body["model"], body["max_tokens"]
    pid = MODEL_TO_PROFILE[model]
    est = prompt_tokens_estimate(body)
    prices = pinned_prices()
    prob = _price_below(price, pinned_rates(model, est, prices))
    if prob:
        raise BudgetError(prob)
    try:
        fn = DA.build_dispatch_fn(api_key=key, endpoint=DA.APPROVED_ENDPOINT, max_tokens=mt, timeout_s=timeout,
                                  qualification_path=Path(qualification_path or DA.QUALIFICATION_PATH))
        ceiling = fn.input_token_ceiling(pid)  # refuses an unqualified profile or a max_tokens above its ceiling
    except DA.DispatchRefused as exc:
        raise BudgetError(f"Anthropic dispatch adapter refused before sending: {exc}") from None
    if fn.price_sha256 != PRICES_SHA256:
        raise BudgetError("the billing qualification is bound to another price file than the pinned tools/prices-2.json")
    prob = ledger_account_problem(ledger)
    if prob:
        raise BudgetError(prob)
    worst = worst_case_micro(est, mt, price)
    call_id = OR.reserve(ledger, worst, stop_at, {"account": ACCOUNT, "kind": kind, "label": label,
                                                  "model-requested": model, "provider-requested": PROVIDER,
                                                  "prompt-estimate": est, "max-tokens": mt,
                                                  "input-token-ceiling": ceiling})
    sent = {"model": model, "max_tokens": mt, "messages": body["messages"], "service_tier": "standard_only",
            "inference_geo": "global", "stream": False}
    _log(request_log, {"ts": now_iso(), "call-id": call_id, "method": "POST", "url": DA.APPROVED_ENDPOINT + "/v1/messages",
                       "headers": {"x-api-key": "[REDACTED]", "anthropic-version": "2023-06-01",
                                   "content-type": "application/json"}, "body": sent})
    doc, error = None, None
    recorder, opener = _HeaderRecorder(DA._HTTP_OPENER), DA._HTTP_OPENER
    DA._HTTP_OPENER = recorder  # this module's private adapter instance only
    try:
        doc = fn.complete(pid, body["messages"][0]["content"])
    except DA.DispatchRefused as exc:  # HTTP, identity, cache or scope refusal: what was billed is unknown
        error = f"refused: {exc}"
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        # http.client's IncompleteRead, BadStatusLine and LineTooLong are not OSError (break test of #192, H-1)
        error = f"{type(exc).__name__}: {exc}"
    finally:
        DA._HTTP_OPENER = opener
    del key
    usage = doc.get("usage") if isinstance(doc, dict) else None
    stop = doc.get("stop_reason") if isinstance(doc, dict) else None
    violation = None
    if doc is None:
        cost, source = worst, "reply refused or unreadable (usage unknown): kept at worst case"
        violation = error
    else:
        pt, ot = usage["input_tokens"], usage["output_tokens"]  # checked by the adapter: non-negative ints in scope
        actual = pinned_rates(model, pt, prices)
        cost = OR._ceil(Decimal(pt) * OR._rate(actual, "input-per-mtok") + Decimal(ot) * OR._rate(actual, "output-per-mtok"))
        source = "tokens x pinned price (Anthropic reports no cost; thinking is inside output_tokens)"
        if pt > est:
            violation = f"input tokens {pt} above the prompt upper bound {est} the reservation assumed"
            cost, source = max(cost, worst), "contract violation: no less than the worst case"
        elif stop == "refusal":
            violation = "stop_reason refusal: the model declined the task"
    thinking = ((usage or {}).get("output_tokens_details") or {}).get("thinking_tokens") if isinstance(usage, dict) else None
    contract_ok = doc is not None and violation is None
    # owner's decision (2026-12-06): a reply cut at max_tokens is not a success; its true cost is settled all the same
    incomplete = ("stop_reason max_tokens: the reply was cut at the max_tokens limit (incomplete)"
                  if contract_ok and stop == "max_tokens" else None)
    ok = contract_ok and incomplete is None
    meta = {"account": ACCOUNT, "kind": kind, "label": label, "model-requested": model, "provider-requested": PROVIDER,
            "model-reported": doc.get("model") if isinstance(doc, dict) else None, "generation-id":
            doc.get("id") if isinstance(doc, dict) else None, "stop-reason": stop, "identity-ok": doc is not None,
            "contract-ok": contract_ok, "contract-violation": violation, "incomplete": incomplete,
            "prompt-tokens": (usage or {}).get("input_tokens"),
            "completion-tokens": (usage or {}).get("output_tokens"), "reasoning-tokens": thinking,
            "cost-source": source, "worst-case-micro": worst, "error": (error or "")[:500] or None,
            "http-status": recorder.seen.get("http-status"), "response-headers": recorder.seen.get("headers")}
    settle(ledger, call_id, cost, meta)
    _log(request_log, {"ts": now_iso(), "call-id": call_id, "ok": ok, "stop-reason": stop, "contract-violation": violation,
                       "incomplete": incomplete,
                       "model-reported": meta["model-reported"], "usage": usage, "error": meta["error"]})
    # status: the HTTP status observed; provider-reported: Anthropic's API reports none (break test of #192, H-8)
    return {"status": recorder.seen.get("http-status"), "response": doc, "error": error, "identity-ok": doc is not None,
            "contract-ok": contract_ok, "contract-violation": violation, "incomplete": incomplete, "ok": ok,
            "stop-reason": stop, "cost-micro": cost,
            "cost-usd": micro_to_usd(cost), "worst-case-micro": worst, "worst-case-usd": micro_to_usd(worst),
            "cost-source": source, "max-tokens": mt, "prompt-estimate": est, "model-reported": meta["model-reported"],
            "provider-reported": None, "transport": "api.anthropic.com", "prompt-tokens": meta["prompt-tokens"],
            "completion-tokens": meta["completion-tokens"], "reasoning-tokens": thinking,
            "http-status": meta["http-status"], "response-headers": meta["response-headers"],
            "usage": usage}


def success(r: dict) -> bool:
    """HTTP 200 from the requested model, usage inside the qualified scope, no violation, no refusal, and a complete
    reply (owner's decision: stop_reason max_tokens is incomplete, not a success)."""
    return (isinstance(r, dict) and r.get("status") == 200 and r.get("identity-ok") is True
            and r.get("contract-ok") is True and r.get("incomplete") is None)


# ---- operator CLI: plan (no key, no network) and smoke (one paid call, owner's go only) ----------

SMOKE_PROMPT = "Reply with exactly the word OK and nothing else."


def _smoke_body(model: str, max_tokens: int) -> dict:
    return {"model": model, "messages": [{"role": "user", "content": SMOKE_PROMPT}], "max_tokens": max_tokens}


def plan(model: str, max_tokens: int) -> dict:
    """The exact request and its worst case at the pinned price, computed offline."""
    body = _smoke_body(model, max_tokens)
    prob = request_problem(body)
    if prob:
        raise BudgetError(prob)
    est = prompt_tokens_estimate(body)
    price = pinned_rates(model, est)
    worst = worst_case_micro(est, max_tokens, price)
    return {"model": model, "max-tokens": max_tokens, "prompt": SMOKE_PROMPT, "prompt-upper-bound-tokens": est,
            "price-per-mtok": price, "worst-case-micro": worst, "worst-case-usd": micro_to_usd(worst)}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Claude via Anthropic's API: plan (offline) or smoke (ONE paid call).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "smoke"):
        sp = sub.add_parser(name)
        sp.add_argument("--model", required=True, choices=sorted(MODEL_TO_PROFILE))
        sp.add_argument("--max-tokens", type=int, required=True)
        if name == "smoke":
            sp.add_argument("--ledger", type=Path, default=None,
                            help="this user's Anthropic spend ledger (the default; a given path must be that file)")
            sp.add_argument("--request-log", type=Path, required=True)
            sp.add_argument("--qualification", type=Path, required=True, help="host-reviewed billing qualification")
            sp.add_argument("--approved-worst-case-usd", type=float, required=True,
                            help="the worst case the owner approved; refused unless it covers the computed one")
            sp.add_argument("--stop-at", type=float, default=STOP_AT_USD)
    args = ap.parse_args(argv)
    try:
        p = plan(args.model, args.max_tokens)
    except BudgetError as exc:
        print(f"REFUSED: {exc}")
        return 3
    print(json.dumps(p, indent=2))
    if args.cmd == "plan":
        return 0
    if args.request_log.resolve().is_relative_to(ROOT):
        print("REFUSED: keep the request log outside the repository")
        return 3
    args.ledger, prob = spend_ledger_problem(args.ledger)
    if prob:
        print(f"REFUSED: {prob}")
        return 3
    if OR.usd_to_micro(args.approved_worst_case_usd) < p["worst-case-micro"]:
        print(f"REFUSED: the approved worst case ${args.approved_worst_case_usd} is below the computed "
              f"${p['worst-case-usd']:.6f}")
        return 3
    try:
        before = spent_micro(args.ledger)
        r = chat(_smoke_body(args.model, args.max_tokens), p["price-per-mtok"], ledger=args.ledger,
                 request_log=args.request_log, kind="smoke", label="claude-anthropic-smoke", stop_at=args.stop_at,
                 qualification_path=args.qualification)
    except BudgetError as exc:
        print(f"REFUSED: {exc}; nothing sent")
        return 3
    after = spent_micro(args.ledger)
    keep = ("ok", "http-status", "stop-reason", "model-reported", "usage", "prompt-tokens", "completion-tokens",
            "reasoning-tokens", "cost-micro", "cost-usd", "worst-case-micro", "worst-case-usd", "cost-source",
            "contract-violation", "incomplete", "response-headers")
    print(json.dumps({**{k: r[k] for k in keep}, "ledger-before-micro": before, "ledger-after-micro": after}, indent=2))
    print("content:", content_of(r["response"])[:200])
    if r["incomplete"] is None and not r["ok"]:
        return 5
    if r["stop-reason"] != "end_turn":
        print(f"STOP: stop_reason {r['stop-reason']!r} is not end_turn")
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
