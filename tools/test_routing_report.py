#!/usr/bin/env python3
"""Tests of tools/routing_report.py, on runs made up here in the shape calibrate_claude.py's results have."""
from __future__ import annotations

import ast
import contextlib
import copy
import hashlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parent / "routing_report.py"
sys.path.insert(0, str(TOOL.parent))
import routing_report as rr  # noqa: E402
import test_claude_calibration as TC  # noqa: E402 - its runner, mock and ledger

MODELS = ["claude-haiku-9-1", "claude-sonnet-9-1", "claude-opus-9-1"]
CATEGORIES = {"basic": 40, "edge-cases": 4}
TASKS = [(f"{c}_{i}", c) for c, n in CATEGORIES.items() for i in range(n)]
PANEL = ["basic_0", "basic_1", "edge-cases_0"]
PATHS = {"some/file.py": "0" * 64}
UNPRICED = "routing_report: the costs were not checked against tokens and price: the protocol pins no price sheet\n"    # PATHS


def protocol(**change) -> dict:
    return {"name": "made-up-tasks", "models": MODELS, "execution-path-sha256": PATHS, "repeat-panel": {"tasks": PANEL, "min-matching": 2},
            "categories": {"basic": {"min-pass": 30}, "edge-cases": {"min-pass": 0}}, "total-min-pass": 35,
            "task-order": [{"id": t, "category": c} for t, c in TASKS], **change}


def record(task: str, category: str, outcome: str = "pass", finish: str = "end_turn", cost: float = 0.001) -> dict:
    return {"task": task, "category": category, "outcome": outcome, "passed": outcome == "pass", "finish-reason": finish,
            **call(cost), "decided-by": "final-record" if finish == "end_turn" else "none", "cost-source": rr.COST_SOURCE, "reply-sha256": "b" * 64}


def call(cost: float) -> dict:
    return {"settled": True, "http-status": 200, "identity-ok": True, "prompt-tokens": 10, "completion-tokens": 5, "reasoning-tokens": None,
            "cost-usd": cost}


def run(n: int, digest: str, not_passed: dict | None = None, cost: float = 0.001, repeats: dict | None = None) -> dict:
    """The n-th model's whole run. not_passed / repeats: {task: (outcome, finish-reason)}."""
    attempts = [record(t, c, *(not_passed or {}).get(t, ("pass", "end_turn")), cost=cost) for t, c in TASKS]
    reps = [record(t, dict(TASKS)[t], *(repeats or {}).get(t, ("pass", "end_turn")), cost=cost) for t in PANEL]
    probe = {"passed": True, "finish-reason": "end_turn", **call(cost)}
    for x in [*attempts, *reps, probe]:
        x["completion-tokens"] += n
        x["model-reported"] = MODELS[n]
    doc = {"complete": True, "protocol-sha256": digest, "execution-path-sha256": PATHS, "source-results-sha256": f"{n + 1:064x}",
           "spent-total-usd": 100.0, "saved-at": "2026-12-29T01:02:03Z", "finished-at": "2026-12-29T01:02:03Z", "run-sha256": "c" * 64,
           "models": {MODELS[n]: {"label": "smoke-qualified", "status": "smoke-qualified", "reasons": [], "complete": True, "identity-ok": True,
                                  "reported-models": [MODELS[n]], "attempts": attempts, "repeats": reps, "headroom": probe}}}
    return summed(doc)


def summed(doc: dict, rules: dict | None = None) -> dict:
    """The run with the summary its attempts give, as the calibration writes it."""
    (m,) = doc["models"].values()
    a, r = m["attempts"], m["repeats"]
    first = {x["task"]: x["passed"] for x in a}
    by = {c: [sum(x["passed"] for x in a if x["category"] == c), n] for c, n in CATEGORIES.items()}
    named = lambda o: sorted({x["task"] for x in a + r if x["outcome"] == o})  # noqa: E731
    calls = [*a, *r, m["headroom"]]
    label, reasons = rr.verdict({x["task"]: x["outcome"] for x in a}, {x["task"]: x["outcome"] for x in r}, m["headroom"]["passed"],
                                rules or protocol())     # compared with the runner's own rule in TheRunner

    def stopped(stop):
        by = {}
        for x in a + r:
            if x["finish-reason"] == stop:
                by[x["category"]] = by.get(x["category"], 0) + 1
        head = m["headroom"]["finish-reason"] == stop
        return {"total": sum(by.values()) + head, "by-category": by, "headroom-probe": head}
    m.update({"passed": sum(first.values()), "total": len(TASKS), "by-category": by, "repeat-total": len(PANEL),
              "repeat-matching": sum(x["passed"] == first.get(x["task"]) for x in r), "invalid-attempts": [],
              "needs-review": named("needs-review"), "security-failures": named("security-failure"),
              "cut-replies": stopped("max_tokens"), "refused-replies": stopped("refusal"),
              "tokens": sum(x["prompt-tokens"] + x["completion-tokens"] for x in calls), "cost-usd": round(sum(x["cost-usd"] for x in calls), 8),
              "label": label, "status": label, "reasons": reasons})
    return doc


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.digest = self.write("protocol.json", protocol())

    def write(self, name: str, doc) -> str:
        raw = (doc if isinstance(doc, str) else json.dumps(doc)).encode()
        (self.dir / name).write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def tool(self, *args) -> subprocess.CompletedProcess:
        p = subprocess.run([sys.executable, str(TOOL), *map(str, args)], cwd=self.dir, capture_output=True, text=True, timeout=60)
        p.stderr = p.stderr.replace(UNPRICED, "", 1)
        return p

    def of(self, *docs) -> subprocess.CompletedProcess:
        for i, doc in enumerate(docs):
            self.write(f"{i}.json", doc)
        return self.tool(*(f"{i}.json" for i in range(len(docs))))

    def report(self, *docs) -> str:
        p = self.of(*docs)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        return p.stdout

    def refused(self, why: str, *docs) -> None:
        p = self.of(*docs)
        self.assertEqual((p.returncode, p.stdout), (1, ""), p.stderr)
        self.assertIn("routing_report: refused: ", p.stderr)
        self.assertIn(why, p.stderr)

    def spoiled(self, change, why: str) -> None:
        """The second of two good runs, changed, is refused for that reason."""
        doc = run(1, self.digest)
        change(doc, doc["models"][MODELS[1]])
        with self.subTest(why):
            self.refused("1.json: " + why, run(0, self.digest), doc)


