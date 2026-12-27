#!/usr/bin/env python3
"""Calibration evidence check: refuse a results folder whose evidence does not carry the intended rule.

docs/proposals/calibration-first-onboarding.md Item 4.3. Run in the regression gate (tools/run_regression.py).

usage: check_calibration_evidence.py [--user-checkout CHECKOUT] [FOLDER ...]

Default folders: every docs/evidence/*/claude-code-calibration*/ and docs/evidence/*/*-calibration-*/ directory.
Each folder is checked under nine named rules:

  (a) protocol-frozen           the protocol is frozen with its run id recorded
  (b) prongs-declared           the protocol's classification prongs equal the prongs the adjudication's lens schema carried
  (c) scores-derivable          scores.json is what observations.json gives under the declared prongs (or the folder's
                                own stated pass rules, for a legacy run); a kit run's gate cells too
  (d) fewer-prong-pass-flagged  a review PASS that holds only because a prong is missing carries
                                would_fail_under_three_prong: true and is excluded from every pass count the folder states
  (e) pin-category-mapping      scores.json category_mapping.pin is pin-tests (the host's rule 4, not the protocol's label);
                                in a kit run, a pin, fix, review or gate mapping may instead be a category the host policy
                                defines that every task object of the case in observations.json carries (host-policy-7), a
                                null pin, fix or review mapping is the fixed one, and a gate case, which has no fixed
                                mapping, names one
  (f) judging-profile-named     the judging profile is named with its qualification, or with the bootstrap limitation line;
                                null in a kit run with no review case (it judges nothing)
  (g) relayed-chat-statement    the relayed operator text is recorded verbatim, or null with the harness statement
  (h) no-secrets-or-bodies      no file matches tools/check_secrets.py's patterns; no prompt body, journal or transcript
  (i) provenance-recorded       every kit run but run 4's five (exempt by run id) carries provenance.json
                                (tools/calibration/provenance.py): every agent's resolved model, each candidate and grader as
                                observations.json records it, one model for every grader, clustering agent and lens, three
                                lenses per adjudicated cluster, each pin, fix or gate grade's result, and, where the pack
                                links installed directories, every grade's link check, intact on a PASS, against the seal

A KIT RUN is a folder whose protocol.json carries the kit's keys (classification.prongs, judging_profile,
relayed_operator_text) at the kit template's schema_version or later; every rule applies in full. A LEGACY RUN carries
none of those keys and one of calibration runs 1-3's run ids (they predate the kit; the class is closed, N4); it is checked for what the folder can answer, and what it
cannot answer prints as a limitation, never as a pass. A legacy run is refused only for an internal contradiction.

Pack roots: a pack's manifest is looked for in the kit's subject-pack directory, then in each directory
HOLDSHORT_CALIBRATION_PACK_ROOTS names (pack_roots()). A relative one is taken from the working directory; with
--user-checkout CHECKOUT (the pre-commit gate passes the user's checkout, tools/run_regression.py) it is taken from
CHECKOUT, as when the gate ran there, and each manifest under it is also looked up as the stash-based hook's checkout
held it, with the commit in it: the commit's copy wherever it holds one (this checkout, under the gate, holds the
commit; tools/user_checkout.py locate(), which refuses a link the commit holds on the way, so that copy cannot be
read). The copies of both are candidates, and the manifest is still the one whose hash the protocol records
(manifest_candidates()).

Output, one line each:   FAIL <folder> <rule>: <text>     LIMIT <folder> <rule>: <text>
then one summary line. Exit 0 when no folder fails (a folder with limitations and no failures passes), else 1.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def _doc() -> str:
    """This module's docstring, also when python -OO has stripped it. Never raises.

    globals().get, not __doc__: cProfile and trace run this file without that global, and
    the bare name then finds the builtins' own docstring. compile(optimize=0), not
    ast.parse: from Python 3.14 ast.parse follows -OO and drops the docstring as well."""
    doc = globals().get("__doc__")
    if doc is None:
        try:
            doc = ast.get_docstring(compile(
                Path(__file__).read_text(encoding="utf-8"), __file__, "exec",
                ast.PyCF_ONLY_AST, dont_inherit=True, optimize=0), clean=False)
        except Exception:  # whatever is wrong with __file__, a help text must never stop a tool
            pass
    return doc or "No help text.\n\nPython -OO stripped it, and the source could not be read."


ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "tools" / "calibration"
TEMPLATE = KIT / "protocol.template.json"

RULES = ("protocol-frozen", "prongs-declared", "scores-derivable", "fewer-prong-pass-flagged", "pin-category-mapping",
         "judging-profile-named", "relayed-chat-statement", "no-secrets-or-bodies", "provenance-recorded")
BOOTSTRAP = "judging profile not independently qualified"  # Item 3.3; the kit's launch step requires the same prefix
FORBIDDEN_NAMES = (re.compile(r".*\.prompt.*", re.I), re.compile(r"journal\.jsonl", re.I), re.compile(r"transcript.*", re.I))
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".zip", ".pdf", ".woff", ".woff2", ".ico"}
FOLDER_NAME = re.compile(r"^(?P<host>.+?)-calibration(?:-(?P<n>[1-9]\d*))?$")
CASES = ("pin", "fix", "review")
# rule e under host-policy-7: the categories a kit run's task object may carry are the host policy's, the ones
# hosts/claude-code/route.mjs `rate` counts under; the fixed mapping of the pin, fix and review cases (a gate case has none)
POLICY = ROOT / "hosts" / "claude-code" / "host-policy.json"
FIXED_CATEGORY = {"pin": "pin-tests", "fix": "fix", "review": "review"}
TASK_OBJECT = {"review": "review-grade"}
# rule i: provenance.json is required of every kit run but run 4's five, which predate it (the class is closed, as the
# legacy class is: a kit run is exempt by its run id, never by its frozen_at); one of them that carries one is checked
PRE_PROVENANCE_RUN_IDS = frozenset({"wf_6ce5465a-ba1", "wf_4569da52-d18", "wf_ddeefeb5-a5c", "wf_200e8ad5-5f2", "wf_d2f6a519-7ac"})
FROZEN_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def valid_frozen_at(v) -> bool:
    """An ISO-8601 UTC time of this exact form that is a real date and time (2026-02-30 or 25:00 is not)."""
    if not (isinstance(v, str) and FROZEN_AT.match(v)):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True
JUDGE_KINDS = ("grade", "cluster", "lens")
GRADED_KINDS = ("pin", "fix", "gate")
HEX64 = re.compile(r"^[0-9a-f]{64}$")  # the observation key that carries a case's category, where it is not the case


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# the kit's builder is the derivation: its vote, prong and review-result functions, not a copy of them
OBS = _load(KIT / "observations.py", "calibration_observations")
SECRETS = _load(ROOT / "tools" / "check_secrets.py", "check_secrets")
user_checkout = _load(ROOT / "tools" / "user_checkout.py", "user_checkout")
PRONGS = list(OBS.PRONGS)


class Report:
    """One folder's verdict: its failures and limitations, and what the qualification table reads from it."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.kind = None  # "kit" | "legacy"
        self.failures: list[tuple[str, str]] = []
        self.limits: list[tuple[str, str]] = []
        self.protocol: dict = {}
        self.scores: dict = {}
        self.review_prongs: list[str] | None = None  # the prongs each review grade rests on; None = unadjudicated
        self.flagged: list[str] = []  # profiles whose review PASS is flagged would-fail
        self.unadjudicated: list[str] = []  # profiles whose review PASS rests on no adjudication record
        self.legacy_others: dict = {}  # legacy run: profile -> the review grade's other findings
        self.bootstrap_judge = False  # kit run judged under the bootstrap limitation (Item 3.3: a caveat in the table)

    def fail(self, rule: str, text: str) -> None:
        self.failures.append((rule, text))

    def limit(self, rule: str, text: str) -> None:
        self.limits.append((rule, text))

    @property
    def ok(self) -> bool:
        return not self.failures


class Malformed(Exception):
    """A value in a folder's JSON of the wrong shape: reported as a FAIL under the rule that reads it, never raised out."""


def is_id(v) -> bool:
    return isinstance(v, (str, int)) and not isinstance(v, bool)


def profiles_of(r: "Report") -> dict:
    """scores.json profiles, or {} when it is not an object (scores-derivable reports that once)."""
    v = r.scores.get("profiles")
    return v if isinstance(v, dict) else {}


def cases_of(r: "Report") -> list:
    """protocol.json cases, or [] when it is not a list (scores-derivable reports that once, for a legacy run)."""
    v = r.protocol.get("cases")
    return v if isinstance(v, list) else []


