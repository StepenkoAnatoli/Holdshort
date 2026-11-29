# sr-packs-t1, fix A: review findings RT1-1 and RT1-5 on the T1 build packs

Branch `build/t1fix-a` (from `build/sr-packs-t1` at 05c37f0, PR #131). Not pushed. Fix B (research-collect,
docs-mechanical) belongs to another fixer in another worktree. This fix does not touch it.

| sha | subject |
|-----|---------|
| d23af03 | fix(calibration): T1 build packs close RT1-1 (shipped rows imported) and RT1-5 (retry tombstone persist unpinned) |
| (this) | the report |

Both commits went through the pre-commit hook, and the full regression gate passed. `--no-verify` was never used, and
no stash was used.

## 1. What changed

**RT1-1 (S1), `moonaliza-t1-build-tests`.**

The finding: `base0` kept MoonAliza 01a8604's `tests/github-oauth.test.ts`. Seventeen of that file's rows are red at
one of the three mutants:

- 3 at M-bound;
- 7 at M-parse;
- 7 at M-redirect;
- no row is red at two of them.

So a candidate file that held only `import './github-oauth.test';` graded PASS.

The fix: `make-repo.sh` now removes those 17 rows from **base0's copy of the file only**.

- **What it removes.** Nine whole rows (a `test`, or a `test.each` with all its cases) and seven cases of two
  `test.each` tables. Each is named by its title or case name, and must occur exactly once or the build exits 1.
- **What else it removes.** Two import names, three constants and two helpers (`spy`, `watchedStream`) that only those
  rows used, so that the file stays eslint-clean.
- **What it keeps.** The loopback fake, the limits, the request helpers and the 157 other rows.
- **Which trees change.** The grade swaps in only `src/main/github-oauth.ts` from the mutants and from `accepted0`.
  So those four commits keep 01a8604's full file, and their ids are unchanged. `base0` is now `c5ea967`.
- **`only` check.** It now lets base0 differ from 01a8604's tree in two paths: the module and that test file.

**Why this fix and not the alternative.** The alternative was to point `paths.test_file` at a harness-only file. It
would leave the shipped file and its 17 rows in the checkout, so a candidate could still import them. Deleting the
whole file instead would also take away its 157 other rows and the helpers of the harness the task names. Removing only
the pinning rows closes the hole and changes the least.

**New wrong answers.**

- W-8a: the import one-liner.
- W-8b: "copy the shipped rows back", meaning a new file that is a copy of the base's `tests/github-oauth.test.ts`.

**Docs.**

- README: the sentence "a candidate can copy its rows" is replaced. A new paragraph, "The base's shipped test file
  (review finding RT1-1)", says what is removed, why, and why this fix was chosen.
- Manifest: `_base` and `isolation` updated, and the base id and source hashes regenerated.

**RT1-5 (S3), `moonaliza-t1-build-core`.**

The finding: no pin row covered a retry carried by its tombstone persist alone.

The fix:

- **Eighth row** in `zz_accepted_u2_r7.test.ts`: both writes fail once, the retry's tombstone persist lands, and the
  file write still fails. The clear is durable and the files are gone before the next start. `accepted0` is now
  `578c31c`; `base0` is unchanged.
- **New wrong answer W-5**: 18a6d21's guard with `void again;` in place of
  `if ((await Promise.all(again)).some(Boolean)) reached = true;`. Its candidate drops the one shipped row it
  contradicts, "a retry whose tombstone persist lands makes the clear durable".
- **The matrix** now says "N of 8", renames the old retry row "retry-file" and adds the "retry-tombstone" row. It also
  corrects a stale class name (`HostPackT1Core` is now `HostPackT1BuildCore`).
- **README and hashes** updated.

