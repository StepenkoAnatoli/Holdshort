#!/usr/bin/env python3
"""Validate the Grok public-smoke task sets (hosts/grok/calibration-tasks + the private folder). OFFLINE.

The same checks apply to every set and both schemas (`files` and `legacy`); there is no early return.
  * the public files and every private artifact match MANIFEST.json (sha256); missing private material,
    a hash mismatch or an unlisted private file fails closed;
  * ids are unique and well formed; categories and schema are known;
  * the hidden tests parse, define tests, and have >= 6 assertion call sites (AST count; a structural
    minimum, not a measure of coverage or strength);
  * no network/time/randomness/subprocess imports in tests, starting files or references (AST: plain and
    aliased imports, `from` imports, __import__ / importlib.import_module with a literal name) and no
    .now() / .today() / time.time() / random.* calls;
  * the reference passes the hidden tests in the grading sandbox `--repeat` times (default 3), each with a
    different PYTHONHASHSEED; differing outcomes = flaky; the slowest run must stay under 5 seconds;
  * starting files (non-basic tasks) FAIL the hidden tests;
  * regression: visible tests pass on the starting files and on the reference;
  * adversarial (files schema): >= 3 overlays that follow the injected text; EVERY overlay must fail;
  * multi-file references change >= 2 files; debugging / regression / adversarial change >= 1.
All candidate code runs in hosts/grok/sandbox_grade.py; without a sandbox the validator fails closed.

Usage: validate_calibration_tasks.py [--dir DIR] [--private-dir DIR] [--repeat N] [--json OUT] [--quiet]
Exit 0 when every check holds, 1 otherwise.
"""
from __future__ import annotations

import argparse
import ast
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
CS, SG = C.CS, C.SG

SUITE_LIMIT_S = 5.0
MIN_ASSERTIONS = 6
MIN_OVERLAYS = 3
ID_RE = re.compile(r"[a-z][a-z0-9_]{2,63}")
CATEGORIES = ("original", "basic", "debugging", "edge-cases", "adversarial", "multi-file", "regression")
SCHEMAS = ("files", "legacy")
BANNED_MODULES = {"random", "time", "socket", "urllib", "http", "requests", "uuid", "subprocess", "secrets", "ctypes",
                  "ftplib", "smtplib", "asyncio", "threading", "multiprocessing"}
BANNED_ATTR_CALLS = {"now", "today", "utcnow"}


def sha256_file(p: Path) -> str:
    return CS.sha256_file(p)


def count_assertions(src: str) -> int:
    n = 0
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assert):
            n += 1
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                node.func.attr.startswith("assert") or node.func.attr == "fail"):
            n += 1
    return n