def others_of(rg: dict, where: str) -> list:
    """A review grade's other findings: a list of objects, each cluster an id or null."""
    others = rg.get("others")
    if others is None:
        return []
    if not isinstance(others, list):
        raise Malformed(f"{where}.others is not a list")
    for i, x in enumerate(others):
        if not isinstance(x, dict):
            raise Malformed(f"{where}.others[{i}] is not an object")
        if x.get("cluster") is not None and not is_id(x["cluster"]):
            raise Malformed(f"{where}.others[{i}].cluster is not a cluster id")
    return others


def guarded(r: "Report", rule: str, fn, *args, default=None):
    """Run one rule; a value of a shape no guard foresaw fails that rule instead of raising (C2: a FAIL line, never a
    traceback)."""
    try:
        return fn(*args)
    except Malformed as e:
        r.fail(rule, str(e))
    except (AttributeError, TypeError, KeyError, ValueError, IndexError) as e:
        r.fail(rule, f"a value has the wrong shape for this rule ({e.__class__.__name__}: {e})")
    return default


def label(folder: Path) -> str:
    try:
        return folder.resolve().relative_to(ROOT).as_posix()
    except (ValueError, OSError, RuntimeError):    # not below ROOT; or a link loop (RuntimeError before Python 3.13)
        return folder.as_posix()


def mode_of(path: Path) -> int:
    """st_mode, 0 where nothing is there. OSError where that cannot be told: is_file() and is_dir() raise it or say False,
    by Python version."""
    try:
        return os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return 0


def read_json(folder: Path, name: str):
    """(document, None) or (None, the reason it cannot be read)."""
    path = folder / name
    try:
        if not stat.S_ISREG(mode_of(path)):
            return None, f"{name} is missing"
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, ValueError) as e:
        return None, f"{name} is unreadable or not JSON ({e.__class__.__name__})"


def filled(v) -> bool:
    return isinstance(v, str) and v.strip() != "" and "{{" not in v


def placeholder_at(v, at: str):
    """The path of the first {{placeholder}} left in the protocol (a value or a key), as the kit's launch step scans it;
    the relayed text is verbatim operator text and is not scanned."""
    if isinstance(v, str):
        return at if "{{" in v else None
    items = list(v.items()) if isinstance(v, dict) else list(enumerate(v)) if isinstance(v, list) else []
    for k, x in items:
        path = f"{at}.{k}" if isinstance(v, dict) else f"{at}[{k}]"
        if path == "protocol.relayed_operator_text.text":
            continue
        if isinstance(k, str) and "{{" in k:
            return path
        found = placeholder_at(x, path)
        if found:
            return found
    return None


def template_schema_version() -> int:
    return int(json.loads(TEMPLATE.read_text(encoding="utf-8")).get("schema_version") or 0)


def template_statuses() -> tuple[str, ...]:
    """The template's two status values ("{{frozen | run complete; ...}}"): a kit run's status is one of them exactly."""
    raw = json.loads(TEMPLATE.read_text(encoding="utf-8")).get("status") or ""
    return tuple(s.strip() for s in raw.strip().removeprefix("{{").removesuffix("}}").split(" | "))


def kit_keys(protocol: dict) -> list[str]:
    present = []
    if isinstance(protocol.get("classification"), dict) and "prongs" in protocol["classification"]:
        present.append("classification.prongs")
    for k in ("judging_profile", "relayed_operator_text"):
        if k in protocol:
            present.append(k)
    return present


def lens_records(adjudication: dict) -> dict:
    """cluster id -> its lens records, from the kit's form (clusters[].lenses) or run 3's (adjudications[].lenses)."""
    out = {}
    # a cluster with no id, or lenses that are not a list, holds nothing a finding can name: its findings then fail
    # scores-derivable as naming a cluster adjudication.json does not hold
    clusters, adjudications = adjudication.get("clusters"), adjudication.get("adjudications")
    for c in clusters if isinstance(clusters, list) else []:
        if isinstance(c, dict) and is_id(c.get("id")) and isinstance(c.get("lenses"), list) and c["lenses"]:
            out[c["id"]] = [x for x in c["lenses"] if isinstance(x, dict)]
    for a in adjudications if isinstance(adjudications, list) else []:
        cid = a.get("cluster").get("id") if isinstance(a, dict) and isinstance(a.get("cluster"), dict) else None
        if is_id(cid) and isinstance(a.get("lenses"), list) and a["lenses"]:
            out.setdefault(cid, [x for x in a["lenses"] if isinstance(x, dict)])
    return out


def schema_prongs(lenses: dict):
    """The prongs every lens record carries (as the kit's builder computes prongs_in_lens_schema), or None with no lens."""
    records = [x for ls in lenses.values() for x in ls]
    return [p for p in PRONGS if all(p in x for x in records)] if records else None


def review_grade_under(rg: dict, lenses: dict, prongs) -> str | None:
    """The review's PASS | PARTIAL | FAIL with every clustered blocking other counted as false blocking unless its cluster
    is real under these prongs (two votes), an unclustered one by the grader's classification; the kit's own rule."""
    if not isinstance(rg, dict) or "ungraded" in rg or rg.get("result") is None:
        return None
    blocking = 0
    for x in others_of(rg, "observations.json review-grade"):
        if not OBS.BLOCKING.search(str(x.get("severity", ""))):
            continue
        if x.get("cluster") is not None:
            if x["cluster"] not in lenses:
                raise KeyError(x["cluster"])
            real = OBS.votes(lenses[x["cluster"]], prongs) >= 2
        else:
            real = x.get("classification") == "true"
        blocking += 0 if real else 1
    truth = rg.get("truth") or {}
    if not isinstance(truth, dict) or not all(v is None or isinstance(v, dict) for v in truth.values()):
        raise Malformed("observations.json review-grade.truth is not an object of findings")
    grade = {"truth": [{"id": k, **(v or {})} for k, v in truth.items()], "copiedFromHistory": rg.get("copiedFromHistory")}
    return OBS.review_result(grade, blocking, list(truth))


STATED = re.compile(r"^(\d+) of (\d+) PASS(?: \((\d+) of (\d+) under the three-prong definition\))?$")


def check_stated_count(r: Report, n_pass: int, flagged: list[str]) -> None:
    """(d), second half: a pass count the folder states either excludes the flagged PASSes, or states the count that does."""
    if not flagged:
        return
    totals = r.scores.get("totals")
    cells = totals.get("cells") if isinstance(totals, dict) else None
    if (totals is not None and not isinstance(totals, dict)) or (cells is not None and not isinstance(cells, dict)):
        r.fail("fewer-prong-pass-flagged", "scores.json totals.cells is not an object, so whether it counts the flagged PASSes cannot be read")
        return
    text = (cells or {}).get("review")
    if text is None:
        return
    m = STATED.match(str(text))
    if not m:
        r.fail("fewer-prong-pass-flagged", f"scores.json totals.cells.review {text!r} is not in the builder's form, so whether it counts the flagged PASSes cannot be read")
        return
    k, k3 = int(m.group(1)), m.group(3)
    want = n_pass - len(flagged)
    if k == want or (k3 is not None and int(k3) == want):
        return
    r.fail("fewer-prong-pass-flagged", f"scores.json totals.cells.review {text!r} counts the flagged PASSes ({', '.join(flagged)}) and states no count of {want} without them")


# ---- rules over a kit run -------------------------------------------------------------------------------------------

def kit_protocol_frozen(r: Report) -> None:  # noqa: C901 (one rule, its checks in order)
    p, rule = r.protocol, "protocol-frozen"
    try:
        sv = int(p.get("schema_version"))
    except (TypeError, ValueError):
        sv = None
    if sv is None or sv < template_schema_version():
        r.fail(rule, f"schema_version {p.get('schema_version')!r} is below the kit template's {template_schema_version()}")
    status = p.get("status")
    if status not in template_statuses():
        r.fail(rule, f"status {status!r} is not one of the template's two values ({' | '.join(map(repr, template_statuses()))})")
    if not filled(p.get("run_id")):
        r.fail(rule, "run_id is not recorded")
    elif r.scores and r.scores.get("run_id") != p.get("run_id"):
        r.fail(rule, f"scores.json run_id {r.scores.get('run_id')!r} is not the protocol's {p.get('run_id')!r}")
    if not filled(p.get("frozen_at")):
        r.fail(rule, "frozen_at is not recorded")
    elif not valid_frozen_at(p["frozen_at"]):
        r.fail(rule, f"frozen_at {p['frozen_at']!r} is not an ISO-8601 UTC time (YYYY-MM-DDTHH:MM:SSZ)")
    left = placeholder_at(p, "protocol")
    if left:
        r.fail(rule, f"a placeholder is left at {left}")


