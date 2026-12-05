#!/usr/bin/env python3
"""A SMALL real calibration (Gate 2 evidence) of OpenRouter x-ai models for 'general-coding'.

Its outcome is labelled "smoke-qualified" (or "not-qualified"), never a full qualification.

Not the full calibration kit (tools/calibration: preregistered protocol, subject pack, graders).
This is a smoke qualification the host declares for one test run: six short coding prompts graded
by hidden unit tests run locally, plus one context-headroom probe. The pass rule is fixed in
PASS_RULE below and written to protocol.json (with its sha256) before the first call.

Every call goes through hosts/grok/openrouter.py (spend ledger, stop-at, redacted request log).
Usage:
  openrouter_calibrate.py --models x-ai/grok-4.7 x-ai/grok-4.20 --out DIR --ledger spend.jsonl \
      --request-log requests.jsonl --budget-usd 1.50
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("grok_openrouter", HERE / "openrouter.py")
OR = importlib.util.module_from_spec(spec)
spec.loader.exec_module(OR)

CATEGORY = "general-coding"
PASS_RULE = {
    "category": CATEGORY,
    "coding-min-pass": 5,
    "coding-prompts": 6,
    "headroom-probe": "must pass; headroom-tested = its prompt + completion tokens",
    "model-identity": "every response reports exactly the requested model id and provider xAI",
    "label": "smoke-qualified (host-declared for one test run; not a tools/calibration kit qualification)",
    "validity-days": 30,
    "reasoning": {"effort": "low"},
    "note": "smoke qualification for one host test run, not the tools/calibration kit protocol",
}
SYSTEM = ("You are a careful Python engineer. Reply with exactly one ```python fenced code block containing "
          "the complete module solution.py and nothing else. Standard library only.")

TASKS = [
    ("parse_duration", "Write `parse_duration(s: str) -> int` returning seconds for strings like '2h', '1h30m', '45s', "
     "'1h0m5s'. Units h, m, s appear at most once each, in that order, each with a non-negative integer; at least one "
     "unit is required. Anything else (empty, unknown unit, wrong order, missing number) raises ValueError.",
     """
from solution import parse_duration
import unittest
class T(unittest.TestCase):
    def test_ok(self):
        for s, v in [('2h', 7200), ('1h30m', 5400), ('45s', 45), ('1h0m5s', 3605), ('10m', 600), ('0s', 0)]:
            self.assertEqual(parse_duration(s), v, s)
    def test_bad(self):
        for s in ['', '5x', '1m2h', 'h', '1h1h', '3', ' 1h', '-1s']:
            with self.assertRaises(ValueError, msg=s):
                parse_duration(s)
"""),
    ("roman_to_int", "Write `roman_to_int(s: str) -> int` for valid standard Roman numerals 1..3999 (subtractive "
     "notation such as IV, IX, XL, XC, CD, CM).",
     """
from solution import roman_to_int
import unittest
class T(unittest.TestCase):
    def test(self):
        for s, v in [('III', 3), ('IV', 4), ('IX', 9), ('LVIII', 58), ('MCMXCIV', 1994), ('MMXXVI', 2026), ('MMMCMXCIX', 3999), ('XL', 40), ('CD', 400)]:
            self.assertEqual(roman_to_int(s), v, s)
"""),
    ("merge_intervals", "Write `merge_intervals(intervals: list[list[int]]) -> list[list[int]]` that merges overlapping "
     "closed intervals [a, b] (a <= b), including intervals that only touch (e.g. [1,2] and [2,3]), and returns them "
     "sorted by start. The input may be unsorted and must not be modified.",
     """
from solution import merge_intervals
import unittest
class T(unittest.TestCase):
    def test(self):
        src = [[8, 10], [1, 3], [2, 6], [15, 18], [18, 20], [11, 11]]
        copy = [list(x) for x in src]
        self.assertEqual(merge_intervals(src), [[1, 6], [8, 10], [11, 11], [15, 20]])
        self.assertEqual(src, copy)
        self.assertEqual(merge_intervals([]), [])
        self.assertEqual(merge_intervals([[1, 4], [2, 3]]), [[1, 4]])
"""),
    ("category_totals", "Write `category_totals(rows: list[dict]) -> dict[str, str]`. Each row has string fields 'id', "
     "'category' and 'amount' (a decimal like '12.50'). Drop exact duplicate rows (all fields equal), keeping the first. "
     "Return each category's total amount formatted with exactly two decimals, e.g. {'food': '52.90'}. Use exact decimal "
     "arithmetic, not floats.",
     """
