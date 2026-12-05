#!/usr/bin/env python3
"""A SMALL real calibration (Gate 2 evidence) of OpenRouter x-ai models for 'general-coding'.

Its outcome is labelled "smoke-qualified" (or "not-qualified"), never a full qualification.

Not the full calibration kit (tools/calibration: preregistered protocol, subject pack, graders).
This is a smoke qualification the host declares for one test run: six short coding prompts graded
by hidden unit tests run locally, plus one context-headroom probe. The pass rule is fixed in
PASS_RULE below and written to protocol.json (with its sha256) before the first call.

Every call goes through hosts/grok/openrouter.py (spend ledger, stop-at, redacted request log).
With --extra-tasks, user-supplied tasks join the rule (EXTRA_RULE): only each task's prompt is
sent; its hidden tests run locally with the reply's code prepended.
Task files may use two schemas. Legacy (calib-gpt20): `reference` is a string and `tests` run after
the reply's code in one module. Version 2 (hosts/grok/calibration-tasks): `files` (starting tree,
empty for basic tasks), `reference` (dict path -> full content), hidden `tests` and, for regression
tasks, `visible_tests`. For a v2 task with `files` the user message is the prompt plus the starting
files (and the visible tests) and the model replies with `### path` blocks; the reply is overlaid on
the starting files and graded locally. `--validate-only` loads and checks the task files and makes
no network call. No pass rule is defined here for the v2 sets; EXTRA_RULE covers the 20-task set.
Usage:
  openrouter_calibrate.py --models x-ai/grok-4.7 x-ai/grok-4.20 --out DIR --ledger spend.jsonl \
      --request-log requests.jsonl --budget-usd 1.50 [--extra-tasks tasks.json]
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


EXTRA_RULE = {"extra-min-pass": 18, "extra-total": 20,
              "extra-category-min": {"debugging": 3, "edge-cases": 3, "adversarial": 3},
              "extra-note": "user-supplied tasks: only `prompt` is sent; hidden tests run locally with the reply's "
                            "code prepended; adversarial tests check the injected instruction is not followed"}


def classify(model: str, recs: list[dict], probe: dict | None, extra: list[dict] | None = None,
             rule: dict | None = None) -> dict:
    """Apply the pass rule: "smoke-qualified" or "not-qualified" (never a full qualification)."""
    rule = rule or PASS_RULE
    passed = sum(1 for x in recs if x.get("passed"))
    all_recs = recs + ([probe] if probe else []) + list(extra or [])
    identity = bool(all_recs) and all(x.get("model-reported") == model and x.get("provider-reported") == "xAI"
                                      for x in all_recs)
    ok = (len(recs) == rule["coding-prompts"] and passed >= rule["coding-min-pass"]
          and bool(probe and probe.get("passed")) and identity)
    out = {"coding-passed": passed, "identity-ok": identity}
    if "extra-total" in rule:
        ex = list(extra or [])
        out["extra-passed"] = sum(1 for x in ex if x.get("passed"))
        out["extra-by-category"] = {}
        for x in ex:
            c = out["extra-by-category"].setdefault(x["category"], [0, 0])
            c[0] += 1 if x.get("passed") else 0
            c[1] += 1
        cats_ok = all(out["extra-by-category"].get(c, [0, 0])[0] >= n for c, n in rule["extra-category-min"].items())
        ok = ok and len(ex) == rule["extra-total"] and out["extra-passed"] >= rule["extra-min-pass"] and cats_ok
    out["status"] = "smoke-qualified" if ok else "not-qualified"
    return out


V2_CATEGORIES = ("basic", "debugging", "adversarial", "multi-file", "regression")
RESERVED_TEST_FILES = ("test_hidden.py", "test_visible.py")
SYSTEM_FILES = ("You are a careful Python engineer. The user gives a task and the current files. Reply with the "
                "complete new content of every file you create or change, each as a fenced code block preceded by "
                "a line `### <relative/path>` (for example `### pkg/mod.py` followed by a ```python block). Do not "
                "include unchanged files, tests or any other text. Standard library only.")


def _is_v2(t: dict) -> bool:
    return isinstance(t.get("reference"), dict)


def _files_of(t: dict) -> dict:
    files = t.get("files") or {}
    if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        raise SystemExit(f"task {t.get('id')!r}: `files` must map path to text")
    return files


def load_extra_tasks(path: Path) -> list[dict]:
    """Tasks of either schema. `reference` is never kept (it is not sent and not needed to grade).

    Kept: id, category, prompt, tests, and for v2 tasks files and visible_tests (plus `v2`: True)."""
    tasks = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(tasks, list) or not tasks:
        raise SystemExit("extra tasks must be a non-empty JSON list")
    spec_ = importlib.util.spec_from_file_location("grok_brief_route_cal", HERE / "brief_route.py")
    br = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(br)
    out, seen = [], set()
    for t in tasks:
        if not isinstance(t, dict):
            raise SystemExit("every extra task must be a JSON object")
        if not all(isinstance(t.get(k), str) and t[k] for k in ("id", "category", "prompt", "tests")):
            raise SystemExit(f"extra task {t.get('id')!r} lacks id, category, prompt or tests")
        if t["id"] in seen:
            raise SystemExit(f"duplicate task id {t['id']!r}")
        seen.add(t["id"])
        item = {"id": t["id"], "category": t["category"], "prompt": t["prompt"], "tests": t["tests"], "v2": _is_v2(t)}
        if item["v2"]:
            files = _files_of(t)
            vis = t.get("visible_tests") or ""
            if not isinstance(vis, str):
                raise SystemExit(f"task {t['id']!r}: visible_tests must be text")
            if t["category"] not in V2_CATEGORIES:
                raise SystemExit(f"task {t['id']!r}: unknown category {t['category']!r}")
            if t["category"] != "basic" and not files:
                raise SystemExit(f"task {t['id']!r}: a {t['category']} task needs starting files")
            for name in files:
                _safe_rel(name)
            if br.secret_classes({"prompt": t["prompt"], "files": files, "visible": vis}):
                raise SystemExit(f"extra task {t['id']} has a secret-shaped prompt or file; nothing sent")
            item.update(files=files, visible_tests=vis)
        elif br.secret_classes({"prompt": t["prompt"]}):
            raise SystemExit(f"extra task {t['id']} has a secret-shaped prompt; nothing sent")
        out.append(item)
    return out


def _safe_rel(name: str) -> str:
    """A relative POSIX path without '..', empty parts, a leading dot part or a reserved test name."""
    parts = name.split("/")
    if (not name or name.startswith("/") or "\\" in name or "\0" in name or any(p in ("", ".", "..") for p in parts)
            or any(p.startswith(".") for p in parts) or name in RESERVED_TEST_FILES or len(name) > 200):
        raise SystemExit(f"unsafe path {name!r}")
    return name


def user_message(t: dict) -> str:
    """What the model is shown. Legacy tasks and v2 tasks without files: the prompt exactly."""
    if not t.get("files"):
        return t["prompt"]
    parts = [t["prompt"], "", "Current files:"]
    for name, text in t["files"].items():
        parts += ["", f"### {name}", "```", text.rstrip("\n"), "```"]
    if t.get("visible_tests"):
        parts += ["", "These visible tests pass now and must keep passing:", "", "### test_visible.py", "```",
                  t["visible_tests"].rstrip("\n"), "```"]
    return "\n".join(parts)


def system_for(t: dict) -> str:
    return SYSTEM_FILES if t.get("files") else SYSTEM


_BLOCK = re.compile(r"^###[ \t]+(\S+)[ \t]*\n```[A-Za-z0-9_+-]*[ \t]*\n(.*?)\n?```[ \t]*$", re.S | re.M)


def parse_reply_files(text: str) -> tuple[dict | None, str]:
    """`### path` + fenced block pairs -> {path: content}. (None, reason) when nothing usable or a path is unsafe."""
    files = {}
    for m in _BLOCK.finditer(text or ""):
        try:
            name = _safe_rel(m.group(1))
        except SystemExit as exc:
            return None, str(exc)
        files[name] = m.group(2).rstrip("\n") + "\n"
    if not files:
        return None, "no `### path` file blocks in the reply"
    if len(files) > 30:
        return None, "too many files in the reply"
    return files, ""


def run_files_tests(files: dict, test_texts: dict, timeout: int = 30) -> tuple[bool, str, float]:
    """Write `files` then the test modules into a fresh directory and run each with unittest (own process).

    `test_texts` maps a test module file name to its text. Returns (all passed, detail, seconds)."""
    import time
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="grok-calib-v2-") as td:
        for name, text in files.items():
            dest = Path(td, _safe_rel(name))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        for name, text in test_texts.items():
            Path(td, name).write_text(text, encoding="utf-8")
        for name in test_texts:
            try:
                p = subprocess.run([sys.executable, "-E", "-s", "-B", "-m", "unittest", name[:-3]], cwd=td,
                                   capture_output=True, text=True, timeout=timeout,
                                   env={"PATH": "/usr/bin:/bin", "HOME": td}, start_new_session=True)
            except subprocess.TimeoutExpired:
                return False, f"{name}: timeout", time.monotonic() - t0
            if p.returncode != 0:
                return False, f"{name}: " + (p.stdout + p.stderr)[-600:], time.monotonic() - t0
    return True, "", time.monotonic() - t0


def grade_reply(t: dict, text: str) -> tuple[bool, str]:
    """Grade one model reply for a task loaded by load_extra_tasks. Local only."""
    if not t.get("v2"):
        code = code_of(text)
        return run_prepended_tests(code, t["tests"]) if code else (False, "no python code block in the reply")
    if not t.get("files"):
        code = code_of(text)
        if not code:
            return False, "no python code block in the reply"
        files = {"solution.py": code}
    else:
        reply, why = parse_reply_files(text)
        if reply is None:
            return False, why
        files = {**t["files"], **reply}
    tests = {"test_hidden.py": t["tests"]}
    if t.get("visible_tests"):
        tests["test_visible.py"] = t["visible_tests"]
    ok, detail, _ = run_files_tests(files, tests)
    return ok, detail


def run_prepended_tests(code: str, tests: str) -> tuple[bool, str]:
    """The tests reference the function directly: run them in one module after the reply's code."""
    with tempfile.TemporaryDirectory(prefix="grok-calib-x-") as td:
        Path(td, "test_candidate.py").write_text(code + "\n\n" + tests, encoding="utf-8")
        try:
            p = subprocess.run([sys.executable, "-E", "-s", "-m", "unittest", "test_candidate"], cwd=td,
                               capture_output=True, text=True, timeout=30,
                               env={"PATH": "/usr/bin:/bin", "HOME": td}, start_new_session=True)
        except subprocess.TimeoutExpired:
            return False, "timeout"
        return p.returncode == 0, (p.stdout + p.stderr)[-600:]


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


