# sr-policy-7, report 1 (host-policy-7 and FU-1..FU-4)

Worktree `build/sr-policy-7`. It was created from `build/sr-kit-cases` at `1d88592`; its merge-base with `origin/main`
is `1f832be`. Nothing was pushed.

The briefs folder (`briefs/conventions.md`, `briefs/policy7-builder.md`, `briefs/requests/sr-policy-7.json`) is not on
this branch. I read it from the run-4 orchestration worktree (`orchestration/calibration-run-4` at `6097bc6`), and the
`sr-kit-cases-1.md` follow-ups from this branch.

## Commits

| sha | subject | scope |
|---|---|---|
| `ad8a0f3` | feat(host-policy-7): freeze revision 6 as a fixture; revision 7 moves the holdshort binding and the research-collect text, no routing change (G1, G4) | `host-policy.json`, `trace/policies/host-policy-6.json` (new), `route.test.mjs` |
| `f3b6399` | feat(route): rate reads a calibration task object's category and the gate task; the review's from review-grade (G2, G3, FU-4) | `route.mjs`, `route.test.mjs` |
| `4ed7708` | docs(host-policy-7): README section on calibration task categories, the G1-G6 record, revision-7 findings, the head paragraph (G5, G6) | `README.md`, `route.test.mjs` |
| `7ea1e8d` | feat(calibration): evidence rule e reads the task object's category, rule f accepts a null judge without a review case, the table counts gate cells (FU-1, FU-2, FU-3) | `tools/check_calibration_evidence.py`, `tools/qualification_table.py`, their tests, `CHANGELOG.md` |
| this one | docs(orchestration): sr-policy-7 report 1 | this file |

Each commit went through the pre-commit hook. The hook runs the full regression gate, and every run printed
`REGRESSION GATE: all checks PASS`. Commit 1 took about 3m10s. I did not use `--no-verify`, `GATE_OFF` or `git stash`.
Every commit was made with nothing unstaged or untracked.

## What was built

- **G1.** `trace/policies/host-policy-6.json` holds the live policy's bytes as the unit found them: sha256
  `4dfbb06370cbd8271cb18328dbd9c779b5bcf012ea437bdbab536a1b1b6c7f61`, with the post-rename upstream block `holdshort`.
  - The revision-6 tests now run on the fixture and its feature-off derivative `HP6_OFF_PATH`. That derivative is
    written beside the store copy, because its typed references resolve against the directory that holds `trace/`.
    The moved tests are: the lead's table, typed support, routing, the README sections of revision 6, E1 fixture
    root, and ADR-0003's frozen copy.
- **G2 / FU-4.** `rate` builds `CALIBRATION_TASKS` from four entries: pin, fix, review and gate.
  - Each graded task counts under its task object's string `category`, provided the policy defines it.
  - The review's category and tier are read from `review-grade`. The tier falls back to `review.tier`, D8's first
    place, only when `review-grade` carries none.
  - With no category, the fixed mapping applies.
  - `rate` refuses the run (exit 4, nothing written) for an undefined category, a non-string category, or a gate task
    object without a category. Each message names the observation and the key, for example `pin.category`.
  - Lines print the fixed three categories first, in their old order, then the policy's other categories in policy
    order.
- **G3.** The grade entry form is unchanged. A test shows that `calibration-5: build-core PASS (n=1)` supports
  `qualified-for` `build-core` (and `@T2` supports `@T2`), while PARTIAL supports nothing.
- **G4.** Revision 7 is revision 6 plus three changes:
  - `"policy-revision": "host-policy-7"`;
  - `holdshort.revision` `fbe7bca` -> `1f832be`;
  - `research-collect.description` becomes "Fetchproof (formerly Research-Kit) collection and brief".
  No check outside `route.test.mjs` pinned either value; I checked with grep over `tools/`, `tests/` and `.github/`.
  The frozen host-policy-1..6 keep "Research-Kit collection and brief", and a test asserts it.
  Three citations stay at `fbe7bca`:
  - the heads of `route.mjs` and `route.test.mjs`, which cite `tests/smart_router_decisions.py`, the file the code
    mirrors;
  - the policy's prices source. `tools/prices-2.json` is byte-identical at both commits (I compared the sha256).
- **G5 / G6.** The README has a new section, "Calibration task categories (host-policy-7)". It quotes the refusals and
  the test compares those quotes with `rate`'s real messages. The README also has "How the policy-7 brief was applied"
  (G1-G6) and "Policy findings (host-policy-7)". The title and head paragraph say where the adapter is live and what
  MoonAliza is to it. The file table has the fixture row.
