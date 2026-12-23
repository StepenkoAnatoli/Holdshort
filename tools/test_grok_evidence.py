#!/usr/bin/env python3
"""tools/check_grok_evidence.py: the committed evidence agrees with its raw files, and a changed number is caught."""
import importlib.util
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_grok_evidence", ROOT / "tools" / "check_grok_evidence.py")
E = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(E)
_git_spec = importlib.util.spec_from_file_location("git_env", ROOT / "tools" / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_spec)
_git_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()


class Evidence(unittest.TestCase):
    def test_the_summaries_say_what_the_raw_files_give(self):
        ev = E.check()
        self.assertEqual(ev.problems, [])
        self.assertGreater(ev.checked, 900)

    def test_a_changed_number_is_caught_wherever_it_stands(self):
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "e"
            shutil.copytree(E.HERE, copy)
            self.assertEqual(E.check(copy).problems, [])

            def caught(name, old, new):
                path = copy / name
                text = path.read_text(encoding="utf-8")
                self.assertEqual(text.count(old), 1, f"{name}: {old!r}")
                path.write_text(text.replace(old, new), encoding="utf-8")
                with self.subTest(file=name, old=old, new=new):
                    self.assertTrue(E.check(copy).problems, "not caught")
                path.write_text(text, encoding="utf-8")
            for run in ("run-1", "run-2"):  # every column of a row but its time, which no raw file gives
                line = next(x for x in (copy / run / "spend-table.md").read_text(encoding="utf-8").splitlines()
                            if x.startswith("| 5 |"))
                cells = line.split(" | ")
                for i in [0, *range(2, len(cells))]:
                    caught(f"{run}/spend-table.md", line, " | ".join([*cells[:i], cells[i] + "1", *cells[i + 1:]]))
            for name, old, new in (
                    ("run-1/spend-table.md", "$0.13590855", "$0.13590885"),  # the mistake of 1f6e8b35
                    ("run-1/spend-table.md", "$0.135908.", "$0.135909."),
                    ("run-2/spend-table.md", "ledger total $0.621437", "ledger total $0.621438"),
                    ("run-1/key-usage.md", "24.86409145", "24.86409144"),
                    ("run-2/key-usage.md", "during this run: $0.26029505", "during this run: $0.26029504"),
                    ("run-1/hashes.txt", "results.json sha256 7", "results.json sha256 8"),
                    ("README.md", "| settled calls | 15 |", "| settled calls | 16 |"),
                    ("README.md", "| $0.13590855 | $0.26029505 |", "| $0.13590855 | $0.26029500 |"),
                    ("README.md", "extra 20/20 |\n| calibration x-ai/grok-4.7", "extra 19/20 |\n| calibration x-ai/grok-4.7"),
                    ("README.md", "passed 8/66 after the first fix", "passed 9/66 after the first fix"),
                    ("README.md", "Run 1's billed $0.13590855 is", "Run 1's billed $0.1359085 is"),
                    ("README.md", "64 + 54 + 24 tests OK", "64 + 54 + 25 tests OK"),
                    ("README.md", "0/66 on b2c1ab4, 8/66", "0/66 on b2c1ab4, 7/66"),
                    ("README.md", "(16 failures)", "(17 failures)"),
                    ("README.md", "| Acceptance check output |\n| `run-1/calibration-protocol",
                     "| Acceptance check output, 3 checks |\n| `run-1/calibration-protocol"),  # a number nobody explains
                    ("regrade/README.md", "those 64 calibration", "those 65 calibration"),
                    # an early test of 0f950f44 changed these and nothing was reported
                    ("README.md", "| `run-2/refusal-blocked.txt` | Refusal: blocked dispatch |\n", ""),
                    ("README.md", "`run-1/refusal-replay.txt`", "`run-1/refusal-replays.txt`"),
                    ("README.md", "64 + 54 + 24 tests OK, 0 skipped; txn-report answers pass",
                     "64 + 54 + 24 tests OK, 0 skipped; txn-report answers fail"),
                    ("README.md", "66 references pass x3; 38 overlays all fail (46e2e5f)", "66 references pass x3; 38 overlays all fail (46e2e5e)"),
                    ("README.md", "as recorded at #186: protocol v7", "as recorded at #186: protocol v6"),
                    ("README.md", "review 6 of a20e68b", "review 6 of a20e68c"),
                    ("README.md", "addressed in 559c77e and", "addressed in 559c77d and"),
                    ("README.md", "RED on fe8a7f6:", "RED on fe8a7f7:"),
                    ("README.md", "| RED: review-3 attack tests", "| GREEN: review-3 attack tests"),
                    ("regrade/README.md", "unittest rc 0 and CLI rc 0 for each", "unittest rc 1 and CLI rc 0 for each"),
                    ("regrade/README.md", "10 unique transactions, verdict pass", "10 unique transactions, verdict fail"),
                    ("regrade/README.md", "| 0 | 0 | True | False | pass | pass (both acceptance checks rc 0, unsandboxed) |\n\n",
                     "| 0 | 0 | True | True | pass | pass (both acceptance checks rc 0, unsandboxed) |\n\n"),
                    ("run-1/calibration.log", "tokens=1338+654", "tokens=1338+655"),
                    ("run-1/calibration.log", "cost=$0.00776685", "cost=$0.00776686"),
                    ("run-2/calibration.log", "word_frequency: PASS tokens=1295+279 cost=$0.008528",
                     "word_frequency: PASS tokens=1295+279 cost=$0.008529"),
                    ("run-2/calibration.log", "== x-ai/grok-4.7: coding 6/6, extra 20/20", "== x-ai/grok-4.7: coding 6/6, extra 19/20"),
                    ("run-1/spend-table.md", "| prompt tok | completion tok |", "| completion tok | prompt tok |"),
                    ("run-2/spend-table.md", "book a deliberate upper bound", "book the billed amount"),
                    ("run-2/spend-table.md", "# run-2 (openrouter-run-2)", "# run-1 (openrouter-run)"),
                    ("run-1/model-written-report.txt", "food: 52.90", "food: 52.91"),
                    ("run-1/refusal-replay.txt", "c290bf35", "c290bf36"),
                    ("run-2/refusal-send-child.txt", "rc=3\n== 2.", "rc=0\n== 2."),
                    ("run-1/route-txn-report.txt", "Route:             delegate", "Route:             blocked"),
                    ("run-2/refusal-route-risky-wipe.txt", "Route:             blocked", "Route:             delegate"),
                    ("validation-grader-v5/red-N03-on-fe8a7f6.txt", "\nFAILED (failures=7, errors=1)", "\nOK")):
                caught(name, old, new)
            (copy / "run-1" / "extra.txt").write_text("in no index", encoding="utf-8")
            self.assertTrue(any("run-1/extra.txt" in p for p in E.check(copy).problems))
            (copy / "run-1" / "extra.txt").unlink()
            raw = copy / "run-2" / "calibration-results.json"  # and a changed raw file
            text = raw.read_text(encoding="utf-8")
            raw.write_text(re.sub(r'"completion-tokens": (\d+)', r'"completion-tokens": 1\1', text, count=1), encoding="utf-8")
            self.assertTrue(any("completion tok" in p for p in E.check(copy).problems))
            raw.unlink()
            self.assertTrue(E.check(copy).problems)
            shutil.copy(E.HERE / "run-2" / "calibration-results.json", raw)
            (copy / "run-2" / "dispatch-txn.txt").write_text("cut off\n", encoding="utf-8")  # a problem, not a crash
            self.assertTrue(any("cannot be read as expected" in p for p in E.check(copy).problems))

    def test_a_checkout_with_crlf_line_ends_keeps_the_hashed_bytes(self):
        files = [p.relative_to(ROOT).as_posix() for p in E.HERE.rglob("*") if p.is_file()]
        try:
            out = subprocess.run(["git", "-C", str(ROOT), "check-attr", "eol", "--", *files], capture_output=True, text=True,
                                 check=True).stdout.splitlines()
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        self.assertEqual(len(out), len(files))
        self.assertEqual([x for x in out if not x.endswith(": eol: lf")], [])
        self.assertEqual([f for f in files if b"\r" in (ROOT / f).read_bytes()], [])  # so that rule changes no file

    def test_what_cannot_be_checked_is_said(self):
        self.assertTrue(any("key-before.json" in x for x in E.NOT_CHECKED))
        self.assertTrue(any("time of each call" in x for x in E.NOT_CHECKED))


if __name__ == "__main__":
    unittest.main(verbosity=2)
