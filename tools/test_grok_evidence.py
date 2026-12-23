#!/usr/bin/env python3
"""tools/check_grok_evidence.py: the committed evidence agrees with its raw files, and a changed number is caught."""
import importlib.util
import re
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_grok_evidence", ROOT / "tools" / "check_grok_evidence.py")
E = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(E)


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
                    ("regrade/README.md", "those 64 calibration", "those 65 calibration")):
                caught(name, old, new)
            raw = copy / "run-2" / "calibration-results.json"  # and a changed raw file
            text = raw.read_text(encoding="utf-8")
            raw.write_text(re.sub(r'"completion-tokens": (\d+)', r'"completion-tokens": 1\1', text, count=1), encoding="utf-8")
            self.assertTrue(any("completion tok" in p for p in E.check(copy).problems))
            raw.unlink()
            self.assertTrue(E.check(copy).problems)

    def test_what_cannot_be_checked_is_said(self):
        self.assertTrue(any("key-before.json" in x for x in E.NOT_CHECKED))
        self.assertTrue(any("time of each call" in x for x in E.NOT_CHECKED))


if __name__ == "__main__":
    unittest.main(verbosity=2)
