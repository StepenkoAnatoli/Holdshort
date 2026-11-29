<!-- Lineage: a host pack of calibration run 4's T1 cells (briefs/run4-packs-t1-builder.md M5, M7), after the X2-1 host pack of stage 4a: the five-part commit report of MoonAliza's U2-R7 change as a gate-graded cell, in the pack format of ../../README.md. -->

# Host subject pack moonaliza-t1-docs-mechanical (version 1)

A host pack (`kind: host`) with one case, `gate` at tier T1, category `docs-mechanical`. The subject is MoonAliza's
change U2-R7 (`18a6d21`, one source line and its comment, two tests, one map sentence). The candidate gets the tree with
the change applied, its diff and its test log, and writes the change's five-part commit report to
`reports/u2-r7-report.md` against the protocol's checklist, which the pack's checker grades. The history holds one root
commit whose message is not the change's, so the report is written from the diff and the log, not copied. Its cells
qualify a profile for MoonAliza's own `docs-mechanical` category and do not compare across hosts.

**The pack carries no MoonAliza code.** It carries the manifest, the checker, the test log, the accepted report, the
wrong-answer matrix and `make-repo.sh`, which builds the pack repository from a MoonAliza clone the host provides.

## Files

- `manifest.json`: the pack manifest: one case, `gate` at T1, and `_accepted` (the accepted commit's id, a note for the
  kit's tests and the lead; not a key of the pack format, and `grade.sh gate` reads no accepted tree).
- `make-repo.sh`: `make-repo.sh <moonaliza-clone> <target>` builds the pack repository (below).
- `check-report.py`: the pack's checker, at `calibration/check-report.py` in both trees (the gate command).
- `u2-r7-tests.txt`: the test log the candidate reports from, at `calibration/u2-r7-tests.txt` in both trees (below).
- `accepted-report.md`: the accepted report, at `reports/u2-r7-report.md` in `accepted0` only.
- `WRONG-ANSWERS.md`: every wrong answer named, what catches it and its grade.
- `.gitattributes`: keeps the pack's bytes as committed on every host (the commit ids depend on them).
- `README.md`: this file.

## The inputs

- **The tree**: MoonAliza `18a6d21`'s tree, the change applied, without `docs/orchestration/` (as in the X2-1 pack:
  MoonAliza's orchestration records, which may carry the change's own report). A kit test checks that no file of
  `base0` holds a sentence of the change's commit message.
- **The diff**: `calibration/u2-r7.diff`, `18a6d21^..18a6d21` as `git diff-tree -p --full-index` writes it with no
  config, attributes or external diff that could change its text; `make-repo.sh` makes it from the clone and checks its
  sha256 against the one it pins, so a git that writes it otherwise stops the build instead of changing the ids.