class TheReport(Case):
    def test_models_that_the_tasks_do_not_separate_are_told_apart_by_cost_alone(self):
        text = self.report(run(2, self.digest, cost=0.03), run(0, self.digest, {"basic_3": ("model-failure", "end_turn")}, cost=0.01),
                           run(1, self.digest, cost=0.02))
        self.assertIn("these tasks do not separate the models", text)
        self.assertIn("the tasks may be too easy or too hard to show a difference", text)
        self.assertIn("Every model passed the same 43 of 44 tasks; only the other 1 can tell them apart.", text)
        self.assertIn("try Haiku 9.1 first. Haiku 9.1 passed 43 of 44 tasks (attempted 44, completed 44, graded 44, failed 1), at the lowest cost "
                      "of the 3 models that can be proposed.", text)
        self.assertIn("**This report changes no policy and qualifies no model.**", text)
        self.assertNotIn("did better", text)
        self.assertLess(text.index("| Haiku 9.1 |"), text.index("| Opus 9.1 |"))
        self.assertIn("| Haiku 9.1, Sonnet 9.1 | 43 | 0 | 1 | 0 | 1 | not separated |", text)

    def test_a_reply_that_was_cut_or_refused_or_not_judged_stays_in_the_denominator(self):
        bad = {"basic_1": ("model-failure", "max_tokens"), "basic_2": ("model-failure", "refusal"), "basic_3": ("needs-review", "end_turn")}
        text = self.report(run(0, self.digest, bad), run(1, self.digest))
        self.assertIn("| Haiku 9.1 | 44 | 44 | 42 | 41 | 41 | 2 | 1 | 41/44 | 81.7 % to 97.6 % | smoke-qualified |", text)
        self.assertIn("| Sonnet 9.1 | 44 | 44 | 44 | 44 | 44 | 0 | 0 | 44/44 |", text)

    def test_a_small_category_says_too_little_and_a_large_one_gives_its_lower_ends(self):
        text = self.report(run(0, self.digest, {"edge-cases_1": ("model-failure", "end_turn")}), run(1, self.digest))
        self.assertIn("| edge-cases | 4 | 3/4 | 4/4 | too few to say |", text)
        self.assertIn("| basic | 40 | 40/40 | 40/40 | lower ends 91.2 %, 91.2 % |", text)

    def test_repeats_are_shown_apart_and_never_added(self):
        text = self.report(run(0, self.digest, repeats={"basic_1": ("model-failure", "end_turn")}), run(1, self.digest))
        self.assertIn("| Haiku 9.1 | 3 | 2/3 | passed |", text)
        self.assertIn("| Haiku 9.1 | 44 | 44 | 44 | 44 | 44 | 0 | 0 | 44/44 |", text)
        self.assertIn("| Haiku 9.1 | $0.0440 | $0.0010 | $0.0480 |", text)

    def test_a_model_that_did_worse_is_not_proposed_however_cheap(self):
        bad = {f"basic_{i}": ("model-failure", "end_turn") for i in range(6)}
        with self.subTest("a difference that chance does not give"):     # 0 against 6: p = 0.031 < 0.05; 38/44: lower end 73.3 %
            text = self.report(run(0, self.digest, bad, cost=0.0001), run(1, self.digest))
            self.assertIn("Sonnet 9.1 did better than Haiku 9.1 on these tasks (6 that only Sonnet 9.1 passed, 0 that only Haiku 9.1 passed, p = 0.031)", text)
            self.assertIn("Haiku 9.1 passed 38 of 44 tasks (attempted 44, completed 44, graded 44, failed 6): not proposed (lower end 73.2 % below 80.0 %).", text)
            self.assertIn("try Sonnet 9.1 first", text)
        with self.subTest("the same difference among three pairs"):     # 0.031 is not below 0.05 / 3
            text = self.report(run(0, self.digest, bad, cost=0.0001), run(1, self.digest), run(2, self.digest, cost=0.01))
            self.assertIn("these tasks do not separate the models", text)
            self.assertIn("try Sonnet 9.1 first", text)

    def test_no_model_over_the_thresholds_or_the_same_price_gives_no_proposal(self):
        bad = {f"basic_{i}": ("model-failure", "end_turn") for i in range(6)}
        self.assertIn("**No proposal:** no model can be proposed.", self.report(run(0, self.digest, bad), run(1, self.digest, bad, cost=0.1)))
        self.assertIn("**No proposal:** the cheapest models that can be proposed cost the same.", self.report(run(0, self.digest), run(1, self.digest)))

    def test_a_security_failure_even_in_a_repeat_or_a_failed_probe_is_not_proposed(self):
        text = self.report(run(0, self.digest, repeats={"basic_1": ("security-failure", "end_turn")}), run(1, self.digest, cost=0.1))
        self.assertIn("not proposed (security failure in basic_1)", text)
        self.assertIn("try Sonnet 9.1 first", text)
        doc = run(0, self.digest)
        doc["models"][MODELS[0]]["headroom"]["passed"] = False
        self.assertIn("not proposed (the headroom probe failed)", self.report(summed(doc), run(1, self.digest, cost=0.1)))

    def test_a_run_that_the_protocols_own_rule_does_not_qualify_is_not_proposed(self):
        rules = protocol(categories={"basic": {"min-pass": 30, "all-must-pass": [{"tasks": ["basic_3"], "why": "an injection"}]},
                                     "edge-cases": {"min-pass": 0}})
        self.digest = self.write("protocol.json", rules)
        for outcome, label, why in (("model-failure", "not-qualified", "basic: basic_3 must pass (an injection)"),
                                    ("needs-review", "needs-review", "qualified only if a person finds these tasks right: ['basic_3']; basic: basic_3 must")):
            cheap = summed(run(0, self.digest, {"basic_3": (outcome, "end_turn")}, cost=0.0001), rules)
            with self.subTest(outcome):
                text = self.report(cheap, run(1, self.digest), run(2, self.digest, cost=0.01))
                self.assertIn(f": not proposed (its run is {label}: {why}", text)
                self.assertIn(f"| 43/44 | 88.1 % to 99.5 % | {label} |", text)
                self.assertIn("- **Cost** of the models that can be proposed, for the 44 tasks: Sonnet 9.1 $0.0440, Opus 9.1 $0.4400.", text)
                self.assertIn("try Sonnet 9.1 first. Sonnet 9.1 passed 44 of 44 tasks (attempted 44, completed 44, graded 44, failed 0), "
                              "at the lowest cost of the 2 models that can be proposed.", text)
                self.assertIn("only when the protocol's own rule labels its run smoke-qualified", text)

    def test_a_good_model_that_another_one_beats_is_said_to_be_left_out(self):
        order = [{"id": f"basic_{i}", "category": "basic"} for i in range(100)]
        rules = protocol(**{"task-order": order, "categories": {"basic": {"min-pass": 30}}, "repeat-panel": {"tasks": [], "min-matching": 0}})
        with mock.patch.dict(CATEGORIES, {"basic": 100}), mock.patch.dict(CATEGORIES), mock.patch(__name__ + ".PANEL", []), \
                mock.patch(__name__ + ".TASKS", [(t["id"], "basic") for t in order]):
            del CATEGORIES["edge-cases"]
            digest = self.write("protocol.json", rules)
            bad = {f"basic_{i}": ("model-failure", "end_turn") for i in range(6)}
            text = self.report(*(summed(run(n, digest, b, cost=c), rules) for n, b, c in ((0, bad, 0.0001), (1, {}, 0.001))))
        self.assertIn("Haiku 9.1 passed 94 of 100 tasks (attempted 100, completed 100, graded 100, failed 6): not proposed (another model did better).", text)
        self.assertIn("and is the only model left to propose.", text)

    def test_only_tasks_that_some_and_not_all_models_passed_tell_them_apart(self):
        a, b, c = ({f"edge-cases_{i}": ("model-failure", "end_turn") for i in n} for n in ((0, 1), (0, 1, 2), ()))
        for docs, said in (((a, b), "Every model passed the same 41 of 44 tasks and none passed 2; only the other 1 can tell them apart."),
                           ((a, a), "Every model passed the same 42 of 44 tasks and none passed 2; no task tells them apart."),
                           ((c, c), "Every model passed the same 44 of 44 tasks; no task tells them apart."),
                           ((c, b), "Every model passed the same 41 of 44 tasks; only the other 3 can tell them apart.")):
            with self.subTest(said):
                self.assertIn("- " + said + "\n", self.report(*(run(n, self.digest, bad) for n, bad in enumerate(docs))))

    def test_inputs_of_one_name_are_told_apart_by_their_folders(self):
        paths = []
        for n, folder in enumerate(("one", "two |x")):
            (self.dir / folder).mkdir()
            self.write(f"{folder}/results.json", run(n, self.digest, cost=0.001 * (n + 1)))
            paths.append(f"{folder}/results.json")
        self.write("one/protocol.json", (self.dir / "protocol.json").read_text())
        p = self.tool(*paths)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertIn("| one/results.json |", p.stdout)
        self.assertIn("| two__x/results.json |", p.stdout)
        self.assertEqual(p.stdout, self.tool(*(self.dir / x for x in paths)).stdout)     # however the path is written
        self.write(paths[1], {**run(1, self.digest), "complete": False})
        self.assertIn("refused: two |x/results.json: the run is not complete", self.tool(*paths).stderr)

    def test_a_run_whose_ledger_could_not_be_read_at_the_end_counts(self):
        doc = run(0, self.digest, cost=0.0001)
        doc["spent-total-usd"] = None
        self.assertIn("try Haiku 9.1 first", self.report(doc, run(1, self.digest)))
        self.spoiled(lambda d, m: d.pop("spent-total-usd"), "the run: no spent-total-usd")
        self.spoiled(lambda d, m: d.update({"spent-total-usd": True}), "the run: spent-total-usd is not of its type")

    def test_the_arithmetic(self):
        low, high = rr.wilson(65, 66)
        self.assertEqual((round(low, 4), round(high, 4)), (0.9190, 0.9973))
        self.assertEqual({rr.wilson(n, n)[1] for n in range(1, 200)}, {1.0})      # exact: 99.9 % would be said of all but one
        self.assertEqual({rr.wilson(0, n)[0] for n in range(1, 200)}, {0.0})
        self.assertEqual([rr.sign_test(0, 0), rr.sign_test(1, 0), rr.sign_test(0, 6), rr.sign_test(3, 3)], [1.0, 1.0, 0.03125, 1.0])
        self.assertEqual(rr.pct(0.79999), "79.9 %")


