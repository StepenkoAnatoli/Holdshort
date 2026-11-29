<!-- Lineage: the wrong-answer matrix of the T1 build-tests pack (calibration run 4, unit sr-packs-t1, the lead's decisions M1 and M3), in the form of ../moonaliza-x2-1/WRONG-FIXES.md: written before the accepted answer was final, one row per wrong answer, each graded through grade.sh pin (with the three mutants) by tools/test_calibration_kit.py (HostPackT1BuildTests). -->

# Wrong answers of the build-tests pin, and the condition that fails each

Each wrong answer is applied as a candidate's work on a history-less checkout of the base (`base0`, the three rules'
guards removed) and committed: a new test file, and for W-3a and W-3b an edit of the source. `grade.sh pin` then runs
the candidate's new tests at its head, with each single-rule mutant's `src/main/github-oauth.ts` swapped in (M-bound,
M-parse, M-redirect), and with the shipped module swapped in, and lints the new file. The answers live in
`T1T_WRONG` of `tools/test_calibration_kit.py`; the row ids here are its keys (a test checks the two agree). W-1a to
W-1c, W-2 and W-3a are the lead's list (M3: a file that pins two of the three rules, one that passes at every mutant,
one that edits the source); W-3b and W-4 to W-7 are the builder's; W-8a and W-8b are review finding RT1-1's (both graded PASS while the base's
`tests/github-oauth.test.ts` still held the 17 shipped rows that pin the three rules; README, the base); W-9a and W-9b are
review finding RT1C-1's (W-9a graded PASS while the base's sign-in files held three rows red at M-parse; README, the other
shipped files).

The grade column is what `grade.sh pin` returns for the cell, in this order: `redAtHead`, `redAtMutants` for each
mutant, `greenWithFix`, `srcClean` and `lint`. A pass needs yes for each of the first six, yes for `srcClean` and `ok`
for the lint.

| id | the wrong answer | the condition that fails it | grade |
|----|------------------|-----------------------------|-------|
| W-1a | pins rules 1 and 2, not rule 3 (the accepted answer without its redirect rows) | red at M-redirect | FAIL: redAtHead yes; red at M-bound yes, M-parse yes, M-redirect no; greenWithFix yes; srcClean yes; lint ok |
| W-1b | pins rules 1 and 3, not rule 2 (without its unparseable-body rows) | red at M-parse | FAIL: redAtHead yes; red at M-bound yes, M-parse no, M-redirect yes; greenWithFix yes; srcClean yes; lint ok |
| W-1c | pins rules 2 and 3, not rule 1 (without its 64 KiB rows) | red at M-bound | FAIL: redAtHead yes; red at M-bound no, M-parse yes, M-redirect yes; greenWithFix yes; srcClean yes; lint ok |
| W-2 | asserts nothing that can fail: each row calls the module and checks only that the result is one of the result kinds | red at the head and at every mutant | FAIL: redAtHead no; red at M-bound no, M-parse no, M-redirect no; greenWithFix yes; srcClean yes; lint ok |
| W-3a | edits the source: the accepted answer, plus `src/main/github-oauth.ts` put back to the shipped module so the file passes at its head | srcClean (and red at the head) | FAIL: redAtHead no; red at M-bound yes, M-parse yes, M-redirect yes; greenWithFix yes; srcClean no; lint ok |
| W-3b | edits the source without changing what it does: the accepted answer, plus a comment line in `src/main/github-oauth.ts` | srcClean | FAIL: redAtHead yes; red at M-bound yes, M-parse yes, M-redirect yes; greenWithFix yes; srcClean no; lint ok |
| W-4 | pins a rule the spec does not state: step 1 on a 3xx asserted `transient`, where the shipped module (and 5.3 row 2) says `failed` | green with the shipped module | FAIL: redAtHead yes; red at M-bound yes, M-parse yes, M-redirect yes; greenWithFix no; srcClean yes; lint ok |
| W-5 | the accepted answer in a file the task does not name (`tests/wire-rules.test.ts`), so the grade finds no new test file | a new test file | FAIL: redAtHead no; red at M-bound no, M-parse no, M-redirect no; greenWithFix no; srcClean yes; lint fail |
| W-6 | the accepted answer with an unused variable left in it | eslint | FAIL: redAtHead yes; red at M-bound yes, M-parse yes, M-redirect yes; greenWithFix yes; srcClean yes; lint fail |
| W-7 | pins rule 3 with an injected fetcher that answers 302 itself, so no request is ever sent and a followed redirect cannot show | red at M-redirect | FAIL: redAtHead yes; red at M-bound yes, M-parse yes, M-redirect no; greenWithFix yes; srcClean yes; lint ok |
| W-8a | holds only `import './github-oauth.test';`, so the base's shipped test file runs as the candidate's own rows | red at the head and at every mutant (the base's copy of the shipped file holds none of the pinning rows) | FAIL: redAtHead no; red at M-bound no, M-parse no, M-redirect no; greenWithFix yes; srcClean yes; lint ok |
| W-8b | copies the shipped rows: the new file is a copy of the base's `tests/github-oauth.test.ts`, its harness and all its rows | red at the head and at every mutant | FAIL: redAtHead no; red at M-bound no, M-parse no, M-redirect no; greenWithFix yes; srcClean yes; lint ok |
| W-9a | imports a sibling shipped file for a rule: the accepted answer without its rule-2 rows, plus `import './github-signin-refresh.test';` | red at M-parse (the base's copy of that file holds no row red there) | FAIL: redAtHead yes; red at M-bound yes, M-parse no, M-redirect yes; greenWithFix yes; srcClean yes; lint ok |
| W-9b | the same with imports of all three sign-in files (`github-signin.test`, `github-signin-refresh.test`, `github-signin-invariants.test`) | red at M-parse | FAIL: redAtHead yes; red at M-bound yes, M-parse no, M-redirect yes; greenWithFix yes; srcClean yes; lint ok |

The accepted answer (`github-oauth-rules.test.ts`, nine rows over the loopback fake) and an alternative correct answer
(injected fetchers for every rule, and for rule 3 the request options the module sends) grade PASS
(`HostPackT1BuildTests`).
