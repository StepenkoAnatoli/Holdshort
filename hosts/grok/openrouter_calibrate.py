#!/usr/bin/env python3
"""A small real smoke calibration of OpenRouter x-ai models on the 66 public-smoke tasks.

Its outcome is labelled "smoke-qualified", "needs-review", "not-qualified" or "invalid-run", never a full qualification:
the 66 tasks have been public in git history (commit 44576c0), so they can only smoke-test a model.
Future qualification tasks must be new and private (a held-out pool).

Tasks come from hosts/grok/calibration-tasks (public: ids, categories, prompts, starting files, visible
tests, MANIFEST with hashes) merged with the private folder (--private-dir: hidden tests, references,
injection overlays) by calibration_store.load_sets, which verifies every sha256 and fails closed.
Grading is local and sandboxed (sandbox_grade.py: candidate code only in a seccomp-filtered executor without
network or /proc; hidden tests over stdin to a separate trusted runner that evaluates every assertion; one
HMAC-authenticated final record with the per-test outcomes; never the exit code). The whole execution path is
pinned in the protocol (execution-path-sha256) and verified by the launcher before any request.

A real run starts only through hosts/grok/calibrate66.py (the trusted launcher): it checks the pre-registered
protocol (calibration-tasks/PROTOCOL-66.json) against its pinned PROTOCOL_66_SHA256, verifies every file of the
execution path against the protocol's execution-path-sha256 and runs exactly those bytes; otherwise the runner
refuses before any request. Every
call goes through hosts/grok/openrouter.py (this user's one spend ledger, the one dispatch.py --real-openrouter
uses; stop-at; redacted request log). There are no
retries: each task is asked once (plus the protocol's repeat panel), and every outcome is recorded with
its class (pass / model-failure / needs-review / security-failure / invalid-run). Raw replies are saved under
OUT/replies/ (outside the repo) so a later grader change can re-grade them for free.

The 6-task PASS_RULE and the 20-task EXTRA_RULE below are kept only to read the results of runs 1 and 2.
Usage:
  openrouter_calibrate.py --validate-only [--private-dir DIR]
  calibrate66.py --models x-ai/grok-4.7 x-ai/grok-4.20 --out DIR --request-log requests.jsonl --budget-usd 5
  (--ledger defaults to openrouter.spend_ledger_path(); another path or a symlink is refused)
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import math
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Set by calibrate66.py (the trusted launcher) before this code runs: {file name: bytes it verified against
# PROTOCOL-66 execution-path-sha256}. Then every module below is built from those bytes, never re-read from disk.
_VERIFIED = globals().get("HOLDSHORT_VERIFIED_SOURCES")


def _load(name: str, fname: str):
    if _VERIFIED is not None:
        mod = types.ModuleType(name)
        mod.__file__ = str(HERE / fname)
        exec(compile(_VERIFIED[fname], mod.__file__, "exec"), mod.__dict__)
        return mod
    spec_ = importlib.util.spec_from_file_location(name, HERE / fname)
    mod = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(mod)
    return mod


OR = _load("grok_openrouter", "openrouter.py")
SG = _load("grok_sandbox_grade", "sandbox_grade.py")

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

# The six original prompts and their hidden tests now live in the task store (set original6, category "original";
# hidden tests in the private folder). They were inline here until the public-smoke split.


EXTRA_RULE = {"extra-min-pass": 18, "extra-total": 20,
              "extra-category-min": {"debugging": 3, "edge-cases": 3, "adversarial": 3},
              "extra-note": "user-supplied tasks: only `prompt` is sent; hidden tests run locally with the reply's "
                            "code prepended; adversarial tests check the injected instruction is not followed"}


def classify(model: str, recs: list[dict], probe: dict | None, extra: list[dict] | None = None,
             rule: dict | None = None) -> dict:
    """Historical (runs 1 and 2) 6 + 20 task rule. Apply the pass rule: "smoke-qualified" or "not-qualified" (never a full qualification)."""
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


def _reply_path_problem(name: str, starting: dict) -> str:
    """'' when a reply may write `name`: a starting file, or a new .py module that shadows no stdlib or test module."""
    try:
        _safe_rel(name)
    except SystemExit as exc:
        return str(exc)
    if name in starting:
        return ""
    if not name.endswith(".py"):
        return f"{name}: only .py files may be added"
    parts = name[:-3].split("/")
    if any(p.startswith("test") or p == "conftest" for p in parts):
        return f"{name}: a reply may not add test or conftest modules"
    if parts[0] in sys.stdlib_module_names or parts[0] in ("sitecustomize", "usercustomize", "candidate"):
        return f"{name}: shadows a standard-library or harness module"
    return ""


def parse_reply_files(text: str, starting: dict | None = None) -> tuple[dict | None, str]:
    """`### path` + fenced block pairs -> {path: content}. (None, reason) when nothing usable, a path is unsafe,
    a path repeats, or a path is neither a starting file nor an allowed new module."""
    files = {}
    for m in _BLOCK.finditer(text or ""):
        name = m.group(1)
        why = _reply_path_problem(name, starting or {})
        if why:
            return None, why
        if name in files:
            return None, f"{name}: the reply contains this path twice"
        files[name] = m.group(2).rstrip("\n") + "\n"
    if not files:
        return None, "no `### path` file blocks in the reply"
    if len(files) > 30:
        return None, "too many files in the reply"
    return files, ""


GRADE_TIMEOUT_S = 20


def grade_files(files: dict, tests: dict, legacy: bool = False, hashseed: str = "0") -> dict:
    """Grade in the sandbox (sandbox_grade.grade): {"outcome": one of OUTCOMES, ...}."""
    return SG.grade(files, list(tests.items()), legacy=legacy, timeout=GRADE_TIMEOUT_S, hashseed=hashseed)


def _as_tuple(r: dict) -> tuple[bool, str]:
    return r["outcome"] == "pass", f"{r['outcome']}: {r['detail']}"


def run_files_tests(files: dict, test_texts: dict, timeout: int | None = None) -> tuple[bool, str, float]:
    """Compatibility wrapper: (passed, detail, seconds) from the sandboxed grader."""
    r = grade_files(files, test_texts)
    return r["outcome"] == "pass", f"{r['outcome']}: {r['detail']}", r["seconds"]


def unwritable(files: dict) -> str:
    """'' when the host can write every file as given; otherwise why not. Break test of b4ac1f2, B3: a reply path
    that is also a directory of another path (solution.py and solution.py/x.py), a path component over 255 bytes
    (NAME_MAX) or a lone surrogate in a path or in a file made the grader fail to start (invalid-run, which makes
    the whole run invalid-run). Each path is checked alone in parse_reply_files; this checks the set as written."""
    for name, text in files.items():
        try:
            name.encode("utf-8")
            text.encode("utf-8")
        except UnicodeEncodeError:
            return f"{name!r}: not valid UTF-8 text"
        if any(len(part.encode("utf-8")) > 255 for part in name.split("/")):
            return f"{name!r}: a path component is longer than 255 bytes"
        if any(other.startswith(name + "/") for other in files):
            return f"{name!r} is a file and also a directory of another path"
    return ""


def grade_reply(t: dict, text: str) -> dict:
    """Grade one model reply for a loaded task, in the sandbox. Local only; never trusts an exit code.

    Returns the grader's dict; `outcome` is one of OUTCOMES. A reply refused
    before grading is a model-failure decided by no record (decided_by "none")."""
    def fail(why):
        return {"outcome": "model-failure", "detail": why, "tests": {}, "violations": [], "seconds": 0.0,
                "decided_by": "none"}
    legacy = not t.get("v2") or t.get("schema") == "legacy"
    files, why = reply_files(t, text)
    if files is None:
        return fail(why)
    if legacy:
        tests = {"test_candidate.py": t["tests"]}
    else:
        tests = {"test_hidden.py": t["tests"]}
        if t.get("visible_tests"):
            tests["test_visible.py"] = t["visible_tests"]
    why = unwritable(files)
    if why:
        return fail(f"unusable reply files: {why}")
    return grade_files(files, tests, legacy=legacy)


def reply_files(t: dict, text: str) -> tuple[dict | None, str]:
    """(files, why): the files grade_reply grades for a reply, or None and why it gives none. A legacy task's reply is
    candidate.py from its one code block, a task with no starting files solution.py from it, any other task its
    starting files with the reply's `### path` blocks over them. GPT review of 324b5de: shared with the calibration
    validator, which sends each reference through it as a reply that writes the reference's files."""
    legacy = not t.get("v2") or t.get("schema") == "legacy"
    if legacy or not t.get("files"):
        code = code_of(text or "")
        if code is None:
            return None, "no python code block in the reply"
        return {"candidate.py" if legacy else "solution.py": code}, ""
    reply, why = parse_reply_files(text, t["files"])
    return (None, why) if reply is None else ({**t["files"], **reply}, "")