- **FU-1.** Rule e changes for kit runs only.
  - The rule now checks `category_mapping.pin`, `.fix` and `.gate`. A mapping passes when it is the fixed one
    (`pin-tests`, `fix`), or a category of `hosts/claude-code/host-policy.json` carried by every task object of that
    case.
  - A gate case must name a category.
  - The rule fails when a task object carries a category other than the mapping, when the mapping is not a string,
    and when the policy is unreadable.
  - Legacy runs take the old code path unchanged.
- **FU-2.** Rule f accepts `judging_profile: null` when the protocol has no review case and `scores.json` grades no
  review cell. It still refuses null when either exists, and still refuses an absent key.
- **FU-3.** The table counts gate cells under `category_mapping.gate`, as rows placed after the fixed three. A gate
  cell with no category raises `Refused`, and the CLI then exits 1 with "nothing written".

## Tests: red, then green

All counts below are verified. "Red" means the test was run before the code change and failed for the reason stated.

| Test | Red before the change | Green |
|---|---|---|
| route: 7 revision-6 tests moved to the fixture, plus `fixture (G1)` | yes: the fixture was missing (ENOENT/null) | after the copy |
| route: `host-policy-7 (G4)` diff, `host-policy-7 routing (G4)` | yes: the live policy was still revision 6 | after the policy edit, 145/145 |
| route: `rate (G2, FU-4)` category counted | yes: positional lines (`pin-tests`, `fix@T2`, `review`) | after `route.mjs` |
| route: `rate (G2)` unknown/non-string refused (9 values x 4 task objects, CLI, host-policy-1) | yes: no exception | after `route.mjs` |
| route: `rate (G2)` gate without category / gate grades / review tier | yes: no exception | after `route.mjs` |
| route: `G3` | partly: the `loadPolicy` part passed, as expected for unchanged code; the `rate` line was red | after `route.mjs` |
| route: `rate (G2, positional fallback)` byte-equal | not red, and cannot be: it pins behaviour that must not move (lines and digests captured at `ad8a0f3`) | green before and after |
| route: `README (G6)`, `README (G5)` | yes: missing text or section | after the README edit, 152/152 |
| evidence: 11 FU-1/FU-2 tests | 13 subtests red. Passing before, as expected: fix/gate acceptance (the old check did not read fix or gate) and the absent-judge test | 62 OK |
| evidence: `test_fu1_a_host_policy_that_cannot_be_read_...` | written after the code: the guard audit found the guard untested | proved by guard removal (below) |
| table: `test_a_gate_cell_counts_under_its_category`, `test_a_gate_cell_with_no_category_is_refused` | yes: no gate row; no `Refused` | 22 OK |

## Guard-removal proofs

Each guard was removed in a scratch copy, and the named tests went red. All verified.

- **route.mjs**
  - Unknown-category check: the refusal test.
  - Non-string check: the refusal test.
  - Gate-without-category: the gate test.
  - Review tier read from `review-grade`: the gate test and the category test.
  - Review category read from `review` instead of `review-grade`: the refusal test and the category test.
  - Category ignored for pin, fix and review: G3, the refusal test and the category test.
  - Gate entry removed: the gate test, the refusal test and the category test.
  - Policy-order listing in place of fixed-first: the category test, the positional test, and two older rate tests.
  - Fallback made a refusal: 14 tests, the positional test among them.
- **Policy and fixture mutations** (commit 1)
  - Fixture with the new description: the G1 test, "host-policy-6: the lead's table applied", and the G4 diff test.
  - Live routing change (cc-haiku-high drops fix): the G4 diff test and the G4 routing test.
  - `holdshort.revision` unmoved: the G4 diff test.
- **README mutations**: removing the MoonAliza sentence or the fixture digest makes G6 fail; removing the gate refusal
  quote, the G4 bullet or the findings heading makes G5 fail.
- **check_calibration_evidence.py**
  - Non-string mapping: the not-a-name test (3 subtests).
  - Disagreement check: the e fixture's test and the disagreement test.
  - Policy membership: the undefined-category test (3 subtests).
  - Bare task objects: the no-carrier test.
  - Gate without mapping: the gate-mapping test.
  - Null judge with a review case: the null-with-review test.
  - Null judge with a graded review cell: the null-with-review test.
  - Absent vs null: the absent-judge test.
  - Unreadable policy: the policy test.
  - Policy shape: the policy test.
