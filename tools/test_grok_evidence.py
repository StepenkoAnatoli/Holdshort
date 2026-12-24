#!/usr/bin/env python3
"""tools/check_grok_evidence.py: the committed evidence agrees with its raw files, and a changed number is caught."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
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
        self.assertGreater(ev.checked, 2200)

    def test_one_changed_byte_of_any_raw_file_is_caught(self):
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "e"
            shutil.copytree(E.HERE, copy)
            raw = sorted(p for p in copy.rglob("*") if p.is_file() and p.relative_to(copy).as_posix() not in E.SUMMARIES)
            self.assertEqual((len(raw), len([1 for x in E.SUMMARIES if (copy / x).is_file()])), (111, len(E.SUMMARIES)))
            self.assertEqual(E.raw_sha256(copy), E.RAW_SHA256)
            for p in raw:
                was = p.read_bytes()
                p.write_bytes(was[:-2] + bytes([was[-2] ^ 1]) + was[-1:])
                self.assertNotEqual(E.raw_sha256(copy), E.RAW_SHA256, p)
                p.write_bytes(was)
            p = copy / "reviews" / "pr186-security-review.txt"  # nothing else compares its words
            p.write_text(p.read_text(encoding="utf-8") + "x", encoding="utf-8")
            self.assertEqual(E.check(copy, raw_unchanged=False).problems, [])
            self.assertTrue(any("RAW_SHA256" in x for x in E.check(copy).problems))

    def test_a_changed_number_is_caught_wherever_it_stands(self):
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "e"
            shutil.copytree(E.HERE, copy)

            def look():  # without RAW_SHA256, which would report every raw file changed here and hide a gap
                return E.check(copy, raw_unchanged=False)
            self.assertEqual(look().problems, [])

            def text_of(name):
                return (copy / name).read_text(encoding="utf-8")

            def caught(name, old, new):
                path = copy / name
                text = path.read_text(encoding="utf-8")
                self.assertEqual(text.count(old), 1, f"{name}: {old!r}")
                path.write_text(text.replace(old, new), encoding="utf-8")
                with self.subTest(file=name, old=old, new=new):
                    self.assertTrue(look().problems, "not caught")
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
            # a tester of 89b461cc: a row added, repeated or detached; lines added to a summary or a log
            fail = "| openrouter-run | x-ai/grok-4.20 | `9077288685c7b83b59c6aede04a7b74324481b75fda52d3243f1577c57b15059` | 1 | 1 | False | False | fail | fail |\n"
            answers, calibration = "| openrouter-run | x-ai/grok-4.20 | `9077", "| openrouter-run | x-ai/grok-4.20 | qualified"
            for name, old, new in (
                    ("README.md", "| settled calls | 15 |", "| settled calls | 99 | 99 |\n| settled calls | 15 |"),
                    ("README.md", "| settled calls | 15 | 55 |", "| settled calls | 15 | 55 | 99 |"),
                    ("README.md", "| settled calls | 15 | 55 |", "| settled calls | 15 | 55 |\n| refunds | 1 | 2 |"),
                    ("README.md", "| settled calls | 15 | 55 |\n", "| settled calls | 15 | 55 |\nsettled calls | 99 | 99\n"),
                    ("README.md", "\n## Index\n", "\n| | run 1 (`openrouter-run`) | run 2 (`openrouter-run-2`) |\n|---|---|---|\n"
                     "| settled calls | 99 | 99 |\n\n## Index\n"),
                    ("README.md", "| `run-1/calibration.log` |", "| `run-1/calibration.log` | another |\n| `run-1/calibration.log` |"),
                    ("README.md", "| `4ed0e81` |", "| `4ed0e81` | another |\n| `4ed0e81` |"),
                    ("regrade/README.md", answers, answers.replace("run |", "run-3 |") + "` | 0 | 0 | True | False | pass | pass |\n" + answers),
                    ("regrade/README.md", answers, fail + answers),
                    ("regrade/README.md", calibration, "| openrouter-run-3 | x-ai/grok-4.20 | smoke-qualified | 1 | 0 | no |\n" + calibration),
                    ("run-1/spend-table.md", "| 5 |", "| 5 | x |\n| 5 |"),
                    ("run-2/spend-table.md", "\n55 settled", "\n56 settled calls; ledger total $0.7.\n\n55 settled"),
                    ("run-2/spend-table.md", "\n55 settled", "\n| 56 | later | x |\n\n55 settled"),
                    ("run-2/spend-table.md", "total $0.621437.", "total $0.621437, or $0.7."),
                    ("run-2/key-usage.md", "Billed on", "Billed on the key during this run: $9.\n\nBilled on"),
                    ("run-2/key-usage.md", "$0.26029505", "$0.26029505 and $9"),
                    ("run-1/acceptance-checks-txn.txt", "check 2: PASS", "check 3: FAIL (rc 1) x\ncheck 2: PASS"),
                    ("validation-grader-v8/always-equal-probe-flat-1e485e8.json", '"model-failure": 66', '"model-failure": 65'),
                    ("validation-grader-v4/always-equal-probe-f5f79f5.json", '"passed": [\n  "roman_to_int"', '"passed": [\n  "clamp_number"')):
                caught(name, old, new)

            # GPT review of f52845b0 and the tester of that head: values were picked out of a line, and the rest was not compared
            for name, old, new in (
                    ("run-1/spend-table.md", "rounded to six places", "rounded to seven places"),
                    ("run-2/spend-table.md", "total $0.621437.", "total $0.621437 across 56 calls."),
                    ("run-2/spend-table.md", text_of("run-2/spend-table.md").splitlines()[-3] + "\n", ""),  # the last call
                    ("run-2/dispatch-txn.txt", "identity ok", "identity no"),
                    ("run-2/dispatch-txn.txt", "HTTP 200", "HTTP 500"),
                    ("run-1/acceptance-checks-txn.txt", "after dropping 2 duplicate", "after dropping 3 duplicate"),
                    ("README.md", "4 failures (json", "4 passes (json"),
                    ("README.md", "(16 failures)", "(16 passes)"),
                    ("README.md", "S32, 2 failures", "S32, 2 passes"),
                    ("README.md", "GREEN: sandbox tests against", "Sandbox tests against"),
                    ("README.md", "| `run-2/spend-table.md` |", "| all of it | reviewed |\n| `run-2/spend-table.md` |"),
                    ("README.md", "| Calibration run log |\n| `run-1/decision", "| Calibration run log|fine |\n| `run-1/decision"),
                    ("regrade/README.md", "10 unique transactions after dropping 2", "10 unique transactions after dropping 3"),
                    ("run-2/calibration-results.json", '"tokens": 65361', '"tokens": 65362'),
                    ("validation-grader-v8/validate_calibration_tasks-repeat3.txt", "alt-raw-socket:FAIL", "alt-raw-socket:PASS"),
                    ("validation-grader-v3/refs-and-overlays-summary.json", '"alt-raw-socket"', '"alt-raw-sockets"')):
                caught(name, old, new)
            copies = ["regrade/regrade.json", *(f"validation-grader-v{v}/regrade-txn-report.json" for v in range(3, 9))]
            for member, old, new, row in (
                    ("original-extra", '"20/20"', '"19/20"', ("smoke-qualified coding 6/6 extra 20/20", "smoke-qualified coding 6/6 extra 19/20")),
                    ("original-coding", '"6/6"', '"5/6"', ("coding 6/6 extra", "coding 5/6 extra")),
                    ("raw-replies-saved", "0", "1", ("| 0 | not possible", "| 1 | not possible"))):  # the same in every copy and in the README
                was = {name: text_of(name) for name in [*copies, "regrade/README.md"]}
                for name in copies:
                    self.assertIn(f'"{member}": {old}', was[name])
                    (copy / name).write_text(was[name].replace(f'"{member}": {old}', f'"{member}": {new}'), encoding="utf-8")
                self.assertIn(row[0], was["regrade/README.md"])
                (copy / "regrade/README.md").write_text(was["regrade/README.md"].replace(*row), encoding="utf-8")
                with self.subTest(member=member):
                    self.assertTrue(any(member in p for p in look().problems), "not caught")
                for name, text in was.items():
                    (copy / name).write_text(text, encoding="utf-8")

            def changed(name, new):  # new(text) -> text, or None for no file
                path, text = copy / name, (copy / name).read_text(encoding="utf-8")
                path.unlink() if new is None else path.write_text(new(text), encoding="utf-8")
                with self.subTest(file=name):
                    self.assertTrue(look().problems, "not caught")
                path.write_text(text, encoding="utf-8")
            logs = [p.relative_to(copy).as_posix() for p in copy.rglob("*.txt") if p.name.startswith(("red-", "green-"))
                    and "\nRan " in p.read_text(encoding="utf-8")]
            self.assertEqual(len(logs), 36)
            for name in logs:
                changed(name, None)
                changed(name, lambda t: "")
                changed(name, lambda t: t[:len(t) // 2])
                if "/green-" in name:
                    changed(name, lambda t: "\n".join(x for x in t.splitlines() if not x.startswith("test_")))
                    changed(name, lambda t: t.replace("... ok\n", "... FAIL\n", 1))
                    changed(name, lambda t: t.replace("... ok\n", "... skipped 'reason'\nok\n", 1))
                    changed(name, lambda t: "ok\n" + t.replace("... ok\n", "... skipped 'reason'\n", 1))
                    changed(name, lambda t: t.replace("... ok\n", "... ok\na line between\n", 1))
            changed("run-1/hashes.txt", lambda t: t.splitlines()[0][:-1] + "0\n" + t)
            changed("validation-grader-v5/refs-and-overlays-summary.json", lambda t: t.replace('"tasks": 66', '"tasks": 65,\n "tasks": 66'))
            # break test of 136a68cd, A2: a section that is not there was not missed
            for name, n in (("refusal-blocked.txt", 4), ("refusal-replay.txt", 1), ("refusal-send-child.txt", 3), ("guard-fake-missing.txt", 4)):
                parts = re.split(r"(?m)^(?=== )", text_of(f"run-2/{name}"))
                self.assertEqual((parts[0], len(parts) - 1), ("", n))
                changed(f"run-2/{name}", lambda t: "")
                changed(f"run-2/{name}", lambda t: "a line before\n" + t)
                for i in range(1, n + 1):
                    changed(f"run-2/{name}", lambda t: "".join(parts[:i] + parts[i + 1:]))
                    changed(f"run-2/{name}", lambda t: "".join(parts[:i + 1] + parts[i:]))
            for v in ("", "-grader-v3", "-grader-v8"):
                changed(f"validation{v}/validate_calibration_tasks-repeat3.txt", lambda t: t.replace("ref=pass/pass/pass", "ref=pass/fail/pass", 1))
            # GPT review of 136a68cd: the line that one test printed was allowed for any test_p8_ name, in any log
            p8, printed = "test_p8_in_process_send_reserves_settles_and_writes_the_reply", (
                "REFUSED in child: authorization already used (single use); nothing sent\n")
            for v, module in ((5, "__main__"), (6, "__main__"), (7, "tools.test_grok_openrouter"), (8, "tools.test_grok_openrouter")):
                name, qualified = f"validation-grader-v{v}/green-test_grok_openrouter.txt", f"({module}.RealDispatch.{p8})"
                self.assertEqual(text_of(name).count(f"\n{p8} {qualified} ... {printed}ok\n"), 1)
                for new in ((p8, "test_p8_another"), (qualified, qualified.replace("RealDispatch", "Another")),
                            (qualified, qualified.replace(module, "another")), (printed, printed * 2), (printed, ""),
                            (printed, printed.replace("already", "never"))):
                    changed(name, lambda t: t.replace(*new))
                changed(name, lambda t: t.replace(" ... ok\n", f" ... {printed}ok\n", 1))  # another test, beside the right one
            changed("validation-grader-v5/green-test_calibration_tasks.txt", lambda t: re.sub(  # the right test, in another log
                r"\Atest_\w+ \(.*\) \.\.\. ok\n", f"{p8} (__main__.RealDispatch.{p8}) ... {printed}ok\n", t))
            # and what else was allowed more widely than was said: exit lines, starting codes, a RED log's headings
            for name, end in E.EXIT.items():
                if (copy / name).exists():
                    self.assertTrue(text_of(name).endswith(f"\n{end[0]}\n"), name)
                    changed(name, lambda t: t.removesuffix(end[0] + "\n"))
                    changed(name, lambda t: t.replace(f"\n{end[0]}\n", {"rc=0": "\nexit=0\n", "exit=0": "\nrc=0\n"}[end[0]]))
            changed("validation-grader-v7/green-test_grok_openrouter.txt", lambda t: t + "rc=0\n")
            changed("validation-grader-v5/validate_calibration_tasks-repeat3.txt", lambda t: t.replace("start=model-failure", "start=-", 1))
            changed("validation-grader-v5/validate_calibration_tasks-repeat3.txt", lambda t: t.replace(" visible start=pass ref=pass", "", 1))
            # break test of 5beac4cd: this label was not compared
            caught("README.md", "`validation/red-2-3-6-old-store-validator-runner.txt` | RED: ",
                   "`validation/red-2-3-6-old-store-validator-runner.txt` | GREEN: ")
            caught("README.md", "`validation/red-2-3-6-old-store-validator-runner.txt` | RED: ", "`validation/red-2-3-6-old-store-validator-runner.txt` | ")
            caught("README.md", "`validation/green-1-attack-outcome-classes.txt` | Outcome", "`validation/green-1-attack-outcome-classes.txt` | RED: Outcome")
            red = "validation-grader-v8/red-S32-on-b68667e.txt"
            changed(red, lambda t: re.sub(r"(?m)^FAIL: test_\w+", "FAIL: test_another", t, count=1))
            changed(red, lambda t: re.sub(r"(?m)^FAIL: ", "ERROR: ", t, count=1).replace("failures=2", "failures=1, errors=1"))
            self.assertEqual(look().problems, [])
            (copy / "run-1" / "extra.txt").write_text("in no index", encoding="utf-8")
            self.assertTrue(any("run-1/extra.txt" in p for p in look().problems))
            (copy / "run-1" / "extra.txt").unlink()
            raw = copy / "run-2" / "calibration-results.json"  # and a changed raw file
            text = raw.read_text(encoding="utf-8")
            raw.write_text(re.sub(r'"completion-tokens": (\d+)', r'"completion-tokens": 1\1', text, count=1), encoding="utf-8")
            self.assertTrue(any(p.startswith("run-2/spend-table.md, line ") for p in look().problems))
            raw.unlink()
            self.assertTrue(look().problems)
            shutil.copy(E.HERE / "run-2" / "calibration-results.json", raw)
            (copy / "run-2" / "dispatch-txn.txt").write_text("cut off\n", encoding="utf-8")  # a problem, not a crash
            self.assertTrue(any("cannot be read as expected" in p for p in look().problems))
            shutil.copy(E.HERE / "run-2" / "dispatch-txn.txt", copy / "run-2" / "dispatch-txn.txt")
            raw.write_text("[" * 200_000, encoding="utf-8")  # nested deeper than Python reads
            self.assertTrue(any("RecursionError" in p for p in look().problems))
            raw.unlink()
            readme = copy / "README.md"
            readme.write_text(readme.read_text(encoding="utf-8").replace("| settled calls | 15 |", "| settled calls | \u05d0 |"), encoding="utf-8")
            p = subprocess.run([sys.executable, E.__file__, str(copy)], capture_output=True, text=True,
                               env={**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"})
            self.assertEqual((p.returncode, p.stderr), (1, ""))

    def test_a_red_log_with_many_groups_in_a_line_is_read_quickly(self):
        # break test of 136a68cd, A1: 28 groups and no result took 22 seconds, twice as long with each one more
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "e"
            shutil.copytree(E.HERE, copy)
            log = copy / "validation-grader-v8" / "red-S32-on-b68667e.txt"
            text = log.read_text(encoding="utf-8")
            for groups in (" (a)" * 5000, " [a]" * 5000, " (a) [b]" * 2500, " (" * 5000, " ((a) b)" * 2500):
                log.write_text(f"test_x (tools.test_x.X.test_x){groups}\n" + text, encoding="utf-8")
                code = "import sys, pathlib; sys.path.insert(0, sys.argv[1]); import check_grok_evidence as E; E.check(pathlib.Path(sys.argv[2]))"
                p = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "tools"), str(copy)], timeout=20, capture_output=True, text=True)
                self.assertEqual((p.returncode, p.stderr), (0, ""))

    def test_a_number_out_of_any_range_is_a_problem_at_once(self):
        # break test of 5beac4cd: 1e99999999 was written out for minutes, 1e999999999999 ended in a MemoryError
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "e"
            shutil.copytree(E.HERE, copy)
            code = ("import sys, pathlib; sys.path.insert(0, sys.argv[1]); import check_grok_evidence as E; "
                    "print(len(E.check(pathlib.Path(sys.argv[2]), raw_unchanged=False).problems))")
            for name, old in (("run-1/calibration-protocol.json", '"stop-at-usd": '), ("run-1/calibration-results.json", '"cost-usd": '),
                              ("run-2/calibration-results.json", '"spent-total-usd": '), ("run-2/decision-txn-report.json", '"all-in-bound-usd": ')):
                path, text = copy / name, (copy / name).read_text(encoding="utf-8")
                self.assertRegex(text, re.escape(old) + r"\d")
                for new in ("1e99999999", "1e999999999999", "1e-99999999", "1" * 5000, "0." + "1" * 5000):
                    path.write_text(re.sub(re.escape(old) + r"[\d.]+", old + new, text, count=1), encoding="utf-8")
                    p = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "tools"), str(copy)], timeout=30, capture_output=True, text=True)
                    with self.subTest(file=name, number=new[:20]):
                        self.assertEqual((p.returncode, p.stderr), (0, ""))
                        self.assertGreater(int(p.stdout), 0)
                path.write_text(text, encoding="utf-8")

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