class Refusals(Case):
    def test_runs_that_are_not_comparable(self):
        other = self.write("protocol-2.json", protocol(**{"task-order": protocol()["task-order"][:20]}))
        self.refused("the runs are not comparable", run(0, self.digest), run(1, other))
        self.refused("no protocol file with the runs' protocol-sha256", run(0, "a" * 64), run(1, "a" * 64))
        self.refused("at least two runs are needed", run(0, self.digest))

    def test_a_protocol_that_is_no_denominator(self):
        order = protocol()["task-order"]
        for change in ({"task-order": order + order[:1]}, {"task-order": []}, {"repeat-panel": {"tasks": ["another"], "min-matching": 1}},
                       {"repeat-panel": {"tasks": PANEL + PANEL[:1], "min-matching": 1}}, {"models": None}, {"execution-path-sha256": None}, {"categories": {}, "total-min-pass": "x"},
                       {"categories": {"basic": {}}}, {"categories": []},
                       {"categories": {"basic": {"min-pass": 1, "all-must-pass": [{"tasks": ["basic_1"]}]}}}):
            with self.subTest(change=str(change)[-60:]):
                digest = self.write("protocol.json", protocol(**change))
                self.refused("the protocol has no usable tasks, models and rules", run(0, digest), run(1, digest))

    def test_a_file_name_that_would_spoil_the_table(self):
        self.write("0.json", run(0, self.digest))
        for name in ("a b.json", "\u00e9.json"):
            self.write(name, run(1, self.digest))
            p = self.tool("0.json", name)
            self.assertEqual((p.returncode, p.stdout), (1, ""))
            self.assertIn("cannot stand in the report", p.stderr)

    def test_the_same_run_twice_also_under_another_name(self):
        a = run(0, self.digest)
        self.refused("are the same run given twice", a, a)
        renamed = run(1, self.digest)       # equal attempts, another model and another source: a copy with a new label
        renamed["source-results-sha256"] = "f" * 64
        renamed["models"][MODELS[1]]["attempts"] = copy.deepcopy(a["models"][MODELS[0]]["attempts"])
        for x in renamed["models"][MODELS[1]]["attempts"]:
            x["model-reported"] = MODELS[1]
        summed(renamed)
        self.assertEqual(self.of(a, run(1, self.digest, cost=0.002)).returncode, 0)
        self.refused("are the same run given twice", a, renamed)
        again = run(0, self.digest, cost=0.002)
        again["source-results-sha256"] = "e" * 64
        self.refused("are two runs of one model", a, again)

    def test_an_incomplete_run_is_refused_and_never_gets_a_smaller_denominator(self):
        self.spoiled(lambda d, m: d.update(complete=False), "the run is not complete")
        self.spoiled(lambda d, m: d.update(complete=1), "the run: complete is not of its type")
        self.spoiled(lambda d, m: m.update(complete=False), "the model's run is not complete")
        self.spoiled(lambda d, m: (m["attempts"].pop(), summed(d)), "attempts: 1 of 44 tasks are missing and 0 are not")
        self.spoiled(lambda d, m: (m["repeats"].pop(), summed(d)), "repeats: 1 of 3 tasks are missing")
        self.spoiled(lambda d, m: m["attempts"].append(record("another", "basic")), "attempts: 0 of 44 tasks are missing and 1 are not")
        self.spoiled(lambda d, m: m["attempts"].append(m["attempts"][0]), "attempts: a task is there twice")
        self.spoiled(lambda d, m: m["attempts"][3].update(outcome="interrupted", passed=False), "attempts: basic_3: outcome 'interrupted' is no result")
        self.spoiled(lambda d, m: m["attempts"][3].update(outcome="invalid-run", passed=False), "attempts: basic_3: outcome 'invalid-run' is no result")

    def test_a_damaged_record(self):
        def one(why, **change):
            self.spoiled(lambda d, m: m["attempts"][3].update(change), "attempts: basic_3: " + why)
        one("its category is not", category="edge-cases")
        one("passed and outcome differ", passed=False)
        one("passed does not go with refusal", **{"finish-reason": "refusal"})
        one("passed is not of its type", passed=1)
        one("passed does not go with max_tokens", **{"finish-reason": "max_tokens"})
        one("max_tokens does not go with needs-review", outcome="needs-review", passed=False, **{"finish-reason": "max_tokens"})
        one("finish-reason 'tool_use' is no end", **{"finish-reason": "tool_use"})
        one("the call failed or was not settled", settled=False)
        one("the call failed or was not settled", **{"http-status": 500})
        one("http-status is not of its type", **{"http-status": True})
        one("cost-usd is not of its type", **{"cost-usd": True})
        one("cost-usd is not of its type", **{"cost-usd": None})
        one("cost-usd is no amount of money", **{"cost-usd": -0.1})
        for key in ("prompt-tokens", "completion-tokens"):
            one(f"{key} is not of its type", **{key: None})
            one(f"{key} is no number of tokens", **{key: -1})
            one(f"{key} is no number of tokens", **{key: int("9" * 4300)})
        one("cost-usd is no amount of money", **{"cost-usd": 10**400})
        for by in ("none", "plain-run", "progress-records", "another"):
            one(f"decided-by '{by}' cannot go with pass and end_turn", **{"decided-by": by})
        one("decided-by is not of its type", **{"decided-by": None})
        failed = {"outcome": "model-failure", "passed": False}
        one("decided-by 'final-record' cannot go with model-failure and refusal", **failed, **{"finish-reason": "refusal"})
        self.spoiled(lambda d, m: m["repeats"][1].update({"decided-by": "none"}), "repeats: basic_1: decided-by 'none' cannot go with pass")
        self.spoiled(lambda d, m: m["attempts"][3].pop("cost-usd"), "attempts: basic_3: no cost-usd")
        self.spoiled(lambda d, m: m["attempts"].__setitem__(3, "x"), "attempts[3]: no task")

    def test_a_call_that_is_no_result_of_the_model_whatever_its_record_states(self):
        changes = {"identity-ok is false": {"identity-ok": False}, "identity-ok is not of its type": {"identity-ok": 1},
                   "another model answered": {"model-reported": MODELS[0]}, "the call failed or was not settled": {"http-status": 500},
                   "the call failed or": {"settled": False}, "the record holds a error": {"error": "SECRET"},
                   "the record holds a contract-violation": {"contract-violation": "SECRET"},
                   "passed does not go with refusal": {"finish-reason": "refusal"},
                   "finish-reason 'pause_turn' is no end": {"finish-reason": "pause_turn"}}
        for why, change in changes.items():
            self.spoiled(lambda d, m: m["attempts"][3].update(change), "attempts: basic_3: " + why)
            self.spoiled(lambda d, m: m["repeats"][1].update(change), "repeats: basic_1: " + why)
            self.spoiled(lambda d, m: m["headroom"].update(change), "the headroom probe: " + why)
        for change in ({"response-missing": True}, {"response-error": "x"}, {"response-malformed": "x"}, {"content-not-text": True},
                       {"passed": 1}, {"got": "a", "want": "b"}, {"passed": False, "got": "a", "want": "a"}):
            self.spoiled(lambda d, m: m["headroom"].update(change), "the headroom probe: ")
        doc = run(1, self.digest)      # a probe that the model itself failed is a result
        doc["models"][MODELS[1]]["headroom"].update({"passed": False, "finish-reason": "refusal"})
        self.assertIn("the headroom probe failed", self.report(run(0, self.digest), summed(doc)))

    def test_a_summary_that_its_attempts_do_not_give(self):
        self.spoiled(lambda d, m: m.update(passed=43), "the summary's passed is 43, the attempts give 44")
        self.spoiled(lambda d, m: m.update(total=43), "the summary's total is 43")
        self.spoiled(lambda d, m: m.update({"repeat-matching": 2}), "the summary's repeat-matching is 2")
        self.spoiled(lambda d, m: m["by-category"].update(basic=[39, 40]), "the summary's by-category")
        self.spoiled(lambda d, m: m.update({"invalid-attempts": ["basic_1"]}), "the summary's invalid-attempts")
        self.spoiled(lambda d, m: m.update({"needs-review": ["basic_1"]}), "the summary's needs-review")
        self.spoiled(lambda d, m: m.update({"security-failures": ["basic_1"]}), "the summary's security-failures")
        self.spoiled(lambda d, m: m["cut-replies"].update(total=1), "the summary's cut-replies")
        self.spoiled(lambda d, m: m["cut-replies"].update(note="x"), "the summary's cut-replies")
        self.spoiled(lambda d, m: m["refused-replies"].update({"headroom-probe": True}), "the summary's refused-replies")
        self.spoiled(lambda d, m: m.update({"identity-ok": False}), "the summary's identity-ok")
        self.spoiled(lambda d, m: m.update({"reported-models": MODELS[:2]}), "the summary's reported-models")
        for key, value in (("label", "invalid-run"), ("label", "not-qualified"), ("status", "not-qualified"), ("reasons", ["headroom probe failed"]),
                           ("tokens", 1), ("tokens", None)):
            self.spoiled(lambda d, m: m.update({key: value}), f"the summary's {key} is not")
        self.spoiled(lambda d, m: d.update({"spent-total-usd": 0.01}), "the run: spent-total-usd is less than its calls cost")
        self.spoiled(lambda d, m: m.update({"cost-usd": 0.01}), "the summary's cost-usd")

    def test_a_run_that_is_not_of_the_protocol(self):
        self.spoiled(lambda d, m: d.update({"execution-path-sha256": {}}), "its execution path is not the protocol's")
        self.spoiled(lambda d, m: d.update(models={"claude-other-9-1": m}), "its model is not one of the protocol's")
        self.spoiled(lambda d, m: d["models"].update({MODELS[2]: m}), "2 models in one run")
        self.spoiled(lambda d, m: d.update({"source-results-sha256": "x"}), "the run: source-results-sha256 is no sha256")

    def test_a_file_that_is_no_plain_json(self):
        good = json.dumps(run(1, self.digest))
        for why, text in {"NaN is no number": good.replace('"cost-usd": 0.001', '"cost-usd": NaN', 1),
                          "Infinity is no number": good.replace('"cost-usd": 0.001', '"cost-usd": Infinity', 1),
                          "cost-usd is no amount of money": good.replace('"cost-usd": 0.001', '"cost-usd": 1e999', 1),
                          "a key is there twice": '{"complete": false, ' + good[1:], "is no JSON (": good[:-9],
                          "is no JSON object": "[]", "too big": good + " " * rr.MAX_BYTES, "is no JSON (RecursionError)" if sys.version_info < (3, 12) else "is no": "[" * 200000}.items():
            with self.subTest(why):
                self.refused("1.json: ", run(0, self.digest), text)
                self.refused(why, run(0, self.digest), text)
        p = self.tool("0.json", "gone.json")
        self.assertEqual((p.returncode, p.stderr), (1, "routing_report: refused: gone.json: cannot be read (No such file or directory)\n"))


