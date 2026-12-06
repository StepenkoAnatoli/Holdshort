#!/usr/bin/env python3
"""Step (a): ONE real chat completion through hosts/grok/openrouter.py chat(), to prove the transport end to end.

The ledger is this user's one spend ledger (BT4), created with the state directory 0700. Without --go it makes no request and never reads or tests the key: it prints the plan and the worst case.
With --go it needs OPENROUTER_API_KEY, reads the key's usage before and after (GET /key, free, numbers only),
makes exactly one POST, and writes sanitized evidence into --out. The call goes through chat(): xAI endpoints
only, no fallback, no redirect, reserve-before-send and settle in the hash-chained spend ledger, redacted
request log. The cap applies to THIS call on top of whatever the ledger already holds:
stop-at = ledger spent so far + --cap-usd (never above openrouter.STOP_AT_USD). Prices: --prices-file (offline) or the
free, key-less GET /models.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location("grok_openrouter_smoke", ROOT / "hosts" / "grok" / "openrouter.py")
OR = importlib.util.module_from_spec(spec)
spec.loader.exec_module(OR)

PROMPT = "Reply with exactly the one word: OK"
MAX_CAP_USD = 0.10


def plan(model: str, price: dict, ledger: Path, cap_usd: float, max_tokens: int) -> dict:
    body = {"model": model, "messages": [{"role": "user", "content": PROMPT}], "max_tokens": max_tokens,
            "temperature": 0, "reasoning": {"effort": "low"}}
    est = OR.prompt_tokens_estimate(body)
    worst = OR.worst_case_micro(est, max_tokens, price)
    spent = OR.spent_micro(ledger)
    stop_micro = min(spent + OR.usd_to_micro(cap_usd), OR.STOP_AT_MICRO)
    return {"body": body, "prompt-estimate": est, "worst-case-micro": worst, "spent-micro": spent,
            "stop-at-micro": stop_micro, "fits": spent + worst <= stop_micro}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="x-ai/grok-4.20")
    ap.add_argument("--ledger", type=Path, help="default and only sensible value: this user's one spend ledger (openrouter.spend_ledger_path())")
    ap.add_argument("--request-log", type=Path, help="default: requests.jsonl in the per-user state directory")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cap-usd", type=float, default=MAX_CAP_USD)
    ap.add_argument("--max-tokens", type=int, default=1000)
    ap.add_argument("--prices-file", type=Path, help="offline: JSON {input-per-mtok, output-per-mtok} for the model")
    ap.add_argument("--go", action="store_true", help="make the one real call (needs the owner's go for this step)")
    a = ap.parse_args(argv)
    if not (0 < a.cap_usd <= MAX_CAP_USD):
        raise SystemExit(f"--cap-usd must be in (0, {MAX_CAP_USD}]")
    if a.ledger is None:   # BT4: one spend ledger per user, so the stop-at counts every step
        a.ledger = OR.ensure_state_dir() / OR.SPEND_LEDGER_NAME
    else:
        prob = OR.fixed_path_problem(a.ledger, OR.state_dir() / OR.SPEND_LEDGER_NAME, "spend ledger")
        if prob:
            raise SystemExit(f"refusing: {prob}")
    if a.request_log is None:
        a.request_log = a.ledger.parent / OR.REQUEST_LOG_NAME
    price = json.loads(a.prices_file.read_text()) if a.prices_file else OR.live_prices([a.model])[a.model]
    p = plan(a.model, price, a.ledger, a.cap_usd, a.max_tokens)
    print(f"plan: model {a.model} (xAI endpoints only), max_tokens {a.max_tokens}, prompt upper bound {p['prompt-estimate']}, "
          f"bound price ${price['input-per-mtok']}/${price['output-per-mtok']} per MTok (x{OR.PRICE_MARGIN} margin), "
          f"worst case ${OR.micro_to_usd(p['worst-case-micro']):.6f}, ledger spent ${OR.micro_to_usd(p['spent-micro']):.6f}, "
          f"stop-at ${OR.micro_to_usd(p['stop-at-micro']):.6f}")
    if not p["fits"]:
        print("REFUSED: the worst case does not fit under this step's cap; nothing sent")
        return 3
    if not a.go:
        print("dry run: no --go, no request, key not read")
        return 0
    if not OR.has_key():
        print(f"REFUSED: {OR.KEY_ENV} is not set; nothing sent")
        return 3
    a.out.mkdir(parents=True, exist_ok=True)
    before = OR.key_status()
    r = OR.chat(p["body"], price, ledger=a.ledger, request_log=a.request_log, kind="smoke", label=f"{a.model}:smoke",
                stop_at=OR.micro_to_usd(p["stop-at-micro"]), timeout=120)
    after = OR.key_status()
    content = OR.content_of(r["response"]).strip() if r["response"] else ""
    ev = {"model-requested": a.model, "http-status": r["status"], "identity-ok": r["identity-ok"],
          "model-reported": r["model-reported"], "provider-reported": r["provider-reported"],
          "prompt-tokens": r["prompt-tokens"], "completion-tokens": r["completion-tokens"],
          "reasoning-tokens": r["reasoning-tokens"], "cost-usd-booked": r["cost-usd"], "cost-source": r["cost-source"],
          "worst-case-usd": r["worst-case-usd"], "reply": content[:80], "reply-is-OK": content.upper().startswith("OK"),
          "error": (r["error"] or "")[:200] or None,
          "key-usage-before-usd": before.get("usage"), "key-usage-after-usd": after.get("usage"),
          "key-billed-usd": None if None in (before.get("usage"), after.get("usage")) else round(after["usage"] - before["usage"], 8),
          "key-limit-usd": after.get("limit"), "key-limit-remaining-usd": after.get("limit_remaining")}
    (a.out / "smoke-result.json").write_text(json.dumps(ev, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(ev, indent=2))
    ok = r["status"] == 200 and r["identity-ok"] and ev["reply-is-OK"]
    print("SMOKE " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(main())