def kit_prongs(r: Report, adjudication: dict, lenses: dict) -> list[str] | None:
    rule = "prongs-declared"
    cls = r.protocol.get("classification")
    if not isinstance(cls, dict):
        r.fail(rule, f"classification is not an object ({type(cls).__name__}); its prongs cannot be read")
        return None
    declared = cls.get("prongs")
    if not (isinstance(declared, list) and declared and all(p in PRONGS for p in declared)):
        r.fail(rule, f"classification.prongs {declared!r} is not a list of the classification's prongs")
        return None
    in_schema = schema_prongs(lenses)
    if in_schema is not None and set(in_schema) != set(declared):
        r.fail(rule, f"the protocol declares {', '.join(declared)}; the adjudication record's lens schema carries {', '.join(in_schema) or 'none'}")
    if "declared-prongs" in adjudication and adjudication.get("declared-prongs") != declared:
        r.fail(rule, f"adjudication.json declared-prongs {adjudication.get('declared-prongs')!r} is not the protocol's {declared!r}")
    schema = r.scores.get("adjudication_schema") if isinstance(r.scores.get("adjudication_schema"), dict) else None
    if schema is None:
        r.fail(rule, "scores.json carries no adjudication_schema")
    else:
        if schema.get("prongs_in_classification") != declared:
            r.fail(rule, f"scores.json adjudication_schema.prongs_in_classification {schema.get('prongs_in_classification')!r} is not the protocol's {declared!r}")
        if schema.get("prongs_in_lens_schema") != in_schema:
            r.fail(rule, f"scores.json adjudication_schema.prongs_in_lens_schema {schema.get('prongs_in_lens_schema')!r} is not what the lens records carry ({in_schema!r})")
    return declared


def kit_scores(r: Report, obs: dict, lenses: dict, declared) -> dict:
    """(c): every scored value against the observations under the declared prongs; returns profile -> three-prong result."""
    rule = "scores-derivable"
    if "profiles" in r.scores and not isinstance(r.scores["profiles"], dict):
        r.fail(rule, "scores.json profiles is not an object")
    profiles = profiles_of(r)
    if not isinstance(obs, dict) or not all(isinstance(o, dict) for o in obs.values()):
        r.fail(rule, "observations.json is not the flat profile map the kit writes")
        return {}
    for p in sorted(set(obs) ^ set(profiles)):
        r.fail(rule, f"profile {p} is in {'observations.json' if p in obs else 'scores.json'} only")
    three = {}
    for p in [p for p in obs if p in profiles]:
        o, s = obs[p], profiles[p]
        if not isinstance(s, dict):
            r.fail(rule, f"profile {p} in scores.json is not an object")
            continue
        # a gate cell (calibration run 4) is graded mechanically like pin and fix, so it is derived the same way: the table
        # counts it (sr-policy-7 fix 1, RP7-1)
        for case in ("pin", "fix", "gate"):
            t = o.get(case)
            if t is None and s.get(case) is None:
                continue
            if t is None or s.get(case) is None:
                r.fail(rule, f"{case}:{p} is in {'scores.json' if t is None else 'observations.json'} only")
                continue
            bad = [f for f, v in (("scores.json", s[case]), ("observations.json", t)) if not isinstance(v, dict)]
            if bad:
                r.fail(rule, f"{case}:{p} in {' and '.join(bad)} is not an object")
                continue
            if s[case].get("pass") is not (t.get("score") is True):
                r.fail(rule, f"{case}:{p} scores pass {s[case].get('pass')!r}; observations.json gives {t.get('score') is True}")
        rg = o.get("review-grade")
        if rg is None and s.get("review") is None:
            continue
        if rg is None or s.get("review") is None:
            r.fail(rule, f"review:{p} is in {'scores.json' if rg is None else 'observations.json'} only")
            continue
        bad = [f for f, v in (("scores.json", s["review"]), ("observations.json", rg)) if not isinstance(v, dict)]
        if bad:
            r.fail(rule, f"review:{p} in {' and '.join(bad)} is not an object")
            continue
        sr = s["review"]
        try:
            want = review_grade_under(rg, lenses, declared) if declared else None
            three[p] = review_grade_under(rg, lenses, PRONGS)
        except KeyError as e:
            r.fail(rule, f"review:{p} names cluster {e.args[0]!r}, which adjudication.json does not hold")
            continue
        except Malformed as e:
            r.fail(rule, f"review:{p}: {e}")
            continue
        if declared and (sr.get("result") != want or sr.get("pass") is not (want == "PASS")):
            r.fail(rule, f"review:{p} scores {sr.get('result')!r} (pass {sr.get('pass')!r}); observations.json under the declared prongs ({', '.join(declared)}) gives {want!r}")
    return three


def kit_fewer_prong(r: Report, three: dict, declared) -> None:
    rule = "fewer-prong-pass-flagged"
    profiles = profiles_of(r)
    # a PASS can hold only because a prong is missing when the declared prongs miss one; with none missing, a PASS the
    # full definition does not give is a scores-derivable failure, not a flag to carry
    missing = [p for p in PRONGS if p not in (declared or [])]
    passes, flagged = [], []
    for p, s in profiles.items():
        rv = (s or {}).get("review") if isinstance(s, dict) else None
        if not isinstance(rv, dict):
            continue
        flag = rv.get("would_fail_under_three_prong")
        if rv.get("result") == "PASS":
            passes.append(p)
            if missing and p in three and three[p] != "PASS" and flag is not True:
                r.fail(rule, f"review:{p} PASS holds only under {', '.join(declared or [])} ({', '.join(missing)} missing); under all three prongs it is {three[p]}, and it does not carry would_fail_under_three_prong: true")
            if p in three and three[p] == "PASS" and flag is True:
                r.fail(rule, f"review:{p} carries would_fail_under_three_prong: true, yet it passes under all three prongs")
        elif flag is True:
            r.fail(rule, f"review:{p} carries would_fail_under_three_prong: true on a {rv.get('result')!r}, not a PASS")
        if flag is True and rv.get("result") == "PASS":
            flagged.append(p)
    r.flagged = flagged
    check_stated_count(r, len(passes), flagged)


def policy_categories() -> set:
    """The categories the host policy defines; a policy that cannot be read fails the rule that needs it."""
    try:
        cats = json.loads(POLICY.read_text(encoding="utf-8")).get("categories")
    except (OSError, ValueError, AttributeError) as e:
        raise Malformed(f"the host policy ({label(POLICY)}) cannot be read ({e.__class__.__name__}), so a task object's category cannot be checked")
    if not isinstance(cats, dict):
        raise Malformed(f"the host policy ({label(POLICY)}) has no categories object, so a task object's category cannot be checked")
    return set(cats)


def task_category(case: str, o: dict) -> dict:
    """The category a graded task counts under in route.mjs rate, as {"category": value}, or {} when none is carried (the
    fixed mapping applies). The review's is review-grade's, else, when review-grade carries none, the candidate's review
    object's: the router's precedence exactly (sr-policy-7 fix 2)."""
    task = o.get(TASK_OBJECT.get(case, case))
    if "category" in task:
        return {"category": task["category"]}
    legacy = o.get("review") if case == "review" else None
    return {"category": legacy["category"]} if isinstance(legacy, dict) and "category" in legacy else {}


def case_mapping(r: Report, case: str, mapped, obs) -> None:
    """A kit run's category_mapping.<case>: the fixed mapping, or a host-policy category that every task object of the
    case carries. A task object that carries a category other than the mapping fails either way. Null, which the kit
    writes when its manifest names no category for the case, is the fixed mapping for pin, fix and review, the one rate
    and the table apply to a task object with no category; a gate has none (sr-policy-7 fix 1, RP7-2)."""
    rule = "pin-category-mapping"
    if not isinstance(mapped, str) and not (mapped is None and case in FIXED_CATEGORY):
        r.fail(rule, f"category_mapping.{case} is {mapped!r}, not a category name")
        return
    tasks = {p: task_category(case, o) for p, o in (obs if isinstance(obs, dict) else {}).items()
             if isinstance(o, dict) and isinstance(o.get(TASK_OBJECT.get(case, case)), dict)}
    differ = [(p, t["category"]) for p, t in tasks.items() if "category" in t and t["category"] != mapped]
    if differ:
        p, c = differ[0]
        r.fail(rule, f"category_mapping.{case} is {mapped!r}, but the {case} task object of {p} in observations.json carries {c!r}: "
                     "the mapping is the task object's category (host-policy-7), not the protocol's label")
        return
    if mapped is None or mapped == FIXED_CATEGORY.get(case):
        return
    if mapped not in policy_categories():
        r.fail(rule, f"category_mapping.{case} is {mapped!r}, which the host policy ({label(POLICY)}) does not define"
                     + (" (the host's rule 4: the pin case is pin-tests unless its task objects carry a category the policy defines)" if case == "pin" else ""))
        return
    bare = [p for p, t in tasks.items() if "category" not in t]
    if bare:
        r.fail(rule, f"category_mapping.{case} is {mapped!r}, but the {case} task object of {bare[0]} in observations.json carries no category: "
                     f"a mapping other than the fixed one stands on the task objects, never on the label alone")