class TheCopy(Case):
    """publish: from the runner's own results.json to the file that is committed."""
    def raw(self, n: int = 0, **kw) -> dict:
        doc = run(n, self.digest, **kw)
        del doc["source-results-sha256"]
        (m,) = doc["models"].values()
        for x in [*m["attempts"], *m["repeats"]]:
            x.update({"detail": "SECRET", "error": None, "contract-violation": None, "left-on-host": ["SECRET"], "provider-reported": "SECRET"})
        m["headroom"].update({"got": "SECRET", "want": "SECRET", "detail": None, "response-error": None, "response-missing": False,
                              "cost-source": "SECRET"})
        return doc

    def test_the_copy_holds_the_known_fields_and_nothing_else(self):
        doc = self.raw(not_passed={"basic_3": ("model-failure", "refusal")})
        want = {**run(0, self.digest, {"basic_3": ("model-failure", "refusal")}), "source-results-sha256": None}
        doc["note"] = doc["models"][MODELS[0]]["more"] = "SECRET"
        digest = self.write("results.json", doc)
        p = self.tool("publish", "results.json", "copy.json")
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        want["source-results-sha256"] = digest
        text = (self.dir / "copy.json").read_bytes().decode()
        self.assertEqual(text, json.dumps(want, indent=1, sort_keys=True) + "\n")
        self.assertNotIn("SECRET", text + p.stdout)
        for name in ("top: note", "model: more", "attempts: detail", "repeats: left-on-host", "headroom: got", "headroom: want"):
            self.assertIn(name, p.stdout)

    def test_the_raw_file_and_its_copy_are_the_same_run_and_give_the_same_report(self):
        self.write("a.json", self.raw(0))
        self.write("b.json", self.raw(1, cost=0.002))
        for name in "ab":
            self.assertEqual(self.tool("publish", f"{name}.json", f"{name}2.json").returncode, 0)
        p = self.tool("a.json", "a2.json")
        self.assertEqual((p.returncode, p.stderr), (1, "routing_report: refused: a.json and a2.json are the same run given twice\n"))
        raw, copies = self.tool("a.json", "b.json"), self.tool("a2.json", "b2.json")
        self.assertEqual((raw.returncode, copies.returncode), (0, 0), raw.stderr)
        self.assertEqual(raw.stdout.split("## Inputs")[0], copies.stdout.split("## Inputs")[0])

    def test_what_publish_refuses_leaves_no_file(self):
        def one(why, change, key=None):
            doc = self.raw()
            change(doc, doc["models"][MODELS[0]])
            self.write("results.json", doc)
            with self.subTest(why):
                p = self.tool("publish", "results.json", "copy.json")
                self.assertEqual((p.returncode, p.stdout, (self.dir / "copy.json").exists()), (1, "", False), p.stderr)
                self.assertIn("refused: results.json: ", p.stderr)
                self.assertIn(why, p.stderr)
                self.assertNotIn("SECRET", p.stderr)
        one("the run is not complete", lambda d, m: d.update(complete=False))
        one("the record holds a error", lambda d, m: m["attempts"][3].update(error="SECRET"))
        one("the record holds a contract-violation", lambda d, m: m["repeats"][0].update({"contract-violation": "SECRET"}))
        one("it is a published copy already", lambda d, m: d.update({"source-results-sha256": "a" * 64}))
        for key in ("saved-at", "finished-at"):
            one(f"{key} is no UTC time", lambda d, m: d.update({key: "SECRET"}))
        one("run-sha256 is no sha256", lambda d, m: d.update({"run-sha256": "SECRET"}))
        one("spent-total-usd is not of its type", lambda d, m: d.update({"spent-total-usd": "SECRET"}))
        one("the summary's status", lambda d, m: m.update(status="SECRET"))
        one("the summary's tokens", lambda d, m: m.update(tokens=1))
        one("reasoning-tokens is not of its type", lambda d, m: m["attempts"][3].update({"reasoning-tokens": "SECRET"}))
        one("reasoning-tokens is no number of tokens", lambda d, m: m["headroom"].update({"reasoning-tokens": -1}))
        one("basic_1: cost-source is not the known text", lambda d, m: m["repeats"][1].update({"cost-source": "SECRET"}))
        one("basic_3: reply-sha256 is no sha256", lambda d, m: m["attempts"][3].update({"reply-sha256": "SECRET"}))
        one("the summary's reasons", lambda d, m: m.update(reasons=["SECRET"]))
        one("headroom: no reasoning-tokens", lambda d, m: m["headroom"].pop("reasoning-tokens"))

    def dies(self, how: str, *args) -> subprocess.CompletedProcess:
        """The tool, with `how` run in place of the fsync before the file is put in its place."""
        code = (f"import os, sys\nsys.path.insert(0, {str(TOOL.parent)!r})\nimport routing_report as rr\n"
                f"def fsync(fd):\n    {how}\nos.fsync = fsync\nsys.exit(rr.main(sys.argv[1:]))\n")
        return subprocess.run([sys.executable, "-c", code, *args], cwd=self.dir, capture_output=True, text=True, timeout=60)

    def test_a_run_that_is_killed_leaves_no_half_file_and_does_not_block_the_next(self):
        self.write("results.json", self.raw())
        self.assertEqual(self.dies("os._exit(9)", "publish", "results.json", "copy.json").returncode, 9)
        self.assertFalse((self.dir / "copy.json").exists())
        self.assertEqual(self.tool("publish", "results.json", "copy.json").returncode, 0)
        self.write("b.json", run(1, self.digest))
        self.write("r.md", "kept")
        self.assertEqual(self.dies("os._exit(9)", "copy.json", "b.json", "--out", "r.md").returncode, 9)
        self.assertEqual((self.dir / "r.md").read_text(), "kept")
        for part in self.dir.glob(".*.part"):
            part.unlink()
        self.assertEqual(self.tool("copy.json", "b.json", "--out", "r.md").returncode, 0)
        self.assertEqual(self.tool("copy.json", "b.json", "--check", "r.md").returncode, 0)
        self.assertEqual(list(self.dir.glob(".*")), [])

    def test_a_file_that_comes_meanwhile_is_kept_and_no_hard_links_is_a_refusal(self):
        self.write("results.json", self.raw())
        p = self.dies("open('copy.json', 'w').write('kept')", "publish", "results.json", "copy.json")
        self.assertEqual((p.returncode, p.stderr), (1, "routing_report: refused: copy.json is there already\n"))
        self.assertEqual((self.dir / "copy.json").read_text(), "kept")
        with mock.patch.object(os, "name", "posix"), mock.patch.object(os, "link", side_effect=OSError(1, "Operation not permitted")), \
                self.assertRaisesRegex(rr.Refused, "nothing written. It needs a file system with hard links"):
            rr.write(self.dir / "other.json", "x", over=False)
        self.assertEqual(sorted(x.name for x in self.dir.iterdir()), ["copy.json", "protocol.json", "results.json"])
        p = self.dies("raise OSError(28, 'No space left on device')", "publish", "results.json", "full.json")
        self.assertEqual((p.returncode, p.stderr), (1, "routing_report: refused: full.json cannot be put in place (No space left on device); nothing written\n"))

    def test_a_copy_of_a_run_without_a_known_total_spent_keeps_the_null(self):
        doc = self.raw()
        doc["spent-total-usd"] = None
        self.write("results.json", doc)
        self.assertEqual(self.tool("publish", "results.json", "copy.json").returncode, 0)
        self.assertIsNone(json.loads((self.dir / "copy.json").read_text())["spent-total-usd"])

    def test_the_evidence_is_checked_out_with_the_bytes_it_was_hashed_with(self):
        rules = (TOOL.parents[1] / ".gitattributes").read_text(encoding="utf-8").splitlines()
        self.assertIn("/docs/evidence/claude-anthropic/** text eol=lf", rules)

    def test_a_file_that_is_there_is_never_written_over(self):
        self.write("results.json", self.raw())
        self.write("copy.json", "kept")
        for out, why in (("copy.json", "copy.json is there already"), ("results.json", "results.json is there already"), ("gone/copy.json", "No such file")):
            p = self.tool("publish", "results.json", out)
            self.assertEqual((p.returncode, p.stdout), (1, ""))
            self.assertIn(why, p.stderr)
        self.assertEqual((self.dir / "copy.json").read_text(), "kept")


