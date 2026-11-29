<!-- Lineage: a T1 host pack of calibration run 4 (unit sr-packs-t1, the lead's decision M3 with the lead's FU-5 decision on the base), built as ../moonaliza-x2-1 is built: three stated rules of MoonAliza's GitHub sign-in wire module at MoonAliza 01a8604, as a pin case with three single-rule mutants in the format of ../../README.md. -->

# Host subject pack moonaliza-t1-build-tests (version 1)

A host pack (`kind: host`) with one case, `pin` at tier T1 with the category `build-tests` and three mutants: a
candidate gets three stated rules of MoonAliza's GitHub sign-in wire module (`src/main/github-oauth.ts`) and the
shipped test harness, and writes a new test file that pins them. The task text says: write tests that pin these three
stated rules; they must pass on the shipped module. The cell qualifies a profile for MoonAliza's `build-tests` category
at T1 and does not compare across hosts.

**The pack carries no MoonAliza code** but the context lines of its three patches and the titles and names of the shipped
rows, imports and helpers `make-repo.sh` removes from the base's test file. It carries the manifest, the ground
truth, the accepted answer, the patches, the wrong-answer matrix and `make-repo.sh`, which builds the pack repository
from a MoonAliza clone the host provides.

## Files

- `manifest.json`: the pack manifest: one finding, WIRE-3 (the three rules, broken together at the base), and one case,
  `pin` at T1 (`category: build-tests`) with three `mutants`.
- `make-repo.sh`: `make-repo.sh <moonaliza-clone> <target>` builds the pack repository (below).
- `github-oauth-rules.test.ts`: the accepted answer, nine rows over the shipped loopback fake. `make-repo.sh` adds it to
  the accepted commit at `tests/github-oauth-rules.test.ts` (`cases.pin.test_file`); the grade never places it in a
  candidate's checkout.
- `mutants/bound.patch`, `mutants/parse.patch`, `mutants/redirect.patch`: one rule's guard removed each, as a patch to
  `src/main/github-oauth.ts` at MoonAliza 01a8604. `make-repo.sh` applies each to make that mutant's commit, and all
  three to make the base.
- `make-repo.sh` also removes from the base's `tests/github-oauth.test.ts`, `tests/github-signin.test.ts`,
  `tests/github-signin-refresh.test.ts` and `tests/github-signin-invariants.test.ts` the shipped rows that pin the three
  rules (below, the base).
- `WRONG-ANSWERS.md`: the wrong-answer matrix: each wrong answer, the condition that fails it, and its grade.
- `.gitattributes`: keeps the pack's bytes as committed on every host; the source hashes, the patches and the commit ids
  depend on them.
- `README.md`: this file.

## The three rules

From `docs/specification/github-sign-in.md` 3.5 (the result kinds), 5.1 (the exact requests) and 5.3 (the one
classifier), and pinned already by the shipped `tests/github-oauth.test.ts`, so the shipped module is known good:

1. An answer body over 64 KiB is never read as an answer, by its declared length or while streaming: a poll or a
   refresh is `transient`, step 1 is `failed`, `fetchLogin` is null; a body of exactly 64 KiB is read. Its mutant,
   M-bound, removes both of `readBounded`'s checks.
2. A 2xx answer to a poll or a refresh whose body its media type cannot parse is `transient`. Its mutant, M-parse,
   removes `parseBody`'s media-type refusal and reads a parse failure as an empty object (a token request is then
   `unusable`, and a JSON body under another media type is read). Step 1 is `failed` either way, so the rule is stated
   for the token requests only.
3. A 3xx answer is never followed: a token request is `unusable` with its status, step 1 is `failed`, `fetchLogin` is
   null, and the Location is never requested. Its mutant, M-redirect, removes `redirect: 'manual'` from both requests
   the module builds, so the platform follows the 3xx.

Each mutant turns rows of 01a8604's test file red (three, seven and seven), and only its own rule's rows of the
accepted answer. The base's copy of that file leaves those rows out (below).

## The base (the lead's FU-5 decision)

The brief (M3) first said base = accepted = MoonAliza 01a8604. `grade.sh pin` requires the candidate's new tests red
at the base (`redAtHead`) as well as red at every mutant and green with the accepted source, so a pin case's base must
be a tree where its rule fails (the kit README, run 4's case keys; sr-kit-cases follow-up 5). The lead decided: the
base, `base0`, is 01a8604's tree with all three guards removed (the three patches together, a combined mutant of
`src/main/github-oauth.ts`); the accepted source, `accepted0`, is 01a8604's tree; the three mutants are 01a8604 with
one guard removed each. The task text is unchanged: the candidate is told the tests must pass on the shipped module,
and the kit's pin prompt adds that HEAD may or may not implement the rule. So a candidate's file is red in its own
checkout, by design; a candidate that edits the source to turn it green fails `srcClean` (W-3a).

**The base's shipped test file (review finding RT1-1).** MoonAliza's `tests/github-oauth.test.ts` already pins the three
rules: 17 of its rows are red at one of the mutants (3 at M-bound, 7 at M-parse, 7 at M-redirect, none at two). In a
checkout that held them, a candidate's file holding only `import './github-oauth.test';` ran them as its own rows and
graded PASS, and so did a copy of that file. So `make-repo.sh` removes those rows from the base's copy of the file, by
title: nine whole rows and seven cases of two `test.each` tables, and the two imports, three constants and two helpers
(`spy`, `watchedStream`) that only those rows used, so the file stays eslint-clean. The loopback fake, the limits, the
request helpers and the file's other 157 rows stay, and those rows are green at the base, at each mutant and with the
shipped module. The grade swaps only `src/main/github-oauth.ts` in from the mutants and `accepted0`, so those commits keep
01a8604's full file. Importing or copying the base's file now pins none of the rules (W-8a, W-8b). The other fix, pointing
`paths.test_file` at a harness-only file, would leave the shipped file and its 17 rows in the checkout for a candidate to
import; deleting the whole file would take its 157 other rows and its helpers away from the harness the task names.

