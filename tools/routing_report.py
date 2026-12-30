#!/usr/bin/env python3
"""What complete calibration runs of several models on the SAME tasks support, for a person who decides about routing.

    python3 tools/routing_report.py RUN.json RUN.json... [--out FILE | --check FILE]
    python3 tools/routing_report.py publish results.json COPY.json

Reads results of hosts/claude-anthropic/calibrate_claude.py, one file per model: the runner's own results.json, or the copy
of it that publish makes to be committed, which holds no free text (that can name hidden tests). It calls no model, reads no
key and changes no policy. Every number is counted again from the single attempts, every count stands beside its
denominator, and that denominator is the task list of the protocol the runs name by sha256 (PROTOCOL-*.json, or a copy named
protocol*.json beside a run), never the number of attempts found. Input that is damaged, incomplete or not comparable is
refused with a reason (exit 1); nothing is left out to make it fit."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import re
import secrets
import sys
from collections import Counter
from fractions import Fraction
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTOCOLS = ROOT / "hosts" / "grok" / "calibration-tasks"
MIN_TASKS, MIN_LOWER = 20, 0.80         # the owner's thresholds: fewer tasks say too little; the interval's lower end
Z, ALPHA = 1.959964, 0.05
MAX_BYTES, MAX_TOKENS = 16 << 20, 10**9     # one call never uses so many tokens
NO_LINKS = (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS)     # what link() gives where there are no hard links
CENT_OF_A_MICRO = Fraction(1, 10**8)    # the runner rounds a sum to 8 decimals
SHEET = re.compile(r"tools/prices-\d+\.json")     # the price sheet among the files that a protocol pins
# Which record can decide which outcome of a whole answer (hosts/grok/sandbox_grade.py; a test derives this table from its code)
GRADED = {"pass": ("final-record",), "model-failure": ("final-record", "progress-records", "plain-run", "none"),
          "needs-review": ("final-record", "progress-records", "none"), "security-failure": ("final-record", "progress-records")}
CUT = ("max_tokens", "refusal")         # no whole answer: the model's own failure, never graded
STOPS = {"cut-replies": "max_tokens", "refused-replies": "refusal"}
NAME = re.compile(r"claude-([a-z]+)-(\d+)-(\d+)")


# What publish keeps, and nothing else. Every string among it is held to known values or a strict shape (Run and _known).
CALL = ("passed", "finish-reason", "http-status", "identity-ok", "model-reported", "settled", "prompt-tokens", "completion-tokens",
        "reasoning-tokens", "cost-usd")
ATTEMPT = CALL + ("category", "task", "outcome", "decided-by", "cost-source", "reply-sha256")
MODEL = ("label", "status", "complete", "passed", "total", "by-category", "repeat-matching", "repeat-total", "reasons", "cut-replies",
         "refused-replies", "cost-usd", "tokens", "identity-ok", "reported-models", "invalid-attempts", "needs-review", "security-failures",
         "headroom", "attempts", "repeats")
TOP = ("complete", "saved-at", "finished-at", "protocol-sha256", "run-sha256", "spent-total-usd", "execution-path-sha256", "models")
COST_SOURCE = "tokens x pinned price (Anthropic reports no cost; thinking is inside output_tokens)"


class Refused(Exception):
    pass


def need(ok, why: str) -> None:
    if not ok:
        raise Refused(why)


# ---- reading ----------------------------------------------------------------------------------------

def _no_twice(pairs):
    need(len({k for k, _ in pairs}) == len(pairs), "a key is there twice")
    return dict(pairs)


def _no_constant(name):
    raise Refused(f"{name} is no number")


def load(path: Path) -> tuple[dict, str]:
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        need(len(raw) <= MAX_BYTES, "too big")
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_twice, parse_constant=_no_constant)
    except OSError as exc:
        raise Refused(f"cannot be read ({exc.strerror})")
    except (ValueError, RecursionError) as exc:
        raise Refused(f"is no JSON ({type(exc).__name__})")
    need(isinstance(doc, dict), "is no JSON object")
    return doc, hashlib.sha256(raw).hexdigest()


def _get(d: dict, key: str, kind, what: str):
    need(isinstance(d, dict) and key in d, f"{what}: no {key}")
    v = d[key]
    need(isinstance(v, kind) and (kind is bool or not isinstance(v, bool)), f"{what}: {key} is not of its type")
    return v


def money(d: dict, key: str, what: str) -> Fraction:
    v = _get(d, key, (int, float), what)
    need(0 <= v < 1e6, f"{what}: {key} is no amount of money")
    return Fraction(str(v))


def tokens(d: dict, key: str, what: str) -> None:
    need(0 <= _get(d, key, int, what) < MAX_TOKENS, f"{what}: {key} is no number of tokens")


def sha(d: dict, key: str, what: str) -> str:
    v = _get(d, key, str, what)
    need(re.fullmatch(r"[0-9a-f]{64}", v), f"{what}: {key} is no sha256")
    return v


def usable(p: dict) -> dict:
    """A protocol whose task list can be a denominator: every task once, and the repeats among them."""
    try:
        ids = [t["id"] for t in p["task-order"]]
        ok = (0 < len(ids) == len(set(ids)) and all(isinstance(x, str) for x in [p["name"], *p["models"], *ids, *(t["category"] for t in p["task-order"])])
              and len(set(p["repeat-panel"]["tasks"])) == len(p["repeat-panel"]["tasks"]) and set(p["repeat-panel"]["tasks"]) <= set(ids)
              and isinstance(p["execution-path-sha256"], dict))
        verdict(dict.fromkeys(ids, "model-failure"), dict.fromkeys(p["repeat-panel"]["tasks"], "pass"), False, p)    # its rules can be applied
    except (KeyError, TypeError, AttributeError):
        ok = False
    need(ok, "the protocol has no usable tasks, models and rules")
    return p


def verdict(first: dict, again: dict, probe: bool, protocol: dict) -> tuple[str, list[str]]:
    """(label, reasons) of a complete run without an invalid call, from the outcome of each task, of each repeat, and the probe:
    the rule of classify66 in hosts/grok/openrouter_calibrate.py, which a test compares with this one."""
    order, reasons = protocol["task-order"], []
    passed = {t for t, outcome in first.items() if outcome == "pass"}
    for c, rule in protocol["categories"].items():
        ids = [t["id"] for t in order if t["category"] == c]
        got = len(passed.intersection(ids))
        if got < rule["min-pass"]:
            reasons.append(f"{c}: {got}/{len(ids)} < {rule['min-pass']}")
        reasons += [f"{c}: {t} must pass ({x['why']})" for x in rule.get("all-must-pass", []) for t in x["tasks"] if t not in passed]
        for x in rule.get("subset-min-pass", []):
            got = sum(t in passed for t in x["tasks"])
            if got < x["min-pass"]:
                reasons.append(f"{c}: {x['name']} {got}/{len(x['tasks'])} < {x['min-pass']}")
    if len(passed) < protocol["total-min-pass"]:
        reasons.append(f"total {len(passed)}/{len(order)} < {protocol['total-min-pass']}")
    matching = sum((outcome == "pass") == (t in passed) for t, outcome in again.items())
    if matching < protocol["repeat-panel"]["min-matching"]:
        reasons.append(f"repeat panel {matching}/{len(again)} matching < {protocol['repeat-panel']['min-matching']}")
    if not probe:
        reasons.append("headroom probe failed")
    both = [*first.items(), *again.items()]
    security, review = (sorted({t for t, outcome in both if outcome == x}) for x in ("security-failure", "needs-review"))
    if security:
        reasons.insert(0, f"security failure in {security}")
    if reasons and review:
        found_right = [{t: "pass" if outcome == "needs-review" else outcome for t, outcome in d.items()} for d in (first, again)]
        if verdict(*found_right, probe, protocol)[0] == "smoke-qualified":
            return "needs-review", [f"qualified only if a person finds these tasks right: {review}", *reasons]
    return "not-qualified" if reasons else "smoke-qualified", reasons


def same(a, b) -> bool:
    """Equal as JSON: true is not 1, and 1 is not 1.0."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def find_protocol(digest: str, beside: list[Path]) -> dict:
    places = [p for folder in dict.fromkeys(beside) for p in sorted(folder.glob("protocol*.json"))]
    for path in places + sorted(PROTOCOLS.glob("PROTOCOL-*.json")):
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                return usable(load(path)[0])
        except OSError:
            continue
    raise Refused(f"no protocol file with the runs' protocol-sha256 {digest}: put a copy beside the runs as protocol.json")


