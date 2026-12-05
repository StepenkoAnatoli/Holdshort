#!/usr/bin/env python3
"""OpenRouter transport, live prices and the spend ledger for the Grok host adapter's REAL mode.

Real mode is off by default (hosts/grok/dispatch.py needs --real-openrouter). The only real host
accepted anywhere is OPENROUTER_BASE. The key is read from the OPENROUTER_API_KEY environment
variable inside this process only; it is never printed, logged, written or put in argv or a URL.
Request logs carry a redacted Authorization marker, never the value.

Spend ledger (JSON lines): a "reserve" entry with the worst-case cost is written before each real
call and a "settle" entry with the reported cost (usage.cost) or, failing that, a cost computed
from the token counts and the live price, after it. An unsettled reservation counts at its worst
case, so a crash can only over-count. HARD_CAP_USD and STOP_AT_USD are ceilings no policy can raise.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
HARD_CAP_USD = 5.00
STOP_AT_USD = 4.50
KEY_ENV = "OPENROUTER_API_KEY"
PROVIDER_ONLY = ["xai"]  # xAI's own endpoints; no fallback to other providers (e.g. Bedrock)


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy


OPENER_FACTORY = _opener  # tests replace this; nothing else should


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def has_key() -> bool:
    return bool(os.environ.get(KEY_ENV, "").strip())


def _get_json(path: str, auth: bool, timeout: float = 30):
    headers = {"Authorization": "Bearer " + os.environ[KEY_ENV].strip()} if auth else {}
    req = urllib.request.Request(OPENROUTER_BASE + path, headers=headers)
    with OPENER_FACTORY().open(req, timeout=timeout) as resp:
        return json.loads(resp.read(8 * 1024 * 1024))


def key_status() -> dict:
    """Limit and usage numbers of the key (GET /key). Nothing else is returned."""
    d = _get_json("/key", auth=True).get("data", {})
    return {k: d.get(k) for k in ("limit", "limit_remaining", "usage", "usage_daily", "usage_weekly", "usage_monthly", "limit_reset")}


def live_prices(model_ids: list[str]) -> dict:
    """Per-model USD per MTok from GET /models (no key), plus the highest xAI-endpoint price as the bound."""
    out = {"source": OPENROUTER_BASE + "/models and /models/<id>/endpoints", "fetched-at": now_iso()}
    models = {m["id"]: m for m in _get_json("/models", auth=False)["data"]}
    for mid in model_ids:
        m = models.get(mid)
        if m is None:
            raise ValueError(f"model {mid} not listed by OpenRouter")
        p = m["pricing"]
        listed_in, listed_out = float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6
        eps = _get_json(f"/models/{mid}/endpoints", auth=False)["data"]["endpoints"]
        xai = [e for e in eps if str(e.get("tag", "")).split("/")[0] in PROVIDER_ONLY]
        if not xai:
            raise ValueError(f"model {mid} has no xAI endpoint")
        max_in = max(float(e["pricing"]["prompt"]) for e in xai) * 1e6
        max_out = max(float(e["pricing"]["completion"]) for e in xai) * 1e6
        out[mid] = {
            # the bound Holdshort uses: the dearest xAI endpoint OpenRouter might pick (e.g. priority)
            "input-per-mtok": round(max(listed_in, max_in), 6),
            "output-per-mtok": round(max(listed_out, max_out), 6),
            "listed-input-per-mtok": round(listed_in, 6),
            "listed-output-per-mtok": round(listed_out, 6),
            "xai-endpoints": sorted(str(e.get("tag")) for e in xai),
            "long-context-override": p.get("overrides"),
        }
    return out


def prompt_tokens_estimate(body: dict) -> int:
    """Conservative: one token per 3 UTF-8 bytes of the messages, plus a margin."""
    text = json.dumps(body.get("messages", []), ensure_ascii=False).encode("utf-8")
    return math.ceil(len(text) / 3) + 64


def worst_case_usd(prompt_est: int, max_tokens: int, price: dict) -> float:
    return prompt_est * price["input-per-mtok"] / 1e6 + max_tokens * price["output-per-mtok"] / 1e6


def max_tokens_within(budget_usd: float, prompt_est: int, price: dict) -> int:
    left = budget_usd - prompt_est * price["input-per-mtok"] / 1e6
    return max(0, math.floor(left * 1e6 / price["output-per-mtok"]))


def read_ledger(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def spent_usd(path: Path) -> float:
    """Settled costs plus the worst case of every unsettled reservation."""
    res, settled = {}, {}
    for e in read_ledger(path):
        if e.get("entry") == "reserve":
            res[e["call-id"]] = float(e["worst-case-usd"])
        elif e.get("entry") == "settle":
            settled[e["call-id"]] = float(e["cost-usd"])
    return round(sum(settled.get(k, v) for k, v in res.items()) + sum(v for k, v in settled.items() if k not in res), 6)


def _append(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


class BudgetError(Exception):
    pass


def budget_problem(ledger: Path, worst: float, stop_at: float = STOP_AT_USD):
    stop_at = min(stop_at, STOP_AT_USD, HARD_CAP_USD)
    spent = spent_usd(ledger)
    if not (spent + worst <= stop_at):
        return f"worst case ${worst:.6f} + spent ${spent:.6f} > stop-at ${stop_at:.2f} (hard cap ${HARD_CAP_USD:.2f})"
    return None


def chat(body: dict, price: dict, *, ledger: Path, request_log: Path, kind: str, label: str,
         stop_at: float = STOP_AT_USD, timeout: float = 300) -> dict:
    """One real POST /chat/completions with reservation, settlement and a redacted request log.

    body must carry model and max_tokens. Raises BudgetError before sending when the worst case
    would pass stop_at. Returns {"status", "response" (parsed or None), "error", "cost-usd", ...}.
    """
    if not has_key():
        raise BudgetError(f"{KEY_ENV} is not set")
    body = dict(body)
    body["usage"] = {"include": True}
    body["provider"] = {"only": PROVIDER_ONLY, "allow_fallbacks": False}
    if not (isinstance(body.get("max_tokens"), int) and body["max_tokens"] > 0):
        raise BudgetError("max_tokens must be a positive integer")
    est = prompt_tokens_estimate(body)
    worst = round(worst_case_usd(est, body["max_tokens"], price), 6)
    prob = budget_problem(ledger, worst, stop_at)
    if prob:
        raise BudgetError(prob)
    call_id = uuid.uuid4().hex
    _append(ledger, {"entry": "reserve", "call-id": call_id, "ts": now_iso(), "kind": kind, "label": label,
                     "model-requested": body["model"], "prompt-estimate": est, "max-tokens": body["max_tokens"],
                     "worst-case-usd": worst})
    _append(request_log, {"ts": now_iso(), "call-id": call_id, "method": "POST",
                          "url": OPENROUTER_BASE + "/chat/completions",
                          "headers": {"Authorization": "Bearer [REDACTED]", "Content-Type": "application/json"},
                          "body": body})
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
        error = exc.read(4096).decode("utf-8", "replace")
    except (OSError, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    usage = (parsed or {}).get("usage") or {}
    pt, ct = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if isinstance(usage.get("cost"), (int, float)):
        cost, source = float(usage["cost"]), "usage.cost"
    elif isinstance(pt, int) and isinstance(ct, int):
        cost, source = pt * price["input-per-mtok"] / 1e6 + ct * price["output-per-mtok"] / 1e6, "computed from tokens x bound price"
    elif status in (400, 401, 402, 403, 404, 429) and parsed is None:
        cost, source = 0.0, f"HTTP {status}: request rejected before generation (no tokens reported)"
    else:
        cost, source = worst, "unknown: counted at worst case"
    details = usage.get("completion_tokens_details") or {}
    settle = {"entry": "settle", "call-id": call_id, "ts": now_iso(), "kind": kind, "label": label,
              "model-requested": body["model"], "model-reported": (parsed or {}).get("model"),
              "provider-reported": (parsed or {}).get("provider"), "generation-id": (parsed or {}).get("id"),
              "http-status": status, "prompt-tokens": pt, "completion-tokens": ct,
              "reasoning-tokens": details.get("reasoning_tokens"), "cost-usd": round(cost, 8), "cost-source": source,
              "worst-case-usd": worst, "error": (error or "")[:500] or None}
    _append(ledger, settle)
    _append(request_log, {"ts": now_iso(), "call-id": call_id, "response-status": status,
                          "model-reported": settle["model-reported"], "provider-reported": settle["provider-reported"],
                          "usage": usage or None, "error": settle["error"]})
    return {"status": status, "response": parsed, "error": error, **{k: settle[k] for k in (
        "cost-usd", "cost-source", "model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
        "reasoning-tokens", "worst-case-usd")}}


def content_of(response: dict | None) -> str:
    try:
        return response["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        return ""
