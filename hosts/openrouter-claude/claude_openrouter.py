#!/usr/bin/env python3
"""OpenRouter transport for Anthropic's Claude models: the Grok host's guarantees, with the provider pinned to Anthropic.

This module does not copy the money code. It loads hosts/grok/openrouter.py as a private module instance (OR) and
reuses its integer-microdollar arithmetic, the prompt upper bound, the price-snapshot freshness rule and the
hash-chained spend ledger. A Grok call and a Claude call can therefore share one spend ledger and one stop-at
(STOP_AT_USD under HARD_CAP_USD). hosts/grok/openrouter.py is pinned by PROTOCOL-66 (execution-path-sha256), so
it is read, never edited, and never mutated (OR.PROVIDER_ONLY stays ["xai"]).

What differs from the Grok transport:
  * Provider: provider.only ["anthropic"], allow_fallbacks false (Anthropic's own API; no Bedrock, Vertex, Azure
    or Claude Platform on AWS). A reply counts only when it reports exactly the requested model and the provider
    "Anthropic".
  * Cold-cache rule (CLAUDE.md, PHASE3 preregistration, PHASE4 live-start packet): the request may carry only
    model, plain-text user/assistant messages, max_tokens, reasoning and temperature. cache_control, a system
    message or field, tools and caller-supplied provider/usage are refused before any reservation. A reply whose
    usage reports any nonzero or unreadable cache read or write (prompt_tokens_details.cached_tokens /
    cache_write_tokens, cache_discount, Anthropic-style cache_read_input_tokens / cache_creation_input_tokens /
    cache_creation) is a contract violation: settled at no less than the worst case, not a successful call.
  * Reasoning (extended thinking): only reasoning.max_tokens (1024 <= budget < max_tokens), reasoning.effort (with
    max_tokens > 1024, OpenRouter's budget floor), {"enabled": false} and exclude are accepted, and never with
    temperature. The worst case is max_tokens x the output price, so it covers the thinking inside max_tokens.
    Settlement takes the larger of usage.cost and tokens x the bound price; a reply without usage.cost settles at
    the worst case. Reasoning tokens above completion tokens, or completion tokens above max_tokens, contradict
    the accounting this bound rests on, and so do prompt tokens above the prompt upper bound: a contract violation
    settled at no less than the worst case and no less than (prompt, completion + reasoning) x the bound price.
  * Prices: the bound is the dearest rate on Anthropic's own endpoints and the listed model price, including the
    long-context overrides and the cache-write rates (a cache write is billed up to 2x input). The live bound
    must not exceed the policy snapshot.

The key is read from OPENROUTER_API_KEY inside this process only (as in the Grok module); request logs carry
"Bearer [REDACTED]". Redirects and proxies are never followed (OR._opener).
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import urllib.error
import urllib.request
import http.client
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
GROK_OPENROUTER = HERE.parent / "grok" / "openrouter.py"


def _load_grok_openrouter():
    spec = importlib.util.spec_from_file_location("holdshort_openrouter_claude_base", GROK_OPENROUTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OR = _load_grok_openrouter()

# shared, unchanged: money, prompt bound, snapshot freshness, ledger, limits
OPENROUTER_BASE, KEY_ENV, MICRO = OR.OPENROUTER_BASE, OR.KEY_ENV, OR.MICRO
HARD_CAP_USD, STOP_AT_USD, PRICE_MARGIN, CHAT_TIMEOUT_S = OR.HARD_CAP_USD, OR.STOP_AT_USD, OR.PRICE_MARGIN, OR.CHAT_TIMEOUT_S
BudgetError, LedgerError = OR.BudgetError, OR.LedgerError
has_key, now_iso, content_of = OR.has_key, OR.now_iso, OR.content_of
snapshot_problem, prompt_tokens_estimate = OR.snapshot_problem, OR.prompt_tokens_estimate
worst_case_micro, max_tokens_within, usd_to_micro, micro_to_usd = OR.worst_case_micro, OR.max_tokens_within, OR.usd_to_micro, OR.micro_to_usd
reserve, settle, read_ledger, spent_micro, spent_usd, budget_problem = OR.reserve, OR.settle, OR.read_ledger, OR.spent_micro, OR.spent_usd, OR.budget_problem

PROVIDER = "anthropic"                # the policy profile's "provider" and the authorization destination
PROVIDER_ONLY = ["anthropic"]         # OpenRouter's slug for Anthropic's own API; no fallback to other hosts of Claude
EXPECTED_PROVIDER = "Anthropic"       # the provider name OpenRouter reports for those endpoints
PROVIDER_LABEL = "Anthropic"
MODEL_ID = re.compile(r"^anthropic/[a-z0-9][a-z0-9.-]*$")  # no ":batch" / ":thinking" variants, no path tricks
BODY_KEYS = frozenset({"model", "messages", "max_tokens", "reasoning", "temperature"})
REASONING_KEYS = frozenset({"max_tokens", "effort", "enabled", "exclude"})
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
REASONING_MIN_BUDGET = 1024           # OpenRouter: reasoning.max_tokens used directly, minimum 1024; effort floor 1024
CACHE_DETAIL_KEYS = ("cached_tokens", "cache_write_tokens")
CACHE_USAGE_KEYS = ("cache_discount", "cache_read_input_tokens", "cache_creation_input_tokens", "cache_creation")
PRICE_INPUT_KEYS = ("prompt", "input_cache_write", "input_cache_write_1h")


def _opener():
    return OR._opener()  # no proxy, no redirect (the key never leaves openrouter.ai)


OPENER_FACTORY = _opener  # tests replace this; nothing else should


def _get_json(path: str, auth: bool, timeout: float = 30):
    headers = {"Authorization": "Bearer " + os.environ[KEY_ENV].strip()} if auth else {}
    req = urllib.request.Request(OPENROUTER_BASE + path, headers=headers)
    with OPENER_FACTORY().open(req, timeout=timeout) as resp:
        return json.loads(resp.read(8 * 1024 * 1024))


# ---- request contract -------------------------------------------------------------------------

def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def reasoning_problem(reasoning, max_tokens: int):
    if not isinstance(reasoning, dict):
        return "reasoning must be an object"
    extra = sorted(set(reasoning) - REASONING_KEYS)
    if extra:
        return f"unsupported reasoning keys: {', '.join(extra)}"
    if "exclude" in reasoning and not isinstance(reasoning["exclude"], bool):
        return "reasoning.exclude must be a boolean"
    if "max_tokens" in reasoning and "effort" in reasoning:
        return "give reasoning.max_tokens or reasoning.effort, not both"
    if "max_tokens" in reasoning:
        b = reasoning["max_tokens"]
        if not _int(b):
            return "reasoning.max_tokens must be an integer"
        if b < REASONING_MIN_BUDGET:
            return f"reasoning.max_tokens must be at least {REASONING_MIN_BUDGET} (OpenRouter's minimum)"
        if b >= max_tokens:
            return (f"reasoning.max_tokens must be below max_tokens ({b} >= {max_tokens}): the worst case bounds the "
                    "thinking only inside max_tokens")
        if reasoning.get("enabled") is False:
            return "reasoning.enabled false contradicts reasoning.max_tokens"
        return None
    if "effort" in reasoning:
        if reasoning["effort"] not in EFFORTS:
            return f"reasoning.effort must be one of {', '.join(EFFORTS)}"
        if max_tokens <= REASONING_MIN_BUDGET:
            return (f"reasoning.effort needs max_tokens above {REASONING_MIN_BUDGET} (the effort budget's floor), "
                    f"got {max_tokens}")
        if reasoning.get("enabled") is False:
            return "reasoning.enabled false contradicts reasoning.effort"
        return None
    if reasoning.get("enabled") is False:
        return None
    return "reasoning needs an explicit budget (max_tokens or effort) or enabled false: an unbudgeted thinking mode is not bounded here"


def request_problem(body) -> str | None:
    """Why this body may not be sent to Claude under the cold-cache rule and the worst-case bound, or None."""
    if not isinstance(body, dict):
        return "request body must be an object"
    extra = sorted(set(body) - BODY_KEYS)
    if extra:
        return f"unsupported request fields: {', '.join(extra)} (cold-cache rule: model, messages, max_tokens, reasoning, temperature only)"
    model = body.get("model")
    if not isinstance(model, str) or not MODEL_ID.match(model) or ".." in model:
        return f"{model!r} is not an Anthropic model id (anthropic/<name>, no variant suffix)"
    mt = body.get("max_tokens")
    if not _int(mt) or mt <= 0:
        return "max_tokens must be a positive integer"
    try:
        msgs = OR.validate_messages(body)
    except ValueError as exc:
        return f"unsupported request: {exc}"
    if any(m["role"] == "system" for m in msgs):
        return "no system message on a Claude call (fold the instructions into the user message)"
    if "reasoning" in body:
        prob = reasoning_problem(body["reasoning"], mt)
        if prob:
            return prob
        if "temperature" in body and body["reasoning"].get("enabled") is not False:
            return "temperature cannot be set together with extended thinking (Anthropic refuses it)"
    if "temperature" in body:
        t = body["temperature"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or not 0 <= t <= 1:
            return "temperature must be a number in [0, 1]"
    return None


# ---- prices -----------------------------------------------------------------------------------

def _usd_per_mtok(pricing: dict, keys) -> list[float]:
    out = []
    for k in keys:
        if k in pricing:
            v = float(pricing[k])  # ValueError on anything unreadable: the bound cannot be established
            if not math.isfinite(v) or v < 0:
                raise ValueError(f"price {k} unusable")
            out.append(v * 1e6)
    return out


def _bound_rates(pricing: dict) -> tuple[list[float], list[float]]:
    ins, outs = _usd_per_mtok(pricing, PRICE_INPUT_KEYS), _usd_per_mtok(pricing, ("completion",))
    for o in pricing.get("overrides") or []:
        if not isinstance(o, dict):
            raise ValueError("price override unusable")
        ins += _usd_per_mtok(o, PRICE_INPUT_KEYS)
        outs += _usd_per_mtok(o, ("completion",))
    return ins, outs


def live_prices(model_ids: list[str]) -> dict:
    """USD per MTok bounds from GET /models and /models/<id>/endpoints (no key), Anthropic's own endpoints only."""
    out = {"source": OPENROUTER_BASE + "/models and /models/<id>/endpoints (provider anthropic)", "fetched-at": now_iso()}
    models = {m["id"]: m for m in _get_json("/models", auth=False)["data"]}
    for mid in model_ids:
        if not isinstance(mid, str) or not MODEL_ID.match(mid):
            raise ValueError(f"{mid!r} is not an Anthropic model id")
        m = models.get(mid)
        if m is None:
            raise ValueError(f"model {mid} not listed by OpenRouter")
        listed = m["pricing"]
        ins, outs = _bound_rates(listed)
        listed_in, listed_out = float(listed["prompt"]) * 1e6, float(listed["completion"]) * 1e6
        eps = _get_json(f"/models/{mid}/endpoints", auth=False)["data"]["endpoints"]
        own = [e for e in eps if str(e.get("tag", "")).split("/")[0] in PROVIDER_ONLY]
        if not own:
            raise ValueError(f"model {mid} has no Anthropic endpoint")
        for e in own:
            i, o = _bound_rates(e["pricing"])
            ins, outs = ins + i, outs + o
        if not ins or not outs:
            raise ValueError(f"model {mid}: no usable price")
        out[mid] = {
            "input-per-mtok": round(max(ins), 6),
            "output-per-mtok": round(max(outs), 6),
            "listed-input-per-mtok": round(listed_in, 6),
            "listed-output-per-mtok": round(listed_out, 6),
            "anthropic-endpoints": sorted(str(e.get("tag")) for e in own),
            "bound-includes": "listed and Anthropic-endpoint prompt, cache-write (5 min and 1 h) and long-context override rates",
            "long-context-override": listed.get("overrides"),
        }
    return out


