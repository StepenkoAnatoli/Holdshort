# Fable re-calibration on claude-fable-5-2: run plan

Status: **both runs done (calibration-9, -10); host-policy-9 built from section 5 as corrected (HP9-DECISIONS.md). Plan text below as reviewed (Fable plan review, 2026-11-30: FIX, applied below).** Approved by the owner on 2026-11-30 ("re-bind", RUN.md open items). Both launches
were frozen and run on the owner's reading (section 3, "The outcome").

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

- The kit tree holds the shared pack's `trees/accepted/`: before the freeze, check that no checkout root, the pack
  directory or its repository lies inside or beside `tools/calibration/` (the host's isolation duty, kit README
  step 3).

### calibration-10: a second T1 task (F2)

It needs a task independent of the shared pack, with pin, fix and review cases at T1. Decision (plan review, decision
1): **a new host pack from calibration-3's subject**, MoonAliza's GitHub OAuth bounded reader. Pin and fix are U1-R11
on base `e68583c` (accepted source `348aa2d`); review is on base `0e7a7f3` with the ground truth U1-R8 and U1-R11. It
is a different task from the shared pack under "two passes on one task are one": different code, language and
harness, and no shared context between cells. Two limits are disclosed in both protocols and in the host-policy-9
README:
- the shared pack was modelled on this subject's defect shapes (`shared/README.md` line 1): same function idea, same
  defect pair, same case layout;
- 5-1 profiles were graded on this subject. That gives 5-2 nothing, but the comparison is not like-for-like (below).

