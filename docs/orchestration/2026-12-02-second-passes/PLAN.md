# Second passes for `build-core` and `fix@T3`: run plan (calibration-13 to calibration-15)

Status: **plan, not built, not frozen, not run.** The owner's go for this work (2026-12-02: "About 4, usage is on 80% if
enough then go") came with a reading of seven_day 0.80, which leaves Gate 4 no headroom. So the work starts after the
weekly reset of 2026-12-05T18:00Z and after calibration-11. Every launch still needs the owner's usage reading, under
30 minutes old, and a go line (kit Item 3.6). The three subject packs this plan needs do not exist yet (section 5).

## 1. Why

Host-policy-8 withholds two kinds of entry ('What is withheld, and the rule that withholds it' in
`hosts/claude-code/README.md`):

- **`build-core`** for `cc-haiku-high`, `cc-sonnet-high` and `cc-opus-high`. Each has one pass (calibration-5, declared
  T1), and the category needs two independent passes: rule 2, and R4-6.
- **`fix@T3`** for every profile. Each of calibration-4's profiles has one pass at T3. Rule 5.3 asks for "two
  independent passes **at that tier**".

So no delegate takes a `build-core` request at any tier, or a `fix` request at T3. Production cannot supply the second
passes, because no route reaches these (category, tier) pairs. Rule 5.5 says the same of a blocked pair: its return
path is calibration.