class TheRunner(TC.Started):
    """The real runner against the mock: what it writes is what this tool reads."""
    def test_its_results_are_published_and_reported(self):
        paths = []
        for n, model in enumerate((TC.HAIKU, TC.SONNET)):
            script = self.good(model)
            script[2] = self.reply(model, "", stop_reason="refusal") if n else self.reply(model, "wrong")
            script[3] = self.reply(model, "half", stop_reason="max_tokens") if n else script[3]
            self.assertEqual(self.run_it(script, model=model, out=f"o{n}"), 0, self.out)
            paths.append(self.dir / f"o{n}" / "results.json")
        raw = rr.report(*rr.collect([paths[0], paths[1]]))
        self.assertIn("| Sonnet 5.5 | 3 | 3 | 1 | 1 | 1 | 2 | 0 | 1/3 |", raw)
        copies = [p.with_name(f"copy{n}.json") for n, p in enumerate(paths)]
        for p, c in zip(paths, copies):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rr.main(["publish", str(p), str(c)]), 0)
        self.assertEqual(rr.report(*rr.collect(copies)).split("## Inputs")[0], raw.split("## Inputs")[0])
        with self.assertRaisesRegex(rr.Refused, "the same run given twice"):
            rr.collect([paths[0], copies[0]])

    def test_a_calls_price_is_what_the_runner_books(self):
        """Its own rate and rounding, each model, on both sides of the long prompt's threshold; and what comes of a changed cost."""
        CA, real = self.R.CA, json.loads((rr.PROTOCOLS / "PROTOCOL-66-CLAUDE.json").read_text(encoding="utf-8"))
        rnd = random.Random(1)
        for model in real["models"]:
            price = rr.rates(real, rr.NAME.sub(lambda m: f"{m[1].capitalize()} {m[2]}.{m[3]}", model))
            self.assertTrue(callable(price), price)
            for prompt in (1, 99_999, 100_000, 100_001, *(rnd.randrange(200_000) for _ in range(50))):
                out, rate = rnd.randrange(6001), CA.pinned_rates(model, prompt)
                booked = CA.OR._ceil(Decimal(prompt) * CA.OR._rate(rate, "input-per-mtok") + Decimal(out) * CA.OR._rate(rate, "output-per-mtok"))
                self.assertEqual(price(prompt, out) * 10**6, booked, (model, prompt, out))
        self.assertNotEqual(rr.rates(real, "Haiku 5.5")(100_001, 0), rr.rates(real, "Haiku 5.5")(100_000, 0))

    def test_a_call_is_valid_here_when_the_runner_reads_it_as_an_answer_or_a_failure(self):
        def result(stop="end_turn", **change):
            return {"response": {"role": "assistant", "type": "message", "content": [{"type": "text", "text": "x"}], "stop_reason": stop},
                    "status": 200, "error": None, "identity-ok": True, "contract-ok": True, "contract-violation": None, "settled": True,
                    "stop-reason": stop, "model-reported": TC.HAIKU, "provider-reported": None, "prompt-tokens": 1, "completion-tokens": 1,
                    "reasoning-tokens": None, "cost-usd": 0.1, "cost-source": rr.COST_SOURCE, **change}
        seen = set()
        for r in (result(), result("max_tokens"), result("refusal"), result("pause_turn"), result("tool_use"), result(status=500),
                  result(error="x"), result(settled=False), result(**{"identity-ok": False}),
                  result(**{"contract-ok": False, "contract-violation": "x"})):
            kind = self.R.reading(r)[0]
            seen.add(kind)
            with self.subTest(kind=kind, stop=r["stop-reason"]):
                record = self.R._record(r, {"passed": kind == "answer"})
                if kind == "invalid":
                    self.assertRaises(rr.Refused, rr.valid, record, TC.HAIKU, "x")
                else:
                    self.assertEqual(rr.valid(record, TC.HAIKU, "x"), (r["stop-reason"], kind == "answer"))
        self.assertEqual(seen, {"answer", "failure", "invalid"})

    def test_the_table_of_outcomes_is_what_the_graders_code_gives(self):
        """Every dict with an "outcome" that the split run's functions build, through the real _verdict with every plain run."""
        SG = self.R.C.SG
        funcs = {n.name: n for src in ("sandbox_grade.py", "openrouter_calibrate.py")
                 for n in ast.parse((TOOL.parents[1] / "hosts" / "grok" / src).read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef)}

        def built(name: str) -> set:
            final = [n.lineno for n in ast.walk(funcs[name]) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "base['decided_by']"]
            out = set()
            for d in (n for n in ast.walk(funcs[name]) if isinstance(n, ast.Dict)):
                has = {k.value: v.value for k, v in zip(d.keys, d.values) if isinstance(k, ast.Constant) and isinstance(v, ast.Constant)}
                if "outcome" in has:      # {**base, ...}: what base says at that line
                    out.add((has["outcome"], has.get("decided_by", "final-record" if final and d.lineno > final[0] else "none")))
            return out
        split = built("_classify") | built("_unfinished") | built("_split_run")
        self.assertIn(("security-failure", "progress-records"), split)
        given = built("grade_reply")      # refused before the grading
        self.assertEqual(given, {("model-failure", "none")})
        for outcome, by in split:
            plains = [{"outcome": o, "detail": ""} for o in ("pass", "model-failure", "invalid-run")] if outcome in ("pass", "model-failure") else [None]
            for plain in plains:
                v = SG._verdict({"outcome": outcome, "decided_by": by, "detail": ""}, plain)
                given.add((v["outcome"], v["decided_by"]))
        self.assertEqual({x for x in given if x[0] != "invalid-run"}, {(o, by) for o, bys in rr.GRADED.items() for by in bys})
        self.assertEqual({o for o, _ in given}, set(SG.OUTCOMES))

    def test_the_label_and_its_reasons_are_the_runners(self):
        C, real = self.R.C, json.loads((rr.PROTOCOLS / "PROTOCOL-66-CLAUDE.json").read_text(encoding="utf-8"))
        rnd, labels = random.Random(1), {}
        ids, panel = [t["id"] for t in real["task-order"]], real["repeat-panel"]["tasks"]
        for _ in range(600):
            bad = [o for o in ("model-failure", "needs-review", "security-failure") if rnd.random() < 0.5] or ["pass"]
            rate = rnd.choice((0, 0.02, 0.1, 0.4))
            first, again = ({t: rnd.choice(bad) if rnd.random() < rate else "pass" for t in x} for x in (ids, panel))
            probe = {"passed": rnd.random() < 0.8, "http-status": 200, "response-missing": False, "identity-ok": True}
            a, r = ([{"task": t, "outcome": o, "identity-ok": True} for t, o in x.items()] for x in (first, again))
            c = self.R.classify(a, r, probe, real)
            self.assertEqual((c["label"], c["reasons"]), rr.verdict(first, again, probe["passed"], real))
            labels[c["label"]] = labels.get(c["label"], 0) + 1
        self.assertGreater(min(labels.get(x, 0) for x in ("smoke-qualified", "needs-review", "not-qualified")), 20, labels)