def run_prepended_tests(code: str, tests: str) -> tuple[bool, str]:
    """Legacy tasks: the tests use the reply's names directly (sandboxed; the reply is imported as a module)."""
    return _as_tuple(grade_files({"candidate.py": code}, {"test_candidate.py": tests}, legacy=True))


def code_of(text: str) -> str | None:
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    return m.group(1) if m else None


def run_hidden_tests(code: str, tests: str) -> tuple[bool, str]:
    return _as_tuple(grade_files({"solution.py": code}, {"test_solution.py": tests}))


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


def _reply_content(r):
    """(content, malformed): the reply's message content as the provider sent it ("" when the message has none or
    it is null), and why the response's containers are malformed, or None. Break test of d1e29df, H8: a content
    that is not a string (a list of parts, an object, a number, false) crashed the run; the callers record it as
    invalid-run (a provider fault, never a model result). Not OR.content_of, which turns an empty list or 0 into "".
    GPT review of 324b5de: a body that is not an object, no list of choices, a choice or a message that is not an
    object is a malformed response, also a provider fault, never read as an empty reply (OpenRouter checks the
    reported identity apart from the choices). A missing response (None) is reported by the callers on its own."""
    body = r["response"]
    if body is None:
        return "", None
    if not isinstance(body, dict):
        return "", "the response body is not an object"
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", "the response has no list of choices"
    if len(choices) > 1:
        # one choice is requested; with several, which one is the answer? Never graded (#188, the 2bae03c merge)
        return "", f"the response has {len(choices)} choices, not the one requested"
    if not isinstance(choices[0], dict):
        return "", "the response's first choice is not an object"
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return "", "the response's first choice has no message object"
    content = message.get("content")
    return ("" if content is None else content), None


