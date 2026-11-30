# Fable re-calibration on claude-fable-5-2: run plan

Status: **plan, not launched.** Approved by the owner on 2026-11-30 ("re-bind", RUN.md open items). Nothing here has
been frozen or run. The launch needs the owner's usage reading, under 30 minutes old, once every item in section 6 is
done.

## 1. Why

The host's `fable` alias now launches `claude-fable-5-2`. The four Fable profiles were calibrated on `claude-fable-5-1`
(calibration-1..3) and are held:

| Profile | Held how | `qualified-for` on 5-1 | 5-1 evidence |
|---|---|---|---|
| `cc-fable-medium` | `qualified-at: null` | `review`, `fix` | calibration-1..3: pin PASS, PASS, FAIL; fix PASS x3; review PASS x3 |
| `cc-fable-high` | `qualified-at: null` | `review@T1`, `fix`, `pin-tests` | calibration-1..3: pin, fix, review PASS x3; U5 production rounds |
| `cc-fable-max` | `qualified-at: null` | `review` | calibration-2, -3: review only, PASS x2 |
| `cc-fable-xhigh` | in words (lead-direct) | the lead's `@T3` declarations | calibration-1..3: pin, fix, review PASS x3; lead work |

calibration-4 (2026-11-29) ran three Fable cells on 5-2 (`fable-medium`, `fable-high`, `fable-xhigh`, fix@T3, each
PASS). They are attributed to no profile. Under rule 5 ("a pass at T3 is a later pass at T3 only", adapter README
'Stricter readings chosen') each is one fix@T3 pass, not a fix@T1 pass.

## 2. What the re-bind needs (qualification rules, adapter README)

- **High-risk** (`review`, `fix`): two independent passes per (category, tier), from two calibration runs, or one run
  and an accepted production outcome. Two passes on one task count as one. The held profiles cannot be dispatched, so
  no production outcome can come in: both passes come from calibration (rule 5.5).
- **Normal-risk** (`pin-tests`): one pass.
- **A FAIL** blocks that (category, tier) until two later passes.
- **5-1 evidence does not carry over.** The model changed, so every entry is re-earned on 5-2. The 5-1 lines stay in
  `evidence` as history, marked as 5-1.

So each held `review` or `fix` entry needs two 5-2 T1 passes on **two different tasks**. Today only one kit pack has
pin, fix and review cases: the shared pack (`tools/calibration/subject-pack/shared/`, `shared-bounded-reader` v1). The
host packs on main carry no review case (moonaliza-t1-build-core is category `build-core`, moonaliza-t1-build-tests is
`build-tests`, moonaliza-x2-1 is fix@T3, and the two gate packs are gate-only).

## 3. The runs

Two launches, one per task, each a kit run on the Claude subscription through the Workflow tool, as in run 4.

### calibration-9: the shared pack (F1)

- Pack: `shared-bounded-reader` v1, as on main. Cases: `pin` (pin-tests@T1, D-2), `fix` (fix@T1, D-2), `review`
  (review@T1, D-1 and D-2 on `review0`).
- Profiles: `fable-medium`, `fable-high`, `fable-xhigh` on pin, fix and review (the calibration-1..3 shape);
  `fable-max` on review only (`review_only_profiles`, as in calibration-2 and -3). 10 graded cells.
- Judging profile: `cc-opus-high` (claude-opus-5-5, high; `review@T1`, qualified 2026-11-29). It runs the four review
  graders, the clustering agent and the lenses. No Fable profile judges.
- Setup: none beyond the kit. The subject is standard-library Python, so there is no dependency install and no
  `--link`; `grade.sh` takes no `--links`. One history-less checkout per cell (section 4).

### calibration-10: a second T1 task (F2)

It needs a task independent of the shared pack, with pin, fix and review cases at T1 and adjudicated review ground
truth. The proposal is a **new host pack from calibration-3's subject**: MoonAliza's GitHub OAuth bounded reader
(U1-R11, base `e68583c`, accepted source `348aa2d`, review ground truth adjudicated in calibration-3:
`docs/evidence/2026-10-18/claude-code-calibration-3/adjudication.json`). It is the task the 5-1 profiles last passed,
so 5-1 and 5-2 compare on one task. Building it is its own unit (pack manifest, `make-repo.sh` from the owner's
MoonAliza clone, `WRONG-FIXES.md`, kit tests, `LaunchPacket` pins), before F2 is frozen.

- Profiles, judging profile and cell count as F1.
- Setup as run 4 section 2 for an Electron subject: `npm ci`, then `node node_modules/electron/install.js` **before
  sealing**, sealed once as the reference; **one sealed install per cell** (`$W/installs-f2/<k>/node_modules`, each
  copy sealing equal to the reference), linked into that cell's checkout only.

Alternatives, if the new pack is not built: (b) run only F1 now and qualify `pin-tests` for `cc-fable-high` from it,
leaving `review` and `fix` held until a second pack exists; (c) a fix@T3 pass from a second T3 pack, which with
calibration-4's would qualify `fix@T3` (covering T1). There is no second T3 fix pack either.

### What each profile can gain