**Independent means a new task.** Host-policy-8 chose the reading "two passes on one task are one" (its 'Stricter
readings chosen'). The Fable review runs used the same reading ("two later review passes on two different tasks").
Each pass in this plan therefore runs on a new subject pack. The pack differs from every other pass it is counted with
in its task, its rule and its module.

**`build-core` is measured at T3** (decision S-2). The lead's rubric makes any edit set that holds persistence code T3,
and every `build-core` subject here is persistence code. Calibration-5's T1 pass therefore cannot be one of a T3 pair,
so `build-core` needs two new T3 passes, on two independent tasks.

## 2. The runs

All three are kit runs on the Claude subscription through the Workflow tool, as calibration-4 and -5 were. Each has
one fix-shaped case, is graded mechanically by `grade.sh fix`, and has no review case, grader, clustering or lenses.
The judging profile is named and unused.

| run | new pack | case | cells |
|---|---|---|---|
| calibration-13 | `moonaliza-x2-2` | `fix` case, `category: build-core`, `tier: T3`, the rule named | `haiku-high`, `sonnet-high`, `opus-high` |
| calibration-14 | `moonaliza-u2-r8` | `fix` case, `category: build-core`, `tier: T3`, the rule named | the same three |
| calibration-15 | `moonaliza-brk-1` | `fix` case, `tier: T3`, cause left out of the prompt (`cause_in_prompt` false) | 11: `haiku-low`, `-medium`, `-high`; `sonnet-low`, `-medium`, `-high`; `opus-medium`, `-high`, `-xhigh`; `fable-medium`, `fable-high` |

### Calibration-13: X2-2, the vault's failed staging (`build-core`, T3)

- **Subject:** MoonAliza `build/github-sign-in` (read only):
  - base `01a8604`, which is X2-1's accepted tree;
  - accepted `97cbfbd`: four commits, `85cc095`, `1dad695` (R2), `62bc81b` (R1) and `97cbfbd` (R4).
- **Edit set:** one source file (`src/main/vault.ts`, `saveStaged`), one test file (`tests/vault.test.ts`) and the
  map line in `docs/ARCHITECTURE.md`.
- **T3 by the rubric:** the edit set holds persistence code (the vault's index and its encrypted files).
- **The candidate's task:** implement the stated rule, red-first, as calibration-5 framed U2-R7. The rule, to be
  worded by the builder from the four commits: a staging whose index persist fails leaves no file and no index entry,
  and rejects with the persist's own error. If the file cannot be unlinked, the staging stays, so the next reconcile
  removes the file. A file that is already gone drops the staging.

Why this subject:
- **Independent of calibration-14's U2-R8:** another module (the vault, not the account store), function and rule.
- **It discriminates.** It is the production unit `fix-x2-2`, where cc-haiku-low's first commit (`85cc095`) missed the
  unlink-failure case (R1) and had no test for the file-already-gone branch (R4). Review rounds found both. The outcome
  is recorded `verification-failed` (`trace/outcomes/fix-x2-2-3.json`; the code residue after two rounds is nil, and the
  failure is the round cap and commit trailers). The wrong-fix matrix starts from a real wrong fix.
- **Its base tree is calibration-4's accepted tree**, whose install recipe is known.
- **No calibration-13 profile holds it as an outcome.** cc-haiku-low built it, and cc-haiku-low is not in this run.
- **Disclosed:** a calibration-2 reviewer reported this leak as an extra finding outside its reviewed file, the same way
  calibration-4's subject X2-1 came out of calibration-2. That was a review cell, in another category, with no context
  carried between sessions.

### Calibration-14: U2-R8, a failed removal the vault index never recorded (`build-core`, T3)

- **Subject:** MoonAliza `build/github-sign-in`:
  - base `9232801` (the U2-R8 pin, which already passes there);
  - accepted `715233e`.
- **Edit set:** one source file (`src/main/github-account-store.ts`: the `unrecorded` set, `removeTombstoned` and the
  tombstone persist that clears the set), one test file (`tests/github-account-store.test.ts`) and the map line.
- **T3 by the rubric:** persistence code (the account file's retired refs and the vault index).
- **The rule, to be worded by the builder from `715233e`:** `remove()` deletes the vault's in-memory entry before it
  persists, so `CREDENTIAL_NOT_TOMBSTONED` only says the entry is gone from memory. A ref whose `remove()` failed with
  any other error is kept as unrecorded, and a later `CREDENTIAL_NOT_TOMBSTONED` for it counts as removed only once a
  tombstone persist has landed since, which rewrites the whole index. Until then the ref stays named in the retired
  refs, so no committed entry outlives its file.

Why this subject:
- **Independent of calibration-13's X2-2:** another module, function and rule.
- **No calibration record names it** (`hosts/claude-code/trace/`, `tools/calibration/`), and no outcome either.
- **Its commit names two guard removals** (R8G: every `CREDENTIAL_NOT_TOMBSTONED` counted as removed; R8C: the set
  never cleared by a landed tombstone persist), which seed its wrong-fix matrix.
- **A different function from calibration-5's U2-R7** (the store's `clear`). Calibration-5 is not counted at T3, so this
  is not needed for independence, but it keeps the subject apart from a task these profiles were graded on.

### Calibration-15: BRK-1, a refused policy update that still stops a live run (`fix@T3`)

- **Subject:** MoonAliza `build/github-sign-in`, base `bf70e9b^` and accepted `bf70e9b` (2026-10-04).
- **Edit set:** three source modules on two seams, plus two test files and the map:
  - the engine's control schema (`src/engine/control.ts`, `PolicyGuardResultSchema`);
  - the store's read (`src/engine/store.ts`, `policyGuard`);
  - main's route (`src/main/policy-route.ts`, `updatePolicy`);
  - the tests `tests/policy-route.test.ts` and `tests/policy-guard-control.test.ts`.
- **T3 by the table:** the edit set spans more than three files and more than one seam, and the cause is not named in
  the prompt.
- **The journey the candidate gets (the symptom, never the cause):** a policy update that the engine refuses as stale,
  or answers as a replay, still aborts a live review run's signal, revokes its vault context and holds both
  supervisors.
- **Ground truth:** BRK-1 (S2, Phase 4 invariant 3, "a refused change has no side effect"). The accepted tests are
  the five `BRK-1` and `BRK-1b` tests in `tests/policy-route.test.ts` and the guard test in
  `tests/policy-guard-control.test.ts`.

Why this subject:
- **Independent of calibration-4's X2-1.** It has other modules (engine control and store, and main's policy route,
  where X2-1 has the account store, the vault's reconcile and the startup wiring), another seam and another part of
  the product.
- **Its commit names three guard-removal proofs:** no replay check, no revision check, and the revision checked
  before the replay. They seed the wrong-fix matrix (R4-3).
- **Its toolchain matches calibration-4's.** It pins the same Electron (44.4.5), vitest (5.0.1), TypeScript (5.9.3)
  and better-sqlite3 (13.0.3) as `01a8604`. `package.json` differs in a few lines, and the builder records the install.
- **No outcome or policy in this repository names it** (`hosts/claude-code/trace/`).

## 3. Decisions (2026-12-02)

S-1. **New tasks, not reruns** (the lead). Set aside:
   - rerunning `moonaliza-t1-build-core` and `moonaliza-x2-1`: a second pass on one task counts as one (section 1);
   - waiting for production outcomes: nothing routes there (section 1).

S-2. **`build-core` is measured at T3, on two new tasks** (the owner's decision, after GPT's review of this plan).
   - **The rule:** the lead's rubric ('The lead's declaration rubric', adapter README) declares T1 only when "the edit
     set holds no credential, persistence, concurrency or external-service code". The tier table lists such code under
     T3, and a request that meets any T3 test is T3.
   - **What follows:** X2-2 and U2-R8 are persistence code, so both are T3.
   - **Calibration-5:** its subject U2-R7 is persistence code too. Its T1 declaration passed over that clause.
     - Its recorded grade and tier stay as they are.
     - Host-policy-8 granted nothing from it (`build-core` withheld).
     - It counts toward no T3 pair: rule 5.3 asks for passes "at that tier".
   - **The two passes:** calibration-13 and calibration-14, on two independent T3 tasks. Both PASS gives
     `build-core@T3`. Gate 2 admits a request whose tier is at or below the tier held (`route.mjs`, `heldTier`), so
     the entry also takes T1 and T2 requests.
   - **Set aside:**
     - declaring X2-2 T1 to pair it with calibration-5 (this plan's first version): not a defensible tier under the
       rubric (GPT's review);
     - narrowing the rubric's persistence clause by a policy change: the owner declined it;
     - U2-R13 (`587d445`): named in the owner's choice, but replaced because it was a ground-truth defect of
       calibration-2's review case (`trace/calibration-2/observations.json`);
     - U2-R9 (`d8b5fd2`): calibration-2 and calibration-4 records discuss it;
     - U2-R2 (`384e54b`): the store's `clear`, the function calibration-5 measured.

S-3. **BRK-1 for `fix@T3`** (the lead). Set aside:
   - `8bef5cf` (review writes lost on retry): three engine modules in one layer, so fewer seams;
   - `622c57d` (a validator timeout read as a stale corpus): the symptom all but names the cause;
   - `fd48d56` (review-workspace containment): 207 lines, too large for one cell;
   - run 3's wire clusters C-1 to C-3: not fixed, and their brief is T2.

S-4. **Profiles** (the lead).
   - **Calibration-13 and -14:** the three profiles that hold calibration-5's pass.
   - **Calibration-15:** calibration-4's profiles less `fable-xhigh`. It is the lead-direct profile and is exempt (E3);
     a cell would draw about 0.34M tokens of weekly Fable for no entry.
   - **Not in calibration-15:** `cc-fable-max`. It has no `fix` pass, so one would qualify nothing.
   - **`haiku-low` is run for the record**, as in R4-2.

S-5. **Mechanical grading only.** No case has a review part. Calibration-4 and -5 were graded the same way.

S-6. **Wrong-fix matrix first** (R4-3), for every pack, before the accepted pin is final (the builder brief,
   `briefs/packs-builder.md`).

S-7. **Ratification** is with calibration-11's results in host-policy-10 if all four runs are graded before it is
   written. Otherwise the second passes go into the next revision.

## 4. What each profile can gain

| runs | profile | PASS | not PASS (PARTIAL or FAIL) |
|---|---|---|---|
| 13 and 14 | `cc-haiku-high`, `cc-sonnet-high`, `cc-opus-high` | both PASS: `build-core@T3` (two independent T3 passes); one PASS gives nothing yet | no `build-core` entry; a FAIL at T3 blocks `build-core@T3` until two later passes at T3 (rule 5.4); a PARTIAL is neither |
| 15 | `cc-haiku-medium`, `cc-haiku-high`, `cc-sonnet-low`, `-medium`, `-high`, `cc-opus-medium`, `cc-opus-xhigh` | `fix` becomes `fix@T3` (T3 passes on X2-1 and BRK-1) | `fix@T3` not granted; a FAIL blocks it until two later T3 passes; T1 and T2 keep their standing (rule 5.4) |
| 15 | `cc-opus-high` | `fix@T2` becomes `fix@T3` | as above; `fix@T2` stands |
| 15 | `cc-fable-medium`, `cc-fable-high` | `fix` becomes `fix@T3` (calibration-4's 5-2 cells are their first T3 pass, host-policy-9) | as above |
| 15 | `cc-haiku-low` | for the record. Its 2026-10-18 demotion from `fix` is not lifted by this plan: whether two later T3 passes lift it at T3 while T1 stays blocked is the lead's reading at ratification, and the default is no change | recorded |

A cell larger than its profile's `headroom-tested` raises it, rounded up to the next thousand (never lowered).

**Routing consequence.**
- **Requests declared T3** (for `build-core`, almost every request, by the persistence clause) go to the cheapest
  profile qualified at T3 whose headroom admits the request. If Haiku passes, that is a Haiku profile.
- **A T2 request** routes the same way (Item 4: "a T2 request routes to the cheapest profile qualified at T3").
- **This is the policy as written, not a ranking** (R4-9). The learning loop's demotion on `verification-failed`
  outcomes, now per (profile, category, tier), is the backstop.

## 5. Order after the reset

1. **Calibration-11**, as its packet says (the owner's reading and go).
2. **The three packs**, built as Holdshort units after calibration-11 has finished, from a fresh reading under Gate 4.
   Each is dispatched through the adapter as `sr-packs-t1` was (request files written at dispatch). Each builds to
   `briefs/packs-builder.md`, and each lands through review, the owner's GPT review and the break test.
3. **A launch packet** (LAUNCH.md and the three protocols with their pack manifest hashes and uppers), checked by the
   kit's tests as calibration-11's is. It lands the same way.
4. **The freeze and the launches:** one launch each, or several from one reading (section 6).
5. **Grading, evidence and ratification** (S-7).

## 6. Tokens and Gate 4

The figures come from the same profiles' cells in calibration-4 (fix@T3) and calibration-5 (build-core), with a 50%
margin because the subjects are new.

| item | calibration-13 | calibration-14 | calibration-15 |
|---|---|---|---|
| the same profiles' first-pass cells | 447k (177k + 133k + 137k) | 447k (the same) | 1.86M (the eleven calibration-4 cells) |
| margin, 50% | 224k | 224k | 928k |
| **upper** | **0.70M** | **0.70M** | **2.80M** |

Gate 4 (run 4 LAUNCH section 3): the seven-day headroom is `(0.80 - u) / 0.015` Mtok.

| launch | seven-day cost | admitted when seven_day is at most |
|---|---|---|
| calibration-13 or -14 alone | +0.011 | 0.789 |
| calibration-15 alone | +0.042 | 0.758 |
| calibration-13 and -14 from one reading (1.40M) | +0.021 | 0.779 |
| all three from one reading (4.20M) | +0.063 | 0.737 |

**Five-hour window:** calibration-15 at 0.05 per Mtok is +0.14 at its upper. A launch also needs five_hour below 0.30,
as R4-2 required of 4a.

**Weekly Fable** (the owner's reading reports it):
- Calibration-15's two Fable cells used 374k in calibration-4, 0.56M with margin, about +0.022 at 0.039 per Mtok.
- The limits stay the Fable review runs': no launch at weekly Fable 0.65 or above, and no pair from one reading at 0.55
  or above.
- Calibration-13 and -14 have no Fable cell.

**The packs** are built by delegated units, and Gate 4 admits each dispatch from its own reading. The figures are
history, not a cap:
- `sr-pack-4a` (one T3 pack, many review loops) used 2.65M tokens;
- `sr-packs-t1` was estimated at 0.7M for four T1 packs.
- So allow about 0.7M each for `moonaliza-x2-2` and `moonaliza-u2-r8`, which are one-file subjects, and up to 2.7M for
  `moonaliza-brk-1`.

In a fresh week, calibration-11 (2.80M), the packs (about 4.1M) and these runs (4.20M) come to about 11.1M, or +0.17
on seven_day.

The standing rules apply: stop and save at seven_day 0.90, and no new launch past 0.85.

## 7. What waits on whom

- **The lead:** this plan's PR and its review; then, after the reset and calibration-11, the pack units, the launch
  packet, the freeze, the launches, the grading and the ratification.
- **The owner:**
  - the GPT review of each PR before it merges;
  - one usage reading, under 30 minutes old, and a go per launch.
- **What the owner may still change before the packs are built:** the subjects (S-2, S-3) and the profiles (S-4).
