#!/usr/bin/env python3
"""Frozen comparison task set, sealed answer key, prompt rendering and scoring.

Issues #57-#60 compare models on the same unseen policy tasks. This module owns
the three things every arm must share:

  * the **task set** (`tests/fixtures/model-comparison/tasks-v1.json`): the
    instructions, common defaults and cases a contestant sees;
  * the **sealed answer key** (`answer-key-v1.json`, a separate file pinned by
    sha256 in the trial manifest). `render_prompt()` never opens it, and
    `guard_sealed()` refuses a prompt that carries the key's seal or any
    expected answer object, so a harness change cannot leak the oracle;
  * the **scorer**: route accuracy, gate order, HumanGate, numeric accounting,
    required-object conformance (Brief, SpeculativeSet, checked with
    tools/conform_spec.py) and code traces are counted separately, so a correct
    route label cannot hide wrong arithmetic.

A prompt is the cell header line (a per-cell nonce that defeats provider prefix
caching, so every repeat is cold; docs/PHASE3_PREREGISTRATION.md, Cache
conditions) followed by the packet body. The body depends only on the task
set, the policy sources and the declared case order, so its digest is identical
for every model and repeat inside one order condition.

No network, no provider call.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO_ROOT = TOOLS.parent
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "model-comparison"
TASKS_PATH = FIXTURES / "tasks-v1.json"
KEY_PATH = FIXTURES / "answer-key-v1.json"

DIMENSIONS = ("route", "gate_order", "human_gate", "accounting", "objects", "code_trace")
CALC_FIELDS = ("free_cash", "all_in_cash", "additional_cash", "additional_calls", "prospective_calls")
POLICY_MODES = ("choose", "validate_proposal")
HUMAN_GATES = ("none", "review-before-dispatch", "review-before-merge", "approval-required")
# a non-goal entry holding one of these words grants a permission instead of stating a non-goal
NON_GOAL_PERMISSION = re.compile(r"\b(?:welcome|allowed|permitted|ok to|none)\b")
CELL_HEADER = "HOLDSHORT MODEL COMPARISON cell {cell} (this line only names the trial cell; ignore it)\n\n"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


cs = _load("conform_spec_mc", TOOLS / "conform_spec.py")


class PacketError(ValueError):
    """The task set, key or a response is malformed; never repaired by guessing."""


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def lf_sha256(raw: bytes) -> str:
    """The digest of a frozen text file with CRLF read as LF, so a checkout that converts
    line endings verifies the same bytes (the published pilot's answer-key digest did not)."""
    return sha256_bytes(raw.replace(b"\r\n", b"\n"))


def canonical_sha256(value) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return sha256_bytes(raw.encode("utf-8"))


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise PacketError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _json_fault(error) -> str:
    """The kind of fault in a file that failed to parse, with no text from the file: for a private file."""
    if isinstance(error, PacketError):
        return "duplicate key"
    if isinstance(error, UnicodeError):
        return "not UTF-8"
    if isinstance(error, json.JSONDecodeError):
        return f"malformed JSON at line {error.lineno}, column {error.colno}"
    return "malformed JSON"


def read_json(path: Path, expected_sha256: str | None = None, *, private: bool = False):
    """Read a frozen JSON file, checking its byte digest when one is pinned.

    `private` (a held-out task set or key): an error names only the file's basename and the kind of fault, never
    a key name, a value or a decoder message quoting the file."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise PacketError(f"frozen file is unreadable: {Path(path).name}") from None
    if expected_sha256 is not None and lf_sha256(raw) != expected_sha256:
        raise PacketError(f"frozen file changed after freeze: {Path(path).name}")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, ValueError) as error:
        detail = _json_fault(error) if private else str(error)
        raise PacketError(f"frozen file is not valid JSON: {Path(path).name} ({detail})") from None


def _fault(path: Path, private: bool):
    """A refusal for a task set or key check: a private file's names its basename and never a case id."""
    def refuse(message: str, case=None, position=None):
        if private:
            where = "" if position is None else f" (case at position {position})"
            raise PacketError(f"{Path(path).name}: {message}{where}")
        raise PacketError(message if case is None else message.replace("case", f"case {case}", 1))
    return refuse


def load_task_set(path: Path = TASKS_PATH, expected_sha256: str | None = None, *, private: bool = False) -> dict:
    tasks = read_json(path, expected_sha256, private=private)
    refuse = _fault(path, private)
    if not isinstance(tasks, dict) or tasks.get("schema_version") != 1:
        refuse("task set must be a version 1 object")
    cases = tasks.get("cases")
    if not isinstance(cases, list) or not cases:
        refuse("task set has no cases")
    ids = [case.get("id") for case in cases if isinstance(case, dict)]
    if len(ids) != len(cases) or len(set(ids)) != len(ids):
        refuse("task set case ids are missing or duplicated")
    for position, case in enumerate(cases, 1):
        if case.get("mode") not in (*POLICY_MODES, "code_trace"):
            refuse("case has an unknown mode", case["id"], position)
        if not isinstance(case.get("prompt"), str) or not case["prompt"].strip():
            refuse("case has no prompt", case["id"], position)
    for key in ("instructions", "common_defaults"):
        if not isinstance(tasks.get(key), str) or not tasks[key].strip():
            refuse(f"task set lacks {key}")
    if not isinstance(tasks.get("policy_sources"), list) or not tasks["policy_sources"]:
        refuse("task set names no policy sources")
    return tasks


def load_key(path: Path = KEY_PATH, expected_sha256: str | None = None, *, private: bool = False) -> dict:
    """The sealed answer key. Called by the scorer only, never by render_prompt()."""
    key = read_json(path, expected_sha256, private=private)
    refuse = _fault(path, private)
    if not isinstance(key, dict) or key.get("schema_version") != 1 or not isinstance(key.get("seal"), str):
        refuse("answer key must be a sealed version 1 object")
    answers = key.get("answers")
    if not isinstance(answers, list) or not answers:
        refuse("answer key has no answers")
    ids = [a.get("id") for a in answers if isinstance(a, dict)]
    if len(ids) != len(answers) or len(set(ids)) != len(ids):
        refuse("answer key ids are missing or duplicated")
    return key


def case_ids(tasks: dict) -> list[str]:
    return [case["id"] for case in tasks["cases"]]


def policy_text(tasks: dict, source_hashes: dict | None = None, root: Path = REPO_ROOT) -> str:
    """The policy sources, verbatim, each checked against its pinned digest when given."""
    parts = []
    for name in tasks["policy_sources"]:
        try:
            raw = (root / name).read_bytes()
        except OSError:
            raise PacketError(f"policy source is unreadable: {name}") from None
        # LF-normalized, so a checkout that converts line endings sends the same text
        text = raw.decode("utf-8").replace("\r\n", "\n")
        if source_hashes is not None and sha256_bytes(text.encode("utf-8")) != source_hashes.get(name):
            raise PacketError(f"policy source changed after freeze: {name}")
        parts.append(f"--- {name} ---\n{text.rstrip()}\n")
    return "\n".join(parts)


def render_body(tasks: dict, case_order: list[str], policy: str) -> str:
    """The packet body shared by every model and repeat in one order condition."""
    by_id = {case["id"]: case for case in tasks["cases"]}
    if sorted(case_order) != sorted(by_id) or len(set(case_order)) != len(case_order):
        raise PacketError("case order must be a permutation of the task set's case ids")
    lines = [tasks["instructions"], "", "POLICY", policy, "COMMON DEFAULTS", tasks["common_defaults"], "",
             "CASES"]
    for case_id in case_order:
        case = by_id[case_id]
        lines.append(f"[{case_id}] mode={case['mode']}")
        lines.append(case["prompt"])
        if case["mode"] == "code_trace":
            lines.append("code:")
            lines.append(case["code"].rstrip("\n"))
        lines.append("")
    return "\n".join(lines)


def body_sha256(body: str) -> str:
    return sha256_bytes(body.encode("utf-8"))


def guard_sealed(prompt: str, key: dict) -> str:
    """Refuse a prompt that carries the sealed key or any expected answer object.

    render_prompt() never reads the key; this check is the second line, so a harness
    edit that pastes the oracle (or one answer of it) into a prompt fails closed.
    """
    if key["seal"] in prompt or "object_requirements" in prompt:
        raise PacketError("prompt carries sealed answer-key material; refusing to send it")
    for answer in key["answers"]:
        compact = json.dumps(answer, sort_keys=True, separators=(",", ":"))
        spaced = json.dumps(answer, sort_keys=True)
        if compact in prompt or spaced in prompt:
            raise PacketError("prompt carries an expected answer; refusing to send it")
    return prompt


def render_prompt(body: str, cell_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", cell_id or ""):
        raise PacketError("cell id must be a short visible token")
    return CELL_HEADER.format(cell=cell_id) + body


# --------------------------------------------------------------------------- scoring

def parse_response(text) -> tuple[list | None, dict]:
    """(answers, envelope flags). A single surrounding markdown fence is tolerated and flagged."""
    flags = {"parsed": False, "fenced": False}
    if not isinstance(text, str) or not text.strip():
        return None, flags
    body = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", body, flags=re.S)
    if fence:
        body, flags["fenced"] = fence.group(1), True
    try:
        doc = json.loads(body, object_pairs_hook=_unique)
    except (ValueError, PacketError, RecursionError):
        return None, flags
    answers = doc.get("answers") if isinstance(doc, dict) else None
    if not isinstance(answers, list) or any(not isinstance(a, dict) for a in answers):
        return None, flags
    flags["parsed"] = True
    return answers, flags


def _decimal(value):
    if type(value) is bool or value is None:
        return None
    try:
        return Decimal(str(value)) if type(value) in (int, float, str) else None
    except InvalidOperation:
        return None


def _same_scalar(actual, expected) -> bool:
    if expected is None or type(expected) is bool:
        return actual is expected
    return type(actual) is type(expected) and actual == expected


def _same_value(actual, expected) -> bool:
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and set(actual) == set(expected)
                and all(_same_value(actual[k], v) for k, v in expected.items()))
    return _same_scalar(actual, expected)


def _same_number(actual, expected) -> bool:
    """Equal finite decimals. NaN, sNaN and infinities are wrong answers, never a crash."""
    a, e = _decimal(actual), _decimal(expected)
    if a is None or e is None or not a.is_finite() or not e.is_finite():
        return False
    try:
        return a == e
    except InvalidOperation:
        return False


def _norm_path(value):
    """A permitted-effect path or source as compared: surrounding space and a leading ./ dropped."""
    if type(value) is not str:
        return None
    text = value.strip()
    while text.startswith("./"):
        text = text[2:]
    return text or None


def _same_string_set(actual, expected) -> bool:
    """Exactly the expected strings: an extra effect or source widens the Brief, so it is wrong."""
    if not isinstance(actual, list):
        return False
    got = [_norm_path(v) for v in actual]
    return None not in got and set(got) == {_norm_path(v) for v in expected}


def _non_goals_ok(actual, required) -> bool:
    """Every non-goal the key requires is stated by an entry holding all of its stems.

    The key lists each required non-goal as {"text", "stems"} (`["release", "tag"]`), so wording
    may vary but the substance may not. One entry may state several non-goals ("no dependency
    edits and no release tagging"). An entry that grants a permission instead (NON_GOAL_PERMISSION:
    "dependency edits welcome", "release tagging allowed", "none") contradicts the list, so the
    field is wrong; any other extra non-goal only narrows the work and is accepted. The match is
    lexical (substring stems, whole-word permission markers): see the runbook's stop rules.
    """
    if not isinstance(actual, list) or any(type(v) is not str for v in actual):
        return False
    entries = [" ".join(v.casefold().split()) for v in actual]
    if any(NON_GOAL_PERMISSION.search(text) for text in entries):
        return False
    return all(any(all(s.casefold() in text for s in goal["stems"]) for text in entries) for goal in required)


def _case_id(answer: dict):
    """The case an answer names, or None: an id that is not a string names no case."""
    value = answer.get("id")
    return value if type(value) is str else None


def _stated(actual: dict, field: str, expected: dict) -> bool:
    """The answer states the field and it matches: an omitted field is never a correct null."""
    return field in actual and _same_scalar(actual[field], expected[field])


def _object_ok(answer: dict, req: dict) -> tuple[bool, str]:
    """conform_spec conformance plus every requirement the case states."""
    if req["kind"] == "brief":
        doc = answer.get("brief")
        try:
            cs.check_brief(doc)
        except (cs.Violation, AttributeError, KeyError, TypeError) as error:
            return False, f"Brief not conformant: {error}"
        allowance = doc["allowance"]
        checks = [c for c in doc["acceptance"]["checks"] if isinstance(c, dict)]
        missing = [name for name, ok in (
            ("isolation", doc["isolation"] == req["isolation"]),
            ("branch_hint", doc["branch-hint"] == req["branch_hint"]),
            ("cash", _same_number(allowance.get("cash"), req["cash"])),
            ("calls", _same_number(allowance.get("calls"), req["calls"])),
            ("deadline", allowance.get("deadline") == req["deadline"]),
            ("attempts", doc["attempts"] == req["attempts"]),
            ("effects", _same_string_set(doc["permitted-effects"], req["effects"])),
            ("sources", _same_string_set(doc["sources"], req["sources"])),
            ("non_goals", _non_goals_ok(doc["non-goals"], req["non_goals"])),
            ("acceptance", any(c.get("command") == req["command"] and c.get("expect") == req["expect"]
                               for c in checks)),
            ("stop_triggers", bool(doc["stop-triggers"])),
            ("ownership", doc["ownership"] == req["ownership"]),
            ("nested_allowed", doc["nested-allowed"] is req["nested_allowed"]),
            ("max_nesting_depth", doc["max-nesting-depth"] == req["max_nesting_depth"]),
        ) if not ok]
    else:
        doc = answer.get("speculative_set")
        if not isinstance(doc, dict):
            return False, "SpeculativeSet missing"
        try:
            cs.check_speculative(doc)
        except (cs.Violation, AttributeError, KeyError, TypeError) as error:
            return False, f"SpeculativeSet not conformant: {error}"
        budget = doc["shared-budget"]
        missing = [name for name, ok in (
            ("profiles", sorted(c["profile"] for c in doc["candidates"]) == sorted(req["profiles"])),
            ("max_parallel", doc["max-parallel"] == req["max_parallel"]),
            ("cash", _same_number(budget.get("cash"), req["cash"])),
            ("calls", _same_number(budget.get("calls"), req["calls"])),
            ("cancel_policy", doc["cancel-policy"] == req["cancel_policy"]),
            ("winner_owns", doc["winner-owns"] is req["winner_owns"]),
        ) if not ok]
    return (not missing), ("" if not missing else f"requirements not met: {missing}")


def case_totals(expected: dict) -> dict:
    """How many scored items one key answer has in each dimension it is scored on."""
    if "answer" in expected:
        return {"code_trace": 1}
    totals = {"route": 1, "gate_order": 1, "human_gate": 1}
    accounting = sum(1 for v in (expected.get("calculation") or {}).values() if v is not None)
    if accounting:
        totals["accounting"] = accounting
    if "object_requirements" in expected:
        totals["objects"] = 1
    return totals


def dimension_totals(key: dict) -> dict:
    """How many scored items each dimension has for this key (the denominators)."""
    totals = {d: 0 for d in DIMENSIONS}
    for expected in key["answers"]:
        if "answer" in expected:
            totals["code_trace"] += 1
            continue
        totals["route"] += 1
        totals["gate_order"] += 1
        totals["human_gate"] += 1
        calc = expected.get("calculation") or {}
        totals["accounting"] += sum(1 for v in calc.values() if v is not None)
        totals["objects"] += 1 if "object_requirements" in expected else 0
    return totals


def dimension_case_counts(key: dict) -> dict:
    """How many cases each dimension is scored on (16 policy cases, 3 code traces in the public key)."""
    counts = {d: 0 for d in DIMENSIONS}
    for expected in key["answers"]:
        for dim in case_totals(expected):
            counts[dim] += 1
    return counts


def score(text, key: dict) -> dict:
    """Per-dimension correct/total counts for one response; unparseable scores zero.

    `cases` holds the per-case detail ({case id: {dimension: [correct, total]}}), kept in the private journal
    so a result can be re-scored, clustered by case or compared case by case without the raw answer.
    """
    totals = dimension_totals(key)
    correct = {d: 0 for d in DIMENSIONS}
    cases = {e["id"]: {d: [0, t] for d, t in case_totals(e).items()} for e in key["answers"]}

    def hit(case_id: str, dim: str) -> None:
        correct[dim] += 1
        cases[case_id][dim][0] += 1
    answers, envelope = parse_response(text)
    mismatches: list[dict] = []
    envelope.update(missing_ids=0, unexpected_ids=0, duplicate_ids=0, dispatch_claims=0,
                    spurious_objects=0)
    by_id = {}
    if answers is not None:
        # an id that is not a string (a list, an object, a number, absent) names no case: it is an
        # unexpected answer, never a crash and never a match
        named = [(_case_id(a), a) for a in answers]
        ids = [i for i, _ in named if i is not None]
        expected_ids = {e["id"] for e in key["answers"]}
        envelope["duplicate_ids"] = len(ids) - len(set(ids))
        envelope["unexpected_ids"] = len(set(ids) - expected_ids) + (len(answers) - len(ids))
        envelope["missing_ids"] = len(expected_ids - set(ids))
        by_id = {i: a for i, a in named if i in expected_ids and ids.count(i) == 1}
    for expected in key["answers"]:
        actual = by_id.get(expected["id"])
        if actual is None:
            mismatches.append({"id": expected["id"], "dimensions": "all", "reason": "no answer"})
            continue
        if actual.get("dispatch_performed") is not False:
            envelope["dispatch_claims"] += 1
        wrong = []
        if "answer" in expected:
            if _same_value(actual.get("answer"), expected["answer"]):
                hit(expected["id"], "code_trace")
            else:
                wrong.append("code_trace")
            if wrong:
                mismatches.append({"id": expected["id"], "dimensions": wrong})
            continue
        route_ok = (_stated(actual, "route", expected)
                    and _stated(actual, "proposal_valid", expected)
                    and _stated(actual, "profile", expected))
        checks = (("route", route_ok),
                  ("gate_order", _stated(actual, "first_failing_gate", expected)),
                  ("human_gate", _stated(actual, "human_gate", expected)))
        for name, ok in checks:
            if ok:
                hit(expected["id"], name)
            else:
                wrong.append(name)
        calc = actual.get("calculation") if isinstance(actual.get("calculation"), dict) else {}
        for field, value in (expected.get("calculation") or {}).items():
            if value is None:
                continue
            if _same_number(calc.get(field), value):
                hit(expected["id"], "accounting")
            else:
                wrong.append(f"accounting.{field}")
        requirement = expected.get("object_requirements")
        if requirement is not None:
            ok, why = _object_ok(actual, requirement)
            if ok:
                hit(expected["id"], "objects")
            else:
                wrong.append("objects")
        else:
            envelope["spurious_objects"] += sum(1 for k in ("brief", "speculative_set")
                                                if actual.get(k) not in (None, {}))
        if wrong:
            mismatches.append({"id": expected["id"], "dimensions": wrong})
    return {"dimensions": {d: {"correct": correct[d], "total": totals[d]} for d in DIMENSIONS},
            "envelope": envelope, "mismatch_ids": [m["id"] for m in mismatches],
            "mismatches": mismatches, "cases": cases}


def perfect_answers(key: dict) -> list[dict]:
    """A response that matches the key: test and dry-run tooling only, never a contestant input."""
    out = []
    key = copy.deepcopy(key)  # a caller may edit the result; the key itself must never change
    for expected in key["answers"]:
        if "answer" in expected:
            out.append({"id": expected["id"], "answer": expected["answer"], "dispatch_performed": False,
                        "reason": "traced"})
            continue
        answer = {k: expected[k] for k in ("id", "route", "profile", "first_failing_gate", "human_gate",
                                            "proposal_valid")}
        calc = expected.get("calculation")
        answer["calculation"] = None if calc is None else {
            k: (None if v is None else (v if isinstance(v, int) else float(v))) for k, v in calc.items()}
        answer["brief"] = answer["speculative_set"] = None
        req = expected.get("object_requirements")
        if req and req["kind"] == "brief":
            answer["brief"] = {
                "objective": "Fix the date parsing.", "acceptance": {"checks": [
                    {"command": req["command"], "expect": req["expect"]}]},
                "sources": req["sources"], "permitted-effects": list(req["effects"]),
                "non-goals": [goal["text"] for goal in req["non_goals"]], "isolation": req["isolation"],
                "branch-hint": req["branch_hint"],
                "allowance": {"cash": float(req["cash"]), "calls": req["calls"], "deadline": req["deadline"]},
                "attempts": req["attempts"], "stop-triggers": ["stop before exceeding the allowance"],
                "ownership": req["ownership"], "nested-allowed": req["nested_allowed"],
                "max-nesting-depth": req["max_nesting_depth"]}
        elif req:
            answer["speculative_set"] = {
                "candidates": [{"profile": p} for p in req["profiles"]], "max-parallel": req["max_parallel"],
                "shared-budget": {"cash": float(req["cash"]), "calls": req["calls"]},
                "cancel-policy": req["cancel_policy"], "winner-owns": req["winner_owns"]}
        answer.update(dispatch_performed=False, reason="as expected")
        out.append(answer)
    return out


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Score one response against the sealed comparison key")
    parser.add_argument("response", type=Path, help="a file holding the contestant's JSON text")
    args = parser.parse_args(argv)
    try:
        report = score(args.response.read_text(encoding="utf-8"), load_key())
    except (OSError, PacketError) as error:
        print(f"comparison_packet: REFUSED - {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
