#!/usr/bin/env python3
"""What complete calibration runs of several models on the SAME tasks support, for a person who decides about routing.

    python3 tools/routing_report.py RUN.json RUN.json... [--out FILE | --check FILE]

Reads the committed results of hosts/claude-anthropic/calibrate_claude.py, one file per model. It calls no model, reads no
key and changes no policy. Every number is counted again from the single attempts, every count stands beside its
denominator, and that denominator is the task list of the protocol the runs name by sha256 (PROTOCOL-*.json, or a copy named
protocol*.json beside a run), never the number of attempts found. Input that is damaged, incomplete or not comparable is
refused with a reason (exit 1); nothing is left out to make it fit."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from fractions import Fraction
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTOCOLS = ROOT / "hosts" / "grok" / "calibration-tasks"
MIN_TASKS, MIN_LOWER = 20, 0.80         # the owner's thresholds: fewer tasks say too little; the interval's lower end
Z, ALPHA = 1.959964, 0.05
MAX_BYTES = 16 << 20
GRADES = ("pass", "model-failure", "needs-review", "security-failure")
CUT = ("max_tokens", "refusal")         # no whole answer: the model's own failure, never graded
NAME = re.compile(r"claude-([a-z]+)-(\d+)-(\d+)")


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
    need(math.isfinite(v) and 0 <= v < 1e6, f"{what}: {key} is no amount of money")
    return Fraction(str(v))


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
    except (KeyError, TypeError):
        ok = False
    need(ok, "the protocol has no usable list of tasks and models")
    return p


def find_protocol(digest: str, beside: list[Path]) -> dict:
    places = [p for folder in dict.fromkeys(beside) for p in sorted(folder.glob("protocol*.json"))]
    for path in places + sorted(PROTOCOLS.glob("PROTOCOL-*.json")):
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                return usable(load(path)[0])
        except OSError:
            continue
    raise Refused(f"no protocol file with the runs' protocol-sha256 {digest}: put a copy beside the runs as protocol.json")


def records(m: dict, key: str, tasks: dict, wanted: list[str]) -> list[dict]:
    """The attempts or the repeats: one graded reply for each wanted task, no more and no fewer."""
    out = _get(m, key, list, "the model")
    ids = [_get(r, "task", str, f"{key}[{i}]") for i, r in enumerate(out)]
    need(len(set(ids)) == len(ids), f"{key}: a task is there twice")
    missing, extra = [t for t in wanted if t not in set(ids)], sorted(set(ids) - set(wanted))
    need(not missing and not extra, f"{key}: {len(missing)} of {len(wanted)} tasks are missing and {len(extra)} are not the protocol's")
    for r in out:
        what = f"{key}: {r['task']}"
        need(_get(r, "category", str, what) == tasks[r["task"]], f"{what}: its category is not the protocol's")
        outcome, finish = _get(r, "outcome", str, what), _get(r, "finish-reason", str, what)
        need(outcome in GRADES, f"{what}: outcome {ascii(outcome)} is no result of the model, so the run is not complete")
        need(finish == "end_turn" or finish in CUT and outcome == "model-failure", f"{what}: {ascii(finish)} does not go with {outcome}")
        need(_get(r, "passed", bool, what) == (outcome == "pass"), f"{what}: passed and outcome differ")
        need(_get(r, "settled", bool, what) and _get(r, "http-status", int, what) == 200, f"{what}: the call failed or was not settled")
        money(r, "cost-usd", what)
    return out


class Run:
    def __init__(self, path: Path, doc: dict, digest: str, protocol: dict):
        self.file, self.sha256 = path.name, digest
        self.source = sha(doc, "source-results-sha256", "the run")
        need(_get(doc, "complete", bool, "the run"), "the run is not complete")
        need(doc.get("execution-path-sha256") == protocol["execution-path-sha256"], "its execution path is not the protocol's")
        models = _get(doc, "models", dict, "the run")
        need(len(models) == 1, f"{len(models)} models in one run")
        (self.model, m), = models.items()
        need(self.model in protocol["models"], "its model is not one of the protocol's")
        need(_get(m, "complete", bool, "the model"), "the model's run is not complete")
        self.tasks = {t["id"]: t["category"] for t in protocol["task-order"]}
        self.attempts = {r["task"]: r for r in records(m, "attempts", self.tasks, list(self.tasks))}
        self.repeats = {r["task"]: r for r in records(m, "repeats", self.tasks, protocol["repeat-panel"]["tasks"])}
        probe = _get(m, "headroom", dict, "the model")
        self.probe = _get(probe, "passed", bool, "the headroom probe")
        self.cost = sum(money(r, "cost-usd", t) for t, r in self.attempts.items())
        self.whole_cost = (self.cost + sum(money(r, "cost-usd", t) for t, r in self.repeats.items())
                           + money(probe, "cost-usd", "the headroom probe"))
        self.matching = sum(r["passed"] == self.attempts[t]["passed"] for t, r in self.repeats.items())
        self.security = sorted({r["task"] for r in [*self.attempts.values(), *self.repeats.values()] if r["outcome"] == "security-failure"})
        self._as_stated(m)

    def _as_stated(self, m: dict) -> None:
        """The run's own summary must say what its attempts say: else one of the two was changed or damaged."""
        both = [*self.attempts.values(), *self.repeats.values()]
        for key, mine in (("passed", self.n("pass")), ("total", len(self.tasks)),
                          ("repeat-matching", self.matching), ("repeat-total", len(self.repeats))):
            need(_get(m, key, int, "the model") == mine, f"the summary's {key} is {m[key]}, the attempts give {mine}")
        by = _get(m, "by-category", dict, "the model")
        mine = {c: [self.n("pass", c), self.planned(c)] for c in self.tasks.values()}
        need(by == mine and all(type(n) is int for v in by.values() for n in v), "the summary's by-category is not what the attempts give")
        need(_get(m, "invalid-attempts", list, "the model") == [], "the run has invalid attempts")
        need(_get(m, "security-failures", list, "the model") == self.security, "the summary's security-failures are not the attempts'")
        need(_get(m, "needs-review", list, "the model") == sorted({r["task"] for r in both if r["outcome"] == "needs-review"}),
             "the summary's needs-review is not what the attempts give")
        cut = _get(m, "cut-replies", dict, "the model")
        head = _get(cut, "headroom-probe", bool, "cut-replies")
        need(_get(cut, "total", int, "cut-replies") == sum(r["finish-reason"] == "max_tokens" for r in both) + head,
             "the summary's cut-replies are not what the attempts give")
        need(abs(money(m, "cost-usd", "the model") - self.whole_cost) <= Fraction(1, 10**7), "the summary's cost-usd is not the sum of its calls")

    @property
    def name(self) -> str:
        m = NAME.fullmatch(self.model)
        return f"{m[1].capitalize()} {m[2]}.{m[3]}" if m else self.model

    def _of(self, category=None) -> list[dict]:
        return [r for r in self.attempts.values() if category in (None, r["category"])]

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
        return why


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
            raise Refused(f"{path.name}: {exc}")
        digests.append(docs[-1][3])
    need(len(set(digests)) == 1, "the runs are not comparable: they name different protocols (protocol-sha256), so not the same tasks "
         "under the same rules")
    protocol = find_protocol(digests[0], [p.parent for p in paths])
    runs = []
    for path, doc, digest, _ in docs:
        try:
            runs.append(Run(path, doc, digest, protocol))
        except Refused as exc:
            raise Refused(f"{path.name}: {exc}")
    for a, b in combinations(runs, 2):
        need(a.source != b.source and a.attempts != b.attempts, f"{a.file} and {b.file} are the same run given twice")
        need(a.model != b.model, f"{a.file} and {b.file} are two runs of one model: choosing between them is no comparison of models")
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
                   "proof that the models are equal: the tasks may be too easy to show a difference.")
    everyone = sum(all(r.attempts[t]["passed"] for r in runs) for t in runs[0].tasks)
    out.append(f"- Every model passed the same {everyone} of {runs[0].planned()} tasks; only the other {runs[0].planned() - everyone} can tell "
               "them apart.")
    worse = {id(b if w is a else a) for a, b, *_, w in better}
    fit = [r for r in runs if not r.fit() and id(r) not in worse]
    out += [f"- {with_counts(r)}: not proposed ({'; '.join(r.fit())})." for r in runs if r.fit()]
    fit.sort(key=lambda r: r.cost)
    if not fit:
        out.append("- **No proposal:** no model reaches the thresholds.")
    elif len(fit) > 1 and fit[0].cost == fit[1].cost:
        out.append("- **No proposal:** the cheapest models cost the same.")
    else:
        first = fit[0]
        out.append(f"- **Cost:** for the {first.planned()} tasks, " + ", ".join(f"{r.name} {usd(r.cost)}" for r in fit) + ".")
        out.append(f"- **Proposal, for a person to decide:** for tasks like these, try {first.name} first. {with_counts(first)}, "
                   + ("at the lowest cost." if len(fit) > 1 else "and is the only model left to propose."))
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
        *table(["model", "tasks", "attempted", "completed", "graded", "passed", "failed", "for a person to read", "passed / tasks", "95 % interval"],
               [[r.name, *c.values(), f"{c['passed']}/{c['tasks']}", " to ".join(pct(x) for x in wilson(c["passed"], c["tasks"]))]
                for r, c in zip(runs, counts)]),
        "- *tasks*: the protocol's list, the denominator of every rate. *Attempted*: a paid reply came. *Completed*: a whole answer, not cut at "
        "the token limit and not refused. *Graded*: the grader could judge it. *Failed*: everything attempted that did not pass, cut and "
        "refused replies included, but for those a person has to read, which count as not passed in every rate.",
        f"- A model is proposed only with at least {MIN_TASKS} tasks and a lower end of its interval of at least {pct(MIN_LOWER)}.", "",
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
    ap = argparse.ArgumentParser(description="Report what complete runs of several models on the same tasks support.")
    ap.add_argument("runs", nargs="+", type=Path, metavar="RUN.json")
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--out", type=Path, help="write the report here, in place of stdout")
    where.add_argument("--check", type=Path, help="exit 1 when this file is not the report these runs give")
    a = ap.parse_args(argv)
    try:
        text = report(*collect(a.runs))
        if a.check:
            need(a.check.read_bytes().replace(b"\r\n", b"\n") == text.encode("utf-8"),
                 f"{a.check.name} is not the report these runs give: generate it again with --out")
            print(f"routing_report: {a.check.name} is the report these {len(a.runs)} runs give")
        elif a.out:
            need(a.out.suffix == ".md", "--out must end in .md, so that it is never one of the runs")
            a.out.write_bytes(text.encode("utf-8"))
            print(f"routing_report: written {a.out.name}")
        else:
            print(text, end="")
    except Refused as exc:
        print(f"routing_report: refused: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"routing_report: refused: {exc.filename}: {exc.strerror}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