def live_price_problem(model: str, snapshot_price: dict):
    """Fetch the live bound price; refuse when it cannot be fetched or exceeds the snapshot."""
    try:
        live = live_prices([model])[model]
    except Exception as exc:  # any failure: freshness cannot be established
        return f"price freshness cannot be established: live price fetch failed ({type(exc).__name__})"
    for k in ("input-per-mtok", "output-per-mtok"):
        try:
            if OR._rate(live, k) > OR._rate(snapshot_price, k):
                return f"live {k} {live[k]} exceeds the policy snapshot {snapshot_price[k]} (price changed; regenerate the policy)"
        except BudgetError as exc:
            return f"live price unusable: {exc}"
    return None


# ---- settlement -------------------------------------------------------------------------------

def _count(v):
    return v if _int(v) and v >= 0 else None


def _nonzero_or_unreadable(v) -> bool:
    if v is None:
        return False
    if isinstance(v, dict):
        return any(_nonzero_or_unreadable(x) for x in v.values())
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return True
    return v != 0


def cache_usage_problem(usage: dict):
    """A nonzero or unreadable cache read or write in usage, or None (the cold-cache rule allows none)."""
    details = usage.get("prompt_tokens_details")
    if details is not None and not isinstance(details, dict):
        return "cache usage unreadable (prompt_tokens_details is not an object)"
    found = [f"prompt_tokens_details.{k}" for k in CACHE_DETAIL_KEYS if _nonzero_or_unreadable((details or {}).get(k))]
    found += [k for k in CACHE_USAGE_KEYS if _nonzero_or_unreadable(usage.get(k))]
    if found:
        return "cache read or write reported (" + ", ".join(found) + "): the cold-cache rule allows none"
    return None