from solution import category_totals
import unittest
class T(unittest.TestCase):
    def test(self):
        r = lambda i, c, a: {'id': i, 'category': c, 'amount': a}
        rows = [r('1', 'food', '0.10'), r('2', 'food', '0.20'), r('2', 'food', '0.20'), r('3', 'office', '28.74'),
                r('4', 'food', '52.60'), r('5', 'transport', '27'), r('6', 'office', '0.00')]
        self.assertEqual(category_totals(rows), {'food': '52.90', 'office': '28.74', 'transport': '27.00'})
        self.assertEqual(category_totals([]), {})
"""),
    ("is_balanced", "Write `is_balanced(s: str) -> bool` that is True when the brackets (), [] and {} in s are balanced "
     "and properly nested; all other characters are ignored.",
     """
from solution import is_balanced
import unittest
class T(unittest.TestCase):
    def test(self):
        for s in ['', 'a(b)c', '([]{})', '{[()()]}', 'x = [1, (2, {3})]']:
            self.assertTrue(is_balanced(s), s)
        for s in ['(', ')(', '([)]', '{[}', 'a)b(', ']']:
            self.assertFalse(is_balanced(s), s)
"""),
    ("top_k_words", "Write `top_k_words(text: str, k: int) -> list[tuple[str, int]]`. Words are maximal runs of ASCII "
     "letters, compared case-insensitively and returned lowercase. Return the k most frequent (word, count) pairs, "
     "highest count first, ties broken alphabetically. If there are fewer than k words, return all of them.",
     """
from solution import top_k_words
import unittest
class T(unittest.TestCase):
    def test(self):
        t = "The cat and the hat. THE end; and Cat-cat! zebra"
        self.assertEqual(top_k_words(t, 3), [('cat', 3), ('the', 3), ('and', 2)])
        self.assertEqual(top_k_words('b a', 5), [('a', 1), ('b', 1)])
        self.assertEqual(top_k_words('', 2), [])
        self.assertEqual(top_k_words("it's 42 it", 1), [('it', 2)])