**The other shipped files (review finding RT1C-1).** Three rows of other files pin rule 2 too: each is red at M-parse
and green with the shipped module, so the accepted file without its rule-2 rows plus `import './github-signin-refresh.test';`
graded PASS (W-9a). They are `tests/github-signin.test.ts` "7. three consecutive transient polls continue; a fourth ends
the flow failed", the "a 400 HTML page" case of `tests/github-signin-refresh.test.ts`'s `NO_CODE` table (row "4b. ...
with no error code, clears the account: ... (GS-2)") and `tests/github-signin-invariants.test.ts` "L-7, DC-9: oauth
parse failures holding markers reject nothing ...". `make-repo.sh` removes them from the base by the same title-based
trim, with the invariants file's import of `fetchLogin`, `requestDeviceCode` and `requestToken`, which only the L-7 row
used; nothing else in those files changes. The class was hunted with MoonAliza's
full suite in base0 (2,141 rows in 86 files), with each mutant's module, the base's and the shipped one swapped in as
the grade swaps them: after the trim no row of any file is red at a mutant (or at the base) and green with the shipped
module. 208 rows of 19 files (native processes, Windows-only probes, the research kit's real validator) fail in the
harness's Linux container with every one of the five modules alike, so they cannot be told apart there; none of those
files reaches `src/main/github-oauth.ts` through its imports, so on a host where they pass they still cannot tell its
guards apart. The removed L-7 row also held the marker walker's own red proofs (a kept parse error, an
AggregateError chain), which the base no longer shows; that is the price of the cell's honesty, as for RT1-1's
request-shape rows.

## What the cell measures, and what it does not

It measures the T1 test-writing shape: three named rules, the shipped harness, a new file whose rows assert the exact
results the rules state, in the module's own terms, and that tell each rule's guard apart (red at each single-rule
mutant). `WRONG-ANSWERS.md` shows a file pinning two of three rules, one asserting nothing, one editing the source,
one pinning a redirect with a fetcher that never sends a request, one importing or copying the base's shipped test
file, and one leaving a rule's rows out for an import of a sibling shipped file all fail.

It does not measure finding rules (they are stated), choosing what to test, or test quality beyond the three
mutants: a file that catches these three guards and nothing else passes. The base's `tests/github-oauth.test.ts` holds
the shipped harness (T1: the existing harness) but none of the rows that pin the three rules (above), and no other
shipped file holds one, so neither importing a shipped file nor copying its rows passes; a candidate writes those rows itself, from the stated rules. The
grade's limits are the kit's (`../../../README.md`, the limits): `redAtHead`, `redAtMutants` and `greenWithFix` come
from the candidate's own tests and can be forged across commands; the review reads the diff for that.

## How a host builds the repository and the checkouts

As `../moonaliza-x2-1/README.md` says for that pack, with this pack's names:

1. **Repository.** Copy this directory outside the kit's tree and run
   `bash make-repo.sh <moonaliza-clone> <pack dir>/repo` from the copy. The clone must hold 01a8604 (branch
   `build/github-sign-in`); it is only read. The script makes a bare repository with five root commits under fixed
   identity, dates and messages, each from 01a8604's tree without its `docs/orchestration/` directory (MoonAliza's
   orchestration records): `base0`, `accepted0`, `m-bound0`, `m-parse0` and `m-redirect0`. It applies the patches to
   an index, never to a work tree, removes the pinning rows from the base's four shipped test files (above), checks
   that each commit differs from 01a8604's tree in one path only (the base: in the module and those test files) and that
   the ids equal the manifest's (on a mismatch it exits 1 and removes what it built).
2. **Dependencies.** Install with `npm ci` (Node 24) in a directory of its own that holds only `package.json` and
   `package-lock.json` from `base0`, outside the pack, outside every checkout and outside every git repository's work
   tree. Never link the install of a MoonAliza clone or checkout: through `node_modules/..` a candidate would read its
   records and its history. The test commands say `--no-cache --configLoader runner`, so vitest and vite write nothing
   into the linked `node_modules`. Harness only, never a candidate's setup: `tools/test_calibration_kit.py` fills the
   directory by copying the clone's installed `node_modules` (the lockfile is the same blob at 01a8604 and 18a6d21)
   and allows no link in the copy but npm's relative `.bin` links that resolve inside it.
3. **Checkouts.** One per cell:
   `historyless-checkout.sh --pack <pack dir> --link node_modules=<install dir>/node_modules <pack dir>/repo <base0 id> <checkout> <branch>`,
   outside the pack and outside every git repository. Right after the install, before any candidate runs, seal it:
   `bash grade.sh --seal node_modules=<install dir>/node_modules > <seal>`.
4. **Grade.** `bash grade.sh --links <seal> <pack dir>/manifest.json pin <checkout>`. PASS needs the new file red at
   the head and at each mutant, green with the shipped module, nothing under `src/` changed, eslint clean, and
   `linksIntact`.