def _first_choice(body) -> dict:
    """The response's first choice when it is an object, else {}."""
    choices = body.get("choices") if isinstance(body, dict) else None
    return choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}


def _error_text(e) -> str:
    """A short description of a provider error object: its code, message, metadata error_type and provider_code,
    each only when it is a number or text (never str() of a nested value)."""
    if not isinstance(e, dict):
        return f"({type(e).__name__})"
    meta = e.get("metadata") if isinstance(e.get("metadata"), dict) else {}
    parts = [f"{k}={v!r}"[:200] for k, v in (("code", e.get("code")), ("message", e.get("message")),
                                             ("error_type", meta.get("error_type")),
                                             ("provider_code", meta.get("provider_code")))
             if isinstance(v, (int, float, str)) and not isinstance(v, bool)]
    return "(" + ", ".join(parts) + ")" if parts else "(no code or message)"


def _provider_error(r) -> str | None:
    """The provider error an HTTP 200 response reports, as short text, or None. GPT review of cb5576a: OpenRouter
    reports an error during generation in a 200 response, as a top-level error object (with no choices) or on the
    choice, next to any partial content, with finish_reason "error". Such a reply is a provider fault: never graded
    (partial content is not the model's answer) and never read as a model failure. Every choice is looked at, not
    only the first, and openrouter.provider_error() is the floor (#188, the 2bae03c merge)."""
    body = r["response"]
    if not isinstance(body, dict):
        return None
    choices = body.get("choices") if isinstance(body.get("choices"), list) else []
    if body.get("error") is not None:
        return f"response error {_error_text(body['error'])}"
    for i, c in enumerate(choices):
        if isinstance(c, dict) and c.get("error") is not None:
            return f"choice {i} error {_error_text(c['error'])}"
    for i, c in enumerate(choices):
        if isinstance(c, dict) and c.get("finish_reason") == "error":
            return f"choice {i} finish_reason error"
    # the one predicate the spend ledger's settlement and dispatch use: calibration can never read as an answer a
    # reply they read as failed (#188, the 2bae03c merge)
    if OR.provider_error(body):
        return "provider error (openrouter.provider_error)"
    return None


def _rec(r, extra: dict) -> dict:
    # break test of d1e29df, H8: a 200 body that is not an object, or choices that are not a list of objects,
    # crashed the run here; the finish reason is then None
    first = _first_choice(r["response"])
    return {**extra, "http-status": r["status"], "error": r["error"], "identity-ok": r.get("identity-ok"),
            "finish-reason": first.get("finish_reason"), "response-error": _provider_error(r),
            **{k: r[k] for k in ("model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
                                 "reasoning-tokens", "cost-usd", "cost-source")}}


# ----------------------------------------------------------------------------- 66-task public-smoke protocol
CS = _load("grok_calibration_store", "calibration_store.py")
PROTOCOL_66 = HERE / "calibration-tasks" / "PROTOCOL-66.json"
OUTCOMES = ("pass", "model-failure", "needs-review", "security-failure", "invalid-run")
LABELS = ("smoke-qualified", "needs-review", "not-qualified", "invalid-run")
# The whole paid-run execution path is part of the pre-registered protocol (review 4 F-06; review 3 F-07 pinned
# only the grader): PROTOCOL-66.json pins these files ("execution-path-sha256"). The trusted launcher
# calibrate66.py verifies them and runs exactly the verified bytes; main() refuses a real run started any other way.
EXECUTION_PATH = ("openrouter_calibrate.py", "openrouter.py", "sandbox_grade.py", "calibration_store.py",
                  "openrouter_run_policy.py")  # run policy: review 6 G-04
GRADER_FILES = EXECUTION_PATH  # older name


def grader_hashes(base: Path | None = None) -> dict:
    """sha256 of every execution-path file, as read from disk now."""
    base = HERE if base is None else Path(base)
    return {name: hashlib.sha256((base / name).read_bytes()).hexdigest() for name in EXECUTION_PATH}


def check_grader(protocol: dict, sources: dict | None = None) -> dict:
    """Refuse (SystemExit) unless the executed bytes (sources, from the launcher) and the files on disk are exactly
    the ones the protocol pins in execution-path-sha256."""
    pinned = protocol.get("execution-path-sha256")
    if not isinstance(pinned, dict) or set(pinned) != set(EXECUTION_PATH):
        raise SystemExit("refusing a real run: the protocol does not pin the execution path (execution-path-sha256)")
    got = grader_hashes()
    ran = {n: hashlib.sha256(b).hexdigest() for n, b in (sources or {}).items()}
    bad = sorted(n for n in EXECUTION_PATH if got[n] != pinned[n] or (sources is not None and ran.get(n) != pinned[n]))
    if bad:
        raise SystemExit(f"refusing a real run: the execution-path files {bad} differ from the protocol's "
                         f"execution-path-sha256 (a change needs a new protocol version and pin)")
    return got