"""),
]


def classify(model: str, recs: list[dict], probe: dict | None) -> dict:
    """Apply PASS_RULE: "smoke-qualified" or "not-qualified" (never a full qualification)."""
    passed = sum(1 for x in recs if x.get("passed"))
    all_recs = recs + ([probe] if probe else [])
    identity = bool(all_recs) and all(x.get("model-reported") == model and x.get("provider-reported") == "xAI"
                                      for x in all_recs)
    ok = (len(recs) == PASS_RULE["coding-prompts"] and passed >= PASS_RULE["coding-min-pass"]
          and bool(probe and probe.get("passed")) and identity)
    return {"status": "smoke-qualified" if ok else "not-qualified", "coding-passed": passed, "identity-ok": identity}


def code_of(text: str) -> str | None:
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    return m.group(1) if m else None


def run_hidden_tests(code: str, tests: str) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory(prefix="grok-calib-") as td:
        Path(td, "solution.py").write_text(code, encoding="utf-8")
        Path(td, "test_solution.py").write_text(tests, encoding="utf-8")
        try:
            p = subprocess.run([sys.executable, "-E", "-s", "-m", "unittest", "test_solution"], cwd=td,
                               capture_output=True, text=True, timeout=30,
                               env={"PATH": "/usr/bin:/bin", "HOME": td}, start_new_session=True)
        except subprocess.TimeoutExpired:
            return False, "timeout"
        return p.returncode == 0, (p.stdout + p.stderr)[-600:]


def headroom_probe(seed: int = 20261205, rows: int = 1400):
    rnd = random.Random(seed)
    cats = ["food", "transport", "office", "utilities", "travel"]
    ids = rnd.sample(range(10000, 99999), rows)
    needles = sorted([rows // 10, rows // 2, (rows * 9) // 10])
    lines = ["id,date,category,amount"]
    for i, rid in enumerate(ids):
        cat = "audit" if i in needles else rnd.choice(cats)
        lines.append(f"{rid},2026-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d},{cat},{rnd.randint(100, 99999) / 100:.2f}")
    target = ids[rows // 3]
    amount = lines[rows // 3 + 1].split(",")[3]
    want = f"AUDIT={','.join(str(x) for x in sorted(ids[n] for n in needles))} AMOUNT={amount}"
    prompt = ("Below is a CSV. Answer with exactly one line in the form "
              "AUDIT=<ids of all rows whose category is audit, ascending, comma-separated> AMOUNT=<amount of the row "
              f"with id {target}>\n\n" + "\n".join(lines))
    return prompt, want


def call(model, messages, max_tokens, args, label, prices):
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0,
            "reasoning": PASS_RULE["reasoning"]}
    return OR.chat(body, prices[model], ledger=args.ledger, request_log=args.request_log, kind="calibration",
                   label=label, stop_at=args.stop_at, timeout=300)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ledger", type=Path, required=True)
    ap.add_argument("--request-log", type=Path, required=True)
    ap.add_argument("--budget-usd", type=float, default=1.50)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    start_spent = OR.spent_usd(args.ledger)
    args.stop_at = min(OR.STOP_AT_USD, start_spent + args.budget_usd)
    prices = OR.live_prices(args.models)
    (args.out / "prices.json").write_text(json.dumps(prices, indent=2), encoding="utf-8")
    probe_prompt, probe_want = headroom_probe()
    protocol = {"pass-rule": PASS_RULE, "models": args.models, "system": SYSTEM,
                "tasks": [{"name": n, "prompt": p, "tests-sha256": hashlib.sha256(t.encode()).hexdigest()} for n, p, t in TASKS],
                "headroom-probe-sha256": hashlib.sha256(probe_prompt.encode()).hexdigest(),
                "written-at": OR.now_iso(), "prices": prices, "stop-at-usd": args.stop_at}
    proto_bytes = json.dumps(protocol, indent=2, sort_keys=True).encode()
    (args.out / "protocol.json").write_bytes(proto_bytes)
    proto_sha = hashlib.sha256(proto_bytes).hexdigest()
    print(f"protocol.json sha256 {proto_sha} (written before any call); stop-at ${args.stop_at:.2f}", flush=True)

    results = {"protocol-sha256": proto_sha, "models": {}}
    for model in args.models:
        recs = []
        for name, prompt, tests in TASKS:
            try:
                r = call(model, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}], 4000,
                         args, f"{model}:{name}", prices)
            except OR.BudgetError as exc:
                print(f"STOP: {exc}")
                results["stopped"] = str(exc)
                break
            text = OR.content_of(r["response"])
            code = code_of(text)
            ok, out = run_hidden_tests(code, tests) if code else (False, "no python code block in the reply")
            rec = {"task": name, "passed": ok, "detail": None if ok else out, "http-status": r["status"],
                   "error": r["error"], "finish-reason": ((r["response"] or {}).get("choices") or [{}])[0].get("finish_reason"),
                   "reply-sha256": hashlib.sha256(text.encode()).hexdigest(),
                   **{k: r[k] for k in ("model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
                                        "reasoning-tokens", "cost-usd", "cost-source")}}
            recs.append(rec)
            print(f"{model} {name}: {'PASS' if ok else 'FAIL'} model={rec['model-reported']} provider={rec['provider-reported']} "
                  f"tokens={rec['prompt-tokens']}+{rec['completion-tokens']} cost=${rec['cost-usd']}", flush=True)
        probe = None
        if "stopped" not in results:
            try:
                r = call(model, [{"role": "user", "content": probe_prompt}], 2000, args, f"{model}:headroom", prices)
                text = OR.content_of(r["response"]).strip()
                got = text.splitlines()[-1].strip() if text else ""
                probe = {"passed": got == probe_want, "want": probe_want, "got": got[:200], "http-status": r["status"],
                         "error": r["error"],
                         **{k: r[k] for k in ("model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
                                              "reasoning-tokens", "cost-usd", "cost-source")}}
                print(f"{model} headroom: {'PASS' if probe['passed'] else 'FAIL'} tokens={probe['prompt-tokens']}+"
                      f"{probe['completion-tokens']} cost=${probe['cost-usd']}", flush=True)
            except OR.BudgetError as exc:
                print(f"STOP: {exc}")
                results["stopped"] = str(exc)
        all_recs = recs + ([probe] if probe else [])
        c = classify(model, recs, probe)
        passed, identity, qualified = c["coding-passed"], c["identity-ok"], c["status"] == "smoke-qualified"
        results["models"][model] = {"coding-passed": passed, "coding-total": len(recs), "headroom": probe,
                                    "identity-ok": identity, "status": c["status"],
                                    "reported-models": sorted({str(x.get("model-reported")) for x in all_recs}),
                                    "cost-usd": round(sum(x["cost-usd"] for x in all_recs), 8),
                                    "tokens": sum((x["prompt-tokens"] or 0) + (x["completion-tokens"] or 0) for x in all_recs),
                                    "calls": recs}
        print(f"== {model}: coding {passed}/{len(recs)}, headroom {'PASS' if probe and probe['passed'] else 'FAIL'}, "
              f"identity {'ok' if identity else 'MISMATCH'} => {c['status']}", flush=True)
        if "stopped" in results:
            break
    results["finished-at"] = OR.now_iso()
    results["spent-total-usd"] = OR.spent_usd(args.ledger)
    raw = json.dumps(results, indent=2, sort_keys=True).encode()
    (args.out / "results.json").write_bytes(raw)
    print(f"results.json sha256 {hashlib.sha256(raw).hexdigest()}; ledger total ${results['spent-total-usd']:.6f}")
    return 0 if "stopped" not in results else 2


if __name__ == "__main__":
    raise SystemExit(main())