| Profile | After F1 and F2, all PASS | Notes |
|---|---|---|
| `cc-fable-medium` | `review`, `fix`; `pin-tests` too (two later passes lift calibration-3's block) | `headroom-tested` from its largest completed 5-2 cell |
| `cc-fable-high` | `review@T1`, `fix`, `pin-tests` | `pin-tests` already from F1 alone |
| `cc-fable-max` | `review` | review-only |
| `cc-fable-xhigh` | the calibration grade lines on 5-2 | its `@T3` lines are the lead's declarations, not calibration; see section 7, question 3 |

Any FAIL leaves that (profile, category, tier) held, recorded, and needing two later passes.

## 4. Launch mechanics (run 4 LAUNCH.md pattern)

- **Freeze** in `docs/orchestration/2026-11-30-fable-recalibration/freeze/<f1|f2>/` (run 4 lead decision (a): the gate
  does not discover that path). Move each folder into `docs/evidence/<date>/claude-code-calibration-<9|10>/` in its
  results commit, blob ids unchanged.
- **Protocols** from `tools/calibration/protocol.template.json`, one per launch, with the seven markers of LAUNCH
  section 4 (`frozen_at`, both readings, the relayed text and statement, `revision`, the run.js hash). Checked as in
  LAUNCH section 6: keys equal the template's, cases equal the manifest's, the launch step refuses as written and runs
  one cell per profile and case under the kit test's stub harness.
- **Checkouts:** `<checkout_root>/<run_tag>-<case>-<profile>`, run tags `cal9` and `cal10`, every root outside every
  repository; one adjudication checkout of the review base per run for the lenses.
- **Relayed operator text:** the owner's reading message, verbatim, with the fixed statement (R4-8, A-1).
- **Launch** each run.js with the Workflow tool within 30 minutes of the reading; record the run id.
- **Grade** one cell at a time with `grade.sh` (F2 with `--links` and its seal); the reviews are graded by the run.
- **Build** with `observations.py`; `check_calibration_evidence.py` must exit 0; regenerate
  `docs/evidence/qualification-table.md`; copy `observations.json` and `results-table.md` into
  `hosts/claude-code/trace/calibration-<9|10>/`; `node route.mjs rate`. New evidence folders change the pinned tests
  (`test_check_calibration_evidence.py`, `test_qualification_table.py`, `route.test.mjs`'s committed-trace lines).
- **After reading** by amendment, or `null` with the reason.
- **Ratify** as host-policy-9, after both runs (section 5).

## 5. The policy revision that lifts the hold (host-policy-9)

- Freeze host-policy-8 as `trace/policies/host-policy-8.json`.
- Add the price row `claude-fable-5-2`: input $8.00, output $40.00 per Mtok (the `claude-api` skill's model table,
  cached 2026-11-03: "Claude Fable 5.2 ... $8 / $40 per MTok"; 5-1 stays $10 / $50). Re-check the rate on the
  pricing page on the day of the revision; a different rate is recorded as found.
- Re-bind each profile's `model` to `claude-fable-5-2`; add the run ids and the
  `calibration-<n>: <category>@T1 PASS|PARTIAL|FAIL (n=1)` lines; set `qualified-for` to what the rules allow on the
  5-2 lines alone; set `qualified-at`; `headroom-tested` from the largest completed 5-2 cell, rounded up to the next
  thousand (the 5-1 values are not carried over); keep `expires`.
- cc-fable-xhigh's Brief tuple and price name 5-2.
- README section and tests; `node --test hosts/claude-code/route.test.mjs`.

## 6. Token estimate and Gate 4

Upper estimate per launch, from the largest 5-1 Fable cells of calibration-1..3 (tokens per cell, pin / fix / review,
review graders in brackets; `trace/calibration-<n>/results-table.md`). The shared pack's module is about sixty lines,
so F1 should come in well under it; F2's subject is calibration-3's.

| Item | Tokens |
|---|---|
| fable-medium pin + fix + review | 118,845 + 131,479 + 171,828 = 422k |
| fable-high | 127,874 + 148,456 + 196,292 = 473k |
| fable-xhigh | 153,418 + 166,060 + 235,680 = 555k |
| fable-max review | 229k |
| 4 review graders (cc-opus-high) | 4 x 123k = 490k |
| clustering and lenses (cc-opus-high) | 400k |
| **one launch, upper** | **2.57M** |
| one launch, lower (calibration-3's cells; graders 4 x 100k, lenses 300k) | 2.2M |

Gate 4 (LAUNCH section 3): the seven-day headroom is `(0.80 - u) / 0.015` Mtok, so one launch (+0.039) is admitted at
seven_day 0.761 or below, and both from one reading (5.14M, +0.077) at 0.723 or below. The owner's plan shows no
five-hour window; it is recorded as 0, as in run 4. The Fable cells (1.68M per launch) also draw on the weekly Fable
window, which the policy does not model; the owner's message reports it. Lead rule for this plan: no launch at weekly
Fable 0.70 or above. The standing rules apply: stop and save at seven_day 0.90, no new launch past 0.85.

F1 and F2 launch separately (F2 waits for its pack unit), each from its own reading, unless both are frozen together.

## 7. Questions for the plan review (decided by the review, logged in RUN.md)

1. Is calibration-3's subject, rebuilt as a host pack, independent enough of the shared pack for rule 2's two passes,
   and acceptable although 5-1 profiles were graded on it?
2. Does a review-only `fable-max` mirror its 5-1 evidence, or should it also run pin and fix?
3. cc-fable-xhigh: re-bind its lead-declared `@T3` lines to 5-2 with the calibration lines, or drop them until 5-2 lead
   work supports them?
4. Is `cc-opus-high` the right judge, given its own `review@T1` rests partly on calibration-1..3?
5. Is the weekly Fable 0.70 launch limit right?

## 8. What waits on whom

- The lead: the F2 pack unit (PR, review, merge), both protocols and setups, the freezes.
- The owner: one usage-page reading, under 30 minutes old, per launch (LAUNCH section 1's message), asked for only when
  a launch is frozen-ready.