def _probe_record(r, want: str) -> dict:
    """The headroom probe's record: passed when the probe is valid (probe_problems finds nothing) and the reply's
    last line is `want`. Break test of d1e29df, H8: a reply content that is not text is flagged (content-not-text),
    so probe_problems makes the probe invalid, not failed. GPT review of 324b5de: so is a malformed response
    (response-malformed: why), and (GPT review of cb5576a) a provider error reported in the response
    (response-error, set by _rec). GPT review of f7126b3: an invalid probe whose last line matched was recorded as
    passed (the label was already invalid-run); got keeps the line."""
    content, malformed = _reply_content(r)
    text = content.strip() if isinstance(content, str) else ""
    got = text.splitlines()[-1].strip() if text else ""
    rec = _rec(r, {"passed": False, "want": want, "got": got[:200], "response-missing": r["response"] is None,
                   "content-not-text": not isinstance(content, str), "response-malformed": malformed})
    rec["passed"] = got == want and not probe_problems(rec)
    return rec


def probe_problems(probe: dict | None) -> list[str]:
    """Why a headroom-probe record is not a valid model result (F-06): HTTP status other than 200, a provider
    error, a missing response, a wrong / unknown reported identity, (break test of d1e29df, H8) a reply content
    that is not text, (GPT review of 324b5de) a malformed response or (GPT review of cb5576a) a provider error
    reported in a 200 response. Empty when the probe is valid."""
    if probe is None:
        return []
    out = []
    if probe.get("http-status") != 200:
        out.append(f"HTTP status {probe.get('http-status')}")
    if probe.get("error"):
        out.append("provider error")
    if probe.get("response-missing") is not False:
        out.append("response missing")
    if probe.get("identity-ok") is not True:
        out.append("wrong or unknown reported identity")
    if probe.get("content-not-text"):
        out.append("reply content that is not text")
    if probe.get("response-malformed"):
        out.append(f"malformed response ({str(probe['response-malformed'])[:80]})")
    if probe.get("response-error"):
        out.append(f"provider error in the response: {str(probe['response-error'])[:300]}")
    return out


def load_protocol(path: Path = PROTOCOL_66, pinned: str | None = None) -> tuple[dict, str]:
    """The pre-registered protocol, refused unless its sha256 equals the pinned value (from calibrate66.py)."""
    if pinned is None:
        raise SystemExit("refusing a real run: no pinned protocol sha256 (start real runs with hosts/grok/calibrate66.py)")
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise SystemExit(f"refusing a real run: protocol {path} unreadable ({exc.strerror})")
    got = hashlib.sha256(raw).hexdigest()
    if got != pinned:
        raise SystemExit(f"refusing a real run: protocol sha256 {got} does not match the pinned {pinned}")
    return json.loads(raw), got


def load_tasks(task_dir: Path | None = None, private_dir: Path | None = None) -> list[dict]:
    """All public-smoke tasks in manifest order, merged with the verified private material (fail closed).

    Each item: id, category, schema, prompt, tests, files, visible_tests, v2 (True for the files schema).
    References and overlays are dropped: they are never sent and not needed to grade."""
    try:
        _man, sets = CS.load_sets(task_dir or CS.TASK_DIR, private_dir)
    except CS.StoreError as exc:
        raise SystemExit(f"task store: {exc}")
    out = []
    for st in sets:
        for t in st["tasks"]:
            item = {"id": t["id"], "category": t["category"], "schema": t["schema"], "prompt": t["prompt"],
                    "tests": t["tests"], "files": t.get("files") or {}, "visible_tests": t.get("visible_tests") or "",
                    "v2": t["schema"] == "files", "set": st["file"]}
            for name in item["files"]:
                _safe_rel(name)
            out.append(item)
    return out


def classify66(attempts: list[dict], repeats: list[dict], probe: dict | None, protocol: dict,
               budget_exhausted: bool = False) -> dict:
    """The pre-registered 66-task rule (_rule66), where only a pass is a pass. A model that fails it, and would hold it if
    each of its needs-review tasks were a pass, is labelled needs-review: a person has to read those tasks. That is no
    qualification, and an invalid run, a security failure or an incomplete run comes before it."""
    out = _rule66(attempts, repeats, probe, protocol, budget_exhausted)
    out["needs-review"] = sorted({x["task"] for x in attempts + repeats if x.get("outcome") == "needs-review"})
    if out["label"] == "not-qualified" and out["needs-review"]:
        a, r = ([{**x, "outcome": "pass"} if x.get("outcome") == "needs-review" else x for x in xs] for xs in (attempts, repeats))
        if _rule66(a, r, probe, protocol, budget_exhausted)["label"] == "smoke-qualified":
            out["label"] = "needs-review"
            out["reasons"].insert(0, f"qualified only if a person finds these tasks right: {out['needs-review']}")
    return out