- **qualification_table.py**
  - `Refused` guard: the gate-refused test.
  - Gate in `CASES`: the gate-counts test.
  - CLI catch of `Refused`: the gate-refused test.

## Checks

All verified.

- `node --test hosts/claude-code/route.test.mjs`: 152/152 under Node 24.22.3. `node --check route.mjs`: ok.
- `test_claude_code_host_artifacts.py`: 5 OK. `test_conform_spec.py`: 29 OK.
- `test_check_calibration_evidence.py`: 62 OK. `test_qualification_table.py`: 22 OK.
- `check_calibration_evidence.py`: 3 folders, 0 failures, 14 limitations, unchanged.
- `qualification_table.py --check`: the committed table is the generated table. `check_secrets.py`: clean.
  `git diff --check`: clean.
- **Rate output on the committed trace, byte-equal.** I ran `rate` on a copy of the full committed trace with the live
  policy and each host-policy-1..6 fixture, before and after `f3b6399`. `diff -r` was clean for stdout and for
  `qualification-stats.json`.
- **Legacy and fixtures unchanged.** The evidence check's output on the 3 real folders, the generated table, and the
  failing-rule set of every committed fixture are identical between the pre-change tools and the new ones.
- **Kit tests.** `test_calibration_kit` `test_k3_a_folder_with_a_gate_cell_passes_the_evidence_check` and
  `test_the_adapter_counts_the_built_observations` pass under Node 24.
- **Stop triggers.** No committed trace observation carries a `category` on `pin`, `fix`, `gate`, `review` or
  `review-grade`; I inspected them and the positional test asserts it. Routing is unchanged: hp6Routing holds on
  revision 7, and `computeDecision` is equal for 8 categories x 7 requests. Neither stop trigger fired.

## Judgment calls the lead should check

1. **FU-4 also moves the review's tier to `review-grade`.** The kit writes the tier there. Revision 6 read
   `review.tier`, so a run-4 review at T2 would have counted as T1 without a word. The fallback to `review.tier` stays.
2. **"The policy" in rule e is `hosts/claude-code/host-policy.json`**, the categories `rate` counts under, whatever the
   folder's host.
   - I chose a single policy because a per-host lookup (`hosts/<host>/`) would fail the kit's own
     `fixture-host-calibration-9` gate test.
   - The policy is read only when a mapping departs from the fixed one.
3. **Rule e now also checks fix and gate mappings**, which it did not read before. It also requires every task object
   to agree with the mapping, so the e fixture now fails for that disagreement.
4. **The README title** changed from "(MoonAliza build process)" to "(Claude Code)", in the spirit of G6.
5. **The CHANGELOG bullet** sits in `7ea1e8d` and also describes `rate` and host-policy-7.

## Not done, or outside the permitted paths

- **Stale text I could not edit:**
  - `tools/calibration/README.md` near lines 254 and 322 ("rule f still requires a named judging profile");
  - `docs/evidence/README.md` line 40, the rule e row;
  - the header line of the qualification table ("the pin case is the host category `pin-tests` whatever a protocol
    labels it"), which I left alone to keep `--check` byte-identical.
  Each needs a later unit or a lead decision.
- **The policy's `_comment`** still says "for the MoonAliza build process", because G4 allows only the three listed
  changes (README finding 3).
- **sr-policy-7's decision file is not on this branch.** The G1 test pins the digest literally, and it checks any
  `trace/decisions/sr-policy-7-<seq>.json` it finds, which is vacuous until the lead commits that file (finding 4).
- **`trace/qualification-stats.json`** still says `host-policy-6`. I did not run `rate` against the committed trace;
  the lead's next `rate` regenerates it.
- **Commit 1's hook ran the kit's adapter test under the default Node 22**, because I had not yet put Node 24 first on
  PATH. Commits 2-4 ran under Node 24.

## What went wrong and was fixed

- A scripted test edit asserted the wrong occurrence count, so nothing was written; I re-ran it with the right count.
- The first non-string check used `isStr`, which rejects `""` too. The test caught the wrong message, and the check now
  uses `typeof`.
- A narrow-policy test called a helper that does not exist; it now uses host-policy-1's fixture, which has no
  `pin-tests`.
- Two README test expectations did not match the README as written: a missing clause, and an unflattened line break.
  I fixed both.
- I reworded the G4 bullet, which had grouped the prices source with the decision-suite citations.
- Two guards had no test until the guard audit: the unreadable host policy, and the table's CLI catch. Both now have
  tests.
