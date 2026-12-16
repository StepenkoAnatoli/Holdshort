# Fable review runs under G-3: run plan (calibration-11 and calibration-12)

Status: **calibration-12 ran on 2026-12-02** (its evidence is frozen in `docs/evidence/2026-12-02/claude-code-calibration-12/`).
**Calibration-11: plan and launch packet, not frozen, not run.** The owner approved preparing them (2026-12-01). Its
launch needs the owner's usage reading, under 30 minutes old, and the owner's go.

## 1. Why

Host-policy-9 (#158) re-bound the Fable profiles to `claude-fable-5-2`. Calibration-10's review FAIL blocks `review`
for all four (rules 3 and 5.4): `cc-fable-medium` and `cc-fable-high` hold `fix` and `pin-tests` only, `cc-fable-max`
holds nothing and is still held, and `cc-fable-xhigh` lost `review@T3`. Two later review passes on two different tasks
lift the block (HP9-DECISIONS.md). Calibration-9's review PASS ran in the same launch window as calibration-10's FAIL,
so it is not a later pass.

The judging change was their precondition. G-3 (#160, `tools/calibration/classification.md`) is now on main: admissible
input is the caller input the protocol declares, and the specification's promises hold for all of it.

## 2. The runs

Two launches, one per task, each a kit run on the Claude subscription through the Workflow tool, as in run 4 and
calibration-9 and -10. HP9-DECISIONS.md names the two tasks: "a shared-pack rerun and the wire pack under the amended
definition".

| run | pack | cells | judging |
|---|---|---|---|
| calibration-11 | `shared-bounded-reader` (the shared pack) | review only: fable-medium, fable-high, fable-xhigh, fable-max | cc-opus-high: 4 graders, clustering, 3 lenses per cluster |
| calibration-12 | `moonaliza-t1-u1-wire` | the same four | the same |

- **Review only.** `profiles` is empty and all four Fable profiles are `review_only_profiles`. Medium and high hold
  `fix` and `pin-tests` already (two T1 passes on two tasks), and no other pin or fix entry is at stake.
- **The declaration.** Each protocol's `classification.caller_input` is the pack's JSON block, copied unchanged:
  - `tools/calibration/caller-input.md` (shared);
  - `tools/calibration/subject-pack/host/caller-input.md` (wire).

  The lead keeps the wire declaration at the declared types (decision 1).
- **The same packs, a second time.** These are the only two packs with a review case. The same four profiles reviewed
  both on 2026-11-30. No context carries between sessions, but each run is a second measurement on a known task. Each
  protocol says so in its `limits`.

### What each profile can gain (host-policy-10, after both runs)

| profile | both runs PASS | one or none |
|---|---|---|
| `cc-fable-medium`, `cc-fable-high` | `review` (bare, T1): two later passes on two tasks | review stays blocked; a FAIL is one more fail |
| `cc-fable-max` | `review` recorded, the hold kept (`qualified-at` stays null): qualification does not authorize dispatch (amendment B below; until 2026-12-02 this cell read "and the hold lifted") | stays `[]` and held |
| `cc-fable-xhigh` | the block lifted, so `review@T3` may be re-declared as the lead's own inline work (E3); the lead's call at ratification | no `review@T3` |

The grade stays the preregistered rule's. A review whose grade turns on a lens vote about a disclosed real defect is
reported beside its grade, as in calibration-10.

**Amendment B (2026-12-02, decided with the owner and GPT; calibration-11 not frozen).** It is made after
calibration-12 was graded, so its results were known when this was written: medium, high and max PASS, and xhigh FAIL.
It changes what a PASS leads to, never how a cell is graded:
- **cc-fable-max.** If both runs PASS, host-policy-10 records `review` for it and keeps the hold: `qualified-at` stays
  null, as host-policy-8 held it with `review`, so Gate 2 and `dispatch` keep refusing it.
  - **Why:** a review pass shows the capability. It does not show that max is worth its cost: its calibration-12 cell
    used 374,156 tokens, about 2.6 times medium's 141,511.
  - **What lifting the hold needs:** a separate decision by the owner, on comparative quality evidence against the
    cheapest qualified profile and an owner-set cost ceiling. It may be narrowed to one category or tier.
  - **The hold line** names that condition and a reassessment 30 days after host-policy-10 is ratified, so it does not
    stay by default.
- **No automatic retry.** If medium, high or max does not PASS calibration-11 (PARTIAL or FAIL), its review stays
  blocked. Any later attempt, after a PARTIAL as after a FAIL, is only a new, independent task that the owner
  authorizes, with its pass rule and judging frozen before it runs; never a rerun of these packs. cc-fable-xhigh already
  failed calibration-12, so its row's right-hand column applies whatever calibration-11 shows. No third pack is planned
  for it.
- **What ratification records about G-3:**
  - calibration-9 and -10 were judged before G-3, and calibration-11 and -12 under it;
  - the decision rests on the two G-3 runs, never a pooled count of four;
  - the grade changes between the two regimes are not attributed to model capability alone;
  - the judge is cc-opus-high, host-declared and not independent (the protocols' `limits`).

## 3. Tokens and Gate 4

The figures are the same profiles' review cells and judging in calibration-9 (shared) and calibration-10 (wire), from
their `tokens-and-estimates.md`. A 20% margin is added to the Fable cells, and room for more clusters to the lenses.

| item | calibration-11 (shared) | calibration-12 (wire) |
|---|---|---|
| Fable review cells (medium, high, xhigh, max) | 599k (97k + 108k + 157k + 237k) | 1.18M (139k + 218k + 303k + 519k) |
| margin on the Fable cells, 20% | 120k | 236k |
| 4 review graders (cc-opus-high) | 374k | 491k |
| clustering | 83k | 89k |
| lenses (105k-110k each; 108k in calibration-12) | up to 5 clusters: 1.62M (547k in calibration-9; amended 2026-12-02 from 3 clusters, 945k) | up to 6 clusters: 1.98M (1.65M in calibration-10) |
| **upper** | **2.80M** (amended 2026-12-02 from 2.12M) | **3.98M** |

The uppers assume the cluster counts above; the kit does not cap them. Calibration-10 made five clusters where its
plan allowed three. Each cluster past the assumed count adds three lenses, about 0.33M tokens and +0.005 on seven_day.
The standing stop at seven_day 0.90 is the backstop.

Gate 4 (run 4 LAUNCH section 3): the seven-day headroom is `(0.80 - u) / 0.015` Mtok.

| launch | seven-day cost | admitted when seven_day is at most |
|---|---|---|
| calibration-11 alone | +0.042 (amended from +0.032) | 0.758 (amended from 0.768) |
| calibration-12 alone | +0.060 | 0.740 |
| both from one reading (6.1M; moot since calibration-12 ran alone) | +0.092 | 0.708 |

The owner's plan shows no five-hour window; it is recorded as 0.

**Amendment (2026-12-02, after calibration-12; calibration-11 not yet frozen).** Calibration-11's lenses are re-estimated
at up to five clusters, where three were assumed: calibration-9 made two clusters on the shared pack before G-3; on the
wire pack, calibration-10 made five before G-3 and calibration-12 eight under it, above that plan's six (two runs: an
observed difference, not an isolated effect of G-3). A lens
cost 108k in calibration-12 (2,593,031 tokens over 24 lenses), so five clusters are 15 lenses, 1.62M. Calibration-11's
upper is 2.80M (599k + 120k + 374k + 83k + 1,620k, rounded up), admitted at seven_day 0.758 or less. Its packet carries
no pair entry: no pair can launch now that calibration-12 ran alone, and the launch step refuses a launch count with no
upper estimate, so `launches_from_this_reading` 2 is refused (decision 4, superseded).
Calibration-12's figures and packet are unchanged: they are frozen with its evidence.

**Weekly Fable** (not modelled by the policy; the owner's reading reports it):
- Calibration-9 and -10 moved it about 0.039 per Mtok of Fable tokens (amendment A-1, 2026-12-01).
- These runs hold 0.72M (shared) and 1.42M (wire) Fable tokens with margin, about +0.03 and +0.06. The amendment above
  leaves calibration-11's figure as it was: the lenses run on Opus.
- The limits stay the plan's: no launch at weekly Fable 0.65 or above, no pair from one reading at 0.55 or above.

The standing rules apply: stop and save at seven_day 0.90, and no new launch past 0.85. The launch step itself enforces
Gate 4 against these uppers and the weekly Fable limits, from the owner's recorded reading (kit Item 3.6, LAUNCH.md).

## 4. Decisions (the lead's, 2026-12-01)

1. **The wire declaration stays at the declared types.** A fetcher resolving `undefined` or `null` is outside
   `Promise<Response>`, so it is not admissible input, as HP9's rule says ("any value of its declared type"). The owner
   was told and can reverse it before the freeze; after the freeze it stays.
2. **Review only, all four profiles** (section 2).
3. **cc-opus-high judges**, as in calibration-9 and -10, with the same two `limits` lines (host-declared; it was a
   candidate on the wire subject in calibration-3).
4. **Both may freeze together and launch from one reading**, as calibration-9 and -10 did. Both run after
   calibration-10, so a PASS in either is a later pass. Each is its own task. **Superseded 2026-12-02:** calibration-12
   launched alone (its reading admitted no pair), so calibration-11 launches alone, with `launches_from_this_reading`
   1. Its packet carries no pair upper estimate, so the launch step refuses 2.

## 5. What waits on whom

- **The lead:**
  - this packet's PR, review and merge;
  - then, at the owner's go, the setups, the freeze, the launch and the grading, per LAUNCH.md.
- **The owner:** one usage-page reading, under 30 minutes old, per launch (calibration-11 launches alone, decision 4), and
  the go.