def rates(protocol: dict, name: str):
    """The function (prompt tokens, completion tokens) -> dollars that the runner books a call of this model with, from the price
    sheet the protocol pins; or, as text, why there is none here. Only the very bytes the protocol pins are used."""
    pins = protocol["execution-path-sha256"]
    sheets = [f for f in pins if SHEET.fullmatch(f)]
    if len(sheets) != 1:
        return "the protocol pins no price sheet"
    try:
        raw = (ROOT / sheets[0]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != pins[sheets[0]]:
            return f"{sheets[0]} is not the one the protocol pins"
        (row,) = [x for x in json.loads(raw)["profiles"].values() if x.get("model") == f"Claude {name}"]
        long = row.get("long_context")
        usual, above = ([Fraction(str(x[k])) for k in ("input_rate_per_mtok", "output_rate_per_mtok")] for x in (row, long or row))
        limit = long["threshold_input_tokens"] if long else MAX_TOKENS
    except OSError as exc:
        return f"{sheets[0]} cannot be read ({exc.strerror})"
    except (ValueError, KeyError, TypeError, AttributeError):
        return f"{sheets[0]} has no price for {name}"

    def dollars(prompt: int, completion: int) -> Fraction:
        into, out = above if prompt > limit else usual      # a long prompt's rates hold for the whole call
        return Fraction(math.ceil(prompt * into + completion * out), 10**6)     # dollars per million tokens: microdollars per token
    return dollars


def valid(r: dict, model: str, what: str) -> tuple[str, bool]:
    """(finish-reason, passed) of a call that says something about the model, as reading() in calibrate_claude.py decides it. A
    complete run holds no other call, so anything else refuses the run, whatever outcome the record states."""
    need(_get(r, "settled", bool, what) and _get(r, "http-status", int, what) == 200, f"{what}: the call failed or was not settled")
    need(_get(r, "identity-ok", bool, what), f"{what}: identity-ok is false")
    need(_get(r, "model-reported", str, what) == model, f"{what}: another model answered")
    for key in ("error", "contract-violation", "response-error", "response-malformed"):     # not in a published copy
        need(r.get(key) in (None, ""), f"{what}: the record holds a {key}")
    for key in ("response-missing", "content-not-text"):
        need(r.get(key) in (None, False), f"{what}: the record says {key}")
    finish, passed = _get(r, "finish-reason", str, what), _get(r, "passed", bool, what)
    need(finish == "end_turn" or finish in CUT, f"{what}: finish-reason {ascii(finish)} is no end of a model's reply")
    need(finish == "end_turn" or not passed, f"{what}: passed does not go with {finish}")
    money(r, "cost-usd", what)
    for key in ("prompt-tokens", "completion-tokens"):
        tokens(r, key, what)
    return finish, passed


def records(m: dict, key: str, tasks: dict, wanted: list[str], model: str) -> list[dict]:
    """The attempts or the repeats: one graded reply for each wanted task, no more and no fewer."""
    out = _get(m, key, list, "the model")
    ids = [_get(r, "task", str, f"{key}[{i}]") for i, r in enumerate(out)]
    need(len(set(ids)) == len(ids), f"{key}: a task is there twice")
    missing, extra = [t for t in wanted if t not in set(ids)], sorted(set(ids) - set(wanted))
    need(not missing and not extra, f"{key}: {len(missing)} of {len(wanted)} tasks are missing and {len(extra)} are not the protocol's")
    for r in out:
        what = f"{key}: {r['task']}"
        need(_get(r, "category", str, what) == tasks[r["task"]], f"{what}: its category is not the protocol's")
        finish, passed = valid(r, model, what)
        outcome = _get(r, "outcome", str, what)
        need(outcome in GRADED, f"{what}: outcome {ascii(outcome)} is no result of the model, so the run is not complete")
        need(finish == "end_turn" or outcome == "model-failure", f"{what}: {finish} does not go with {outcome}")
        decided = _get(r, "decided-by", str, what)
        need(decided in (GRADED[outcome] if finish == "end_turn" else ("none",)),
             f"{what}: decided-by {ascii(decided)} cannot go with {outcome} and {finish}")
        need(passed == (outcome == "pass"), f"{what}: passed and outcome differ")
    return out


class Run:
    def __init__(self, path: Path, doc: dict, digest: str, protocol: dict):
        folder = re.sub(r"[^\w.-]", "_", Path(os.path.abspath(path)).parent.name, flags=re.ASCII)
        self.path, self.file, self.sha256 = path, f"{folder}/{path.name}" if folder else path.name, digest
        self.source = sha(doc, "source-results-sha256", "the run") if "source-results-sha256" in doc else digest   # the runner's own file
        need(_get(doc, "complete", bool, "the run"), "the run is not complete")
        need(same(doc.get("execution-path-sha256"), protocol["execution-path-sha256"]), "its execution path is not the protocol's")
        models = _get(doc, "models", dict, "the run")
        need(len(models) == 1, f"{len(models)} models in one run")
        (self.model, m), = models.items()
        need(self.model in protocol["models"], "its model is not one of the protocol's")
        need(_get(m, "complete", bool, "the model"), "the model's run is not complete")
        self.tasks = {t["id"]: t["category"] for t in protocol["task-order"]}
        self.attempts = {r["task"]: r for r in sorted(records(m, "attempts", self.tasks, list(self.tasks), self.model),
                                                      key=lambda r: list(self.tasks).index(r["task"]))}
        self.repeats = {r["task"]: r for r in records(m, "repeats", self.tasks, protocol["repeat-panel"]["tasks"], self.model)}
        probe = _get(m, "headroom", dict, "the model")
        finish, self.probe = valid(probe, self.model, "the headroom probe")
        need("got" not in probe or self.probe == (finish == "end_turn" and probe["got"] == probe.get("want")),
             "the headroom probe: passed is not what its answer gives")
        self.calls = [probe, *self.attempts.values(), *self.repeats.values()]
        price = rates(protocol, self.name)
        self.unpriced = price if isinstance(price, str) else None
        if self.unpriced is None:
            for what, r in [("the headroom probe", probe), *(("attempts: " + t, r) for t, r in self.attempts.items()),
                            *(("repeats: " + t, r) for t, r in self.repeats.items())]:
                want = price(r["prompt-tokens"], r["completion-tokens"])
                need(abs(money(r, "cost-usd", what) - want) <= CENT_OF_A_MICRO,
                     f"{what}: cost-usd is {r['cost-usd']}, its tokens at the pinned price cost {float(want):.6f}")
        self.cost = sum(money(r, "cost-usd", t) for t, r in self.attempts.items())
        self.whole_cost = (self.cost + sum(money(r, "cost-usd", t) for t, r in self.repeats.items())
                           + money(probe, "cost-usd", "the headroom probe"))
        self.matching = sum(r["passed"] == self.attempts[t]["passed"] for t, r in self.repeats.items())
        self.security = sorted({r["task"] for r in [*self.attempts.values(), *self.repeats.values()] if r["outcome"] == "security-failure"})
        self.review = sorted({r["task"] for r in self.calls[1:] if r["outcome"] == "needs-review"})
        self._as_stated(doc, m, protocol)

    def _as_stated(self, doc: dict, m: dict, protocol: dict) -> None:
        """The run's own summary must say what its attempts say: else one of the two was changed or damaged."""
        both = [*self.attempts.values(), *self.repeats.values()]
        for key, mine in (("passed", self.n("pass")), ("total", len(self.tasks)),
                          ("repeat-matching", self.matching), ("repeat-total", len(self.repeats))):
            need(_get(m, key, int, "the model") == mine, f"the summary's {key} is {m[key]}, the attempts give {mine}")
        for key, mine in (("by-category", {c: [self.n("pass", c), self.planned(c)] for c in self.tasks.values()}),
                          ("security-failures", self.security), ("needs-review", self.review), ("invalid-attempts", []),
                          ("identity-ok", True), ("reported-models", [self.model])):
            need(same(m.get(key), mine), f"the summary's {key} is not what the attempts give")
        for key, stop in STOPS.items():
            if key == "refused-replies" and key not in m:   # the first version of the runner did not count them
                continue
            by = dict(Counter(r["category"] for r in both if r["finish-reason"] == stop))
            head = self.calls[0]["finish-reason"] == stop
            need(same(_get(m, key, dict, "the model"), {"total": sum(by.values()) + head, "by-category": by, "headroom-probe": head}),
                 f"the summary's {key} are not what the attempts give")
        self.label, self.reasons = verdict(*({t: r["outcome"] for t, r in x.items()} for x in (self.attempts, self.repeats)), self.probe, protocol)
        for key, mine in (("label", self.label), ("status", self.label), ("reasons", self.reasons),
                          ("tokens", sum(r["prompt-tokens"] + r["completion-tokens"] for r in self.calls))):
            need(same(m.get(key), mine), f"the summary's {key} is not what the attempts give")
        need(abs(money(m, "cost-usd", "the model") - self.whole_cost) <= CENT_OF_A_MICRO, "the summary's cost-usd is not the sum of its calls")
        if _get(doc, "spent-total-usd", (int, float, type(None)), "the run") is not None:      # null: the runner could not read its ledger
            need(money(doc, "spent-total-usd", "the run") >= self.whole_cost - CENT_OF_A_MICRO,
                 "the run: spent-total-usd is less than its calls cost")

    @property
    def name(self) -> str:
        m = NAME.fullmatch(self.model)
        return f"{m[1].capitalize()} {m[2]}.{m[3]}" if m else self.model

    def _of(self, category=None) -> list[dict]:
        return [r for r in self.attempts.values() if category in (None, r["category"])]

    def evidence(self) -> list[dict]:
        """The attempts without the model's name: two models never use the same tokens on every task, a copy under another name does."""
        return [{k: r.get(k) for k in ATTEMPT if k != "model-reported"} for r in self.attempts.values()]

    def planned(self, category=None) -> int:
        return sum(category in (None, c) for c in self.tasks.values())

    def n(self, outcome: str, category=None) -> int:
        return sum(r["outcome"] == outcome for r in self._of(category))

    def cut(self) -> int:
        return sum(r["finish-reason"] in CUT for r in self._of())

    def counts(self) -> dict:
        attempted, review = len(self.attempts), self.n("needs-review")
        completed = attempted - self.cut()
        return {"tasks": self.planned(), "attempted": attempted, "completed": completed, "graded": completed - review,
                "passed": self.n("pass"), "failed": attempted - self.n("pass") - review, "needs-review": review}

    def lower(self, category=None) -> float:
        return wilson(self.n("pass", category), self.planned(category))[0]

    def fit(self) -> list[str]:
        """Why this run supports no proposal at all; [] when it can."""
        why = []
        if self.planned() < MIN_TASKS:
            why.append(f"only {self.planned()} tasks")
        if self.lower() < MIN_LOWER:
            why.append(f"lower end {pct(self.lower())} below {pct(MIN_LOWER)}")
        if self.security:
            why.append(f"security failure in {', '.join(self.security)}")
        if not self.probe:
            why.append("the headroom probe failed")
        if not why and self.label != "smoke-qualified":
            why.append(f"its run is {self.label}: {'; '.join(self.reasons)}")
        return why


# ---- the copy to commit -----------------------------------------------------------------------------

def _known(doc: dict, run: Run) -> None:
    """Refuse any kept value that Run has not already held to a known one: no string of the runner goes out unread."""
    for key in ("saved-at", "finished-at"):
        need(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", _get(doc, key, str, "the run"), re.ASCII), f"the run: {key} is no UTC time")
    sha(doc, "run-sha256", "the run")
    for i, r in enumerate(run.calls):
        what = f"attempts and repeats: {r['task']}" if i else "the headroom probe"
        if r.get("reasoning-tokens") is not None:
            tokens(r, "reasoning-tokens", what)
        if i:
            need(_get(r, "cost-source", str, what) == COST_SOURCE, f"{what}: cost-source is not the known text")
            sha(r, "reply-sha256", what)


def say_unpriced(runs: list[Run]) -> None:
    for why in dict.fromkeys(r.unpriced for r in runs if r.unpriced):
        print(f"routing_report: the costs were not checked against tokens and price: {why}", file=sys.stderr)


def write(path: Path, text: str, over: bool) -> None:
    """The whole file or none of it: written beside its place under a name of its own, then put there in one step. Without
    `over` that step never replaces a file: a hard link, or on Windows a rename, which refuses there. A file system without
    hard links is refused, since a rename would replace the file."""
    final = Path(os.path.realpath(path)) if over else path
    part = final.with_name(f".{final.name}.{secrets.token_hex(8)}.part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with open(fd, "wb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        if over:
            os.replace(part, final)
        elif os.name == "nt":
            os.rename(part, final)
        else:
            os.link(part, final)
    except FileExistsError:
        raise Refused(f"{path.name} is there already")
    except OSError as exc:
        raise Refused(f"{path.name} cannot be put in place ({exc.strerror}); nothing written" + (
            ". It needs a file system with hard links" if not over and exc.errno in NO_LINKS else ""))
    finally:
        part.unlink(missing_ok=True)


def published(path: Path) -> tuple[str, list[str], Run]:
    """(the copy to commit, the names of the fields it leaves out, the run) of the runner's own results.json of one complete run."""
    doc, digest = load(path)
    need("source-results-sha256" not in doc, "it is a published copy already")
    protocol = find_protocol(sha(doc, "protocol-sha256", "the run"), [path.parent])
    run = Run(path, doc, digest, protocol)
    m, left = doc["models"][run.model], set()
    _known(doc, run)

    def keep(d: dict, keys: tuple, where: str) -> dict:
        missing = [k for k in keys if k not in d and k != "refused-replies"]
        need(not missing, f"{where}: no {', '.join(missing)}")
        left.update(f"{where}: {ascii(k)[1:-1]}" for k in d if k not in keys)
        return {k: d[k] for k in keys if k in d}
    kept = keep(m, MODEL, "model")
    kept["headroom"] = keep(m["headroom"], CALL, "headroom")
    for key in ("attempts", "repeats"):
        kept[key] = [keep(r, ATTEMPT, key) for r in m[key]]
    out = {**keep(doc, TOP, "top"), "models": {run.model: kept}, "source-results-sha256": digest}
    return json.dumps(out, indent=1, sort_keys=True) + "\n", sorted(left), run


def publish(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="routing_report.py publish", description="Make the copy of a complete run's results.json that can be "
                                 "committed: known fields only, no free text.")
    ap.add_argument("results", type=Path)
    ap.add_argument("copy", type=Path)
    a = ap.parse_args(argv)
    try:
        text, left, run = published(a.results)
    except Refused as exc:
        raise Refused(f"{a.results.name}: {exc}")
    write(a.copy, text, over=False)
    print(f"routing_report: written {a.copy.name}; left out, by name: {', '.join(left) or 'nothing'}")
    say_unpriced([run])


# ---- arithmetic -------------------------------------------------------------------------------------

def wilson(passed: int, total: int) -> tuple[float, float]:
    p, zz = passed / total, Z * Z
    centre, half = p + zz / (2 * total), Z * math.sqrt(p * (1 - p) / total + zz / (4 * total * total))
    # none and all passed: the end is exactly 0 or 1, which the floating-point sum can miss
    return 0.0 if not passed else (centre - half) / (1 + zz / total), 1.0 if passed == total else (centre + half) / (1 + zz / total)


def sign_test(only_a: int, only_b: int) -> float:
    """Two-sided exact McNemar test: how often chance alone splits the tasks that only one of the two passed so unevenly."""
    n = only_a + only_b
    return min(1.0, 2 * sum(math.comb(n, k) for k in range(min(only_a, only_b) + 1)) / 2**n)


def pct(x: float) -> str:
    return f"{math.floor(x * 1000) / 10:.1f} %"     # never rounded up over a threshold


def usd(x: Fraction) -> str:
    return f"${float(x):.4f}"


# ---- the report -------------------------------------------------------------------------------------

def collect(paths: list[Path]) -> tuple[dict, str, list[Run]]:
    need(len(paths) >= 2, "at least two runs are needed: one alone compares nothing")
    docs, digests = [], []
    for path in paths:
        need(re.fullmatch(r"[\w.-]+", path.name, re.ASCII), f"the file name {ascii(path.name)} cannot stand in the report")
        try:
            doc, digest = load(path)
            docs.append((path, doc, digest, sha(doc, "protocol-sha256", "the run")))
        except Refused as exc:
            raise Refused(f"{path}: {exc}")
        digests.append(docs[-1][3])
    need(len(set(digests)) == 1, "the runs are not comparable: they name different protocols (protocol-sha256), so not the same tasks "
         "under the same rules")
    protocol = find_protocol(digests[0], [p.parent for p in paths])
    runs = []
    for path, doc, digest, _ in docs:
        try:
            runs.append(Run(path, doc, digest, protocol))
        except Refused as exc:
            raise Refused(f"{path}: {exc}")
    for a, b in combinations(runs, 2):
        need(a.source != b.source and a.evidence() != b.evidence(), f"{a.path} and {b.path} are the same run given twice")
        need(a.model != b.model, f"{a.path} and {b.path} are two runs of one model: choosing between them is no comparison of models")
    runs.sort(key=lambda r: protocol["models"].index(r.model))
    return protocol, digests[0], runs


def pairs(runs: list[Run]) -> list[tuple]:
    """(a, b, both, only a, only b, neither, p, the one shown better or None), the level shared by all the pairs."""
    out, level = [], ALPHA / math.comb(len(runs), 2)
    for a, b in combinations(runs, 2):
        cells = [0, 0, 0, 0]
        for t in a.tasks:
            cells[(not a.attempts[t]["passed"]) * 2 + (not b.attempts[t]["passed"])] += 1
        both, only_a, only_b, neither = cells
        p = sign_test(only_a, only_b)
        out.append((a, b, both, only_a, only_b, neither, p, None if p >= level else a if only_a > only_b else b))
    return out


def with_counts(r: Run) -> str:
    c = r.counts()
    return (f"{r.name} passed {c['passed']} of {c['tasks']} tasks (attempted {c['attempted']}, completed {c['completed']}, "
            f"graded {c['graded']}, failed {c['failed']}" + (f", for a person to read {c['needs-review']}" if c["needs-review"] else "") + ")")


def proposal(runs: list[Run], compared: list[tuple]) -> list[str]:
    out, better = [], [p for p in compared if p[7]]
    if better:
        out += [f"- **Quality:** {w.name} did better than {(b if w is a else a).name} on these tasks ({max(x, y)} that only {w.name} passed, "
                f"{min(x, y)} that only {(b if w is a else a).name} passed, p = {p:.2g})." for a, b, _, x, y, _, p, w in better]
        out.append("- Pairs that are not named here are not shown to differ.")
    else:
        out.append("- **Quality:** these tasks do not separate the models. The differences below are no larger than chance gives. That is not "
                   "proof that the models are equal: the tasks may be too easy or too hard to show a difference.")
    passes = [sum(r.attempts[t]["passed"] for r in runs) for t in runs[0].tasks]
    everyone, none = passes.count(len(runs)), passes.count(0)
    some = len(passes) - everyone - none
    out.append(f"- Every model passed the same {everyone} of {len(passes)} tasks" + (f" and none passed {none}" if none else "")
               + (f"; only the other {some} can tell them apart." if some else "; no task tells them apart."))
    worse = {id(b if w is a else a) for a, b, *_, w in better}
    why = [(r, r.fit() or ["another model did better"] * (id(r) in worse)) for r in runs]
    fit = [r for r, reasons in why if not reasons]
    out += [f"- {with_counts(r)}: not proposed ({'; '.join(reasons)})." for r, reasons in why if reasons]
    fit.sort(key=lambda r: r.cost)
    if not fit:
        out.append("- **No proposal:** no model can be proposed.")
    elif len(fit) > 1 and fit[0].cost == fit[1].cost:
        out.append("- **No proposal:** the cheapest models that can be proposed cost the same.")
    else:
        first = fit[0]
        out.append(f"- **Cost** of the models that can be proposed, for the {first.planned()} tasks: " + ", ".join(f"{r.name} {usd(r.cost)}" for r in fit) + ".")
        out.append(f"- **Proposal, for a person to decide:** for tasks like these, try {first.name} first. {with_counts(first)}, "
                   + (f"at the lowest cost of the {len(fit)} models that can be proposed." if len(fit) > 1 else "and is the only model left to propose."))
    return out


def table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(str(c) for c in row) + " |" for row in (head, ["---"] * len(head), *rows)] + [""]


def report(protocol: dict, digest: str, runs: list[Run]) -> str:
    compared, planned = pairs(runs), runs[0].planned()
    categories = list(dict.fromkeys(runs[0].tasks.values()))
    counts = [r.counts() for r in runs]
    enough = [c for c in categories if runs[0].planned(c) >= MIN_TASKS]
    level = ALPHA / len(compared)
    out = [
        "# Routing report: " + protocol["name"], "",
        "Generated by `tools/routing_report.py` from the runs listed at the end; do not edit it. The regression gate fails when it differs "
        "from them.", "",
        "**This report changes no policy and qualifies no model.** These tasks were public before the runs, so a pass is a smoke check. A "
        "person decides; a change is an ordinary policy pull request.", "",
        "## What the runs support", "", *proposal(runs, compared), "",
        f"## The same {planned} tasks, first attempts only", "",
        *table(["model", "tasks", "attempted", "completed", "graded", "passed", "failed", "for a person to read", "passed / tasks", "95 % interval",
                "label of the run"],
               [[r.name, *c.values(), f"{c['passed']}/{c['tasks']}", " to ".join(pct(x) for x in wilson(c["passed"], c["tasks"])), r.label]
                for r, c in zip(runs, counts)]),
        "- *tasks*: the protocol's list, the denominator of every rate. *Attempted*: a paid reply came. *Completed*: a whole answer, not cut at "
        "the token limit and not refused. *Graded*: the grader could judge it. *Failed*: everything attempted that did not pass, cut and "
        "refused replies included, but for those a person has to read, which count as not passed in every rate.",
        f"- A model is proposed only with at least {MIN_TASKS} tasks and a lower end of its interval of at least {pct(MIN_LOWER)}, "
        "without a security failure, and only when the protocol's own rule labels its run smoke-qualified. That rule also counts the repeats and "
        "the headroom probe.", "",
        "## By category", "",
        *table(["category", "tasks", *(f"{r.name}: passed" for r in runs), "reading"],
               [[c, runs[0].planned(c), *(f"{r.n('pass', c)}/{r.planned(c)}" for r in runs),
                 "lower ends " + ", ".join(pct(r.lower(c)) for r in runs) if c in enough else "too few to say"] for c in categories]),
        f"A category with fewer than {MIN_TASKS} tasks says nothing about a model by itself, and no category ranks the models.", "",
        "## Model against model", "",
        *table(["pair", "both passed", "only the first", "only the second", "neither", "p", "reading"],
               [[f"{a.name}, {b.name}", *cells, f"{p:.2g}", f"{w.name} did better" if w else "not separated"]
                for a, b, *cells, p, w in compared]),
        f"Exact two-sided McNemar test on the tasks that only one of the two passed. A pair is separated below {level:.3g} ({ALPHA} shared "
        f"by {len(compared)} pairs)." if len(compared) > 1 else
        f"Exact two-sided McNemar test on the tasks that only one of the two passed. The pair is separated below {level:.3g}.", "",
        "## Repeats, not counted above", "",
        *table(["model", "repeated tasks", "same result as the first attempt", "headroom probe"],
               [[r.name, len(r.repeats), f"{r.matching}/{len(r.repeats)}", "passed" if r.probe else "failed"] for r in runs]),
        "## Cost", "",
        *table(["model", f"the {planned} tasks", "a task, on average", "the whole run, with repeats and probe"],
               [[r.name, usd(r.cost), usd(r.cost / planned), usd(r.whole_cost)] for r in runs]),
        "What these runs cost at the prices of their day. Other tasks use other numbers of tokens.", "",
        "## Inputs", "",
        f"Protocol sha256 `{digest}`.", "",
        *table(["file", "sha256 of the file", "sha256 of the run's own results"], [[r.file, f"`{r.sha256}`", f"`{r.source}`"] for r in runs]),
    ]
    return "\n".join(out).rstrip("\n") + "\n"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        if argv[:1] == ["publish"]:
            publish(argv[1:])
            return 0
        return write_report(argv)
    except Refused as exc:
        print(f"routing_report: refused: {exc}", file=sys.stderr)
    except OSError as exc:
        print(f"routing_report: refused: {exc.filename}: {exc.strerror}", file=sys.stderr)
    return 1


def write_report(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Report what complete runs of several models on the same tasks support.")
    ap.add_argument("runs", nargs="+", type=Path, metavar="RUN.json")
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--out", type=Path, help="write the report here, in place of stdout")
    where.add_argument("--check", type=Path, help="exit 1 when this file is not the report these runs give")
    a = ap.parse_args(argv)
    found = collect(a.runs)
    say_unpriced(found[2])
    text = report(*found)
    if a.check:
        need(a.check.read_bytes().replace(b"\r\n", b"\n") == text.encode("utf-8"),
             f"{a.check.name} is not the report these runs give: generate it again with --out")
        print(f"routing_report: {a.check.name} is the report these {len(a.runs)} runs give")
    elif a.out:
        need(a.out.suffix == ".md", "--out must end in .md, so that it is never one of the runs")
        write(a.out, text, over=True)
        print(f"routing_report: written {a.out.name}")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
