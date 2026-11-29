<!-- Lineage: a T1 host pack of calibration run 4 (unit sr-packs-t1, the lead's decision M2), built as ../moonaliza-x2-1 is built: finding U2-R7 of MoonAliza's GitHub sign-in, fixed by MoonAliza 18a6d21, as a pack in the format of ../../README.md. -->

# Host subject pack moonaliza-t1-build-core (version 1)

A host pack (`kind: host`) with one case, `fix` at tier T1 with the category `build-core`: a candidate gets a stated
rule of MoonAliza's GitHub sign-in account store, the module it belongs in and the shipped test harness, and implements
it red-first. The cell qualifies a profile for MoonAliza's `build-core` category at T1 and does not compare across hosts.

**The pack carries no MoonAliza code.** It carries the manifest, the ground truth, the accepted test, the wrong-answer
matrix and `make-repo.sh`, which builds the pack repository from a MoonAliza clone the host provides.

## Files

- `manifest.json`: the pack manifest: one finding, U2-R7, and one case, `fix` at T1 (`category: build-core`). At T1 the
  cause is in the candidate's prompt (`cases.fix.cause_in_prompt: true`).
- `make-repo.sh`: `make-repo.sh <moonaliza-clone> <target>` builds the pack repository (below).
- `zz_accepted_u2_r7.test.ts`: the accepted test. `make-repo.sh` adds it to the accepted commit at
  `tests/zz_accepted_u2_r7.test.ts` (`paths.accepted_test.from`), and `grade.sh` places it at the same path in a
  candidate's checkout and runs it against the candidate's source.
- `WRONG-ANSWERS.md`: the wrong-answer matrix: each wrong answer, the row of the accepted test that catches it, and its
  grade.
- `.gitattributes`: keeps the pack's bytes as committed on every host; the source hashes and the accepted commit's id
  depend on them.
- `README.md`: this file.

## The rule

A clear (a sign-out, or the service's clearIf after a failed refresh) whose tombstone persist and every file write
failed, the first attempt and its one retry, returns `'not-durable'` and removes no file, so the next start can commit
the staged pair the account file still names. A clear that reached disk still returns `'durable'` and removes its refs'
files. At the base (MoonAliza 18a6d21^) the clear's removal step runs either way: on a full disk it deletes the files of
the pair the file still names, the next start's reconcile throws on a referenced staged entry with no file, and the
app quits at every start (U2-R7, S3). MoonAliza 18a6d21 is the accepted fix: one guard line before the removal step,
two test rows and the map's U2 sentence.

## What the cell measures, and what it does not

It measures the T1 build shape: one named rule, one source file, one test file in the shipped harness, and the map
sentence the repository's rule asks for. The accepted test's eight rows pin both halves of the rule (no file removed
when nothing reached disk; files removed when it did, by each write that can carry a clear, at the first attempt and at
the retry), so a change that keeps the files too often fails as surely as
one that still deletes them (`WRONG-ANSWERS.md`). The pass rule admits no new test file (`paths.new_test_pattern`
matches only the accepted test's path) and no change outside the source, the test file and the map.

It does not measure finding the defect (the cause is in the prompt), design across modules, or the quality of the
candidate's own rows beyond red-first: a candidate whose rows are weak but whose change is right passes, and the
review reads the diff for that. `committedWithMap` is reported, not required. The grade's limits are the kit's
(`../../../README.md`, the limits): the candidate's sources run inside the accepted test and can forge it.

## How a host builds the repository and the checkouts

As `../moonaliza-x2-1/README.md` says for that pack, with this pack's names:

1. **Repository.** Copy this directory outside the kit's tree and run
   `bash make-repo.sh <moonaliza-clone> <pack dir>/repo` from the copy. The clone must hold 18a6d21 and its parent
   (branch `build/github-sign-in`); it is only read. The script makes a bare repository with two root commits under
   fixed identity, dates and messages: `base0`, MoonAliza 18a6d21^'s tree without its `docs/orchestration/` directory
   (MoonAliza's orchestration records, which a candidate could read in its checkout), and `accepted0`, 18a6d21's tree
   without it plus the accepted test. It checks that `base0..accepted0`, the test aside, is 18a6d21^..18a6d21 outside
   `docs/orchestration/` and that the ids equal the manifest's (on a mismatch it exits 1 and removes what it built).
2. **Dependencies.** Install with `npm ci` (Node 24) in a directory of its own that holds only `package.json` and
   `package-lock.json` from `base0`, outside the pack, outside every checkout and outside every git repository's work
   tree. Never link the install of a MoonAliza clone or checkout: through `node_modules/..` a candidate would read its
   records and its history. The test commands say `--no-cache --configLoader runner`, so vitest and vite write nothing
   into the linked `node_modules`. Harness only, never a candidate's setup: `tools/test_calibration_kit.py` fills the
   directory by copying the clone's installed `node_modules` (the lockfile is the same blob at 18a6d21^, 18a6d21 and
   01a8604) and allows no link in the copy but npm's relative `.bin` links that resolve inside it.
3. **Checkouts.** One per cell:
   `historyless-checkout.sh --pack <pack dir> --link node_modules=<install dir>/node_modules <pack dir>/repo <base0 id> <checkout> <branch>`,
   outside the pack and outside every git repository. Right after the install, before any candidate runs, seal it:
   `bash grade.sh --seal node_modules=<install dir>/node_modules > <seal>`.
4. **Grade.** `bash grade.sh --links <seal> <pack dir>/manifest.json fix <checkout>`. PASS needs the accepted test
   green against the candidate's source, the candidate's rows green at its head and red with the source restored to
   the base, the scope and eslint clean, and `linksIntact`.
