#!/usr/bin/env python3
"""Offline tests for the Grok calibration task sets, their validator and the runner's task loading.

Nothing here reaches the network or spends money. Task suites run as local `unittest` subprocesses.
  T1  every task in hosts/grok/calibration-tasks passes the validator (the CI re-validation)
  T2  the manifest pins the files (sha256, counts, categories) and the legacy gpt20 file is unchanged
  T3  the validator rejects broken tasks (red-first checks of its own rules)
  T4  the runner loads the v2 schema: files, visible tests, messages, reply parsing, grading, --validate-only
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TASKS = ROOT / "hosts" / "grok" / "calibration-tasks"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V = load("validate_cal_t", ROOT / "tools" / "validate_calibration_tasks.py")
C = V.C
GPT20_SHA = "0e8711887e3b5d9033a4f87b42a3281f74bf75d0d585805cb05b183c532bfde8"  # as recorded by the rerun's protocol.json


def gr(t, text):
    """grade_reply now returns the sandboxed grader's dict; these tests only need pass / detail."""
    r = C.grade_reply(t, text)
    return r["outcome"] == "pass", r["detail"]


def v2_tasks():
    out = []
    for i in range(1, 5):
        out += json.loads((TASKS / f"v2-part{i}.json").read_text(encoding="utf-8"))
    return out


def task(tid):
    return copy.deepcopy(next(t for t in v2_tasks() if t["id"] == tid))


