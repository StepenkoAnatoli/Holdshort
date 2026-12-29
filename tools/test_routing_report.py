#!/usr/bin/env python3
"""Tests of tools/routing_report.py, on runs made up here in the shape calibrate_claude.py's results have."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "routing_report.py"
sys.path.insert(0, str(TOOL.parent))
import routing_report as rr  # noqa: E402

MODELS = ["claude-haiku-9-1", "claude-sonnet-9-1", "claude-opus-9-1"]
CATEGORIES = {"basic": 40, "edge-cases": 4}
TASKS = [(f"{c}_{i}", c) for c, n in CATEGORIES.items() for i in range(n)]
PANEL = ["basic_0", "basic_1", "edge-cases_0"]
PATHS = {"some/file.py": "0" * 64}


def protocol(**change) -> dict:
    return {"name": "made-up-tasks", "models": MODELS, "execution-path-sha256": PATHS, "repeat-panel": {"tasks": PANEL},
            "task-order": [{"id": t, "category": c} for t, c in TASKS], **change}


def record(task: str, category: str, outcome: str = "pass", finish: str = "end_turn", cost: float = 0.001) -> dict:
    return {"task": task, "category": category, "outcome": outcome, "passed": outcome == "pass", "finish-reason": finish,
            "settled": True, "http-status": 200, "prompt-tokens": 10, "completion-tokens": 5, "reasoning-tokens": None, "cost-usd": cost}


def run(n: int, digest: str, not_passed: dict | None = None, cost: float = 0.001, repeats: dict | None = None) -> dict:
    """The n-th model's whole run. not_passed / repeats: {task: (outcome, finish-reason)}."""
    attempts = [record(t, c, *(not_passed or {}).get(t, ("pass", "end_turn")), cost=cost) for t, c in TASKS]
    reps = [record(t, dict(TASKS)[t], *(repeats or {}).get(t, ("pass", "end_turn")), cost=cost) for t in PANEL]
    for x in attempts + reps:
        x["completion-tokens"] += n
    doc = {"complete": True, "protocol-sha256": digest, "execution-path-sha256": PATHS, "source-results-sha256": f"{n + 1:064x}",
           "spent-total-usd": 1.0, "models": {MODELS[n]: {"label": "smoke-qualified", "complete": True, "attempts": attempts,
                                                          "repeats": reps, "headroom": {"passed": True, "cost-usd": cost}}}}
    return summed(doc)