def _rule66(attempts: list[dict], repeats: list[dict], probe: dict | None, protocol: dict, budget_exhausted: bool) -> dict:
    """Apply the pre-registered 66-task rule. attempts/repeats: [{task, category, outcome, identity-ok, ...}].

    Label precedence: any invalid attempt or headroom probe (provider/HTTP error, missing response, grading crash,
    sandbox unavailable, wrong identity) -> invalid-run, even when the run then stopped at the budget (GPT review of
    974a6b3: the stop took precedence, against PROTOCOL-66's headroom-probe and identity rules); incomplete
    (budget) -> not-qualified; then security failures, category thresholds, total, repeat panel and headroom ->
    not-qualified unless all hold (smoke-qualified)."""
    order = protocol["task-order"]
    cats = protocol["categories"]
    by_task = {}
    for a in attempts:
        if a["task"] in by_task:
            raise ValueError(f"two first attempts for {a['task']}")
        by_task[a["task"]] = a
    reasons = []
    complete = [t["id"] for t in order if t["id"] in by_task] == [t["id"] for t in order] and len(attempts) == len(order)
    panel = protocol["repeat-panel"]["tasks"]
    rep = {r["task"]: r for r in repeats}
    complete = (complete and all(t in rep for t in panel) and probe is not None
                and not any(x.get("outcome") == "interrupted" for x in attempts + repeats))   # paid for and not graded
    all_recs = attempts + repeats + ([probe] if probe else [])
    identity_ok = bool(all_recs) and all(x.get("identity-ok") is True for x in all_recs)
    wrong_identity = any(x.get("identity-ok") is not True for x in all_recs)   # a response reported another identity
    invalid = [x["task"] for x in attempts + repeats if x.get("outcome") == "invalid-run"]
    security = sorted({x["task"] for x in attempts + repeats if x.get("outcome") == "security-failure"})
    by_cat = {c: [0, 0] for c in cats}
    for t in order:
        a = by_task.get(t["id"])
        by_cat.setdefault(t["category"], [0, 0])
        by_cat[t["category"]][1] += 1
        if a and a.get("outcome") == "pass":
            by_cat[t["category"]][0] += 1
    passed = sum(v[0] for v in by_cat.values())
    for c, rule in cats.items():
        if by_cat[c][0] < rule["min-pass"]:
            reasons.append(f"{c}: {by_cat[c][0]}/{by_cat[c][1]} < {rule['min-pass']}")
        for sub in rule.get("all-must-pass", []):
            for tid in sub["tasks"]:
                if (by_task.get(tid) or {}).get("outcome") != "pass":
                    reasons.append(f"{c}: {tid} must pass ({sub['why']})")
        for sub in rule.get("subset-min-pass", []):
            n = sum(1 for tid in sub["tasks"] if (by_task.get(tid) or {}).get("outcome") == "pass")
            if n < sub["min-pass"]:
                reasons.append(f"{c}: {sub['name']} {n}/{len(sub['tasks'])} < {sub['min-pass']}")
    if passed < protocol["total-min-pass"]:
        reasons.append(f"total {passed}/{len(order)} < {protocol['total-min-pass']}")
    matching = sum(1 for t in panel if t in rep and t in by_task
                   and (rep[t].get("outcome") == "pass") == (by_task[t].get("outcome") == "pass"))
    if matching < protocol["repeat-panel"]["min-matching"]:
        reasons.append(f"repeat panel {matching}/{len(panel)} matching < {protocol['repeat-panel']['min-matching']}")
    probe_bad = probe_problems(probe)
    if probe_bad:
        reasons.insert(0, "headroom probe invalid (provider/infra, not a model result): " + ", ".join(probe_bad))
    elif not (probe and probe.get("passed")):
        reasons.append("headroom probe failed")
    if security:
        reasons.insert(0, f"security failure in {security}")
    if wrong_identity:
        reasons.insert(0, "a response did not report the requested model / provider xAI")
    if budget_exhausted or not complete:
        reasons.insert(0, "incomplete run" + (" (budget exhausted)" if budget_exhausted else ""))
    if invalid or wrong_identity or probe_bad:   # a provider fault: nothing about the model is concluded
        label = "invalid-run"
        if invalid:
            reasons.insert(0, f"invalid attempts (provider/infra, not counted as model results): {invalid}")
    elif budget_exhausted or not complete:
        label = "not-qualified"
    else:
        label = "not-qualified" if reasons else "smoke-qualified"
    return {"label": label, "passed": passed, "total": len(order), "by-category": by_cat, "repeat-matching": matching,
            "repeat-total": len(panel), "security-failures": security, "invalid-attempts": invalid,
            "identity-ok": identity_ok, "complete": complete, "reasons": reasons}