def settlement(status, parsed, price: dict, worst_micro: int, max_tokens: int, identity_ok: bool,
               prompt_estimate: int | None = None):
    """(cost_micro, source, violation): never below what the reply proves was used; unknown => worst case.

    violation is None, or why the reply breaks the contract (cache usage, reasoning or completion tokens outside
    the bound, prompt tokens above the prompt upper bound the reservation used); a violation is settled at no less
    than the worst case.
    """
    if status != 200 or not isinstance(parsed, dict):
        return worst_micro, f"HTTP {status} or unreadable reply: kept at worst case", None
    if not identity_ok:
        return worst_micro, "model or provider is not the requested one: kept at worst case", None
    usage = parsed.get("usage")
    if not isinstance(usage, dict):
        return worst_micro, "usage missing: kept at worst case", "usage missing"
    details = usage.get("completion_tokens_details")
    pt, ct = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
    rt = _count(details.get("reasoning_tokens")) if isinstance(details, dict) and "reasoning_tokens" in details else 0
    if details is not None and not isinstance(details, dict):
        rt = None
    rep = usage.get("cost")
    rep_ok = rep is not None and not isinstance(rep, bool) and isinstance(rep, (int, float)) and math.isfinite(rep) and rep >= 0
    reported = usd_to_micro(rep) if rep_ok else None
    if pt is None or ct is None or rt is None:
        return max(worst_micro, reported or 0), "usage token counts missing or invalid: kept at worst case", \
            "usage token counts missing or invalid"
    # documented: reasoning tokens are output tokens, counted inside completion_tokens; take both to never undercount
    out_tokens = ct + rt if rt > ct else ct
    computed = OR._ceil(Decimal(pt) * OR._rate(price, "input-per-mtok") + Decimal(out_tokens) * OR._rate(price, "output-per-mtok"))
    over_bound = OR._ceil(Decimal(pt) * OR._rate(price, "input-per-mtok") + Decimal(ct + rt) * OR._rate(price, "output-per-mtok"))
    violation = cache_usage_problem(usage)
    if violation is None and rt > ct:
        violation = f"reasoning tokens {rt} above completion tokens {ct} (contradicts the documented accounting)"
    if violation is None and (ct > max_tokens or rt > max_tokens):
        violation = f"completion {ct} / reasoning {rt} tokens above the max_tokens {max_tokens} sent (the bound was not honoured)"
    if violation is None and prompt_estimate is not None and pt > prompt_estimate:
        violation = f"prompt tokens {pt} above the prompt upper bound {prompt_estimate} the reservation assumed"
    if violation:
        return max(worst_micro, over_bound, reported or 0), f"contract violation ({violation}): no less than the worst case", violation
    if rep is not None and not rep_ok:
        return worst_micro, "usage.cost invalid: kept at worst case", None
    if reported is None:
        return worst_micro, "usage.cost missing: kept at worst case", None
    if reported >= computed:
        return reported, "usage.cost", None
    return computed, "tokens x bound price (usage.cost was lower)", None