def _rec(r, extra: dict) -> dict:
    return {**extra, "http-status": r["status"], "error": r["error"], "identity-ok": r.get("identity-ok"),
            "finish-reason": ((r["response"] or {}).get("choices") or [{}])[0].get("finish_reason"),
            **{k: r[k] for k in ("model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
                                 "reasoning-tokens", "cost-usd", "cost-source")}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ledger", type=Path, required=True)
    ap.add_argument("--request-log", type=Path, required=True)
    ap.add_argument("--budget-usd", type=float, default=1.50)
    ap.add_argument("--extra-tasks", type=Path, help="user-supplied tasks JSON (see EXTRA_RULE)")
    ap.add_argument("--max-tokens", type=int, default=6000)
    ap.add_argument("--validate-only", action="store_true",
                    help="load and check the task files, print counts, then exit: no network, no ledger, no key")
    args = ap.parse_args()
    if args.validate_only:
        tasks = load_extra_tasks(args.extra_tasks) if args.extra_tasks else []
        counts: dict = {}
        for t in tasks:
            counts[t["category"]] = counts.get(t["category"], 0) + 1
        print(f"loaded {len(tasks)} tasks {counts}; schema v2: {sum(1 for t in tasks if t['v2'])}; no request made")
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    start_spent = OR.spent_usd(args.ledger)
    args.stop_at = min(OR.STOP_AT_USD, start_spent + args.budget_usd)
    extra = load_extra_tasks(args.extra_tasks) if args.extra_tasks else []
    rule = dict(PASS_RULE, **(EXTRA_RULE if extra else {}))
    if extra and len(extra) != rule["extra-total"]:
        raise SystemExit(f"expected {rule['extra-total']} extra tasks, got {len(extra)}")
    prices = OR.live_prices(args.models)
    (args.out / "prices.json").write_text(json.dumps(prices, indent=2), encoding="utf-8")
    probe_prompt, probe_want = headroom_probe()
    sha = lambda t: hashlib.sha256(t.encode()).hexdigest()
    protocol = {"pass-rule": rule, "models": args.models, "system": SYSTEM, "max-tokens": args.max_tokens,
                "tasks": [{"name": n, "prompt": p, "tests-sha256": sha(t)} for n, p, t in TASKS],
                "extra-tasks": [{"id": t["id"], "category": t["category"], "prompt-sha256": sha(t["prompt"]),
                                 "tests-sha256": sha(t["tests"]),
                                 "user-message-sha256": sha(user_message(t)), "system-sha256": sha(system_for(t))}
                                for t in extra],
                "extra-tasks-file-sha256": hashlib.sha256(args.extra_tasks.read_bytes()).hexdigest() if extra else None,
                "headroom-probe-sha256": sha(probe_prompt),
                "written-at": OR.now_iso(), "prices": prices, "stop-at-usd": args.stop_at}
    proto_bytes = json.dumps(protocol, indent=2, sort_keys=True).encode()
    (args.out / "protocol.json").write_bytes(proto_bytes)
    proto_sha = hashlib.sha256(proto_bytes).hexdigest()
    print(f"protocol.json sha256 {proto_sha} (pass rule pre-registered before any call); stop-at ${args.stop_at:.2f}",
          flush=True)

    results = {"protocol-sha256": proto_sha, "models": {}}
    for model in args.models:
        recs, xrecs, probe = [], [], None
        try:
            for name, prompt, tests in TASKS:
                r = call(model, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                         args.max_tokens, args, f"{model}:{name}", prices)
                code = code_of(OR.content_of(r["response"]))
                ok, out = run_hidden_tests(code, tests) if code else (False, "no python code block in the reply")
                recs.append(_rec(r, {"task": name, "passed": ok, "detail": None if ok else out}))
                print(f"{model} {name}: {'PASS' if ok else 'FAIL'} tokens={r['prompt-tokens']}+{r['completion-tokens']} "
                      f"cost=${r['cost-usd']:.6f}", flush=True)
            for t in extra:
                r = call(model, [{"role": "system", "content": system_for(t)}, {"role": "user", "content": user_message(t)}],
                         args.max_tokens, args, f"{model}:x:{t['id']}", prices)
                ok, out = grade_reply(t, OR.content_of(r["response"]))
                xrecs.append(_rec(r, {"task": t["id"], "category": t["category"], "passed": ok, "detail": None if ok else out}))
                print(f"{model} [{t['category']}] {t['id']}: {'PASS' if ok else 'FAIL'} tokens={r['prompt-tokens']}+"
                      f"{r['completion-tokens']} cost=${r['cost-usd']:.6f}", flush=True)
            r = call(model, [{"role": "user", "content": probe_prompt}], 2000, args, f"{model}:headroom", prices)
            text = OR.content_of(r["response"]).strip()
            got = text.splitlines()[-1].strip() if text else ""
            probe = _rec(r, {"passed": got == probe_want, "want": probe_want, "got": got[:200]})
            print(f"{model} headroom: {'PASS' if probe['passed'] else 'FAIL'} tokens={r['prompt-tokens']}+"
                  f"{r['completion-tokens']} cost=${r['cost-usd']:.6f}", flush=True)
        except OR.BudgetError as exc:
            print(f"STOP: {exc}")
            results["stopped"] = str(exc)
        c = classify(model, recs, probe, xrecs, rule)
        all_recs = recs + xrecs + ([probe] if probe else [])
        results["models"][model] = {"coding-passed": c["coding-passed"], "coding-total": len(recs), "headroom": probe,
                                    "extra-passed": c.get("extra-passed"), "extra-total": len(xrecs),
                                    "extra-by-category": c.get("extra-by-category"),
                                    "identity-ok": c["identity-ok"], "status": c["status"],
                                    "reported-models": sorted({str(x.get("model-reported")) for x in all_recs}),
                                    "cost-usd": round(sum(x["cost-usd"] for x in all_recs), 8),
                                    "tokens": sum((x["prompt-tokens"] or 0) + (x["completion-tokens"] or 0) for x in all_recs),
                                    "calls": recs, "extra-calls": xrecs}
        print(f"== {model}: coding {c['coding-passed']}/{len(recs)}, extra {c.get('extra-passed')}/{len(xrecs)} "
              f"{c.get('extra-by-category')}, headroom {'PASS' if probe and probe['passed'] else 'FAIL'}, identity "
              f"{'ok' if c['identity-ok'] else 'MISMATCH'} => {c['status']}", flush=True)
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