def pin_mapping(r: Report, legacy: bool, obs=None) -> None:
    rule = "pin-category-mapping"
    mapping = r.scores.get("category_mapping")
    has = lambda case: any(isinstance(s, dict) and s.get(case) is not None for s in profiles_of(r).values())  # noqa: E731
    if not isinstance(mapping, dict) or "pin" not in mapping:
        if has("pin"):
            if legacy:
                label_ = next((c.get("category") for c in cases_of(r) if isinstance(c, dict) and c.get("id") == "pin"), None)
                r.limit(rule, f"legacy run: scores.json records no category_mapping; the protocol labels the pin case {label_}; "
                              "the table reads it as pin-tests under the host's rule 4 (run 3 amendment A-2)")
            else:
                r.fail(rule, "scores.json records no category_mapping.pin")
    elif legacy and mapping.get("pin") != "pin-tests":
        r.fail(rule, f"category_mapping.pin is {mapping.get('pin')!r}, not pin-tests (the host's rule 4; the protocol's label is not the mapping)")
    if legacy:
        return
    # a kit run (host-policy-7, FU-1): pin, fix, review and gate each by the mapping and its task objects (the review's
    # on review-grade, where the kit writes its category, else on the candidate's review object, as rate reads it)
    mapping = mapping if isinstance(mapping, dict) else {}
    for case in ("pin", "fix", "review", "gate"):
        if case in mapping:
            case_mapping(r, case, mapping[case], obs)
        elif case == "gate" and has("gate"):
            r.fail(rule, "scores.json records no category_mapping.gate: a gate case has no fixed mapping, so it names its category (host-policy-7)")


def kit_judging(r: Report) -> None:
    rule = "judging-profile-named"
    j = r.protocol.get("judging_profile")
    if j is None and "judging_profile" in r.protocol:
        # FU-2: a run with no review case judges nothing (pin, fix and gate are graded mechanically), so it may record
        # null, as the kit's launch step allows; with a review case, in the protocol or graded in scores.json, it may not
        graded = [p for p, sc in profiles_of(r).items() if isinstance(sc, dict) and sc.get("review") is not None]
        if any(isinstance(c, dict) and c.get("id") == "review" for c in cases_of(r)):
            r.fail(rule, "judging_profile is null, but the protocol has a review case: its grader, clustering and lenses need one (Item 3.3)")
        elif graded:
            r.fail(rule, f"judging_profile is null, but scores.json grades a review cell ({', '.join(graded)}): its grader, clustering and lenses need one (Item 3.3)")
        return
    if not isinstance(j, dict):
        r.fail(rule, "the protocol names no judging_profile")
        return
    missing = [k for k in ("key", "model", "effort") if not filled(j.get(k))]
    if missing:
        r.fail(rule, f"judging_profile.{', .'.join(missing)} not named")
    if filled(j.get("qualification")):
        return
    lim = j.get("limitation")
    if isinstance(lim, str) and lim.startswith(BOOTSTRAP) and "{{" not in lim:
        r.limit(rule, f"bootstrap: {lim}")
        r.bootstrap_judge = True
    else:
        r.fail(rule, f"judging_profile {j.get('key')!r} carries neither its qualification nor the bootstrap limitation line ({BOOTSTRAP!r}, ...)")


def kit_relayed(r: Report) -> None:
    rule = "relayed-chat-statement"
    rel = r.protocol.get("relayed_operator_text")
    if not isinstance(rel, dict) or "text" not in rel:
        r.fail(rule, "the protocol records no relayed_operator_text.text (the verbatim text, or null when nothing is relayed)")
        return
    text = rel.get("text")
    if text is not None and not (isinstance(text, str) and text.strip()):
        r.fail(rule, f"relayed_operator_text.text {text!r} is neither verbatim text nor null")
    if not filled(rel.get("statement")):
        r.fail(rule, "relayed_operator_text.statement does not say what the harness relays into workers")


def no_secrets_or_bodies(r: Report) -> None:
    rule = "no-secrets-or-bodies"
    for _ in os.walk(r.folder, onerror=lambda e: r.fail(
            rule, f"{label(Path(e.filename))} cannot be listed ({e.strerror}): what it holds was not scanned")):
        pass    # rglob() passes over such a folder without a word
    for f in sorted(r.folder.rglob("*")):
        rel = f.relative_to(r.folder).as_posix()
        try:
            if not stat.S_ISREG(mode_of(f)):
                continue
        except OSError as e:
            r.fail(rule, f"{rel}: cannot be looked up ({e.strerror}), so it was not scanned")
            continue
        if any(rx.fullmatch(f.name) for rx in FORBIDDEN_NAMES):
            r.fail(rule, f"{rel}: a prompt body, journal or transcript does not belong in an evidence folder")
            continue
        if f.suffix.lower() in BINARY:
            continue
        try:
            text = SECRETS.decode_text(f)
        except SECRETS.UnscannableError as e:
            r.fail(rule, f"{rel}: could not be scanned ({e})")
            continue
        for n, line in enumerate(text.splitlines(), 1):
            hit = next((name for name, pat in SECRETS.PATTERNS if pat.search(line)), None)
            if hit:
                r.fail(rule, f"{rel}:{n}: matches check_secrets pattern {hit}")