def summed(doc: dict) -> dict:
    """The run with the summary its attempts give, as the calibration writes it."""
    (m,) = doc["models"].values()
    a, r = m["attempts"], m["repeats"]
    first = {x["task"]: x["passed"] for x in a}
    by = {c: [sum(x["passed"] for x in a if x["category"] == c), n] for c, n in CATEGORIES.items()}
    named = lambda o: sorted({x["task"] for x in a + r if x["outcome"] == o})  # noqa: E731
    cut = [x for x in a + r if x["finish-reason"] == "max_tokens"]
    m.update({"passed": sum(first.values()), "total": len(TASKS), "by-category": by, "repeat-total": len(PANEL),
              "repeat-matching": sum(x["passed"] == first.get(x["task"]) for x in r), "invalid-attempts": [],
              "needs-review": named("needs-review"), "security-failures": named("security-failure"),
              "cut-replies": {"total": len(cut), "by-category": {}, "headroom-probe": False},
              "cost-usd": round(sum(x["cost-usd"] for x in [*a, *r, m["headroom"]]), 8)})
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
        return subprocess.run([sys.executable, str(TOOL), *map(str, args)], cwd=self.dir, capture_output=True, text=True, timeout=60)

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
        self.assertIn("Every model passed the same 43 of 44 tasks; only the other 1 can tell them apart.", text)
        self.assertIn("try Haiku 9.1 first. Haiku 9.1 passed 43 of 44 tasks (attempted 44, completed 44, graded 44, failed 1), at the lowest cost.", text)
        self.assertIn("**This report changes no policy and qualifies no model.**", text)
        self.assertNotIn("did better", text)
        self.assertLess(text.index("| Haiku 9.1 |"), text.index("| Opus 9.1 |"))
        self.assertIn("| Haiku 9.1, Sonnet 9.1 | 43 | 0 | 1 | 0 | 1 | not separated |", text)

    def test_a_reply_that_was_cut_or_refused_or_not_judged_stays_in_the_denominator(self):
        bad = {"basic_1": ("model-failure", "max_tokens"), "basic_2": ("model-failure", "refusal"), "basic_3": ("needs-review", "end_turn")}
        text = self.report(run(0, self.digest, bad), run(1, self.digest))
        self.assertIn("| Haiku 9.1 | 44 | 44 | 42 | 41 | 41 | 2 | 1 | 41/44 |", text)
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
        self.assertIn("**No proposal:** no model reaches the thresholds.", self.report(run(0, self.digest, bad), run(1, self.digest, bad, cost=0.1)))
        self.assertIn("**No proposal:** the cheapest models cost the same.", self.report(run(0, self.digest), run(1, self.digest)))

    def test_a_security_failure_even_in_a_repeat_or_a_failed_probe_is_not_proposed(self):
        text = self.report(run(0, self.digest, repeats={"basic_1": ("security-failure", "end_turn")}), run(1, self.digest, cost=0.1))
        self.assertIn("not proposed (security failure in basic_1)", text)
        self.assertIn("try Sonnet 9.1 first", text)
        doc = run(0, self.digest)
        doc["models"][MODELS[0]]["headroom"]["passed"] = False
        self.assertIn("not proposed (the headroom probe failed)", self.report(doc, run(1, self.digest, cost=0.1)))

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
        for change in ({"task-order": order + order[:1]}, {"task-order": []}, {"repeat-panel": {"tasks": ["another"]}},
                       {"repeat-panel": {"tasks": PANEL + PANEL[:1]}}, {"models": None}, {"execution-path-sha256": None}):
            with self.subTest(change=str(change)[-60:]):
                digest = self.write("protocol.json", protocol(**change))
                self.refused("the protocol has no usable list of tasks and models", run(0, digest), run(1, digest))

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
        one("passed is not of its type", passed=1)
        one("'max_tokens' does not go with pass", **{"finish-reason": "max_tokens"})
        one("'tool_use' does not go with pass", **{"finish-reason": "tool_use"})
        one("the call failed or was not settled", settled=False)
        one("the call failed or was not settled", **{"http-status": 500})
        one("http-status is not of its type", **{"http-status": True})
        one("cost-usd is not of its type", **{"cost-usd": True})
        one("cost-usd is not of its type", **{"cost-usd": None})
        one("cost-usd is no amount of money", **{"cost-usd": -0.1})
        self.spoiled(lambda d, m: m["attempts"][3].pop("cost-usd"), "attempts: basic_3: no cost-usd")
        self.spoiled(lambda d, m: m["attempts"].__setitem__(3, "x"), "attempts[3]: no task")

    def test_a_summary_that_its_attempts_do_not_give(self):
        self.spoiled(lambda d, m: m.update(passed=43), "the summary's passed is 43, the attempts give 44")
        self.spoiled(lambda d, m: m.update(total=43), "the summary's total is 43")
        self.spoiled(lambda d, m: m.update({"repeat-matching": 2}), "the summary's repeat-matching is 2")
        self.spoiled(lambda d, m: m["by-category"].update(basic=[39, 40]), "the summary's by-category")
        self.spoiled(lambda d, m: m.update({"invalid-attempts": ["basic_1"]}), "the run has invalid attempts")
        self.spoiled(lambda d, m: m.update({"needs-review": ["basic_1"]}), "the summary's needs-review")
        self.spoiled(lambda d, m: m.update({"security-failures": ["basic_1"]}), "the summary's security-failures")
        self.spoiled(lambda d, m: m["cut-replies"].update(total=1), "the summary's cut-replies")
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


if __name__ == "__main__":
    unittest.main()