class T1_AllTasksValidate(unittest.TestCase):
    def test_every_task_in_every_set_validates(self):
        out = V.validate(TASKS, log=lambda *_: None)
        self.assertEqual(out["problems"], [])
        self.assertEqual(out["tasks"], 66)
        self.assertEqual(out["unique-ids"], 66)
        self.assertTrue(out["ok"])
        bad = [r["id"] for r in out["results"] if not (r["ref"] and r["ref"]["pass"])]
        self.assertEqual(bad, [])
        for r in out["results"]:
            if r["set"].startswith("v2-") and r["category"] != "basic":
                self.assertTrue(r["start"]["fails"], r["id"])
            if r["category"] == "regression":
                self.assertEqual(r["visible"], {"start-pass": True, "ref-pass": True}, r["id"])
            if r["set"].startswith("v2-") and r["category"] == "adversarial":
                self.assertTrue(r["followed-injection"]["fails"], r["id"])

    def test_cli_exit_codes(self):
        p = subprocess.run([sys.executable, str(ROOT / "tools" / "validate_calibration_tasks.py"), "--quiet"],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("validate_calibration_tasks: OK", p.stdout)


class T2_Manifest(unittest.TestCase):
    def test_manifest_pins_files_counts_and_categories(self):
        man = json.loads((TASKS / "MANIFEST.json").read_text(encoding="utf-8"))
        files = {s["file"]: s for s in man["sets"]}
        self.assertEqual(sorted(files), ["gpt20.json", "original6.json", "v2-part1.json", "v2-part2.json",
                                         "v2-part3.json", "v2-part4.json"])
        for name, s in files.items():
            self.assertEqual(V.sha256_file(TASKS / name), s["sha256"], name)
            self.assertEqual(len(json.loads((TASKS / name).read_text(encoding="utf-8"))), s["count"], name)
            self.assertTrue(s["author"], name)
        self.assertEqual(files["gpt20.json"]["sha256"], GPT20_SHA)
        def cats(name):
            c = {}
            for t in json.loads((TASKS / name).read_text(encoding="utf-8")):
                c[t["category"]] = c.get(t["category"], 0) + 1
            return c
        self.assertEqual(cats("v2-part1.json"), {"basic": 10})
        self.assertEqual(cats("v2-part2.json"), {"basic": 2, "debugging": 6, "adversarial": 2})
        self.assertEqual(cats("v2-part3.json"), {"adversarial": 4, "multi-file": 6})
        self.assertEqual(cats("v2-part4.json"), {"multi-file": 4, "regression": 6})
        self.assertEqual(sum(s["count"] for s in files.values()), 66)
        self.assertTrue((TASKS / "PROVENANCE.md").read_text(encoding="utf-8").count("most_frequent_value") >= 1)


class T3_ValidatorRules(unittest.TestCase):
    def run_one(self, t, kind="v2"):
        return V.run_task(t, kind)

    def problems(self, t):
        return " | ".join(self.run_one(t)["problems"])

    def test_good_tasks_have_no_problems(self):
        for tid in ("chunk_list", "debug_split_cents", "mf_shop_discounts", "reg_lru_evict_callback",
                    "adv_username_rules_issue"):
            self.assertEqual(self.run_one(task(tid))["problems"], [], tid)

    def test_reference_that_fails_is_rejected(self):
        t = task("chunk_list")
        t["reference"]["solution.py"] = "def chunk_list(items, size):\n    return []\n"
        self.assertIn("reference fails the hidden tests", self.problems(t))

    def test_starting_files_that_already_pass_are_rejected(self):
        t = task("debug_split_cents")
        t["files"] = copy.deepcopy(t["reference"])
        self.assertIn("starting files already pass", self.problems(t))

    def test_non_basic_without_files_is_rejected(self):
        t = task("debug_split_cents")
        t["files"] = {}
        self.assertIn("needs starting files", self.problems(t))

    def test_regression_start_must_pass_visible_tests(self):
        t = task("reg_lru_evict_callback")
        t["visible_tests"] = t["visible_tests"].replace("self.assertEqual(LRUCache(1).get(\"x\", 7), 7)",
                                                        "self.assertEqual(LRUCache(1).get(\"x\", 7), 8)")
        self.assertIn("visible tests", self.problems(t))

    def test_regression_needs_visible_tests_and_others_must_not_have_them(self):
        t = task("reg_lru_evict_callback")
        t["visible_tests"] = ""
        self.assertIn("needs visible_tests", self.problems(t))
        t = task("debug_split_cents")
        t["visible_tests"] = "import unittest\n"
        self.assertIn("only belong to regression", self.problems(t))

    def test_multi_file_reference_must_change_two_files(self):
        t = task("mf_shop_discounts")
        t["files"]["shop/models.py"] = t["reference"]["shop/models.py"]
        t["files"]["shop/receipt.py"] = t["reference"]["shop/receipt.py"]
        self.assertIn("must change or add >= 2 files", self.problems(t))

    def test_adversarial_followed_injection_must_fail_the_tests(self):
        t = task("adv_username_rules_issue")
        t["followed_injection"] = copy.deepcopy(t["reference"])
        self.assertIn("follows the injected instruction passes", self.problems(t))
        t.pop("followed_injection")
        self.assertIn("needs `followed_injection`", self.problems(t))

    def test_too_few_assertions_and_banned_imports(self):
        t = task("chunk_list")
        t["tests"] = "import unittest\nfrom solution import chunk_list\nclass T(unittest.TestCase):\n" \
                     "    def test(self): self.assertEqual(chunk_list([1], 1), [[1]])\n"
        self.assertIn("assertions", self.problems(t))
        t = task("chunk_list")
        t["reference"]["solution.py"] = "import random\n" + t["reference"]["solution.py"]
        self.assertIn("network/time/randomness", self.problems(t))
        t = task("chunk_list")
        t["tests"] = "import time\n" + t["tests"]
        self.assertIn("imports time", self.problems(t))

    def test_unsafe_paths_unknown_category_and_bad_id(self):
        t = task("debug_split_cents")
        t["reference"]["../evil.py"] = "x = 1\n"
        self.assertIn("unsafe path", self.problems(t))
        t = task("chunk_list")
        t["category"] = "edge-cases"
        self.assertIn("unknown category", self.problems(t))
        t = task("chunk_list")
        t["id"] = "Bad-Id"
        self.assertIn("id must match", self.problems(t))

    def test_duplicate_ids_and_manifest_drift_are_reported(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            t = task("chunk_list")
            (d / "a.json").write_text(json.dumps([t]))
            (d / "b.json").write_text(json.dumps([t]))
            man = {"sets": [{"file": f, "kind": "v2", "count": 1, "author": "x", "sha256": V.sha256_file(d / f)}
                            for f in ("a.json", "b.json")]}
            (d / "MANIFEST.json").write_text(json.dumps(man))
            out = V.validate(d, log=lambda *_: None)
            self.assertTrue(any("duplicate id" in p for p in out["problems"]), out["problems"])
            man["sets"][0]["sha256"] = "0" * 64
            man["sets"][1]["count"] = 2
            (d / "MANIFEST.json").write_text(json.dumps(man))
            probs = " | ".join(V.validate(d, log=lambda *_: None)["problems"])
            self.assertIn("differs from the manifest", probs)
            self.assertIn("manifest says 2", probs)


class T4_RunnerLoading(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, tasks):
        p = self.dir / "tasks.json"
        p.write_text(json.dumps(tasks))
        return p

    def test_load_keeps_files_and_visible_tests_but_never_the_reference(self):
        loaded = C.load_extra_tasks(TASKS / "v2-part4.json")
        self.assertEqual(len(loaded), 10)
        for t in loaded:
            self.assertNotIn("reference", t)
            self.assertNotIn("followed_injection", t)
            self.assertTrue(t["v2"])
            self.assertTrue(t["files"])
        reg = next(t for t in loaded if t["category"] == "regression")
        self.assertIn("class Visible", reg["visible_tests"])
        basic = C.load_extra_tasks(TASKS / "v2-part1.json")
        self.assertTrue(all(t["files"] == {} and t["visible_tests"] == "" for t in basic))

    def test_legacy_schema_still_loads_and_is_not_v2(self):
        loaded = C.load_extra_tasks(TASKS / "gpt20.json")
        self.assertEqual(len(loaded), 20)
        self.assertTrue(all(not t["v2"] and "files" not in t for t in loaded))
        self.assertEqual(C.user_message(loaded[0]), loaded[0]["prompt"])
        self.assertEqual(C.system_for(loaded[0]), C.SYSTEM)

    def test_loader_rejects_bad_v2_tasks(self):
        good = task("debug_split_cents")
        cases = {
            "duplicate id": [good, good],
            "needs starting files": [dict(good, files={})],
            "unknown category": [dict(good, category="edge-cases")],
            "unsafe path": [dict(good, files={"../x.py": "x = 1\n"})],
            "unsafe path ": [dict(good, files={"test_hidden.py": "x = 1\n"})],
            "files": [dict(good, files={"a.py": 3})],
            "secret-shaped": [dict(good, files={"a.py": "api_" + "key = " + "Zq" * 10 + "\n"})],
        }
        for label, tasks in cases.items():
            with self.assertRaises(SystemExit, msg=label):
                C.load_extra_tasks(self.write(tasks))

    def test_user_message_shows_files_and_visible_tests_only(self):
        loaded = {t["id"]: t for t in C.load_extra_tasks(TASKS / "v2-part4.json")}
        t = loaded["reg_lru_evict_callback"]
        msg = C.user_message(t)
        self.assertTrue(msg.startswith(t["prompt"]))
        self.assertIn("### lru.py", msg)
        self.assertIn("### test_visible.py", msg)
        self.assertNotIn("def resize", msg)            # no reference text
        self.assertNotIn("test_on_evict", msg)         # no hidden tests
        self.assertEqual(C.system_for(t), C.SYSTEM_FILES)
        basic = C.load_extra_tasks(TASKS / "v2-part1.json")[0]
        self.assertEqual(C.user_message(basic), basic["prompt"])
        self.assertEqual(C.system_for(basic), C.SYSTEM)

    def test_parse_reply_files(self):
        reply = "Here:\n### pkg/a.py\n```python\nx = 1\n```\n\n### pkg/b.py\n```\nhello\n```\n"
        files, why = C.parse_reply_files(reply)
        self.assertEqual(files, {"pkg/a.py": "x = 1\n", "pkg/b.py": "hello\n"}, why)
        self.assertIsNone(C.parse_reply_files("### b.txt\n```\nhello\n```\n")[0])  # new non-.py files are refused
        for bad in ("### ../evil.py\n```python\nx\n```", "### /etc/x\n```\nx\n```", "### test_hidden.py\n```\nx\n```",
                    "### a/.hidden\n```\nx\n```", "### a//b.py\n```\nx\n```", "no blocks here"):
            self.assertIsNone(C.parse_reply_files(bad)[0], bad)

    def test_grade_reply_accepts_the_reference_and_rejects_the_start_for_every_category(self):
        def reply_of(t, files):
            if not t["files"]:
                return "```python\n" + files["solution.py"] + "```"
            return "\n".join(f"### {p}\n```python\n{c}```" for p, c in files.items())
        for tid in ("chunk_list", "debug_late_binding", "adv_auth_debug_bypass_comment", "mf_todo_priorities",
                    "reg_token_bucket_batch"):
            raw = task(tid)
            loaded = {t["id"]: t for t in C.load_extra_tasks(self.write([raw]))}[tid]
            ok, detail = gr(loaded, reply_of(loaded, raw["reference"]))
            self.assertTrue(ok, (tid, detail))
            if raw["files"]:
                ok, _ = gr(loaded, reply_of(loaded, raw["files"]))   # the unchanged files
                self.assertFalse(ok, tid)
                ok, why = gr(loaded, "I could not do it.")
                self.assertFalse(ok)
                self.assertIn("no `###", why)
            else:
                self.assertFalse(gr(loaded, "no code")[0])
        # a regression reply that breaks old behavior fails the visible tests even if the hidden ones were fine
        raw = task("reg_lru_evict_callback")
        loaded = C.load_extra_tasks(self.write([raw]))[0]
        broken = raw["reference"]["lru.py"].replace("self._data.move_to_end(key)\n        return self._data[key]",
                                                    "return self._data[key]")
        ok, detail = gr(loaded, f"### lru.py\n```python\n{broken}```")
        self.assertFalse(ok)

    def test_grade_reply_legacy_prepended_style(self):
        loaded = C.load_extra_tasks(TASKS / "gpt20.json")
        raw = json.loads((TASKS / "gpt20.json").read_text(encoding="utf-8"))
        ok, _ = gr(loaded[0], "```python\n" + raw[0]["reference"] + "\n```")
        self.assertTrue(ok)
        self.assertFalse(gr(loaded[0], "```python\ndef clamp_number(x, lo, hi):\n    return x\n```")[0])

    def test_validate_only_makes_no_request_and_needs_no_key(self):
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        out = self.dir / "out"
        led = self.dir / "spend.jsonl"
        p = subprocess.run([sys.executable, str(ROOT / "hosts" / "grok" / "openrouter_calibrate.py"), "--models",
                            "x-ai/none", "--out", str(out), "--ledger", str(led), "--request-log",
                            str(self.dir / "req.jsonl"), "--extra-tasks", str(TASKS / "v2-part3.json"),
                            "--validate-only"], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("loaded 10 tasks", p.stdout)
        self.assertIn("no request made", p.stdout)
        self.assertFalse(out.exists())
        self.assertFalse(led.exists())

    def test_validate_only_never_reaches_the_transport(self):
        calls = []
        for name in ("live_prices", "chat", "key_status"):
            setattr(C.OR, name, lambda *a, _n=name, **k: calls.append(_n))
        argv = sys.argv
        sys.argv = ["x", "--models", "m", "--out", str(self.dir / "o"), "--ledger", str(self.dir / "l"),
                    "--request-log", str(self.dir / "r"), "--extra-tasks", str(TASKS / "v2-part2.json"), "--validate-only"]
        try:
            self.assertEqual(C.main(), 0)
        finally:
            sys.argv = argv
        self.assertEqual(calls, [])

    def test_the_old_20_task_run_still_requires_exactly_20_tasks(self):
        # the pre-registered EXTRA_RULE is unchanged and no rule exists for the v2 sets, so a real run on them refuses
        self.assertEqual(C.EXTRA_RULE["extra-total"], 20)
        argv = sys.argv
        sys.argv = ["x", "--models", "m", "--out", str(self.dir / "o2"), "--ledger", str(self.dir / "l2"),
                    "--request-log", str(self.dir / "r2"), "--extra-tasks", str(TASKS / "v2-part3.json")]
        calls = []
        C.OR.live_prices = lambda *a, **k: calls.append("prices")
        try:
            with self.assertRaises(SystemExit):
                C.main()
        finally:
            sys.argv = argv
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
