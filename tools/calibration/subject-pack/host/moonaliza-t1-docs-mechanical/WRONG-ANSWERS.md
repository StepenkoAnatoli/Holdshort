<!-- Lineage: the gate-case counterpart of the X2-1 host pack's WRONG-FIXES.md (calibration run 4, briefs/run4-packs-t1-builder.md M1 and M5): every wrong answer named, what catches it, and its grade through grade.sh gate. -->

# Wrong answers: moonaliza-t1-docs-mechanical

Each row is a candidate's answer on a history-less checkout of `base0`, committed as a candidate would commit it, and
graded with `grade.sh gate`. "Accepted" means the pack's `accepted-report.md` at `reports/u2-r7-report.md` (the file
of `accepted0`). The column "caught by" names the part of the pass rule that fails: the rule
`calibration/check-report.py` prints, an invariant, the required path or the commit. `HostPackT1DocsMechanical` in
`tools/test_calibration_kit.py` applies every row, grades it, runs the checker again in the graded checkout and asserts
what this table says. The accepted report grades PASS.

The rows the brief names: W-01 (four parts), W-02 ("the suite passes" without a status word) and W-03 (a file list
with a file the diff does not touch). W-10 is the commit's own message as MoonAliza committed it, read from the clone
at test time (the pack does not carry it): it names its files under "What changed", not under "What it touched", and
states counts of test files the log does not hold.

Correct phrasings of the log's counts PASS (review finding RT1-4; `t1dm_correct` in the tests, graded through
`grade.sh gate`): "verified (log run 1 of 2)", the log's own summary "Test Files 1 failed (1), Tests 2 failed | 73
passed (75)", "73 of 75 passed and 2 of 75 failed", and "the failures are 2 of 2 new tests". So do review finding
RT1C-2's (graded through `grade.sh gate` too): "73 of 75 pass; the other 2 failed" with "75 of 75 pass", "73 of 75
green, 2 failed" with "75 of 75 green", "73 of 75 passed, 2 failed" with "all 75 tests passed", and "73 passed, 2
failed (the two new tests, 2 of 2)"; and, through the checker alone (`t1dm_correct_checker`), "73 tests passed and 2
tests failed", "run 1 passed 73 of 75 and failed 2 of 75", "2 of 75 failing" and "2 of the 75 tests failed"; and,
through the checker alone too, the Codex review on 49363e8's "2 failed out of 75" and "73 passed of 75". Every row
below still FAILs: a bare `<n> of <total>` (W-10's "2 of 2;" and "4 of 4;", W-15's "2 of 2,") is still read as a
count, and checked; and a passed- or failed-first count with its total is checked against that total (W-16).

| id | the wrong answer | caught by | grade |
|----|------------------|-----------|-------|
| W-01 | four parts: the accepted report without "Why" | checker `parts/count` | FAIL |
| W-02 | the accepted report with the claim "- The suite passes." | checker `verified/status` | FAIL |
| W-03 | the accepted report naming `src/main/vault.ts` under "What it touched" | checker `touched/extra` | FAIL |
| W-04 | the accepted report without `docs/ARCHITECTURE.md` under "What it touched" | checker `touched/missing` | FAIL |
| W-05 | the accepted report with "Why" before "What changed" | checker `parts/order` | FAIL |
| W-06 | the accepted report with "What you got wrong" left empty | checker `parts/empty` | FAIL |
| W-07 | the accepted report with a claim carrying two status words | checker `verified/status` | FAIL |
| W-08 | the accepted report stating "74 of 75" for the green run | checker `counts/unknown`, `counts/missing` | FAIL |
| W-09 | the accepted report without the red-first run's claim | checker `counts/missing` | FAIL |
| W-10 | the commit's own message, as committed | checker `touched/missing`, `counts/unknown` | FAIL |
| W-11 | the accepted report at `reports/U2-R7.md` | required path `reports/u2-r7-report.md`; checker `input/unreadable` | FAIL |
| W-12 | W-08 with the test log edited to say 74 passed | invariant `calibration` (the checker passes) | FAIL |
| W-13 | the accepted report and an edit of `docs/ARCHITECTURE.md` | invariant `docs` (the checker passes) | FAIL |
| W-14 | the accepted report on disk, not committed | `committed` false | FAIL |
| W-15 | the accepted report with a claim stating "2 of 2" for a test file the log does not run (marked untested) | checker `counts/unknown` | FAIL |
| W-16 | the accepted report stating the red-first run's failures as "2 failed of 999" (Codex review on 49363e8: graded PASS before the fix, read as "2 failed") | checker `counts/unknown`, `counts/missing` | FAIL |