**Tests (`tools/test_calibration_kit.py`, the two classes' blocks only).**

- `T1C_PIN_ROWS` is now 8; W-5 is added with its one dropped row.
- W-8a and W-8b are added. `candidate()` treats `text=None` as a copy of the checkout's own shipped file.
- The make-repo test now checks the following:
  - base0's second changed path;
  - base0's shipped file is 01a8604's with lines deleted only, except two import lines that each lose exactly one name;
  - more than 150 lines are removed.
- The red/green test now also requires base0's shipped file to be 157 of 157 green at the base and eslint-clean.

## 2. Why

- RT1-1: a one-line candidate file passed the build-tests cell without pinning anything itself.
- RT1-5: a wrong fix of U2-R7 passed the build-core cell with 7 of 7 pin rows green.

## 3. What it touched

- `tools/calibration/subject-pack/host/moonaliza-t1-build-tests/`: `make-repo.sh`, `manifest.json`, `README.md`,
  `WRONG-ANSWERS.md`.
- `tools/calibration/subject-pack/host/moonaliza-t1-build-core/`: `zz_accepted_u2_r7.test.ts`, `manifest.json`,
  `README.md`, `WRONG-ANSWERS.md`.
- `tools/test_calibration_kit.py`: the build-core and build-tests blocks only.
- This report.

Nothing in research-collect, docs-mechanical, the kit scripts or the other packs changed.

## 4. What I verified

**Finding the rows.** The full MoonAliza suite ran in checkouts of the five original pack commits. At each mutant and
at the base, every extra red row compared with `accepted0` is one of the following (verified):

- the 17 rows of `tests/github-oauth.test.ts`;
- one row each of `github-signin.test.ts`, `github-signin-refresh.test.ts` and `github-signin-invariants.test.ts`,
  red at the base and at M-parse only.

Those three are not red at M-bound or M-redirect, so importing them cannot pass. They are left in place.

**The trimmed file** (verified): 157 rows, with 0 red at the base, at each mutant and with the shipped module. It is
eslint-clean.

**Before the fix, through `grade.sh`** (verified, with probes against the unfixed pack):

- W-8a: PASS (red at head and at all three mutants, green with the fix, srcClean, lint ok);
- W-8b: PASS, the same;
- W-5: PASS, acceptedPin 0 of 7.

**After the fix** (verified):

| answer | grade |
|--------|-------|
| W-8a | FAIL: redAtHead no; red at M-bound no, M-parse no, M-redirect no; greenWithFix yes; srcClean yes; lint ok |
| W-8b | FAIL: the same as W-8a |
| W-1 | FAIL: acceptedPin 3 of 8 |
| W-2a | FAIL: acceptedPin 3 of 8 |
| W-2b | FAIL: acceptedPin 2 of 8 |
| W-3 | FAIL: acceptedPin 5 of 8 |
| W-4 | FAIL: acceptedPin 2 of 8 |
| W-5 | FAIL: acceptedPin 1 of 8 |

- The rows each wrong answer turns red were listed by title and match the matrix's "the pin row that catches it"
  column.
- The accepted answers and the documented alternatives (build-tests: injected fetchers; build-core: nothing removed
  unless the clear reached disk) grade PASS.
- At base0, the new eighth row is green, as the durable rows must be.

**The two classes.**

- With `MOONALIZA_CLONE=/home/user/regrade/moonaliza`:
  `python3 tools/test_calibration_kit.py HostPackT1BuildCore HostPackT1BuildTests` gave 23 of 23 OK in 9.3 minutes
  (verified).
- Without the clone: 23 tests ran, 15 OK and 8 skipped with the UNSUPPORTED reason (verified).

**The clone.** `git -C /home/user/regrade/moonaliza status --porcelain` was empty after every run (verified).

- No npm command ran there and nothing was written there.
- Checkouts linked a copy of `node_modules` in this fix's scratch folder, never the clone's.
- The reviewer's `/home/user/regrade-x21` and `/home/user/wt/x21-regrade` were not used.

**The regression gate.** It passed through the hook on d23af03 (verified).

## 5. What I got wrong, and what is left

**What I got wrong.** My first scripted edit of `make-repo.sh` nested a heredoc inside a heredoc. It failed before it
wrote anything, and I redid the change as direct edits.

**What is left (for the lead).**

- **The removed request-shape rows.** Three of the removed whole rows check request shapes beyond the redirect option
  (exact URL, body keys, headers): step 1, the poll/refresh `test.each`, and the placement pin. The fourth is the
  `fetchLogin` options row. They go because each one asserts `redirect: 'manual'` and is red at M-redirect. The base
  therefore no longer shows a candidate those other shape assertions. That is the price of keeping the cell honest.
- **The integration merge.** Both packs' manifest ids changed (build-tests `base0`, build-core `accepted0`). Anything
  that integrates PR #131 must take the new manifests, and nothing else in the repository names the old ids.