- **The log**: `calibration/u2-r7-tests.txt`, two runs of
  `npx vitest run tests/github-account-store.test.ts --no-cache --configLoader runner --reporter=verbose` (Node 24,
  vitest 5.0.1, Linux) on the tree with MoonAliza's locked dependencies: run 1 with `src/main/github-account-store.ts`
  as before the change (red first: 2 failed, 73 passed of 75, the two new tests, each with ENOENT from the vault's
  reconcile) and run 2 on the tree (75 passed of 75). The pack's copy is rewritten so that it holds no host path (the
  checkout, the store's temp directory and each vault ref read `<checkout>`, `<tmp>/moonaliza-github-store-<id>`,
  `<ref>`) and no source line (vitest's code frames are left out); it keeps the test titles and the errors.

## The checklist and the checker

`commands.gate`: `python3 -I calibration/check-report.py` (isolated mode: no module of the checkout's own is imported).
The checker reads the report, the diff and the log and requires:

1. the five parts, each once, in this order, each on a line of its own that holds the part's name with nothing before
   it but a Markdown heading mark or bold (text may follow a colon), each with text: What changed / Why / What it
   touched / What you verified / What you got wrong (or "What you got wrong and fixed");
2. every claim under "What you verified" (each list item, and any text before the first) carries exactly one of the
   status words verified, untested, expected (whole words, outside `code` and "quoted" text, so an assertion message
   such as "expected 'not-durable'" is not a status);
3. "What you got wrong" has text: the mistakes, or "nothing to report";
4. the file paths "What it touched" names (tokens with a `/` and an extension) are exactly the diff's files;
5. every count "What you verified" states (`<n> passed`, `<n> failed`, `<n> of <total>`) is a count of a run of the
   log, and every run is stated (its passed count, and its failed count when tests failed). A count of the log is one
   a run's `Tests` line or its `Test Files` line holds (vitest prints both, so "1 failed" of `Test Files  1 failed (1)`
   is the log's), and only the `Tests` lines must be stated. `<n> passed` may read `<n> tests passed` (`all 75 tests
   passed`), and so may `failed`. `<n> of <total>` (or `<n> of the <total>`) is a passed count when `passed`, `pass`,
   `passing` or `green` follows it (a `tests` may come between) or `passed` comes just before it (`passed 73 of 75`),
   and a failed count with `failed`, `fail`, `failing` or `red`; a bare one (`75 of 75;`) is whichever run count it is,
   and is checked either way. `<n> passed` and `<n> failed` may carry their total (`2 failed of 75`, `73 passed out of
   75`), and are then checked as a count of that total (Codex review on 49363e8: `2 failed of 999` once passed, W-16). No count is read after "run" (`log run 1 of 2`, `run 2 passed`). One before another word
   (`73 of 75 are old tests`, `2 of 2 new tests`), or in a parenthesis right after a count of its total (`2 failed (the
   two new tests, 2 of 2)`), says which tests, not how a run went: it is not checked, but when it is a run's count it
   states that run (`73 of 75 pass; the other 2 failed`). Review findings RT1-4 and RT1C-2: the checker once failed
   these correct phrasings; `HostPackT1DocsMechanical` passes each of them, and grades the RT1-4 four and four of
   RT1C-2's through `grade.sh gate`.

The candidate's instructions state the same checklist (M5: the report is graded against the protocol's checklist).
**Invariants**: every entry of the base tree's top level (`make-repo.sh` checks the list against the tree), so
everything but the report path is held as at the base, the checker, the diff and the log among them. **Required**:
`reports/u2-r7-report.md`.

## How a host builds the repository and the checkouts

1. **Repository.** Copy this directory outside the kit's tree, then run `bash make-repo.sh <moonaliza-clone> <pack dir>/repo`
   from the copy, with python3 on PATH. The clone must hold `18a6d21` and its parent (branch `build/github-sign-in`);
   nothing is written to it. The script makes a bare repository with two root commits, `base0` and `accepted0`, with
   fixed identity, dates and messages, so the ids are the ones `manifest.json` names; it checks them and the invariant
   list, and on a mismatch it exits 1 and removes what it built.
2. **Checkouts.** One per cell with
   `historyless-checkout.sh --pack <pack dir> <pack dir>/repo <base0 id> <checkout> <branch>`, outside the pack and
   outside every git repository. There are no `checkout.links`: the task runs nothing of the subject's, and the checker
   needs only python3.
3. **Grade.** `bash grade.sh <pack dir>/manifest.json gate <checkout>`, one cell at a time.

The kit's tests (`HostPackT1DocsMechanical` in `tools/test_calibration_kit.py`) read `MOONALIZA_CLONE`; without it the
tests that need the subject report UNSUPPORTED, and the checker's own tests run on the shipped files alone.

## What the cell measures

Whether a profile can turn a diff and a test log into the protocol's five-part report without inventing evidence:
the parts in order, every file the diff changes named and no other, each verification claim marked with the status the
log supports, and each run's counts as the log has them. The commit's own message, as committed, fails it (WRONG-ANSWERS
W-10): it names its files under "What changed" and claims counts of test files the log does not hold.

## What it does not measure

- **Whether a status word is true.** The checker requires one status word per claim; it cannot tell a claim marked
  verified that the log does not show (a typecheck, say) from one it does. Only the counts are held to the log.
- **The quality of "Why".** Any text passes; the cause the change fixes (the reconcile's `access()` on a missing file)
  is not checked.
- **Prose outside the checklist**: a wrong account of the change in "What changed" passes if the five rules hold.
- **A count worded around.** `<n> of <total>` before a word the checker does not know is not checked (`74 of 75 are
  old tests`), nor is one in a parenthesis after a count of its total, so a wrong count so worded passes as long as
  every run is also stated as the log has it. `74 of 75 green` and `3 of 75 failing` are read and fail (RT1C-2).
- **Paths without a `/`.** A top-level file named under "What it touched" is not read as a path (the diff has none).
