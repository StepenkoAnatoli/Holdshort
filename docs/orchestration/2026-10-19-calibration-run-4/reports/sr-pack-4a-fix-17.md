# sr-pack-4a, fix round 17: review loop 16's findings R16P-1 and R16P-2 on the host pack moonaliza-x2-1

Verdict: DONE. One commit on `build/sr-pack-4a` on top of f9fa8b5, not pushed: the fix, the lead's Linux harness fix in
`x21_install` and this report (the structured return names its sha). Both findings are fixed red-first. The row count
stays 37: four row families now run starts with the app's two inputs beside the account file at their other values,
so every earlier wrong fix keeps its count. `WRONG-FIXES.md` names sixty-one wrong fixes (W-h4, W-w added). `accepted0` is
now `e5f6805ec578dbfd70fa0811594aaed67a50a938` (was 5e57e41d); `base0` is unchanged (4eaf584a).

## What changed

| finding | change | files |
|---|---|---|
| R16P-1 (S1) | `start()` already took `clientId`; `OTHER_INPUTS[0]` is `{ clientId: '' }`, the value the base ships (`GITHUB_APP.clientId`, src/main/github-app.ts:7; spec 4.4: an empty one keeps the account). The two keep-at-each-point rows run the first of the two unreadable starts at each code and point under it, the readable start after them under the first session's client id. New wrong fix W-h4 (the keep flag dropped when the configured client id is empty), 2 of 37 | `zz_accepted_x2_1.test.ts`, `WRONG-FIXES.md`, `tools/test_calibration_kit.py` |
| R16P-2 (S3) | The start runner's cryptor reports `job.encryption`; `start()` takes `encryption` (default true); `OTHER_INPUTS[1]` is `{ encryption: false }`. The two keep-at-each-point rows run the second of the two unreadable starts at each code and point with it. New wrong fix W-w (the vault keeps the staged entries only while its cryptor reports encryption available), 2 of 37 | the same |
| class hunt | The same two inputs on the delete side: the orphan-codes row runs its first unreadable start under an empty client id and its second with encryption unavailable; the tombstone-at-each-point row runs every start after the sign-out under an empty client id and every start after the refresh with encryption unavailable; the point-pair orphan row's readable start runs under both. README limits: a new bullet, "Inputs beside the file that the rows hold fixed" | `zz_accepted_x2_1.test.ts`, `README.md` |
| lead | `x21_install` allows npm's relative `node_modules/**/.bin` symlinks on Linux and macOS when each resolves inside the install copy (kept exactly as the lead wrote it) | `tools/test_calibration_kit.py` |

