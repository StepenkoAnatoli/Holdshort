# sr-policy-7, fix report 1 (RP7-1..RP7-4 and the rule-e review note)

Worktree `build/sr-policy-7`. The unit started at `1b58ebe`. I merged `origin/main` (`7a25446`, which holds kit #120) as
`84f388f`. The merge had no conflict, CHANGELOG included. Nothing was pushed.

## 1. Commits

| sha | subject |
|---|---|
| `84f388f` | Merge remote-tracking branch 'origin/main' into build/sr-policy-7 |
| `c4c8354` | fix(calibration): a gate cell is derived from its observation, a null mapping is the fixed one, and rate validates the review's fallback category (RP7-1..RP7-4) |
| this one | docs(orchestration): sr-policy-7 fix report 1 |

Each commit went through the pre-commit hook, which printed `REGRESSION GATE: all checks PASS`. Node 24.22.3 was first
on PATH. I did not use `--no-verify` or `git stash`.

## 2. What changed

- **RP7-1 (S2).** `kit_scores` in `tools/check_calibration_evidence.py` now derives pin, fix **and gate**:
  - `pass` must equal `score is True`;
  - a cell present on one side only reports "`gate:<p>` is in scores.json only" (or observations.json only);
  - a value that is not an object reports "is not an object".

  A scores PASS over an observation that is FAIL, `score: null` or `gate: null` now fails rule c. The table then exits
  1 and writes nothing. The legacy loop near `:784` checks the would-fail flag, not derivation, and legacy runs have no
  gate, so I left it unchanged.
- **RP7-2 (S3).** In `case_mapping`, a `null` mapping for pin, fix or review is the fixed mapping, provided no task
  object carries a category. A task object that does carry one fails with the usual disagreement message. A null gate
  still fails ("not a category name"). The table already read null as the fixed mapping.
- **Outside-scope note (done).** Rule e now also checks `category_mapping.review`:
  - it is read against `review-grade`'s category, where the kit writes it (`TASK_OBJECT`);
  - the fixed mapping is `review`;
  - `banana` fails, both as a disagreement with `review-grade` and as a category the policy does not define.
- **RP7-3 (S3).** In `route.mjs rate`, the review's category is read from `review-grade` first. When `review-grade`
  carries none, it falls back to the candidate's `review` object, as the tier does. The refusal names the key it was read
  from, for example `review.category "nope" is not a category of the policy` (exit 4).
  - The builder's assertion that a category on `review` is ignored is reversed: it now counts under that category.
  - A new assertion checks that `review-grade`'s category wins when both objects carry one.
- **RP7-4 (S4).**
  - `rate` refuses a pin, fix or gate that is neither an object nor null (exit 4): "`<key> <json>` is not a task object
    (an object, or null when the task was not run)".
  - **Pin and fix are aligned with the gate.** This was trivial: every committed trace observation's pin and fix is an
    object or null, and the rate output is byte-identical. `review-grade` keeps its old behaviour, where a non-object
    counts nothing.
  - Stale text updated:
    - `tools/calibration/README.md`: the category paragraph (null mapping, "reads", the `review` fallback), the gate
      paragraph (rule c derives gate cells), and the null-judging-profile paragraph (rule f now accepts it);
    - `docs/evidence/README.md`: the rows for rules c, e and f;
    - the checker's docstring;
    - the adapter README: the fallback, and two new refusal quotes, which the G5 test checks against real messages;
    - the CHANGELOG bullet.
  - **The table header sentence is unchanged.** It is generated text, so editing it would change the committed
    `docs/evidence/qualification-table.md` and break `--check` byte-identity.

## 3. Tests: red, then green

All counts are verified. Each test was run red on the pre-fix code before the fix went in.

| Test | Red before the fix | Green |
|---|---|---|
| evidence `test_rp7_1_a_gate_score_its_observation_does_not_give_fails_derivable` (4 subtests: FAIL, ungraded, null gate, non-object; plus observation-only and a consistent FAIL) | yes: 4 subtests and the observation-only case | yes |
| evidence `test_rp7_2_a_manifest_with_no_pin_or_fix_category_passes_rule_e_under_the_fixed_mapping` (folders built by `observations.py` from the kit fixture manifest, with `cases.<c>.category` removed for fix, pin and review; plus null with a carried category) | yes: fix, pin, and the null-carried case. The review subtest passed, as expected, because review was unchecked before | yes |
| evidence `test_rp7_review_mapping_is_checked_like_the_others` | yes: `banana` passed | yes |
| table `test_a_gate_pass_its_observation_does_not_give_is_refused` (FAIL, null score, null gate: exit 1, nothing written) | yes: 3 subtests | yes |
| route `rate (RP7-3)` (`nope`, 7, null, an array on `review`; and the CLI) | yes | yes |
| route `rate (RP7-4)` (`true`, `false`, `'PASS'`, an array, 1, each on gate, pin and fix; the CLI; null and absent count nothing) | yes | yes |
| route `rate (G2, FU-4)`, with the reversed assertion | yes | yes |

Totals: route 154/154, evidence 65 OK, table 23 OK, host artifacts 5 OK, conform spec 29 OK, calibration kit 179 OK
(11 skipped).

## 4. Guard-removal proofs

Each guard was removed in turn, and the named tests went red. The files were then restored, and `cmp` confirmed it.

- **A. Gate in the rule c loop.** Red: rp7_1, and the table's gate-refused test.
- **B1. Null accepted as a mapping name.** Red: rp7_2.
- **B2. Null treated as the fixed mapping.** Red: rp7_2.
- **C. Review in the rule e loop.** Red: the review-mapping test.
- **D. Review read on `review-grade`** (the code reads `review` instead). Red: the review-mapping test.
- **E. The `review.category` fallback.** Red: RP7-3, and G2/FU-4.
- **F. The non-object refusal.** Red: RP7-4.
- **G. `review-grade` read first** (the order swapped). Red: G2/FU-4, through the `onBoth` assertion.
- **README quotes.** Removing either new refusal quote from the adapter README turns README (G5) red.

## 5. Checks, byte-identity, and what is left

- **Commands.** All verified:
  - `node --check route.mjs`: ok;
  - `node --test hosts/claude-code/route.test.mjs`: 154/154;
  - `qualification_table.py --check`: the committed table is the generated table;
  - `check_calibration_evidence.py`: 3 folders, 0 failures, 14 limitations;
  - `git diff --check`: clean;
  - the hook's full gate: PASS.
- **Byte-identity.** Pre-fix tools come from `git archive` of `84f388f`. All outputs below are byte-identical between
  those tools and the fixed ones (`diff -r` clean):
  - `rate` on a copy of the full committed trace, under the live policy and each of host-policy-1..6: stdout, and
    `qualification-stats.json`;
  - the evidence check's output on the 3 legacy folders;
  - the check's output on every committed fixture folder;
  - the generated table.
- **Judgment calls the lead should check.**
  1. Pin and fix are aligned with the gate under RP7-4; `review-grade` is not.
  2. A null review mapping is also read as the fixed mapping, by the same reasoning as for pin and fix. The brief named
     only pin and fix.
  3. A category on the candidate's `review` object now counts. The builder's test had asserted it was ignored.
- **Left undone.**
  - The qualification table's header sentence ("the pin case is the host category `pin-tests` ... whatever a protocol
    labels it"), to keep `--check` byte-identical. Changing it needs the committed table regenerated, which is a lead
    decision.
  - `kit_fewer_prong` still does not check a would-fail flag on kit pin, fix or gate cells. That is outside this scope.

## Fix 2: Codex review on 351ba8e, two P2 findings

- **Table rows pooled categories** (`tools/qualification_table.py`, `host_section`). A row is now one case under one
  category, for every case. A run whose case counts under another category holds `-` in that row. A gate that is
  docs-mechanical in run 4 and build-core in run 5 now gives two rows of `1 of 1`, not one `build-core / docs-mechanical`
  row of `2 of 2`. Pin and fix had the same issue and get the same fix. The committed table is byte-identical
  (`--check` passes).
- **Rule e read the review's category from `review-grade` only** (`tools/check_calibration_evidence.py`, `case_mapping`).
  The new `task_category` resolves it with `rate`'s precedence: `review-grade` first, then the candidate's `review`
  object. With mapping `review`, no category on `review-grade` and `review.category` set to `build-core`, the check now
  fails. `rate` counts the same observations under build-core, and I confirmed that. When both objects carry a
  category, `review-grade`'s wins in both tools.
- **Tests, red first.** Table: `test_a_case_whose_category_varies_between_runs_gets_one_row_per_category` (gate and
  pin subtests, both red before the fix). Evidence: `test_the_review_category_is_resolved_with_the_routers_precedence`
  (red: the fallback folder passed).
- **Guard-removal proofs.** Each guard was removed, the named test went red, and `cmp` confirmed the restore:
  - the table's per-category cell filter;
  - the `review` fallback;
  - the precedence (swapped so the `review` object is read first: red through the both-carry case).
- **Checks.** route 154/154, evidence 66 OK, table 24 OK, `qualification_table.py --check` passes, evidence check 3
  folders with 0 failures. `docs/evidence/README.md` now describes the row rule and the review precedence.