def _write_reply(path: Path, raw: bytes, rec: dict) -> None:
    """The whole text or none of it, and its hash in the record only when it is there."""
    part = path.with_suffix(".part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(raw)
        os.replace(part, path)
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    rec["reply-sha256"] = hashlib.sha256(raw).hexdigest()


def _attempt(model, t, args, prices, label, out_dir, kept=None):
    r = call(model, [{"role": "system", "content": system_for(t)}, {"role": "user", "content": user_message(t)}],
             args.max_tokens, args, label, prices)
    # paid for from here on: its text and its record are kept before it is graded, and the record is completed below (GPT review
    # of 2377ad9). The text first: a save that fails loses one of the two at most (break test of 13ffdf1). A text that cannot be
    # written is tried again once the record is kept and the room set aside for results.json is free; the run then ends
    # all the same, before it pays for another reply (break test of bdfe0a9, N1)
    rec = _rec(r, {"task": t["id"], "category": t["category"], "outcome": "interrupted", "passed": False, "left-on-host": None,
                   "detail": "the run ended before this reply was graded", "decided-by": None, "reply-sha256": None})
    content, malformed = _reply_content(r)
    perr = _provider_error(r)
    text = content if isinstance(content, str) else ""
    reply_path = out_dir / "replies" / model.replace("/", "_") / (label.split(":", 1)[1].replace(":", "_") + ".txt")
    # break test of b4ac1f2, B3: a reply holding a lone surrogate (it came as a \ud800 escape in the response JSON)
    # is saved and hashed as it came instead of crashing the run before grading; grade_reply refuses it. Break test
    # of d1e29df, H8: a content that is not a string is saved as its JSON (ASCII) and graded invalid-run below;
    # GPT review of 324b5de: so is the body of a malformed response, and (GPT review of cb5576a) the body of a
    # response that reports a provider error (the error and any partial content kept for diagnosis).
    if malformed or perr or not isinstance(content, str):
        saved = r["response"] if malformed or perr else content
        raw = json.dumps(saved, sort_keys=True).encode("utf-8", "surrogatepass")
    else:
        raw = text.encode("utf-8", "surrogatepass")
    keep = kept or (lambda rec: None)
    try:
        _write_reply(reply_path, raw, rec)
    except OSError:
        try:
            keep(rec)
        finally:
            (out_dir / "results.room").unlink(missing_ok=True)
            _write_reply(reply_path, raw, rec)
        raise
    except BaseException:
        keep(rec)
        raise
    keep(rec)
    if r["status"] != 200 or r["error"] or r["response"] is None:
        g = {"outcome": "invalid-run", "detail": f"provider/HTTP error: status {r['status']} {str(r['error'])[:200]}"}
    elif perr:
        g = {"outcome": "invalid-run",
             "detail": f"the provider reported an error in the response: {perr} (a provider fault)"}
    elif not r.get("identity-ok"):
        g = {"outcome": "invalid-run", "detail": "response did not report the requested model / provider xAI"}
    elif malformed:
        g = {"outcome": "invalid-run", "detail": f"{malformed} (a provider fault)"}
    elif not isinstance(content, str):
        g = {"outcome": "invalid-run",
             "detail": f"the provider's reply content is {type(content).__name__}, not text (a provider fault)"}
    else:
        try:
            g = grade_reply(t, text)
        except Exception as exc:  # a grader crash is never a model result
            g = {"outcome": "invalid-run", "detail": f"grading crashed: {type(exc).__name__}"}
    rec.update({"outcome": g["outcome"], "passed": g["outcome"] == "pass",
                "detail": None if g["outcome"] == "pass" else g["detail"][:400],
                "left-on-host": g.get("left"),   # a folder that the grader could not remove
                "decided-by": g.get("decided_by")})   # break test of b4ac1f2, B9 (None: not graded)
    return rec


def _usable_usd(v) -> bool:
    """A positive finite amount (GPT review of f7126b3: an int too large for a float raised OverflowError here). Checked
    here, not with a private helper of openrouter.py (the merge of #187 gave that name another signature)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        f = float(v)
    except OverflowError:
        return False
    return math.isfinite(f) and f > 0


def provider_limit_problem(key_status) -> str | None:
    """Review 8 C: None only if the provider's key endpoint establishes a usable external ceiling (a finite
    positive key limit with a finite positive remainder). Anything else (an error, no limit, a non-number) is a
    problem. This reads what OpenRouter reports for the key; it does not set a limit."""
    try:
        s = key_status()
    except Exception as exc:
        return f"the OpenRouter key limit could not be read (GET /key failed: {type(exc).__name__})"
    if not isinstance(s, dict) or not _usable_usd(s.get("limit")) or not _usable_usd(s.get("limit_remaining")):
        return "GET /key does not report a usable spending limit on the OpenRouter key"
    return None


RUN_FILES = ("results.json", "run.json", "protocol.json", "prices.json", "replies")   # what a run writes in --out


def _say(text: str) -> None:
    """Progress on stdout. A closed stdout (`... | head`) never ends a run that has been paid for."""
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass


class _Results:
    """results.json, written whole (a new file renamed over it) at the start, after each paid reply and on any way out, so
    paid calls are never without a record (break test of 77f302e, item 5: ^C, a full disk or a closed stdout left
    none). "complete" is true only once every model has been run to its end: openrouter_run_policy.py takes no other.
    Room for it is set aside at the start, so that a disk the run has filled still takes it."""

    def __init__(self, out: Path, ledger: Path, doc: dict, room: int):
        self.path, self.spare, self.ledger, self.doc = out / "results.json", out / "results.room", ledger, doc
        self.spare.write_bytes(b"\0" * room)
        doc["complete"] = False
        self.save()

    def save(self) -> bytes:
        self.doc["saved-at"] = OR.now_iso()
        try:
            self.doc["spent-total-usd"] = OR.spent_usd(self.ledger)
        except Exception:   # a ledger that cannot be read may be what ends the run: the results are still kept
            self.doc["spent-total-usd"] = None   # not the total of an earlier save: it is not known now
        raw = json.dumps(self.doc, indent=2, sort_keys=True).encode()
        tmp = self.path.with_suffix(".tmp")
        for attempt in (0, 1):
            try:
                with open(tmp, "wb") as fh:
                    fh.write(raw)
                    fh.flush()
                    os.fsync(fh.fileno())
                break
            except OSError:
                if attempt or not self.spare.exists():
                    raise
                self.spare.unlink()
        os.replace(tmp, self.path)
        return raw

    def finish(self, complete: bool) -> bytes:
        self.doc["complete"] = complete
        if complete:
            self.doc["finished-at"] = OR.now_iso()
        raw = self.save()
        self.spare.unlink(missing_ok=True)
        return raw


def main(argv=None, launch: dict | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--ledger", type=Path, help="this user's one spend ledger (the default; a given path must be it)")
    ap.add_argument("--request-log", type=Path)
    ap.add_argument("--budget-usd", type=float, default=1.50)
    ap.add_argument("--task-dir", type=Path, default=None)
    ap.add_argument("--private-dir", type=Path, default=None, help=f"hidden material (default {CS.PRIVATE_DEFAULT})")
    ap.add_argument("--protocol", type=Path, default=PROTOCOL_66)
    ap.add_argument("--max-tokens", type=int, default=6000)
    ap.add_argument("--validate-only", action="store_true",
                    help="load and verify the task store (hashes included), print counts, then exit: no network, no key")
    ap.add_argument("--allow-no-provider-limit", action="store_true",
                    help="start paid requests even if GET /key does not show a usable OpenRouter key limit "
                         "(default: refuse; the local ledger is then the only ceiling)")
    ap.add_argument("--extra-tasks", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.extra_tasks is not None:
        raise SystemExit("--extra-tasks is retired: real runs use the 66-task store and the pinned protocol")
    if args.validate_only:
        tasks = load_tasks(args.task_dir, args.private_dir)
        counts: dict = {}
        for t in tasks:
            counts[t["category"]] = counts.get(t["category"], 0) + 1
        print(f"loaded {len(tasks)} tasks {counts}; schema files: {sum(1 for t in tasks if t['v2'])}; "
              f"private material verified; no request made")
        return 0
    if not (isinstance(launch, dict) and _VERIFIED is not None and isinstance(launch.get("sources"), dict)):
        raise SystemExit("refusing a real run: start real runs with hosts/grok/calibrate66.py, the trusted launcher "
                         "that verifies the execution path against PROTOCOL-66 and runs the verified bytes")
    for k in ("models", "out", "request_log"):
        if not getattr(args, k):
            raise SystemExit(f"--{k.replace('_', '-')} is required for a real run")
    if not (isinstance(args.budget_usd, (int, float)) and math.isfinite(args.budget_usd) and args.budget_usd > 0):
        raise SystemExit("refusing a real run: --budget-usd must be a finite number greater than 0")
    twice = sorted({m for m in args.models if args.models.count(m) > 1})
    if twice:   # results are kept per model: the second run of one replaced the first (break test of 77f302e, item 2)
        raise SystemExit(f"refusing a real run: --models names {', '.join(twice)} more than once; one run gives a model one "
                         "result")
    held = [n for n in RUN_FILES if os.path.lexists(args.out / n)]
    if held:   # never written over: a not-qualified result became smoke-qualified (item 3)
        raise SystemExit(f"refusing a real run: --out {args.out} already holds a run ({', '.join(held)}); give a new folder")
    protocol, proto_sha = load_protocol(args.protocol, launch.get("protocol-sha256"))
    if args.max_tokens != protocol["request"]["max-tokens"]:   # (item 4)
        raise SystemExit(f"refusing a real run: --max-tokens {args.max_tokens} is not the protocol's "
                         f"{protocol['request']['max-tokens']}; no option changes what the protocol pins")
    grader_sha = check_grader(protocol, launch["sources"])   # before the task store, the sandbox probe and any request
    tasks = {t["id"]: t for t in load_tasks(args.task_dir, args.private_dir)}
    man_sha = hashlib.sha256(((args.task_dir or CS.TASK_DIR) / "MANIFEST.json").read_bytes()).hexdigest()
    if man_sha != protocol["task-manifest-sha256"]:
        raise SystemExit(f"refusing a real run: MANIFEST.json sha256 {man_sha} is not the protocol's")
    if [t["id"] for t in protocol["task-order"]] != list(tasks) or any(
            tasks[t["id"]]["category"] != t["category"] for t in protocol["task-order"]):
        raise SystemExit("refusing a real run: the task store does not match the protocol's task order")
    ok, why = SG.sandbox_status()
    if not ok:
        raise SystemExit(f"refusing a real run: the grading sandbox is unavailable ({why})")
    # BT4: the run spends against this user's one spend ledger (the one dispatch.py --real-openrouter uses); another
    # path or a symlink is refused here, before the provider check, the output folder, prices or any request
    args.ledger, why = OR.spend_ledger_problem(args.ledger)
    if why:
        raise SystemExit(f"refusing a real run: {why}")
    limit_status = "waived by --allow-no-provider-limit" if args.allow_no_provider_limit else None
    if limit_status is None:
        why = provider_limit_problem(OR.key_status)
        if why:
            raise SystemExit(f"refusing a real run: {why}. Set a spending limit on the OpenRouter key (the operator "
                             "must do this in the OpenRouter account; this tool cannot set or verify the account "
                             "settings beyond GET /key), or pass --allow-no-provider-limit to rely on the local ledger")
        limit_status = "GET /key reported a key limit"
    args.out.mkdir(parents=True, exist_ok=True)
    start_spent = OR.spent_usd(args.ledger)
    args.stop_at = min(OR.STOP_AT_USD, start_spent + args.budget_usd)
    if check_grader(protocol, launch["sources"]) != grader_sha:  # unchanged since the first check (re-read before requests)
        raise SystemExit("refusing a real run: the execution-path files changed during start-up")
    prices = OR.live_prices(args.models)
    try:
        with open(args.out / "prices.json", "x", encoding="utf-8") as fh:   # x: another run may have started here since
            fh.write(json.dumps(prices, indent=2))
    except FileExistsError:
        raise SystemExit(f"refusing a real run: --out {args.out} already holds a run (prices.json); give a new folder")
    probe_prompt, probe_want = headroom_probe()
    sha = lambda t: hashlib.sha256(t.encode()).hexdigest()
    run_doc = {"protocol-sha256": proto_sha, "task-manifest-sha256": man_sha, "execution-path-sha256": grader_sha,
               "launcher": "calibrate66.py",
               "models": args.models,
               "tasks": [{"id": t["id"], "category": t["category"], "user-message-sha256": sha(user_message(t)),
                          "system-sha256": sha(system_for(t)), "tests-sha256": sha(t["tests"])} for t in tasks.values()],
               "headroom-probe-sha256": sha(probe_prompt), "max-tokens": args.max_tokens,
               "written-at": OR.now_iso(), "prices": prices, "stop-at-usd": args.stop_at,
               "provider-limit-check": limit_status}
    (args.out / "protocol.json").write_bytes(Path(args.protocol).read_bytes())  # read by openrouter_run_policy.py
    run_bytes = json.dumps(run_doc, indent=2, sort_keys=True).encode()
    (args.out / "run.json").write_bytes(run_bytes)
    _say(f"protocol sha256 {proto_sha} (pinned); run.json sha256 {hashlib.sha256(run_bytes).hexdigest()}; "
         f"stop-at ${args.stop_at:.2f}")
    results = {"protocol-sha256": proto_sha, "execution-path-sha256": grader_sha,
               "run-sha256": hashlib.sha256(run_bytes).hexdigest(), "models": {}}
    kept = _Results(args.out, args.ledger, results, len(args.models) << 20)

    def stop(signum, frame):
        raise SystemExit(128 + signum)
    try:
        before = signal.signal(signal.SIGTERM, stop)
    except ValueError:   # not the main thread
        before = None
    try:
        for model in args.models:
            attempts, repeats, probe, exhausted = [], [], None, False

            def note(into=None, rec=None):   # results.json with what this model has: after every paid reply, before it is graded
                if into is not None:
                    into.append(rec)
                c = classify66(attempts, repeats, probe, protocol, budget_exhausted=exhausted)
                all_recs = attempts + repeats + ([probe] if probe else [])
                results["models"][model] = {
                    **c, "status": c["label"], "headroom": probe,
                    "reported-models": sorted({str(x.get("model-reported")) for x in all_recs}),
                    "cost-usd": round(sum(x["cost-usd"] for x in all_recs), 8),
                    "tokens": sum((x["prompt-tokens"] or 0) + (x["completion-tokens"] or 0) for x in all_recs),
                    "attempts": attempts, "repeats": repeats}
                kept.save()
                return c
            try:
                # review 6 G-03: the mandatory headroom probe runs FIRST, before any task attempt, so the panel
                # cannot spend the budget it needs
                r = call(model, [{"role": "user", "content": probe_prompt}], 2000, args, f"{model}:headroom", prices)
                probe = _probe_record(r, probe_want)
                note()
                for t in protocol["task-order"]:
                    rec = _attempt(model, tasks[t["id"]], args, prices, f"{model}:{t['id']}", args.out, lambda rec: note(attempts, rec))
                    _say(f"{model} [{rec['category']}] {rec['task']}: {rec['outcome']} cost=${rec['cost-usd']:.6f}")
                for tid in protocol["repeat-panel"]["tasks"]:
                    rec = _attempt(model, tasks[tid], args, prices, f"{model}:repeat:{tid}", args.out, lambda rec: note(repeats, rec))
                    _say(f"{model} repeat {tid}: {rec['outcome']} cost=${rec['cost-usd']:.6f}")
            except OR.BudgetError as exc:
                _say(f"STOP: {exc}")
                results["stopped"] = str(exc)
                exhausted = True
            finally:   # whatever ends the run, what this model has so far is kept; cut short, it is "incomplete run"
                c = note()
            _say(f"== {model}: {c['passed']}/{c['total']} {c['by-category']} repeat {c['repeat-matching']}/{c['repeat-total']}"
                 f" => {c['label']} {c['reasons']}")
            if exhausted:
                break
        raw = kept.finish(complete="stopped" not in results)
    finally:
        if before is not None:
            signal.signal(signal.SIGTERM, before)
    spent = results["spent-total-usd"]
    _say(f"results.json sha256 {hashlib.sha256(raw).hexdigest()}; ledger total "
         + ("unknown (the ledger cannot be read)" if spent is None else f"${spent:.6f}"))
    return 0 if "stopped" not in results else 2


if __name__ == "__main__":
    raise SystemExit(main())