# ---- the call ---------------------------------------------------------------------------------

def chat(body: dict, price: dict, *, ledger: Path, request_log: Path, kind: str, label: str,
         stop_at: float = STOP_AT_USD, timeout: float = CHAT_TIMEOUT_S) -> dict:
    """One real POST /chat/completions to Claude on Anthropic's own endpoints, reserved, settled and logged redacted.

    Raises BudgetError (or LedgerError) before anything is reserved or sent when the body breaks the request
    contract, the key is missing, the worst case would pass stop_at, or the ledger is not intact.
    """
    if not has_key():
        raise BudgetError(f"{KEY_ENV} is not set")
    prob = request_problem(body)
    if prob:
        raise BudgetError(prob)
    body = dict(body)
    body["usage"] = {"include": True}
    body["provider"] = {"only": list(PROVIDER_ONLY), "allow_fallbacks": False}
    mt = body["max_tokens"]
    est = prompt_tokens_estimate(body)
    worst = worst_case_micro(est, mt, price)
    call_id = reserve(ledger, worst, stop_at, {"kind": kind, "label": label, "model-requested": body["model"],
                                               "provider-requested": PROVIDER, "prompt-estimate": est, "max-tokens": mt,
                                               "reasoning-requested": body.get("reasoning")})
    OR._log(request_log, {"ts": now_iso(), "call-id": call_id, "method": "POST", "url": OPENROUTER_BASE + "/chat/completions",
                          "headers": {"Authorization": "Bearer [REDACTED]", "Content-Type": "application/json"}, "body": body})
    req = urllib.request.Request(OPENROUTER_BASE + "/chat/completions", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + os.environ[KEY_ENV].strip()}, method="POST")
    status, parsed, error = None, None, None
    try:
        with OPENER_FACTORY().open(req, timeout=timeout) as resp:
            status = resp.status
            parsed = json.loads(resp.read(16 * 1024 * 1024))
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            error = exc.read(4096).decode("utf-8", "replace")
        except Exception:
            error = f"HTTP {exc.code}"
    except (OSError, ValueError, http.client.HTTPException) as exc:
        error = f"{type(exc).__name__}: {exc}"
    p = parsed if isinstance(parsed, dict) else {}
    identity_ok = status == 200 and p.get("model") == body["model"] and p.get("provider") == EXPECTED_PROVIDER
    cost, source, violation = settlement(status, parsed, price, worst, mt, identity_ok, est)
    contract_ok = status == 200 and identity_ok and violation is None
    usage = p.get("usage") if isinstance(p.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    pdetails = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    meta = {"kind": kind, "label": label, "model-requested": body["model"], "provider-requested": PROVIDER,
            "model-reported": p.get("model"), "provider-reported": p.get("provider"), "generation-id": p.get("id"),
            "http-status": status, "identity-ok": identity_ok, "contract-ok": contract_ok, "contract-violation": violation,
            "prompt-tokens": usage.get("prompt_tokens"), "completion-tokens": usage.get("completion_tokens"),
            "reasoning-tokens": details.get("reasoning_tokens"), "cached-tokens": pdetails.get("cached_tokens"),
            "cache-write-tokens": pdetails.get("cache_write_tokens"), "cost-reported": usage.get("cost"),
            "cost-source": source, "worst-case-micro": worst, "error": (error or "")[:500] or None}
    settle(ledger, call_id, cost, meta)
    OR._log(request_log, {"ts": now_iso(), "call-id": call_id, "response-status": status, "identity-ok": identity_ok,
                          "contract-ok": contract_ok, "contract-violation": violation,
                          "model-reported": meta["model-reported"], "provider-reported": meta["provider-reported"],
                          "usage": usage or None, "error": meta["error"]})
    return {"status": status, "response": parsed, "error": error, "identity-ok": identity_ok, "contract-ok": contract_ok,
            "contract-violation": violation, "ok": contract_ok, "cost-micro": cost, "cost-usd": micro_to_usd(cost),
            "worst-case-micro": worst, "worst-case-usd": micro_to_usd(worst), "cost-source": source, "max-tokens": mt,
            "prompt-estimate": est,
            **{k: meta[k] for k in ("model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
                                    "reasoning-tokens", "cached-tokens", "cache-write-tokens")}}


def success(r: dict) -> bool:
    """A Claude dispatch succeeded only with HTTP 200, the requested model and provider, and no contract violation."""
    return isinstance(r, dict) and r.get("status") == 200 and r.get("identity-ok") is True and r.get("contract-ok") is True