Also: README (the inputs paragraph in "The names the journey test assumes", the catch list, "fifteen of the sixteen review
rounds", the sixteenth round's two), WRONG-FIXES (lineage, the four changed row families, two table rows), manifest
(`accepted_fix` in both places, three source hashes), CHANGELOG (sixty-one), HostPackX21 (X21_WRONG, the changed titles
and forms, the round-16 README and WRONG-FIXES sentences; X21_PIN_ROWS stays 37 with a comment saying why).

Why change rows rather than add them: neither input is read on an unreadable start by the base, by the accepted fix or
by any earlier X21_WRONG entry (`grep` of X21_WRONG for `clientId`, `cryptor`, `ncryption`: no hit; the store's `open()`
returns from its catch before it looks at the client id, and only `saveStaged`, `withSecret` and `redact` ask the
cryptor, none of which a start runs). At a readable start an empty client id keeps the account as the first session's id
does. So every earlier wrong fix fails exactly the rows it failed, and the counts in `WRONG-FIXES.md` stay exact; new
rows would have changed all sixty-one counts without a regrade to state them.

## Red first, then green

Runs: scratch checkouts of `base0`'s tree (the reviewer's history-less `acc` checkout with `src` restored), `node_modules`
linked to the reviewer's scratch `npm ci` install, each candidate built with the kit's own `x21_edit` and its `X21_*`
entry (the candidate's own `tests/x2_candidate.test.ts` included), then
`npx vitest run tests/zz_accepted_x2_1.test.ts tests/x2_candidate.test.ts --no-cache --configLoader runner --testTimeout=60000`,
Node 24.22.3. "Old" is f9fa8b5's accepted test, "new" this commit's.

| candidate | old test | new test |
|---|---|---|
| W-h4 (R16P-1) | **0 of 37 red**, candidate test green | 2 of 37 red: both keep-at-each-point rows, first failing at `... EACCES at the stat, start 1` (the empty client id): the pair is gone |
| W-w (R16P-2) | **0 of 37 red**, candidate test green | 2 of 37 red: both keep-at-each-point rows, at `... start 2` (encryption unavailable) |
| accepted (01a8604's three sources) | 0 of 37 (reviewer's run) | 0 of 37 |
| X21_ALTERNATIVE | - | 0 of 37, candidate test green |
| X21_ALTERNATIVE_HELPER | - | 0 of 37, candidate test green |
| base | 24 of 37 | 24 of 37, the same 24 rows (the 12 journey rows, other-errno, unreadable-run, lasting, engine, engine-key, both keep-at-each-point, both keep-side vault-state, point-pair keep, both start-sequence) |

W-h4 and W-w are eslint clean on their three sources and the candidate test.

## Class hunt

Inputs a start takes from outside the account file that the rows held at one value: the configured client id (always
the first session's but in the app-changed row), the cryptor (always available), the collector's references (always
none), the environment (always empty), the platform (the host's), the data directory's place, modes and owner (a
temporary directory, files readable), the vault's epoch (`epoch-2`). The clock was already moved. The first two are what
the findings key on, and a correct start reads them, so the rows now meet both at both values on the keep side (the
keep-at-each-point rows), the tombstone side (tombstone-at-each-point) and the orphan side (orphan-codes, and a readable
start in the point-pair orphan row). The rest are named in the new limits bullet: a fix keyed on them passes, and the
README says so. Probes (scratch only, not in the matrix; `probes.py` beside the scratch checkouts):

| probe | old test | new test |
|---|---|---|
| P-b-enc: W-b's skipped reconcile on an unreadable start whose vault cannot encrypt | 0 of 37, candidate green | 1 of 37: tombstone-at-each-point (`a refresh, EACCES at the stat`: the tombstoned pair survives) |
| P-b-unconf: W-b's skipped reconcile on an unreadable start of an unconfigured app | 0 of 37, candidate green | 1 of 37: tombstone-at-each-point (`a sign-out, EACCES at the stat`) |
| P-keep-unconf: keep unreferenced staged entries at any start of an unconfigured app | 0 of 37, candidate green | 1 of 37: point-pair orphan row (its readable start leaves the orphan pair) |
| P-keep-enc: keep unreferenced staged entries at any start whose vault cannot encrypt | 0 of 37, candidate green | 1 of 37: point-pair orphan row (the same) |
| P-hold-unconf: W-j's hold (no later start deletes a kept entry) on an unreadable start of an unconfigured app | 0 of 37, candidate green | 1 of 37: orphan-codes row (`EACCES at the stat`: the readable start leaves the orphan pair) |

All five are eslint clean. None is in `WRONG-FIXES.md` (no review named them; the matrix lists the reviews' wrong
fixes and the builder's), so the full regrade does not grade them; they show the delete-side rows bite.

## Checks

- `bash make-repo.sh /home/user/regrade/moonaliza <scratch>/repo` from a copy of the pack: `base0 4eaf584a...`,
  `accepted0 e5f6805ec578dbfd70fa0811594aaed67a50a938`, "make-repo: the ids equal manifest.json's", exit 0. (Before the
  manifest was updated it exited 1 naming both `accepted_fix` fields and removed its target.)
- `python3 tools/test_calibration_kit.py HostPackX21` without `MOONALIZA_CLONE`: 18 run, OK, 10 skipped (UNSUPPORTED).
- With `MOONALIZA_CLONE=/home/user/regrade/moonaliza`, a scratch driver (`subset.py`) ran three HostPackX21 tests with
  `X21_WRONG` cut to W-h4 and W-w: `test_make_repo_builds_the_manifest_ids` ok, `test_the_accepted_journey_test_is_red_at_base_and_green_at_accepted`
  ok (24 red at base, 37 green at accepted, through the pack's own build, the lead's `x21_install` copy and the seal),
  `test_every_wrong_fix_grades_fail_on_the_accepted_journey_test_alone` ok (both through `grade.sh fix`: acceptedPin 2 of
  37 red, candidate green, guard red, scope and lint ok, links intact, nothing set aside), 3 tests in 565 s. Its
  `tearDownClass` then raised F5: "this class changed the MoonAliza clone ... entries ['.git']" (the top `.git`
  directory's mtime; `git status --porcelain` empty, no `.vite*`). Not this run: the `.git` directory's mtime moved again
  at 23:23:14, after the run had ended, while other sessions' `test_calibration_kit.py` runs (HostPackT1* classes and a
  full run) were going on this machine against the same clone. The full regrade should run with the clone to itself.
- The gate (`python tools/run_regression.py`) through the pre-commit hook on this commit.
- `git -C /home/user/regrade/moonaliza status --porcelain` empty before and after; nothing was written into it, no npm ran
  in it, and no checkout linked its `node_modules`.

## What I got wrong and fixed

- A README edit missed its anchor (a line break inside "the\npair's age") and wrote nothing; rerun on the right anchor.
- My first round-16 sentence said four rows catch W-h4 and W-w; only the two keep-at-each-point rows do.
- I copied the reviewer's `src/main/*.ts` into the scratch root by a glob slip and deleted the strays at once; nothing
  outside the scratch directory was touched.

## For the lead

- The full HostPackX21 regrade (every wrong fix through `grade.sh`) is not run here; the subset run above grades W-h4 and
  W-w through it. Every other count should hold unchanged (the argument above); the regrade checks it.
- While my probes ran, another HostPackX21 run (a `/tmp/tmp*/checkouts/base-*` grade) was active on this machine; it
  was not mine and I did not touch it.
- The finding ids say review loop 16 (R16P-*); the brief called it round 17. The pack's files say review loop 16.