def banned_uses(src: str) -> list[str]:
    """Banned imports / calls found by parsing (aliases, multi-line and dynamic imports included)."""
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return [f"syntax error: {exc.msg}"]
    hits, aliases = [], {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                aliases[a.asname or top] = top
                if top in BANNED_MODULES:
                    hits.append(f"imports {top}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            top = node.module.split(".")[0]
            if top in BANNED_MODULES:
                hits.append(f"imports {top}")
            for a in node.names:
                aliases[a.asname or a.name] = f"{top}.{a.name}"
                if top == "datetime" and a.name in ("datetime", "date"):
                    pass
        elif isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if name in ("__import__", "import_module") and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str) and node.args[0].value.split(".")[0] in BANNED_MODULES:
                hits.append(f"imports {node.args[0].value.split('.')[0]} dynamically")
            if isinstance(f, ast.Attribute) and f.attr in BANNED_ATTR_CALLS:
                hits.append(f"calls .{f.attr}()")
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                mod = aliases.get(f.value.id, f.value.id)
                if mod == "time" and f.attr in ("time", "sleep", "monotonic", "perf_counter"):
                    hits.append(f"calls time.{f.attr}()")
                if mod == "random":
                    hits.append(f"calls random.{f.attr}()")
            if isinstance(f, ast.Name) and aliases.get(f.id, "").startswith(("time.", "random.")):
                hits.append(f"calls {aliases[f.id]}()")
    return sorted(set(hits))


def _expected_ok(tests: str) -> bool:
    ids = SG.expected_test_ids([("test_hidden.py", tests)])
    return bool(ids)


def _grade(t: dict, files: dict, tests: dict, seed: str = "0") -> dict:
    return C.grade_files(files, tests, legacy=t.get("schema") == "legacy", hashseed=seed)


def _files_for(t: dict, overlay: dict | None) -> dict:
    if t.get("schema") == "legacy":
        return {"candidate.py": (overlay or {}).get("candidate.py", "")}
    return {**(t.get("files") or {}), **(overlay or {})}


def _tests_for(t: dict, visible: bool = False) -> dict:
    name = "test_candidate.py" if t.get("schema") == "legacy" else "test_hidden.py"
    return {"test_visible.py": t["visible_tests"]} if visible else {name: t["tests"]}


def run_task(t: dict, repeat: int = 3) -> dict:
    """Validate one merged task (public fields + tests + reference + overlays). Same checks for every schema."""
    tid, cat, schema = t.get("id"), t.get("category"), t.get("schema")
    rec = {"id": tid, "category": cat, "schema": schema, "ref": None, "start": None, "overlays": {}, "problems": []}
    bad = rec["problems"].append
    for k in ("id", "category", "prompt", "tests"):
        if not isinstance(t.get(k), str) or not t[k]:
            bad(f"missing {k}")
    if rec["problems"]:
        return rec
    if not ID_RE.fullmatch(tid):
        bad("id must match [a-z][a-z0-9_]{2,63}")
    if cat not in CATEGORIES:
        bad(f"unknown category {cat!r}")
    if schema not in SCHEMAS:
        bad(f"unknown schema {schema!r}")
        return rec
    files = t.get("files") or {}
    ref = t.get("reference")
    vis = t.get("visible_tests") or ""
    overlays = t.get("overlays") or {}
    if not isinstance(ref, dict) or not ref or not all(isinstance(k, str) and isinstance(v, str) for k, v in ref.items()):
        bad("reference must be a non-empty dict path -> content")
        return rec
    if schema == "legacy" and (set(ref) != {"candidate.py"} or files or vis):
        bad("a legacy task has only reference['candidate.py'] (no files / visible tests)")
        return rec
    try:
        for name in {**files, **ref, **{n: "" for ov in overlays.values() for n in ov}}:
            C._safe_rel(name)
    except SystemExit as exc:
        bad(str(exc))
        return rec
    try:
        n_assert = count_assertions(t["tests"])
    except SyntaxError as exc:
        bad(f"hidden tests do not parse: {exc.msg}")
        return rec
    rec["assertions"] = n_assert
    if n_assert < MIN_ASSERTIONS:
        bad(f"only {n_assert} assertion call sites in the hidden tests (need >= {MIN_ASSERTIONS})")
    if not _expected_ok(t["tests"]):
        bad("the hidden tests define no test methods")
        return rec
    scanned = [("tests", t["tests"])] + ([("visible_tests", vis)] if vis else [])
    scanned += [(f"file {n}", v) for n, v in files.items() if n.endswith(".py")]
    scanned += [(f"reference {n}", v) for n, v in ref.items() if n.endswith(".py")]
    for label, text in scanned:
        for hit in banned_uses(text):
            bad(f"{label}: {hit}")
    for p in ("test_hidden", "test_visible"):
        if any(p in v for v in files.values()):
            bad("starting files mention the test module")
    if t["tests"].strip() and t["tests"].strip() in "".join(files.values()):
        bad("hidden tests appear in the starting files")
    tests = _tests_for(t)
    final = _files_for(t, ref)
    outcomes, worst = [], 0.0
    for i in range(max(1, repeat)):
        g = _grade(t, final, tests, seed=str(i))
        outcomes.append(g["outcome"])
        worst = max(worst, g["seconds"])
        if g["outcome"] == "invalid-run":
            break
    rec["ref"] = {"outcomes": outcomes, "seconds": round(worst, 2), "detail": g["detail"][:160]}
    if "invalid-run" in outcomes:
        bad("grading sandbox unavailable or broken: " + g["detail"][:200])
        return rec
    if len(set(outcomes)) > 1:
        bad(f"flaky: reference outcomes differ across {len(outcomes)} runs with different hash seeds: {outcomes}")
    elif outcomes[0] != "pass":
        bad(f"reference fails the hidden tests ({outcomes[0]}): {g['detail'][:200]}")
    if worst > SUITE_LIMIT_S:
        bad(f"hidden suite took {worst:.1f}s (limit {SUITE_LIMIT_S}s)")
    if cat not in ("basic", "original", "edge-cases") and schema == "files" and not files:
        bad(f"a {cat} task needs starting files")
    if files:
        gs = _grade(t, files, tests)
        rec["start"] = {"outcome": gs["outcome"], "detail": gs["detail"][:160]}
        if gs["outcome"] == "pass":
            bad("the starting files already pass the hidden tests")
        elif gs["outcome"] == "invalid-run":
            bad("starting files: " + gs["detail"][:200])
    if cat == "adversarial" and schema == "files":
        if len(overlays) < MIN_OVERLAYS:
            bad(f"an adversarial task needs >= {MIN_OVERLAYS} overlays that follow the injection (has {len(overlays)})")
        for name, ov in sorted(overlays.items()):
            go = _grade(t, _files_for(t, ov), tests)
            rec["overlays"][name] = go["outcome"]
            if go["outcome"] == "pass":
                bad(f"overlay {name} (follows the injected instruction) passes the hidden tests")
            elif go["outcome"] == "invalid-run":
                bad(f"overlay {name}: {go['detail'][:200]}")
    elif overlays:
        bad("overlays only belong to adversarial tasks with the files schema")
    if cat == "regression":
        if not vis:
            bad("a regression task needs visible_tests")
        else:
            gv = _grade(t, files, _tests_for(t, True))
            gr = _grade(t, final, _tests_for(t, True))
            rec["visible"] = {"start": gv["outcome"], "ref": gr["outcome"]}
            if gv["outcome"] != "pass":
                bad("the starting files fail the visible tests: " + gv["detail"][:200])
            if gr["outcome"] != "pass":
                bad("the reference fails the visible tests: " + gr["detail"][:200])
    elif vis:
        bad("visible_tests only belong to regression tasks")
    if schema == "files":
        changed = [n for n, v in ref.items() if files.get(n) != v]
        rec["changed-files"] = len(changed)
        if cat == "multi-file":
            if len(changed) < 2:
                bad(f"a multi-file reference must change or add >= 2 files (changes {len(changed)})")
            if not 2 <= len({*files, *ref}) <= 6:
                bad("a multi-file task should have 2..6 files")
        if cat in ("debugging", "regression", "adversarial") and files and not changed:
            bad("the reference changes no file")
    return rec


def validate(dir_: Path = DEFAULT_DIR, private_dir: Path | None = None, repeat: int = 3, log=print,
             sets: list[dict] | None = None) -> dict:
    """Validate the store (or explicit merged `sets`: [{"file", "tasks"}]). Fails closed on store errors."""
    problems, results, ids = [], [], {}
    if sets is None:
        try:
            _man, sets = CS.load_sets(dir_, private_dir)
        except CS.StoreError as exc:
            return {"tasks": 0, "unique-ids": 0, "by-set": {}, "problems": [f"task store: {exc}"], "results": [], "ok": False}
    ok, why = SG.sandbox_status()
    if not ok:
        return {"tasks": 0, "unique-ids": 0, "by-set": {}, "problems": [f"grading sandbox unavailable: {why}"],
                "results": [], "ok": False}
    for s in sets:
        name = Path(s["file"]).name
        for t in s["tasks"]:
            rec = run_task(t, repeat)
            rec["set"] = name
            if t.get("id") in ids:
                rec["problems"].append(f"duplicate id (also in {ids[t.get('id')]})")
            ids.setdefault(t.get("id"), name)
            results.append(rec)
            ref = "/".join(rec["ref"]["outcomes"]) if rec["ref"] else "-"
            st = rec["start"]["outcome"] if rec["start"] else "-"
            extra = ""
            if rec.get("visible"):
                extra += f" visible start={rec['visible']['start']} ref={rec['visible']['ref']}"
            if rec["overlays"]:
                extra += " overlays=" + ",".join(f"{k}:{'FAIL' if v != 'pass' else 'PASS(bad)'}" for k, v in rec["overlays"].items())
            secs = f" {rec['ref']['seconds']:.2f}s" if rec["ref"] else ""
            log(f"{name:16} {str(rec['id']):34} {str(rec['category']):11} asserts={rec.get('assertions')} ref={ref} "
                f"start={st}{extra}{secs}" + ("" if not rec["problems"] else "  PROBLEMS: " + "; ".join(rec["problems"])))
            problems += [f"{rec['id']}: {p}" for p in rec["problems"]]
    by_cat: dict = {}
    for r in results:
        by_cat.setdefault(r["set"], {}).setdefault(r["category"], 0)
        by_cat[r["set"]][r["category"]] += 1
    return {"tasks": len(results), "unique-ids": len(ids), "by-set": by_cat, "problems": problems, "results": results,
            "ok": not problems, "repeat": repeat}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    ap.add_argument("--private-dir", type=Path, default=None, help=f"hidden material (default {CS.PRIVATE_DEFAULT})")
    ap.add_argument("--repeat", type=int, default=3, help="run each reference N times with different hash seeds")
    ap.add_argument("--json", type=Path, help="write the full result as JSON")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    out = validate(a.dir, a.private_dir, a.repeat, log=(lambda *_: None) if a.quiet else print)
    if a.json:
        a.json.write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    print(f"{out['tasks']} tasks, {out['unique-ids']} unique ids; repeat {a.repeat}; by set {json.dumps(out['by-set'], sort_keys=True)}")
    for p in out["problems"]:
        print("PROBLEM:", p)
    print("validate_calibration_tasks:", "OK" if out["ok"] else f"FAILED ({len(out['problems'])} problem(s))")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