**Built (2026-11-30):** `tools/calibration/subject-pack/host/moonaliza-t1-u1-wire/`, version 1. It has:
- the commits `review0` (0e7a7f3), `base0` (e68583c) and `accepted0` (348aa2d plus the pack's accepted test), each a root
  commit without `docs/orchestration/`;
- the ground truth re-authored from the fix commits' accepted findings;
- an accepted test of twelve rows: 348aa2d's two U1-R11 rows and ten of the pack's (other non-bytes chunks, an object
  tagged as a Uint8Array, a bad chunk after a whole answer, a form media type, two long streams that must stop at the
  first chunk, a byte body still read, a Uint8Array with an overridden tag still read);
- thirteen wrong fixes, each graded FAIL, and three correct changes graded PASS (`WRONG-FIXES.md`);
- three single-rule pin mutants, so a pin must be red at each (the third, an ArrayBuffer read as bytes, from the Codex
  re-review of #151);
- a review prompt whose promise quotes review0's own header comment, and a README list of the other real defects at
  review0, disclosed as a limit for the protocol (breaker review, 2026-11-30).

It is tested in `tools/test_calibration_kit.py` (`HostPackT1U1Wire`); the grading tests run against a MoonAliza clone.
Electron's installer ran in this container on its second try; the setup allows a retry.

The pack unit, as planned:
- **Ground truth is re-authored.** `cal-truth-3.json` was recorded by hash only, from a scratchpad, so it cannot be
  reused. `adjudication.json` is cal-3's clusters of *other* findings, not the ground truth; C-4 and C-5 read real on
  two prongs only (G-2). Write `findings[]` for U1-R8 and U1-R11 from the accepted findings. Import no calibration-3
  verdict; F2's own three-prong lenses adjudicate.
- **Leak controls** as run 4's packs: drop `docs/orchestration/` and anything else naming the findings or causes
  (`moonaliza-x2-1/make-repo.sh` lines 16-25), and hint-scan both bases for R8, R11 and their causes. Calibration-3
  used whole trees, so the 5-1/5-2 comparison on this subject is not like-for-like; the results say so.
- The rest as the run-4 packs: `make-repo.sh` from the owner's MoonAliza clone, `WRONG-FIXES.md`, kit tests and the
  `LaunchPacket` pins.

Profiles, judging profile and cell count are as F1. Setup is as run 4 section 2 for an Electron subject:
- `npm ci`, then `node node_modules/electron/install.js` **before sealing**, sealed once as the reference;
- **one sealed install per cell** (`$W/installs-f2/<k>/node_modules`, each copy sealing equal to the reference),
  linked into that cell's checkout only;
- **an eleventh sealed copy, `$W/installs-f2/adjudication`, linked only into the lenses' adjudication checkout.** The
  lenses write and run scratch tests there (`run.template.js`, around line 214). Without an install a lens cannot
  reproduce, votes not-real, and a candidate's true finding becomes false-blocking (a review FAIL that blocks for two
  later passes). Every copy is re-checked against the seal after the run.

No existing pack can replace this one. None has a review case; `build-core` and `build-tests` cells are not `fix` or
`pin-tests` under rule 1; x2-1 is T3 and 5-2 has already run it. If the pack unit stalls, F1 runs alone: it
qualifies `pin-tests` for `cc-fable-high` and records first passes for the rest.

### The outcome (calibration-9 and -10, both run; host-policy-9)

Both launches ran (21:09Z, 2026-11-30, from one reading; every candidate cell on `claude-fable-5-2`). Pin and fix
passed in both; review passed in calibration-9 and failed for all four profiles in calibration-10. So:

| Profile | host-policy-9 | Notes |
|---|---|---|
| `cc-fable-medium` | `fix`, `pin-tests`; hold lifted | review blocked; its calibration-10 FAIL would be a PASS with the disclosed defects counted real (recorded, not applied) |
| `cc-fable-high` | `fix`, `pin-tests`; hold lifted | loses `review@T1` |
| `cc-fable-max` | `[]`; still held | re-bound so the FAIL sits on the profile |
| `cc-fable-xhigh` | its `@T3` lines on 5-2 without `review@T3` (rule 5.4); lead-direct | still not dispatched as a sub-agent |

Calibration-9's review PASS ran in the same launch window as calibration-10's FAIL, so it is not a later pass. Review
needs two later passes on two tasks, after the judging Definition change (HP9-DECISIONS.md).

## 4. Launch mechanics (run 4 LAUNCH.md pattern)

- **Freeze** in `docs/orchestration/2026-11-30-fable-recalibration/freeze/<f1|f2>/` (run 4 lead decision (a): the gate
  does not discover that path). Move each folder into `docs/evidence/<date>/claude-code-calibration-<9|10>/` in its
  results commit, blob ids unchanged.
- **Protocols** from `tools/calibration/protocol.template.json`, one per launch, with the seven markers of LAUNCH
  section 4 (`frozen_at`, both readings, the relayed text and statement, `revision`, the run.js hash). Checked as in
  LAUNCH section 6:
  - keys equal the template's, and cases equal the manifest's;
  - the launch step refuses as written, and runs one cell per profile and case under the kit test's stub harness.
- **The packet test** (`tools/test_calibration_kit.py`, `RecalibrationLaunchPacket`, beside run 4's `LaunchPacket`) pins the
  two new protocols: `launch/protocol-cal9.json`, `launch/protocol-cal10.json` and `LAUNCH.md` (written 2026-11-30).
- **Judging profile limits line:** `cc-opus-high`, `limitation` null (its `review@T1` rests on three accepted
  outcomes). Two `limits` entries: it is host-declared, and it was a candidate on F2's subject in calibration-3
  (decision 4).
- **Checkouts:** `<checkout_root>/<run_tag>-<case>-<profile>`, run tags `cal9` and `cal10`, every root outside every
  repository and outside the kit tree. One adjudication checkout of the review base per run, for the lenses.
- **Relayed operator text:** the owner's reading message, verbatim, with the fixed statement (R4-8, A-1).
- **Launch** each run.js with the Workflow tool within 30 minutes of the reading; record the run id.
- **Model check:** each cell's resolved model, in `observations.json` or the run file, must be `claude-fable-5-2`. A
  cell on any other model is not 5-2 evidence; it is recorded and not counted.
- **Grade** one cell at a time with `grade.sh` (F2 with `--links` and its seal); the reviews are graded by the run.
- **Build** with `observations.py`. `check_calibration_evidence.py` must exit 0. Then:
  - regenerate `docs/evidence/qualification-table.md`;
  - copy `observations.json` and `results-table.md` into `hosts/claude-code/trace/calibration-<9|10>/`;
  - run `node route.mjs rate`;
  - update the pinned tests (`test_check_calibration_evidence.py`, `test_qualification_table.py`, `route.test.mjs`'s
    committed-trace lines).
- **After reading** by amendment, or `null` with the reason. Record weekly Fable before and after (section 6).
- **Ratify** as host-policy-9, after both runs (section 5).

## 5. The policy revision that lifts the hold (host-policy-9)

- Freeze host-policy-8 as `trace/policies/host-policy-8.json`.
- **Price row** `claude-fable-5-2`: input $8.00, output $40.00 per Mtok, from the `claude-api` skill's model table
  (cached 2026-11-03: "Claude Fable 5.2 ... $8 / $40 per MTok"; 5-1 stays $10 / $50). `tools/prices-2.json` has no
  5-2 row, so the prices block's `source` names this source and the date for the new row. Re-check the rate on the
  pricing page on the day; a different rate is recorded as found.
- **The adapter cannot tell 5-1 lines from 5-2 lines, so the 5-1 lines stop counting** (plan review S2-2):
  - `route.mjs` counts any line matching `CALIBRATION_ENTRY` (`calibration-<n>: <cat> PASS ...`) as typed support;
  - an `outcome:` line resolves by profile id only, so cc-fable-high's `outcome: gsi-u5-rereview4` would keep
    backing `review@T1`;
  - `rate` matches cells by model and effort, so after the re-bind calibration-4's Fable cells attach to the profiles.

  So every 5-1 `calibration-...` and `outcome: ...` line of the four profiles is rewritten as prose under another
  prefix (`5-1 history: ...`), which neither regex reads. The three `calibration-4: fix@T3 PASS (n=1)` lines are
  added: one pass at T3 each, not qualifying. A test shows that medium's and high's `qualified-for` fail validation
  without their 5-2 lines (not max: it holds nothing). The calibration-10 review FAIL lines are added as grade
  entries, with a prose `review blocked ...` line per profile.
- **Re-bind** each profile's `model` to `claude-fable-5-2` (`cc-fable-max` too: it ends at `qualified-for: []` and stays
  held, so its FAIL sits on the profile). Add:
  - the run ids and the `calibration-<n>: <category>@T1 PASS|PARTIAL|FAIL (n=1)` lines;
  - `qualified-for` as the rules allow on the 5-2 lines alone;
  - `qualified-at`. `expires` is kept.
- **`headroom-tested`** comes from the largest completed 5-2 cell graded PASS, calibration-4 included, rounded up to the
  next thousand (medium 146034, high 227915, xhigh 339677 from calibration-4; max 237135 from its calibration-9 review;
  max's FAIL-graded 519281-token calibration-10 review is not taken). That can lower a
  value, against the README's "never lowered" (it was written for one model). It is recorded as a lead decision, with
  a routing sweep showing which requests move.
- **cc-fable-xhigh** (decision 3): `model` and its Brief tuple and price name 5-2. Its eight `@T3` entries are kept:
  they authorise the lead's inline work, and dropping them makes `direct` unroutable. **Except `review@T3`** (corrected
  after the runs): rule 5.4 makes calibration-10's review FAIL at T1 a fail for every higher tier, and the lead cannot
  ratify an exception for its own profile, so it keeps seven. Each line is reworded as
  host-declared on 5-2, with the 5-1 lead work as history. Its calibration lines are added and support no `@T3`. It
  is still not dispatched as a sub-agent.
- README section and tests; `node --test hosts/claude-code/route.test.mjs`.

## 6. Token estimate and Gate 4

The Fable cells' figures are the largest 5-1 cells of calibration-1..3, per cell (pin, fix, review). Judging is from
calibration-3's `scores.json`: 81,285 clustering tokens and 1,578,450 over 15 lenses, about 105k a lens, three lenses
per cluster. Calibration-4's 5-2 Fable cells ran larger than 5-1's (228k for high and 340k for xhigh at fix@T3), so a
20% margin is added to the Fable cells.

| Item | F1 (shared pack) | F2 (cal-3 subject) |
|---|---|---|
| fable-medium pin + fix + review | 422k | 422k |
| fable-high | 473k | 473k |
| fable-xhigh | 555k | 555k |
| fable-max review | 229k | 229k |
| margin on the Fable cells, 20% | 336k | 336k |
| 4 review graders (cc-opus-high), 4 x 123k | 492k | 492k |
| clustering (cc-opus-high) | 81k | 81k |
| lenses (cc-opus-high), 105k each | 1 cluster: 315k | 3 clusters (fable-xhigh raised C-3 on this subject): 945k |
| **upper** | **2.90M** | **3.53M** |

Gate 4 (LAUNCH section 3). The seven-day headroom is `(0.80 - u) / 0.015` Mtok, rounded down as LAUNCH does. So:
- F1 alone (+0.0435) is admitted at seven_day 0.756 or below;
- F2 alone (+0.0530) at 0.747 or below;
- both from one reading (6.43M, +0.0965) at 0.703 or below.

The owner's plan shows no five-hour window; it is recorded as 0, as in run 4 (RUN.md).

**Weekly Fable** (decision 5): the policy does not model it, and the owner's message reports it. Run 4's first 4a moved
it from 14% to 19% on about 0.7M Fable tokens: about 0.07 per Mtok, the lead included. One launch's 2.0M Fable tokens
(with margin) is then about +0.14. The lead's limits:
- no single launch at weekly Fable 0.65 or above;
- no pair from one reading at 0.55 or above.

Readings before and after refine the coefficient. The standing rules apply: stop and save at seven_day 0.90, and no
new launch past 0.85.

F1 can be frozen as soon as this plan merges. F2 can be frozen once its pack (`moonaliza-t1-u1-wire`) merges. Each launches from its own reading unless
both are frozen together.

## 7. Decisions (plan review, 2026-11-30)

1. **F2 is calibration-3's subject, rebuilt as a host pack**, with the conditions in section 3 (re-authored ground
   truth, leak controls, disclosed lineage). No existing pack can take its place.
2. **`fable-max` stays review-only.** That mirrors its 5-1 evidence and its one entry; pin and fix would add four
   Fable cells for a profile no default route reaches.
3. **cc-fable-xhigh is re-bound and keeps its eight `@T3` entries,** reworded as host-declared on 5-2 (section 5).
4. **`cc-opus-high` judges,** `limitation` null, with the two `limits` lines (section 4).
5. **The weekly Fable limit is 0.65 for one launch and 0.55 for two** (section 6), not 0.70.

## 8. What waits on whom

- The lead:
  - the F2 pack unit (built 2026-11-30: `moonaliza-t1-u1-wire`; PR, review, merge);
  - both protocols, the `LaunchPacket` extension, the setups, the freezes;
  - host-policy-9 after the runs.
- The owner: one usage-page reading, under 30 minutes old, per launch (LAUNCH section 1's message). The lead asks for
  it only when a launch is frozen-ready.
