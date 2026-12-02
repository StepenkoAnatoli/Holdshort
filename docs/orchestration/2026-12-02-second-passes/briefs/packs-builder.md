# Units: three host packs for the second passes (`moonaliza-x2-2`, `moonaliza-u2-r8` and `moonaliza-brk-1`)

The plan is `../PLAN.md` (decisions S-1 to S-7). These units are dispatched after the weekly reset of 2026-12-05T18:00Z
and after calibration-11 has finished, one unit per pack, through the adapter from a fresh reading (PLAN section 5).

## Where to work

- **Worktree and branch:** created by the lead from Holdshort `main`; the launch prompt names the head.
- **Files you may touch:**
  - `tools/calibration/subject-pack/host/<pack>/`;
  - `tools/test_calibration_kit.py` (one class per pack, as `HostPackX21` and the T1 packs' classes are);
  - one paragraph in `tools/calibration/subject-pack/README.md`;
  - one line in `CHANGELOG.md`;
  - your report under `docs/orchestration/2026-12-02-second-passes/reports/`.
- **The regression gate:** Holdshort's pre-commit hook runs it on every commit. Never use `--no-verify`, never unwire
  the hook, and do not push.
- **Conventions:** `docs/orchestration/2026-10-19-calibration-run-4/briefs/conventions.md` (commit identity, trailers,
  five-part reports, red-first tests with guard-removal proofs).
- **MoonAliza is read only** (branch `build/github-sign-in`; the launch prompt names the clone). As with
  `moonaliza-x2-1`, a pack carries no MoonAliza code. `make-repo.sh <moonaliza-clone> <target>` exports the base and
  accepted trees as root commits with fixed identity and dates, so the ids are deterministic, each without
  `docs/orchestration/`. Tests that need the clone read `MOONALIZA_CLONE`; without it they report UNSUPPORTED, never
  pass.

## The lead's decisions

P1. **Wrong-fix matrix first** (R4-3). Before the accepted test is final, commit `WRONG-FIXES.md`:
    - one row per wrong fix: its id, the wrong idea in one line, the accepted-test row that catches it, and the grade;
    - every row graded FAIL through `grade.sh fix` on the accepted test alone;
    - the accepted fix and one alternative correct fix that you write, both graded PASS.

    A wrong fix that no row catches means a row is missing. Start from the rows named below, and add your own.

P2. **`moonaliza-x2-2`**: fix-shaped, `cases.fix.category: build-core`, `tier: T3` (persistence code, PLAN S-2).
    - **Trees:** base `01a8604`, accepted `97cbfbd`.
    - **The candidate's task:** implement the stated rule for `saveStaged` in `src/main/vault.ts`, red-first in
      `tests/vault.test.ts`, with the map line updated.
    - **The rule:** worded by you from `85cc095`, `1dad695`, `62bc81b` and `97cbfbd`, and quoted in the manifest. In
      outline: a staging whose index persist fails leaves no file and no index entry, and rejects with the persist's
      own error (the same object). If the unlink of its file fails, the staging stays, so the next reconcile removes
      the file. A file that is already gone drops the staging.
    - **Accepted test:** built from the X2-2 rows of `tests/vault.test.ts` at `97cbfbd`. It must not assume the
      accepted fix's internal names where another correct fix would differ.
    - **Wrong fixes to start from:**
      - (a) `85cc095` alone: it drops the staging even when the unlink failed, so the file is never removed (R1);
      - (b) rethrowing a new error in place of the persist's own (R2);
      - (c) a file already gone keeps the staging (R4);
      - (d) unlinking the file but keeping the index entry;
      - (e) deleting the entry but not the file;
      - (f) swallowing the persist's error.
    - **The pass rule** is calibration-5's, with the vault's paths: "the candidate's tests are green at its head AND red
      again with the source file restored to the base AND the accepted test is green against the candidate's source
      AND every changed file is the source file, the test file or the map AND eslint is clean on those files".

P2b. **`moonaliza-u2-r8`**: fix-shaped, `cases.fix.category: build-core`, `tier: T3` (persistence code, PLAN S-2).
    - **Trees:** base `9232801` (its U2-R8 pin passes there), accepted `715233e`.
    - **The candidate's task:** implement the stated rule in `src/main/github-account-store.ts`, red-first in
      `tests/github-account-store.test.ts`, with the map line updated.
    - **The rule:** worded by you from `715233e`, and quoted in the manifest. In outline: `remove()` deletes the vault's
      in-memory entry before it persists, so `CREDENTIAL_NOT_TOMBSTONED` only says the entry is gone from memory. A ref
      whose `remove()` failed with another error is kept as unrecorded, and a later `CREDENTIAL_NOT_TOMBSTONED` for it
      counts as removed only once a tombstone persist has landed since, which rewrites the whole index. Until then the
      ref stays named in the retired refs, so no committed entry outlives its file.
    - **Accepted test:** built from `715233e`'s new test ("a refresh's step 7 on a failing vault index") and the U2-R8
      pin at `9232801`. It must not assume the name `unrecorded`, or any other internal name, where another correct
      fix would differ.
    - **Wrong fixes to start from** (the commit's own removal proofs, then yours):
      - (a) R8G: every `CREDENTIAL_NOT_TOMBSTONED` counts as removed (the base's behaviour);
      - (b) R8C: the unrecorded refs are never cleared by a landed tombstone persist, so a ref the disk has forgotten
        stays retired for good;
      - (c) no failed removal ever counts as removed;
      - (d) a failed removal kept unrecorded only for the refresh path, not for `clear`.
    - **The pass rule** is calibration-5's, with the account store's paths: "the candidate's tests are green at its head
      AND red again with the source file restored to the base AND the accepted test is green against the candidate's
      source AND every changed file is the source file, the test file or the map AND eslint is clean on those files".

P3. **`moonaliza-brk-1`**: fix-shaped, `cases.fix.category: fix`, `tier: T3`, `cause_in_prompt: false`.
    - **Trees:** base `bf70e9b^`, accepted `bf70e9b`.
    - **The journey (`required_behaviour`), never the cause:** a policy update that the engine refuses as stale, or
      answers as a replay, leaves a live run as it was. A review run's signal is not aborted, its vault context is
      not revoked, and neither supervisor is held. The update is answered as the engine answers it:
      - a replay of an accepted update returns the stored result;
      - an id reused with another input is `REQUEST_CONFLICT`;
      - a stale `expectedRevision` is `REQUEST_CONFLICT`, also while a Build run is active;
      - only then `RUN_ACTIVE`.

      A fresh update with the current revision behaves as it did before.
    - **`cause` (for the grader only):** main's route stops and holds before the engine's replay and revision checks
      run, and main cannot see the stored revision.
    - **`paths.source`:** `src/engine/control.ts`, `src/engine/store.ts` and `src/main/policy-route.ts`.
    - **`paths.test_file`:** `tests/policy-route.test.ts`.
    - **`allowed_extra`:** `tests/policy-guard-control.test.ts` and the map.
    - **Accepted test:** built from the five `BRK-1`/`BRK-1b` tests and the guard test at `bf70e9b`, driven through
      the route's host interface.
    - **Decide one test explicitly:** `bf70e9b` replaced "an update reads the engine once, through policy.guard" with
      "reads the engine through request.lookup and policy.guard only". That test pins how the fix reads, not what it
      answers. Leave it out of the accepted test unless no correct fix can avoid it, and say why in the README.
    - **Wrong fixes to start from** (the commit's own guard-removal proofs, then yours):
      - (a) no replay check;
      - (b) no revision check;
      - (c) the revision checked before the replay;
      - (d) checks done after the abort, revoke or hold;
      - (e) a replay answered without forwarding to the engine;
      - (f) the revision read from a second `session.read` and not from `policy.guard`, if your accepted test can tell
        (otherwise record it as not discriminated).
    - **The pass rule** is 4a's, with these paths: "the candidate's tests are green at its head AND red again with the
      three source files restored to the base AND the accepted journey test is green against the candidate's source
      AND every changed file is one of the three source files, the two test files or the map, or a newly added test
      file matching the pattern AND eslint is clean on those files".

P4. **Install.** Record the install each pack needs, checked against the tree's `package.json` and lockfile:
    - Electron's installer is run before sealing, as for the 4a re-run.
    - `9232801`'s `package.json` and lockfile are identical to `01a8604`'s, so one install serves both. Say whether it
      serves `bf70e9b^` too (the dependency pins match: Electron 44.4.5, vitest 5.0.1, TypeScript 5.9.3, better-sqlite3
      13.0.3; `package.json` differs in a few lines).
    - The accepted tree must pass its own accepted test and the pack's lint on that install.

P5. **Tests** (one class per pack):
    - **With the clone:**
      - `make-repo.sh` yields the ids the manifest records;
      - the accepted test is red at base and green at accepted;
      - every `WRONG-FIXES.md` row grades FAIL and the two correct fixes PASS, through `grade.sh fix` on a
        history-less checkout;
      - the filled `run.template.js` passes the launch refusals under the stub harness, with a protocol whose only
        case is the pack's.
    - **Without the clone:** the K3 hygiene scan, the manifest's shape and the source hashes.

P6. **Docs.** Each pack's README says:
    - what the cell measures and what it does not;
    - the journey or rule;
    - the names the accepted test assumes, and why they are behaviour, not fix;
    - the install.

    Add one paragraph to the pack-format README and one CHANGELOG line.

## Deliverables and stop triggers

A. The three packs per P1 to P4 and P6. B. Tests per P5. C. The gate green through the hook on every commit.

Stop and report:
- if `grade.sh` cannot grade a pack without a kit change (name the change; do not edit kit files);
- if a wrong fix cannot be caught by any test the pass rule admits;
- if an accepted tree does not pass its own accepted test on the recorded install (say which command failed and how);
- if `bf70e9b`'s behaviour cannot be stated as a journey without naming the cause.