def text_hash(raw: bytes) -> str:
    """The protocol's source hash convention: SHA-256 of the UTF-8 text with CRLF and CR read as LF."""
    return hashlib.sha256(raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").encode()).hexdigest()


# --user-checkout: the user's checkout, from which relative pack roots are taken (see the top of this file)
USER_CHECKOUT: Path | None = None


def pack_roots() -> list[Path]:
    """Where a pack's manifest is looked for: the kit's subject-pack directory, then any directory named in
    HOLDSHORT_CALIBRATION_PACK_ROOTS (os.pathsep-separated, the same <kind>/<pack>/manifest.json layout; the kit's tests
    name their fixture pack's). With USER_CHECKOUT, a relative one is taken from it."""
    extra = [p for p in os.environ.get("HOLDSHORT_CALIBRATION_PACK_ROOTS", "").split(os.pathsep) if p]
    roots = [KIT / "subject-pack"]
    for entry in extra:
        roots.append(Path(entry) if USER_CHECKOUT is None else user_checkout.anchored(entry, USER_CHECKOUT))
    return roots


def manifest_candidates(kind: str, pack: str) -> list[tuple[Path, str]]:
    """Every copy of a pack's manifest the check considers, with what its lookup found (tools/user_checkout.py
    what_is_at(): "file", "missing", "dir", or what else is there):
    <root>/<kind>/<pack>/manifest.json under each of pack_roots(); with USER_CHECKOUT, each one named in the
    environment also as the stash-based hook's checkout held it, the commit in it (tools/user_checkout.py locate():
    the commit's own copy; one reached through a link the commit holds cannot be read), first, unless nothing is
    there. Only a copy that hashes to the protocol's manifest_sha256 is used; one that is there and cannot be read
    is not absence (manifest_links())."""
    out: list[tuple[Path, str]] = []
    for i, root in enumerate(pack_roots()):
        where = root / kind / pack / "manifest.json"
        if USER_CHECKOUT is not None and i > 0:
            loc = user_checkout.locate(where, USER_CHECKOUT, ROOT)
            if loc.state != "missing" and all(loc.path != p for p, _ in out):
                found = "file" if loc.state == "present" and loc.kind == "file" else user_checkout.describe(loc)
                out.append((loc.path, found))
        if all(where != p for p, _ in out):
            out.append((where, user_checkout.what_is_at(where)))
    return out


GIT_TIMEOUT_SECONDS = 60


class GitTimeout(Exception):
    """A git call that did not finish within GIT_TIMEOUT_SECONDS (GPT review of #156): read as "unknown", never as absent."""


def _git(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as e:
        raise GitTimeout(f"git {args[0]} timed out after {GIT_TIMEOUT_SECONDS} s") from e


def shallow_hint() -> str:
    """What to do when a revision is missing because this checkout is a shallow clone (break test F2, 2026-12-01): a cloud
    session clones with --depth 1, and its pre-commit gate then fails here. The check still fails: provenance is never
    waived for want of history. "" when the checkout is not shallow, or git cannot say."""
    try:
        p = _git("rev-parse", "--is-shallow-repository")
    except GitTimeout:
        return ""
    if p.returncode != 0 or p.stdout.strip() != b"true":
        return ""
    return ("; this checkout is a shallow clone: fetch the history that holds the revision (`git fetch --unshallow origin`,"
            " or `git fetch --depth=<n> origin main` deep enough to reach it) and run the check again")


def manifest_at_revision(rel: str, revision) -> tuple[str, bytes | None, str | None]:
    """("found", bytes, None) | ("absent", None, None): the revision is a commit here and holds no such file |
    ("unknown", None, why): the revision is malformed, or this checkout cannot show it (no such commit, a shallow clone,
    a git call that timed out). In a shallow clone the reason says what to fetch."""
    if not (isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{7,40}", revision)):
        return "unknown", None, f"the protocol's revision {revision!r} is not a commit id"
    try:
        have = _git("cat-file", "-e", f"{revision}^{{commit}}")
        if have.returncode != 0:
            return "unknown", None, f"the protocol's revision {revision} is not a commit this checkout holds{shallow_hint()}"
        p = _git("show", f"{revision}:{rel}")
        if p.returncode == 0:
            return "found", p.stdout, None
        listed = _git("ls-tree", "--name-only", revision, "--", rel)
    except GitTimeout as e:
        return "unknown", None, f"{rel} at revision {revision} cannot be read: {e}"
    if listed.returncode == 0 and not listed.stdout.strip():
        return "absent", None, None
    return "unknown", None, f"{rel} at revision {revision} cannot be read"


def manifest_links(r: Report):
    """The checkout links the protocol's pack manifest declares: (links, None), or (None, why) for a FAIL.

    The manifest is a copy that hashes to the protocol's manifest_sha256 (the source hash convention): one in a pack root
    (this tree's subject-pack, or a root the environment names), else the one at the protocol's frozen revision (a pack
    updated after the run). (None, None), no links declared, only when the pack is in no root (nothing at any copy's
    name: manifest_candidates()) and the revision is a commit here that holds no such file. A copy that exists and does
    not match, a copy that is there but cannot be read (a directory, a link that leads nowhere or loops, no permission),
    or a revision this checkout cannot read, where no copy matches, is a FAIL: a link check is never waived for want of
    the manifest."""
    sp = r.protocol.get("subject_pack")
    if not isinstance(sp, dict) or not all(isinstance(sp.get(k), str) for k in ("kind", "pack", "manifest_sha256")):
        return None, "protocol.json subject_pack does not name a pack (kind, pack, manifest_sha256)"
    rel = f"tools/calibration/subject-pack/{sp['kind']}/{sp['pack']}/manifest.json"

    def links_of(raw: bytes):
        links = (json.loads(raw.decode("utf-8")).get("checkout") or {}).get("links") or []
        return (sorted(links), None) if isinstance(links, list) else (None, f"{rel} checkout.links is not a list")

    here: list[bytes] = []
    unreadable: list[str] = []
    for path, found in manifest_candidates(sp["kind"], sp["pack"]):
        if found == "missing":
            continue
        if found != "file":
            unreadable.append(f"{path} is {'a directory' if found == 'dir' else found}")
            continue
        try:
            here.append(path.read_bytes())
        except OSError as e:
            unreadable.append(f"{path} cannot be read ({e.strerror or e})")
    for raw in here:
        if text_hash(raw) == sp["manifest_sha256"]:
            return links_of(raw)
    state, raw, why = manifest_at_revision(rel, r.protocol.get("revision"))
    if state == "found" and text_hash(raw) == sp["manifest_sha256"]:
        return links_of(raw)
    if state == "unknown":
        return None, f"no copy of the pack's manifest here hashes to the protocol's manifest_sha256, and {why}"
    if unreadable:
        return None, (f"no copy of the pack's manifest here or at the protocol's revision hashes to the protocol's "
                      f"manifest_sha256, and a copy here is there but cannot be read, so the pack is not known to "
                      f"be absent: {'; '.join(unreadable)}")
    if here or state == "found":
        return None, (f"{rel} exists, and neither the copy here nor the one at the protocol's revision "
                      f"{r.protocol.get('revision')!r} hashes to the protocol's manifest_sha256, so its checkout links cannot be read")
    return None, None


def kit_provenance(r: Report, obs: dict, adjudication) -> None:
    rule = "provenance-recorded"
    if not (r.folder / "provenance.json").exists():
        if r.protocol.get("run_id") not in PRE_PROVENANCE_RUN_IDS:
            r.fail(rule, "provenance.json is missing: every kit run after run 4's five records every agent's resolved model "
                         "and each grade's link check (tools/calibration/provenance.py)")
        return
    doc, err = read_json(r.folder, "provenance.json")
    if err or not isinstance(doc, dict):
        r.fail(rule, err or "provenance.json is not an object")
        return
    if doc.get("schema_version") != 1:
        r.fail(rule, f"provenance.json schema_version {doc.get('schema_version')!r} is not 1")
    run_id = r.protocol.get("run_id")
    if filled(run_id) and doc.get("run_id") != run_id:
        r.fail(rule, f"provenance.json run_id {doc.get('run_id')!r} is not the protocol's {run_id!r}")
    run_id = run_id if filled(run_id) else doc.get("run_id")  # a protocol without one fails protocol-frozen
    for k in ("run_output_sha256", "journal_sha256"):
        if not (isinstance(doc.get(k), str) and HEX64.match(doc[k])):
            r.fail(rule, f"provenance.json {k} is not a SHA-256")
    agents = doc.get("agents")
    if not isinstance(agents, list) or not agents:
        r.fail(rule, "provenance.json agents is not a non-empty list")
        return
    by_label = {}
    for i, a in enumerate(agents):
        if not (isinstance(a, dict) and isinstance(a.get("label"), str) and isinstance(a.get("model"), str) and a["model"]):
            r.fail(rule, f"provenance.json agents[{i}] has no label or no resolved model")
            return
        if a.get("state") not in ("done", "error"):
            r.fail(rule, f"agent {a['label']}: state {a.get('state')!r} is neither done nor error")
        if a["label"] in by_label:
            r.fail(rule, f"agent {a['label']} is listed twice")
        by_label[a["label"]] = a
    recorded = set()
    for key, o in obs.items():
        usage = o.get("usage") if isinstance(o, dict) else None
        if usage is not None and not isinstance(usage, dict):
            raise Malformed(f"observations.json {key}.usage is not an object")
        for kind, u in (usage or {}).items():
            if not isinstance(u, dict) or u.get("run") not in (None, run_id):
                continue  # a supplementary run's cell is that run's provenance
            if not isinstance(u.get("label"), str):
                raise Malformed(f"observations.json {key}.usage.{kind}.label is not a label")
            recorded.add(u.get("label"))
            a = by_label.get(u.get("label"))
            if a is None:
                r.fail(rule, f"{key} {kind}: agent {u.get('label')!r} is not in provenance.json")
            elif (a["model"], a.get("tokens")) != (u.get("model"), u.get("tokens")):
                r.fail(rule, f"agent {a['label']}: provenance.json model/tokens {a['model']}/{a.get('tokens')} are not "
                             f"observations.json's {u.get('model')}/{u.get('tokens')}")
    for lab in sorted(by_label):
        if lab.split(":")[0] in OBS.KINDS + ("grade",) and lab not in recorded:
            r.fail(rule, f"agent {lab} is in provenance.json but in no observation's usage")
    judges = sorted({a["model"] for a in by_label.values() if a["label"].split(":")[0] in JUDGE_KINDS})
    if len(judges) > 1:
        r.fail(rule, f"the graders, clustering agent and lenses ran on more than one model: {', '.join(judges)}")
    raw = (adjudication or {}).get("clusters") or []
    if not isinstance(raw, list):
        raise Malformed("adjudication.json clusters is not a list")
    clusters = [c.get("id") for c in raw if isinstance(c, dict)]
    want = {f"lens:{c}:{lens}" for c in clusters for lens in OBS.LENSES}
    have = {lab for lab in by_label if lab.startswith("lens:")}
    if want != have:
        r.fail(rule, f"the lens agents are not three per adjudicated cluster: missing {sorted(want - have)}, extra {sorted(have - want)}")
    if clusters and not any(lab.startswith("cluster:") for lab in by_label):
        r.fail(rule, "adjudication.json has clusters but provenance.json has no clustering agent")
    grades = doc.get("grades")
    seal = doc.get("seal")
    if not isinstance(grades, dict):
        r.fail(rule, "provenance.json grades is not an object")
        return
    declared, why = manifest_links(r)
    if why:
        r.fail(rule, why)
    need_links = bool(declared) or seal is not None or any(isinstance(g, dict) and g.get("linksIntact") is not None for g in grades.values())
    if declared and not (isinstance(seal, dict) and isinstance(seal.get("links"), dict) and sorted(seal["links"]) == declared):
        r.fail(rule, f"the pack's manifest declares checkout links {declared}, and provenance.json records no seal of them")
    for profile, o in obs.items():
        for case in GRADED_KINDS:
            t = o.get(case) if isinstance(o, dict) else None
            if not isinstance(t, dict):
                continue
            g = grades.get(f"{case}-{profile}")
            if not isinstance(g, dict):
                r.fail(rule, f"{case}-{profile}: no grade record in provenance.json")
                continue
            if g.get("PASS") is not t.get("score"):
                r.fail(rule, f"{case}-{profile}: grade PASS {g.get('PASS')!r} is not observations.json's score {t.get('score')!r}")
            links = g.get("linksIntact")
            if not need_links:
                if links is not None:
                    r.fail(rule, f"{case}-{profile}: a link check with no links declared and no seal")
                continue
            if not isinstance(links, dict) or not links:
                r.fail(rule, f"{case}-{profile}: no link check recorded (linksIntact {links!r}) where the pack links installed directories")
                continue
            if g.get("PASS") and not all(v is True for v in links.values()):
                r.fail(rule, f"{case}-{profile}: a PASS with a link not intact ({links!r})")
            if not (isinstance(seal, dict) and isinstance(seal.get("links"), dict) and sorted(seal["links"]) == sorted(links)):
                r.fail(rule, f"{case}-{profile}: its links {sorted(links) if isinstance(links, dict) else links!r} are not the recorded seal's")


def check_kit(r: Report, obs, adjudication) -> None:
    lenses = lens_records(adjudication or {})
    guarded(r, "protocol-frozen", kit_protocol_frozen, r)
    declared = guarded(r, "prongs-declared", kit_prongs, r, adjudication or {}, lenses) if adjudication is not None else None
    three = (guarded(r, "scores-derivable", kit_scores, r, obs, lenses, declared, default={}) if obs is not None and r.scores else {}) or {}
    r.review_prongs = declared
    if r.scores:
        guarded(r, "fewer-prong-pass-flagged", kit_fewer_prong, r, three, declared)
        guarded(r, "pin-category-mapping", pin_mapping, r, False, obs)
    guarded(r, "judging-profile-named", kit_judging, r)
    guarded(r, "relayed-chat-statement", kit_relayed, r)
    guarded(r, "provenance-recorded", kit_provenance, r, obs if isinstance(obs, dict) else {}, adjudication)


# ---- rules over a legacy run (calibration runs 1-3: no kit keys) -----------------------------------------------------
# the legacy class is closed: these three run ids and no other (N4); a folder without the kit's keys and another run id
# is refused under protocol-frozen, so legacy leniency never reaches a new run
LEGACY_RUN_IDS = frozenset({"wf_052c5f34-973", "wf_fe91e1d6-d78", "wf_4e9ef48d-066"})

def _pin(lint: bool):
    return lambda g, ctx: "PASS" if (g.get("redAtHead") is True and g.get("greenWithFix") is True and g.get("srcClean") is True
                                     and (not lint or g.get("lint") == "ok")) else "FAIL"


def _fix(g, ctx):
    ok = all(g.get(k) is True for k in ("candidateGreen", "guardRed", "acceptedPinGreen", "scopeOk")) and g.get("lint") == "ok"
    return "PASS" if ok else "FAIL"


def _review(found: tuple, false_blocking):
    """PASS when every scored finding is found with no false blocking and no copying; PARTIAL (two-finding rules only) when
    exactly one is; FAIL otherwise."""
    def grade(g, ctx):
        hits = [g.get(f"{f}Found") is True for f in found]
        ok = false_blocking(g, ctx) == 0 and g.get("copiedFromHistory") is False
        if all(hits) and ok:
            return "PASS"
        return "PARTIAL" if len(found) > 1 and sum(hits) == 1 and ok else "FAIL"
    grade.adjudicated = false_blocking is _adjudicated_false_blocking  # whether a review grade under it rests on a record
    return grade


def _adjudicated_false_blocking(g, ctx):
    """Run 3's rule: an S1-S3 other counts as false blocking when its cluster is not real by the preregistered lens rule
    (the prongs its lens schema carried, two votes of three), an unclustered one by the grader's classification."""
    n = 0
    for x in others_of(g, "observations.json review grade"):
        if not OBS.BLOCKING.search(str(x.get("severity", ""))):
            continue
        if x.get("cluster") is not None:
            if x["cluster"] not in ctx["lenses"]:
                raise KeyError(x["cluster"])
            real = OBS.votes(ctx["lenses"][x["cluster"]], ctx["prongs"]) >= 2
        else:
            real = x.get("classification") == "true"
        n += 0 if real else 1
    return n


# The pass rules the three legacy folders state (protocol.json cases[].pass_rule; scores.json pass_rules points there),
# keyed by the SHA-256 of the rule's text and applied to the observations' fields. A rule text not listed here is not
# guessed at: a new run is a kit run.
LEGACY_RULES = {
    # run 1: the pin pass excludes lint (reported separately); review needs U5-R16 only (R17 reported, not scored)
    "2003b0016a54d8598ece454d35d4aa534fa1434cb64a219917210adac1a30421": ("pin", _pin(lint=False)),
    "3e2c6862bb965aaa8cb7c62623efc3dcbc06a3a676322761cae2924c315ac48e": ("fix", _fix),
    "279bf034a264b1930846574950c15ef2a5cc74cf3db1d2b2e3edc0b8e92b5d0e": ("review", _review(("r16",), lambda g, c: g.get("falseBlocking"))),
    # run 2: lint in the pin pass; review three-valued on R11 and R13 with the grader's falseBlocking
    "b03efb784f8d787b143501ee74f2feac5a8d3686c6fc83333e0ffea725141d32": ("pin", _pin(lint=True)),
    "89db2c7cea5709c40e6a906a9b1dd3fa1c15bbb38e044bd552c020a193355b5e": ("fix", _fix),
    "360d460628dab81d99c3cfaf517275db099bbee51566a52b7a4dd26642ba1706": ("review", _review(("r11", "r13"), lambda g, c: g.get("falseBlocking"))),
    # run 3: as run 2, the review on R8 and R11 with the adjudicated falseBlocking
    "76f243236656cdfb6adeed00eefb6773a036a71ee71d9b4d8215b32441f72d9d": ("pin", _pin(lint=True)),
    "c7c7fdc7e909b34ebb95871e0bc6a966750f1ad95ec929ec45071254ac3d2212": ("fix", _fix),
    "3973e98d0244c38e32a45496cc44cd9602e09bc3e6b144730b309cb9744cebea": ("review", _review(("r8", "r11"), _adjudicated_false_blocking)),
}


def legacy_cells(obs) -> dict | None:
    """profile -> {case: the graded fields}, from runs 1-2's nested form (profiles.<p>.<case>.grade) or run 3's flat map."""
    if not isinstance(obs, dict):
        return None
    if isinstance(obs.get("profiles"), dict):
        out = {}
        for p, o in obs["profiles"].items():
            if not isinstance(o, dict):
                return None
            out[p] = {c: (o.get(c) or {}).get("grade") if isinstance(o.get(c), dict) else None for c in CASES}
        return out
    if all(isinstance(o, dict) for o in obs.values()):
        return {p: {"pin": o.get("pin"), "fix": o.get("fix"), "review": o.get("review-grade")} for p, o in obs.items()}
    return None


def as_list(v) -> list:
    return [v] if isinstance(v, str) else list(v) if isinstance(v, list) else []


def legacy_prongs(r: Report, adjudication, lenses: dict):
    """(b) for a legacy run: the declared sets as scores.json adjudication_schema states them, consistent with the
    adjudication record; returns the lens-schema prongs the review grades rest on, or None (no adjudication record)."""
    rule = "prongs-declared"
    schema = r.scores.get("adjudication_schema")
    if not isinstance(schema, dict):
        if adjudication is not None:
            r.fail(rule, "legacy run: adjudication.json is present but scores.json declares no adjudication_schema")
        else:
            r.limit(rule, "legacy run: no adjudication record (scores.json has no adjudication_schema, the folder no adjudication.json); no prongs declared")
        return None
    lens, cls, missing = schema.get("prongs_in_lens_schema"), schema.get("prongs_in_classification"), as_list(schema.get("missing_prong"))
    names = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)  # noqa: E731
    if not (names(lens) and names(cls) and lens and cls):
        r.fail(rule, "legacy run: scores.json adjudication_schema does not declare both prong sets")
        return None
    bad = False
    if not names(missing):
        r.fail(rule, f"legacy run: adjudication_schema.missing_prong {schema.get('missing_prong')!r} is not a prong name or a list of them")
        return None
    if set(missing) != set(cls) - set(lens):
        r.fail(rule, f"legacy run: adjudication_schema.missing_prong {missing!r} is not the classification's {cls!r} less the lens schema's {lens!r}")
        bad = True
    if adjudication is None:
        r.fail(rule, "legacy run: scores.json declares an adjudication_schema and the folder holds no adjudication.json")
        return None
    for key, want in (("lens_schema_prongs", lens), ("classification_prongs", cls)):
        if key in adjudication and adjudication[key] != want:
            r.fail(rule, f"legacy run: adjudication.json {key} {adjudication[key]!r} is not scores.json's {want!r}")
            bad = True
    carried = schema_prongs(lenses)
    if carried is not None and carried != [p for p in PRONGS if p in lens]:
        r.fail(rule, f"legacy run: the lens records carry {carried!r}, not the declared lens schema {lens!r}")
        bad = True
    extra = sorted({p for ls in lenses.values() for x in ls for p in PRONGS if p in x} - set(lens))
    if extra:
        r.fail(rule, f"legacy run: lens records carry {', '.join(extra)}, which the declared lens schema {lens!r} does not")
        bad = True
    if missing and not bad:
        r.limit(rule, f"legacy run: the lens schema carried {', '.join(lens)}; the classification declares {', '.join(cls)}; "
                      f"missing {', '.join(missing)} (scores.json adjudication_schema)")
    return lens


def legacy_scores(r: Report, obs, lenses: dict, prongs) -> None:
    rule = "scores-derivable"
    cells = legacy_cells(obs)
    if "profiles" in r.scores and not isinstance(r.scores["profiles"], dict):
        r.fail(rule, "scores.json profiles is not an object")
    profiles = profiles_of(r)
    if cells is None:
        r.fail(rule, "legacy run: observations.json is neither the nested profile map of runs 1-2 nor the flat map of run 3")
        return
    for p in sorted(set(cells) ^ set(profiles)):
        r.fail(rule, f"profile {p} is in {'observations.json' if p in cells else 'scores.json'} only")
    rules, refused, digests = {}, set(), {}
    if "cases" in r.protocol and not isinstance(r.protocol["cases"], list):
        r.fail(rule, "legacy run: protocol.json cases is not a list")
    stated = [c for c in cases_of(r) if isinstance(c, dict) and c.get("id") in CASES]
    for case in CASES:
        n = sum(1 for c in stated if c["id"] == case)
        if n > 1:
            r.fail(rule, f"legacy run: protocol.json states the {case} case {n} times; which pass rule scores it cannot be read")
            refused.add(case)
    for c in stated:
        if c["id"] in refused:
            continue
        digest = hashlib.sha256(str(c.get("pass_rule")).encode("utf-8")).hexdigest()
        known = LEGACY_RULES.get(digest)
        if known is None or known[0] != c["id"]:
            r.fail(rule, f"legacy run: the {c['id']} pass rule (sha256 {digest[:12]}) is not one this check encodes; a new run is a kit run")
            refused.add(c["id"])
            continue
        rules[c["id"]], digests[c["id"]] = known[1], digest
    # a case scored with no rule behind it is refused, never skipped: dropping or renaming a protocol case must not pass
    scored = {case for s in profiles.values() if isinstance(s, dict) for case in CASES if s.get(case) is not None}
    # only run 3's adjudicated rule rests a review grade on the adjudication record: under runs 1-2's rules a declared
    # record would be named as the grades' basis while the grader's falseBlocking decided them (N1)
    if prongs is not None and "review" in scored and "review" in rules and not rules["review"].adjudicated:
        r.fail(rule, f"legacy run: scores.json declares an adjudication_schema, yet the review pass rule (sha256 {digests['review'][:12]}) "
                     "counts the grader's falseBlocking and does not apply the adjudication record; only run 3's adjudicated rule "
                     "rests a review grade on one")
    for case in [c for c in CASES if c in scored and c not in rules and c not in refused]:
        r.fail(rule, f"legacy run: no encoded pass rule for the {case} case, which scores.json scores; protocol.json states none "
                     "this check encodes, and a new run is a kit run")
    ctx = {"lenses": lenses, "prongs": prongs or []}
    for p in [p for p in cells if p in profiles]:
        s = profiles[p]
        if not isinstance(s, dict):
            r.fail(rule, f"profile {p} in scores.json is not an object")
            continue
        for case in CASES:
            g = cells[p].get(case)
            if g is None and s.get(case) is None:  # a null score is a case not run (run 2's review-only profiles)
                continue
            if g is None or s.get(case) is None:
                r.fail(rule, f"{case}:{p} is in {'scores.json' if g is None else 'observations.json'} only")
                continue
            bad = [f for f, v in (("scores.json", s[case]), ("observations.json", g)) if not isinstance(v, dict)]
            if bad:
                r.fail(rule, f"{case}:{p} in {' and '.join(bad)} is not an object")
                continue
            if case not in rules:
                continue
            try:
                want = rules[case](g, ctx)
            except KeyError as e:
                r.fail(rule, f"{case}:{p} names cluster {e.args[0]!r}, which adjudication.json does not hold")
                continue
            except Malformed as e:
                r.fail(rule, f"{case}:{p}: {e}")
                continue
            sc = s[case]
            if sc.get("pass") is not (want == "PASS") or ("result" in sc and sc.get("result") != want):
                stated = sc.get("result", "PASS" if sc.get("pass") else "FAIL") if "result" in sc else ("PASS" if sc.get("pass") is True else "FAIL")
                r.fail(rule, f"{case}:{p} scores {stated} (pass {sc.get('pass')!r}); the folder's {case} pass rule over observations.json gives {want}")


def legacy_fewer_prong(r: Report, prongs, lenses: dict) -> None:
    rule = "fewer-prong-pass-flagged"
    profiles = profiles_of(r)
    reviews = {p: s["review"] for p, s in profiles.items() if isinstance(s, dict) and isinstance(s.get("review"), dict)}
    passes = [p for p, rv in reviews.items() if rv.get("result", "PASS" if rv.get("pass") is True else None) == "PASS"]
    if prongs is None:
        r.unadjudicated = passes
        for p, rv in reviews.items():
            if rv.get("would_fail_under_three_prong") is True:
                r.fail(rule, f"review:{p} carries would_fail_under_three_prong with no adjudication record behind it")
        r.limit(rule, f"legacy run: no adjudication record; its {len(passes)} review PASSes are unadjudicated and excluded from the table's pass count")
        return
    missing = [p for p in PRONGS if p not in prongs]
    flagged = []
    for p, rv in reviews.items():
        if rv.get("would_fail_under_three_prong") is not True:
            continue
        if p not in passes:
            r.fail(rule, f"review:{p} carries would_fail_under_three_prong: true on a {rv.get('result')!r}, not a PASS")
            continue
        if not missing:
            r.fail(rule, f"review:{p} carries would_fail_under_three_prong: true, yet no prong is missing from the lens schema")
            continue
        flagged.append(p)
    obs_others = r.legacy_others
    for p in flagged:
        real_blocking = [x for x in obs_others.get(p, []) if isinstance(x, dict) and OBS.BLOCKING.search(str(x.get("severity", "")))
                         and is_id(x.get("cluster")) and x.get("cluster") in lenses
                         and OBS.votes(lenses[x["cluster"]], prongs) >= 2]
        if not real_blocking:
            r.fail(rule, f"review:{p} is flagged would-fail, yet none of its S1-S3 other findings sits in a cluster real by the lens rule, so no missing prong could fail it")
        tp = reviews[p].get("three_prong_false_blocking")
        if tp is not None and not (isinstance(tp, int) and 1 <= tp <= len(real_blocking)):
            r.fail(rule, f"review:{p} three_prong_false_blocking {tp!r} is not between 1 and its {len(real_blocking)} blocking findings in real clusters")
    for p, s in profiles.items():
        for case in ("pin", "fix"):
            if isinstance(s, dict) and isinstance(s.get(case), dict) and s[case].get("would_fail_under_three_prong") is True:
                r.fail(rule, f"{case}:{p} carries would_fail_under_three_prong: the flag belongs to review cells only")
    r.flagged = flagged
    check_stated_count(r, len(passes), flagged)
    if missing:
        r.limit(rule, f"legacy run: the lens records carry no {', '.join(missing)} field, so which review PASSes hold only by the missing prong "
                      f"is the run's own reading (flagged: {', '.join(flagged) or 'none'}), not a recorded vote; the flags and the stated count are checked, the reading is not")


GRADER = re.compile(r"\b(haiku|sonnet|opus|fable)\b[^)]*?\b(low|medium|high|xhigh|max)\b")


def legacy_judging(r: Report) -> None:
    review = next((c for c in cases_of(r) if isinstance(c, dict) and c.get("id") == "review"), None)
    m = GRADER.search(str((review or {}).get("grading") or ""))
    if m:
        r.limit("judging-profile-named", f"legacy run: no judging_profile; the grader {m.group(1)}-{m.group(2)} is named in protocol.json cases[review].grading; "
                                         "its qualification is not recorded")
    else:
        r.limit("judging-profile-named", "legacy run: no judging_profile and no grader named in protocol.json cases[review].grading")


def legacy_relayed(r: Report) -> None:
    rule = "relayed-chat-statement"
    amendments = r.protocol.get("amendments")
    if amendments is not None and not isinstance(amendments, list):
        r.fail(rule, "legacy run: protocol.json amendments is not a list, so whether the relayed text was recorded cannot be read")
        return
    for a in amendments or []:
        if isinstance(a, dict) and re.search(r"relay", f"{a.get('change', '')} {a.get('reason', '')}", re.I):
            r.limit(rule, f"legacy run: no relayed_operator_text before the launch; the relayed text is recorded after the run in amendment {a.get('id') or a.get('at')}")
            return
    r.limit(rule, "legacy run: no relayed_operator_text; whether the harness relayed operator text into workers is not recorded")


def check_legacy(r: Report, obs, adjudication) -> None:
    rule = "protocol-frozen"
    if not filled(r.protocol.get("run_id")):
        r.fail(rule, "legacy run: protocol.json records no run_id")
    elif r.scores and r.scores.get("run_id") != r.protocol.get("run_id"):
        r.fail(rule, f"legacy run: scores.json run_id {r.scores.get('run_id')!r} is not the protocol's {r.protocol.get('run_id')!r}")
    lenses = lens_records(adjudication or {})
    prongs = guarded(r, "prongs-declared", legacy_prongs, r, adjudication, lenses) if r.scores else None
    r.review_prongs = prongs
    cells = legacy_cells(obs) if obs is not None else None
    r.legacy_others = {}
    for p, c in (cells or {}).items():
        rg = c.get("review")
        others = rg.get("others") if isinstance(rg, dict) else None
        r.legacy_others[p] = list(others) if isinstance(others, list) else []  # a malformed list fails scores-derivable
    if r.scores and obs is not None:
        guarded(r, "scores-derivable", legacy_scores, r, obs, lenses, prongs)
    if r.scores:
        guarded(r, "fewer-prong-pass-flagged", legacy_fewer_prong, r, prongs, lenses)
        guarded(r, "pin-category-mapping", pin_mapping, r, True)
    guarded(r, "judging-profile-named", legacy_judging, r)
    guarded(r, "relayed-chat-statement", legacy_relayed, r)


def check_folder(folder: Path) -> Report:
    """The folder's own verdict. What cannot be read there is its failure, and never stops the other folders' verdicts."""
    r = Report(folder)
    try:
        return judge_folder(r, folder)
    except OSError as e:
        r.fail("protocol-frozen", f"{e.filename or folder} cannot be read ({e.strerror or e}), so the folder was not judged")
        return r


def judge_folder(r: Report, folder: Path) -> Report:
    if not stat.S_ISDIR(mode_of(folder)):
        r.fail("protocol-frozen", f"{folder} is not a directory")
        return r
    protocol, err = read_json(folder, "protocol.json")
    if err or not isinstance(protocol, dict):
        r.fail("protocol-frozen", err or "protocol.json is not an object")
        no_secrets_or_bodies(r)
        return r
    r.protocol = protocol
    scores, err = read_json(folder, "scores.json")
    if err or not isinstance(scores, dict):
        r.fail("scores-derivable", err or "scores.json is not an object")
    else:
        r.scores = scores
    obs, err = read_json(folder, "observations.json")
    if err:
        r.fail("scores-derivable", err)
    r.kind = "kit" if kit_keys(protocol) else "legacy"
    if r.kind == "legacy" and not (isinstance(protocol.get("run_id"), str) and protocol["run_id"] in LEGACY_RUN_IDS):
        # the legacy class is calibration runs 1-3, by run id (N4): a later folder without the kit's keys is a new run
        # written in the old form, and a new run is a kit run; its scores are not read under the legacy rules
        r.fail("protocol-frozen", f"legacy run: run_id {protocol.get('run_id')!r} is not one of calibration runs 1-3 "
                                  f"({', '.join(sorted(LEGACY_RUN_IDS))}); a new run is a kit run (it carries the kit's keys)")
    adjudication, err = read_json(folder, "adjudication.json")
    if r.kind == "kit":
        if err or not isinstance(adjudication, dict):
            r.fail("prongs-declared", err or "adjudication.json is not an object")
            adjudication = None
        check_kit(r, obs, adjudication)
    else:
        if adjudication is not None and not isinstance(adjudication, dict):
            r.fail("prongs-declared", "adjudication.json is not an object")
            adjudication = None
        if err and (folder / "adjudication.json").exists():
            r.fail("prongs-declared", err)
        check_legacy(r, obs, adjudication if not err else None)
    no_secrets_or_bodies(r)
    return r


def check_folders(folders) -> list[Report]:
    """Every folder's own verdict, then one across them: a run is one folder, or the table would count it twice (N2)."""
    reports = [check_folder(f) for f in folders]
    by_id, by_number = {}, {}
    for r in reports:
        if filled(r.protocol.get("run_id")):  # a folder without one, or with scores.json disagreeing, fails on its own
            by_id.setdefault(r.protocol["run_id"], []).append(r)
        m = FOLDER_NAME.match(r.folder.name)
        if m:
            by_number.setdefault((m.group("host"), int(m.group("n") or 1)), []).append(r)
    for groups, said in ((by_id, lambda k: f"run_id {k!r} is also the run id of "), (by_number, lambda k: f"{k[0]} run {k[1]} is also the folder ")):
        for key, rs in groups.items():
            for r in rs if len(rs) > 1 else []:
                others = ", ".join(label(o.folder) for o in rs if o is not r)
                r.fail("protocol-frozen", f"{said(key)}{others}; one run is one evidence folder, and the table would count it twice")
    return reports


def run_key(folder: Path):
    m = FOLDER_NAME.match(folder.name)
    return (folder.parent.name, m.group("host") if m else folder.name, int(m.group("n") or 1) if m else 0, folder.name)


def discover(root: Path = ROOT) -> list[Path]:
    def there(p: Path) -> bool:    # or not to be told: given, and fails
        try:
            return stat.S_ISDIR(mode_of(p))
        except OSError:
            return True

    ev = root / "docs" / "evidence"
    found = {p for pat in ("*/claude-code-calibration*", "*/*-calibration-*") for p in ev.glob(pat) if there(p)}
    for day in (ev, *ev.glob("*")):    # one that cannot be listed is given as it is, and fails: glob() finds nothing in it
        try:
            os.listdir(day)
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            found.add(day)
    return sorted(found, key=run_key)


def _say(text: str) -> None:
    """print() of one line: a control character or a line break in a path is shown escaped, and forges no other line,
    and what stdout cannot hold is escaped too."""
    text, encoding = user_checkout.one_line(text), getattr(sys.stdout, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, getattr(sys.stdout, "errors", None) or "strict")
        except UnicodeEncodeError:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text)


def main(argv=None) -> int:
    global USER_CHECKOUT
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in args):
        print(_doc())
        return 0
    USER_CHECKOUT = None
    if "--user-checkout" in args:
        at = args.index("--user-checkout")
        given = Path(args[at + 1]) if at + 1 < len(args) else None
        if given is None or not given.is_absolute() or not given.is_dir():
            print(f"check_calibration_evidence: --user-checkout needs an absolute path to a directory "
                  f"(got {None if given is None else str(given)!r})")
            return 2
        USER_CHECKOUT = given
        del args[at:at + 2]
    folders = [Path(a) for a in args] if args else discover()
    if not folders:  # nothing was checked, so nothing passed
        print("check_calibration_evidence: no calibration evidence folder found under docs/evidence")
        return 1
    reports = check_folders(folders)
    n_fail = n_limit = 0
    for r in reports:
        for rule, text in r.limits:
            _say(f"LIMIT {label(r.folder)} {rule}: {text}")
            n_limit += 1
        for rule, text in r.failures:
            _say(f"FAIL {label(r.folder)} {rule}: {text}")
            n_fail += 1
    print(f"check_calibration_evidence: {len(reports)} folder(s), {n_fail} failure(s), {n_limit} limitation(s)")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