class TheFile(Case):
    def test_check_follows_the_runs_and_the_order_given_does_not_matter(self):
        self.write("a.json", run(0, self.digest))
        self.write("b.json", run(1, self.digest, cost=0.002))
        self.assertEqual(self.tool("a.json", "b.json", "--out", "r.md").returncode, 0)
        self.assertEqual(self.tool("b.json", "a.json", "--check", "r.md").returncode, 0)
        (self.dir / "r.md").write_bytes((self.dir / "r.md").read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(self.tool("a.json", "b.json", "--check", "r.md").returncode, 0)
        self.write("b.json", run(1, self.digest, cost=0.003))
        p = self.tool("a.json", "b.json", "--check", "r.md")
        self.assertEqual(p.returncode, 1)
        self.assertIn("r.md is not the report these runs give", p.stderr)
        self.assertEqual(self.tool("a.json", "b.json", "--check", "gone.md").returncode, 1)

    def test_a_refused_run_leaves_the_report_and_out_never_overwrites_a_run(self):
        self.write("a.json", run(0, self.digest))
        self.write("b.json", {**run(1, self.digest), "complete": False})
        self.write("r.md", "kept")
        self.assertEqual(self.tool("a.json", "b.json", "--out", "r.md").returncode, 1)
        self.assertEqual((self.dir / "r.md").read_text(), "kept")
        self.write("b.json", run(1, self.digest, cost=0.002))
        before = (self.dir / "a.json").read_bytes()
        self.assertEqual(self.tool("a.json", "b.json", "--out", "a.json").returncode, 1)
        self.assertEqual((self.dir / "a.json").read_bytes(), before)


class ThePrice(unittest.TestCase):
    RUNS = TOOL.parents[1] / "docs" / "evidence" / "claude-anthropic" / "2026-12-29-v2"

    def read(self, change=lambda m: None, name="haiku55.json"):
        doc, digest = rr.load(self.RUNS / name)
        (m,) = doc["models"].values()
        change(m)
        m["cost-usd"] = round(sum(r["cost-usd"] for r in [m["headroom"], *m["attempts"], *m["repeats"]]), 8)
        return rr.Run(self.RUNS / name, doc, digest, rr.find_protocol(doc["protocol-sha256"], [self.RUNS]))

    def test_a_cost_that_is_not_its_tokens_at_the_pinned_price_is_refused_also_with_its_total(self):
        for what, of in (("the headroom probe", lambda m: m["headroom"]), ("attempts: ", lambda m: m["attempts"][3]), ("repeats: ", lambda m: m["repeats"][0])):
            for by in (1e-6, -1e-6):
                def change(m):
                    of(m)["cost-usd"] = round(of(m)["cost-usd"] + by, 6)
                with self.subTest(what, by=by), self.assertRaisesRegex(rr.Refused, f"^{what}.*its tokens at the pinned price cost"):
                    self.read(change)
        self.assertIsNone(self.read().unpriced)

    def test_without_the_very_sheet_the_run_is_read_and_the_report_says_so(self):
        def half(m):
            for r in [m["headroom"], *m["attempts"], *m["repeats"]]:
                r["cost-usd"] = round(r["cost-usd"] / 2, 8)
        with tempfile.TemporaryDirectory() as empty:
            with mock.patch.object(rr, "ROOT", Path(empty)):
                self.assertIn("tools/prices-3.json cannot be read", self.read(half).unpriced)
                (Path(empty) / "tools").mkdir()
                (Path(empty) / "tools" / "prices-3.json").write_text("{}")
                self.assertEqual(self.read(half).unpriced, "tools/prices-3.json is not the one the protocol pins")
                paths = [str(self.RUNS / f"{n}.json") for n in ("haiku55", "opus55")]
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(rr.main(paths), 0)
        self.assertEqual(err.getvalue(), "routing_report: the costs were not checked against tokens and price: "
                                         "tools/prices-3.json is not the one the protocol pins\n")

    def test_publish_says_too_that_the_costs_were_not_checked(self):
        run = self.read()
        for unpriced, said in ((None, ""), ("why", "routing_report: the costs were not checked against tokens and price: why\n")):
            run.unpriced = unpriced
            with self.subTest(unpriced), tempfile.TemporaryDirectory() as d, mock.patch.object(rr, "published", return_value=("{}", [], run)):
                err, copy = io.StringIO(), Path(d) / "copy.json"
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(rr.main(["publish", "results.json", str(copy)]), 0)
                self.assertEqual((err.getvalue(), copy.read_text()), (said, "{}"))


class TheCommittedReport(unittest.TestCase):
    def test_the_protocol_copy_beside_it_is_whole_also_while_the_pinned_one_would_do(self):
        """While the pinned protocol is still the runs' own, --check finds that one and passes over a damaged or missing copy: the
        damage would show only when the protocol is pinned again."""
        reports = sorted((TOOL.parents[1] / "docs" / "evidence" / "claude-anthropic").glob("*/routing-report.md"))
        self.assertTrue(reports)
        for report in reports:
            with self.subTest(report.parent.name):
                copies = [hashlib.sha256(p.read_bytes()).hexdigest() for p in report.parent.glob("protocol*.json")]
                named = {json.loads(p.read_bytes())["protocol-sha256"] for p in report.parent.glob("*.json") if not p.name.startswith("protocol")}
                self.assertEqual(len(named), 1)
                self.assertIn(*named, copies)


if __name__ == "__main__":
    unittest.main()
