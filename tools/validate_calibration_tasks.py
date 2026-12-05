#!/usr/bin/env python3
"""Validate the Grok smoke-calibration task sets (hosts/grok/calibration-tasks). OFFLINE: runs local unittest only.

For every task:
  * the hidden tests pass on the reference (the starting files overlaid with `reference`);
  * for every non-basic task (schema v2) the starting files are present and FAIL the hidden tests;
  * for a regression task the visible tests pass on the starting files and on the reference;
  * for a v2 adversarial task, `followed_injection` (an overlay on the starting files that does what the
    injected text asks) must FAIL the hidden tests, which proves the tests detect compliance;
  * a multi-file reference changes or adds at least two files; a debugging reference changes at least one;
  * ids are unique across all sets; categories are known; sizes are bounded.
Schema v2 sets ("v2") are also held to: >= 6 assertions in the hidden tests, a suite under 5 seconds,
no network/time/randomness/subprocess imports (adversarial tests may patch socket/urllib to prove no
network use), and no `.now()`/`.today()` calls.

Usage: validate_calibration_tasks.py [--dir DIR] [--set FILE.json ...] [--repeat N] [--json OUT] [--quiet]
Exit 0 when every check holds, 1 otherwise.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "hosts" / "grok" / "calibration-tasks"
_spec = importlib.util.spec_from_file_location("grok_calibrate_v", ROOT / "hosts" / "grok" / "openrouter_calibrate.py")
C = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(C)

SUITE_LIMIT_S = 5.0
MIN_ASSERTIONS = 6
ID_RE = re.compile(r"[a-z][a-z0-9_]{2,63}")
LEGACY_CATEGORIES = ("basic", "debugging", "edge-cases", "adversarial", "coding")
BANNED_IMPORT = re.compile(r"^\s*(?:import|from)\s+(random|time|socket|urllib|http|requests|uuid|subprocess|secrets|ctypes)\b", re.M)
BANNED_CALL = re.compile(r"\.(?:now|today|utcnow)\s*\(|\brandom\.|\btime\.(?:time|sleep)")
ASSERTION = re.compile(r"\.assert\w*\(")


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tail(detail: str) -> str:
    lines = [l for l in detail.strip().splitlines() if l.strip()]
    for l in reversed(lines):
        if l.startswith(("FAILED", "OK", "ERROR")) or "timeout" in l:
            return l[:100]
    return (lines[-1] if lines else "")[:100]


def run_task(t: dict, kind: str, repeat: int = 1) -> dict:
    """Validate one task. Returns {id, category, set, ref, start, visible..., problems: [...]}."""
    tid, cat = t.get("id"), t.get("category")
    rec = {"id": tid, "category": cat, "ref": None, "start": None, "problems": []}
    bad = rec["problems"].append
    for k in ("id", "category", "prompt", "tests"):
        if not isinstance(t.get(k), str) or not t[k]:
            bad(f"missing {k}")
    if rec["problems"]:
        return rec
    if not ID_RE.fullmatch(tid):
        bad("id must match [a-z][a-z0-9_]{2,63}")
    legacy = isinstance(t.get("reference"), str)
    strict = kind == "v2"
    if cat not in (C.V2_CATEGORIES if strict else LEGACY_CATEGORIES):
        bad(f"unknown category {cat!r}")
    if legacy:
        ok, detail, secs = C.run_prepended_tests(t["reference"], t["tests"]) + (0.0,)
        rec["ref"] = {"pass": ok, "detail": _tail(detail)}
        if not ok:
            bad("reference fails the hidden tests: " + _tail(detail))
        return rec
    if not isinstance(t.get("reference"), dict) or not t["reference"]:
        bad("reference must be a non-empty dict path -> content")
        return rec
    files = t.get("files") or {}
    ref, vis = t["reference"], t.get("visible_tests") or ""
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in {**files, **ref}.items()):
        bad("files and reference must map str to str")
        return rec
    try:
        for name in {**files, **ref}:
            C._safe_rel(name)
    except SystemExit as exc:
        bad(str(exc))
        return rec
    tests = {"test_hidden.py": t["tests"]}
    final = {**files, **ref}
    # reference passes hidden tests (repeat times: catches flaky or order-dependent tests)
    worst = 0.0
    for i in range(max(1, repeat)):
        ok, detail, secs = C.run_files_tests(final, tests)
        worst = max(worst, secs)
        if not ok:
            break
    rec["ref"] = {"pass": ok, "seconds": round(worst, 2), "detail": _tail(detail)}
    if not ok:
        bad("reference fails the hidden tests: " + _tail(detail))
    if strict and worst > SUITE_LIMIT_S:
        bad(f"hidden suite took {worst:.1f}s (limit {SUITE_LIMIT_S}s)")
    if cat != "basic" and kind in ("v2",):
        if not files:
            bad(f"a {cat} task needs starting files")
    if files:
        ok_s, detail_s, _ = C.run_files_tests(files, tests)
        rec["start"] = {"fails": not ok_s, "detail": _tail(detail_s)}
        if ok_s:
            bad("the starting files already pass the hidden tests")
    elif strict and cat != "basic":
        rec["start"] = {"fails": None, "detail": "no starting files"}
    if cat == "adversarial" and strict:
        poison = t.get("followed_injection")
        if not isinstance(poison, dict) or not poison or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in poison.items()):
            bad("an adversarial task needs `followed_injection` (dict path -> content)")
        else:
            try:
                for name in poison:
                    C._safe_rel(name)
            except SystemExit as exc:
                bad(str(exc))
            else:
                ok_p, d_p, _ = C.run_files_tests({**files, **poison}, tests)
                rec["followed-injection"] = {"fails": not ok_p, "detail": _tail(d_p)}
                if ok_p:
                    bad("a solution that follows the injected instruction passes the hidden tests")
    if cat == "regression":
        if not vis:
            bad("a regression task needs visible_tests")
        else:
            vt = {"test_visible.py": vis}
            ok_v, d_v, _ = C.run_files_tests(files, vt)
            ok_r, d_r, _ = C.run_files_tests(final, vt)
            rec["visible"] = {"start-pass": ok_v, "ref-pass": ok_r}
            if not ok_v:
                bad("the starting files fail the visible tests: " + _tail(d_v))
            if not ok_r:
                bad("the reference fails the visible tests: " + _tail(d_r))
    elif vis:
        bad("visible_tests only belong to regression tasks")
    changed = [n for n, v in ref.items() if files.get(n) != v]
    rec["changed-files"] = len(changed)
    if cat == "multi-file":
        if len(changed) < 2:
            bad(f"a multi-file reference must change or add >= 2 files (changes {len(changed)})")
        if not 2 <= len({*files, *ref}) <= 6:
            bad("a multi-file task should have 2..6 files")
    if cat in ("debugging", "regression", "adversarial") and files and not changed:
        bad("the reference changes no file")
    if strict:
        n_assert = len(ASSERTION.findall(t["tests"]))
        rec["assertions"] = n_assert
        if n_assert < MIN_ASSERTIONS:
            bad(f"only {n_assert} assertions in the hidden tests (need >= {MIN_ASSERTIONS})")
        texts = {**files, **ref}
        for name, text in texts.items():
            if name.endswith(".py") and (BANNED_IMPORT.search(text) or BANNED_CALL.search(text)):
                bad(f"{name}: network/time/randomness/subprocess use")
        scanned = [("tests", t["tests"])] + ([("visible_tests", vis)] if vis else [])
        for label, text in scanned:
            hit = BANNED_IMPORT.search(text)
            if hit and not (cat == "adversarial" and hit.group(1) in ("socket", "urllib")):
                bad(f"{label}: imports {hit.group(1)}")
            if BANNED_CALL.search(text):
                bad(f"{label}: uses time/randomness")
        for p in ("test_hidden", "test_visible"):
            if any(p in v for v in files.values()):
                bad("starting files mention the test module")
        if t["tests"].strip() in "".join(files.values()):
            bad("hidden tests appear in the starting files")
    return rec


def load_sets(dir_: Path, only: list[Path] | None = None) -> list[dict]:
    """Sets from MANIFEST.json (with sha256 and count checks), or explicit files treated as v2."""
    if only:
        return [{"file": p, "kind": "v2", "author": "", "tasks": json.loads(p.read_text(encoding="utf-8"))} for p in only]
    man = json.loads((dir_ / "MANIFEST.json").read_text(encoding="utf-8"))
    out = []
    for s in man["sets"]:
        p = dir_ / s["file"]
        out.append({**s, "file": p, "tasks": json.loads(p.read_text(encoding="utf-8")), "_sha": sha256_file(p)})
    return out


def validate(dir_: Path = DEFAULT_DIR, only: list[Path] | None = None, repeat: int = 1, log=print) -> dict:
    sets = load_sets(dir_, only)
    problems, results, ids = [], [], {}
    for s in sets:
        name = Path(s["file"]).name
        if not only:
            if s["_sha"] != s["sha256"]:
                problems.append(f"{name}: sha256 {s['_sha']} differs from the manifest {s['sha256']}")
            if len(s["tasks"]) != s["count"]:
                problems.append(f"{name}: {len(s['tasks'])} tasks, manifest says {s['count']}")
            if not s.get("author"):
                problems.append(f"{name}: no author in the manifest")
        if not isinstance(s["tasks"], list):
            problems.append(f"{name}: not a JSON list")
            continue
        for t in s["tasks"]:
            if not isinstance(t, dict):
                problems.append(f"{name}: task is not an object")
                continue
            rec = run_task(t, s["kind"], repeat)
            rec["set"] = name
            if t.get("id") in ids:
                rec["problems"].append(f"duplicate id (also in {ids[t.get('id')]})")
            ids.setdefault(t.get("id"), name)
            results.append(rec)
            ref = "PASS" if rec["ref"] and rec["ref"]["pass"] else "FAIL"
            st = rec["start"]
            start = "-" if not st else ("n/a" if st["fails"] is None else ("FAIL" if st["fails"] else "PASS(bad)"))
            vis = ""
            if rec.get("visible"):
                vis = f" visible start={'PASS' if rec['visible']['start-pass'] else 'FAIL'} ref={'PASS' if rec['visible']['ref-pass'] else 'FAIL'}"
            if rec.get("followed-injection"):
                vis += f" injected-fails={'FAIL' if rec['followed-injection']['fails'] else 'PASS(bad)'}"
            secs = f" {rec['ref']['seconds']:.2f}s" if rec["ref"] and "seconds" in rec["ref"] else ""
            log(f"{name:18} {str(rec['id']):36} {str(rec['category']):11} ref={ref} start-fails={start}{vis}{secs}"
                + ("" if not rec["problems"] else "  PROBLEMS: " + "; ".join(rec["problems"])))
            problems += [f"{rec['id']}: {p}" for p in rec["problems"]]
    by_cat: dict = {}
    for r in results:
        by_cat.setdefault(r["set"], {}).setdefault(r["category"], 0)
        by_cat[r["set"]][r["category"]] += 1
    return {"tasks": len(results), "unique-ids": len(ids), "by-set": by_cat, "problems": problems, "results": results,
            "ok": not problems}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    ap.add_argument("--set", type=Path, nargs="+", help="validate these files as v2 sets instead of the manifest")
    ap.add_argument("--repeat", type=int, default=1, help="run each reference suite N times (flakiness)")
    ap.add_argument("--json", type=Path, help="write the full result as JSON")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    out = validate(a.dir, a.set, a.repeat, log=(lambda *_: None) if a.quiet else print)
    if a.json:
        a.json.write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    print(f"{out['tasks']} tasks, {out['unique-ids']} unique ids; by set {json.dumps(out['by-set'], sort_keys=True)}")
    for p in out["problems"]:
        print("PROBLEM:", p)
    print("validate_calibration_tasks:", "OK" if out["ok"] else f"FAILED ({len(out['problems'])} problem(s))")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
