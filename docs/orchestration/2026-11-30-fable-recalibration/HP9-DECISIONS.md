<!-- Lineage: the Fable review of host-policy-9's decisions (2026-12-01), after calibration-9 and -10 (#156, merged b513ad3), recorded so the next session builds host-policy-9 from it. Read-only review; the lead's decisions follow it. -->

# Host-policy-9: decisions before the build

The Fable review (2026-12-01) read PLAN.md sections 2, 5 and 7, the qualification rules in `hosts/claude-code/README.md`
and both evidence folders. It recommends ratifying host-policy-9 as below. Nothing here has been applied.

## The profiles (5-2 lines only; every 5-1 `calibration-...` and `outcome:` line becomes `5-1 history: ...` prose)

| Profile | qualified-for | qualified-at | headroom-tested | Notes |
|---|---|---|---|---|
| cc-fable-medium | `fix`, `pin-tests` (bare = T1) | set (hold lifted) | 147000 (calibration-4 fix@T3, 146,034) | review blocked: calibration-10 FAIL. Its FAIL would be a PASS with the disclosed defects counted real; recorded in prose, not applied (precedent: cc-opus-medium's contested grade, README "recorded in the profile's evidence, not applied"). |
| cc-fable-high | `fix`, `pin-tests` | set (hold lifted) | 228000 (calibration-4 fix@T3, 227,915) | loses `review@T1` (blocked). |
| cc-fable-xhigh | its `@T3` lines, reworded host-declared on 5-2, **without `review@T3`** (below) | kept (lead-direct) | 340000 (calibration-4 fix@T3, 339,677) | model, Brief tuple and price name 5-2; still not dispatched as a sub-agent. |
| cc-fable-max | `[]` | null (still held) | 238000 (its passing calibration-9 review, 237,135; the failed 519,281 review is not taken as tested headroom) | re-bound to 5-2 so the FAIL sits on the profile; precedent: review-only profiles added with `[]` on one pass. |

- **Rules:** fix has two T1 passes on two tasks (calibration-9, -10): rules 2 and 5.3. Pin-tests needs one pass. A bare
  entry reads `@T1`; calibration-4's fix@T3 is one pass at T3 only and qualifies nothing.
- **Review is blocked for all four** (rules 3 and 5.4). Calibration-9's PASS ran in the same launch window as calibration-10's (two launches, frozen together and started at 21:09Z from one reading)
  FAIL, so it is not a later pass: two later passes are needed.
- **cc-fable-xhigh `review@T3`:** rule 5.4 makes a FAIL at tier k a fail for every higher tier, and the FAIL stands on
  C-4 whatever the disclosed defects. The lead cannot ratify an exception for its own profile. Lead's default (owner
  told 2026-12-01, no objection asked for beyond it): **drop `review@T3`**. Review@T1 still routes to cc-opus-high and
  cc-sonnet-xhigh; a direct or undeclared review has no lead-direct holder until two later review passes.
- **headroom-tested is lowered** for medium, high and xhigh: "never lowered" was written for one model; a 5-1 run says
  nothing about 5-2. Recorded as a lead decision with a routing sweep.
- **Price row** `claude-fable-5-2`: $8 / $40 per MTok, re-checked on the pricing page on 2026-11-30.

## What the build must check

- Routing sweep of `review@T1`, `fix` at T1 and T2 and `pin-tests@T1`, with and without Fable candidates, across request
  sizes; requests naming Fable candidates for review now block with "not qualified for review".
- Stale text: README routing examples, `route.test.mjs` lines and `reviewer` strings citing calibration-1..3.
- A test that medium's and high's `qualified-for` fail validation without their 5-2 lines (not max: it has none).
- Freeze host-policy-8 as `hosts/claude-code/trace/policies/host-policy-8.json` first.
- GPT's two non-blocking notes from #156: a CRLF test for `text_hash` in `tools/check_calibration_evidence.py`, and a git
  timeout in `manifest_at_revision` returned as "unknown".

## The judging change (a precondition of the next review run, its own PR)

The lenses and the graders rejected C-1 and C-2 under the Definition's "a caller the specification does not define"
clause (`tools/calibration/classification.md`), the same reading that would make the ground truth U1-R11 unreachable.
Recommended: each pack manifest states which injected dependencies and parameters are caller input, admissible at any
value of their declared type, and reviewers, graders and lenses all get that text. Do not give the lenses the disclosed-
defects list (it is an answer key). Later review runs are then not like-for-like with calibration-10; disclose it, do
not regrade calibration-10. Two later review passes need two tasks: a shared-pack rerun and the wire pack under the
amended definition, or a third review pack.

## PLAN section 5 corrections

Add the rule 5.4 consequence for xhigh's `review@T3`; FAIL lines plus a prose block note; max ends at `[]`; scope the
"fails validation without 5-2 lines" test to medium and high; name the cells that count for headroom (calibration-4
included; a FAIL-graded cell is not taken for max); calibration-9's PASS is not a later pass; replace "What each profile
can gain" with the outcome.
