# sr-packs-t1, part A, report 1: the build-core and build-tests packs

Branch `build/sr-packs-t1a` (from `build/sr-kit-cases` at 1d88592), not pushed. Part B (research-collect,
docs-mechanical) is another builder's, on `build/sr-packs-t1b`.

## Commits

| sha | subject |
|-----|---------|
| 7db661d | feat(calibration): host pack moonaliza-t1-build-core, the U2-R7 fix case at T1 (sr-packs-t1 M1, M2, M6) |
| f34a052 | feat(calibration): host pack moonaliza-t1-build-tests, a pin case at T1 with three single-rule mutants (sr-packs-t1 M1, M3, M6) |
| 7bd4f1d | docs(calibration): the two T1 build packs in the pack-format README and the CHANGELOG (sr-packs-t1 M7) |
| (this) | the report |

Every commit went through the pre-commit hook. The full regression gate passed each time, in about 3 minutes.
`--no-verify` was never used, and nothing was left unstaged or untracked at a commit.

## What was built

**`tools/calibration/subject-pack/host/moonaliza-t1-build-core/`** (M2): one `fix` case, `tier: T1`,
`category: build-core`, finding U2-R7, with `cause_in_prompt: true` (at T1 the rule is named).

- `base0` a79d285 is MoonAliza 18a6d21^. `accepted0` 1031aaf is 18a6d21 plus the accepted test. Both trees leave out
  `docs/orchestration/`, as X2-1's do.
- `make-repo.sh` is X2-1's script with this pack's commits and test.
- The accepted test, `zz_accepted_u2_r7.test.ts`, has 7 rows and its own small harness:
  - 18a6d21's two U2-R7 rows;
  - a committed-pair row: a not-durable sign-out keeps the files, and the next start signs in;
  - four durable rows: every write lands; only the tombstone lands; only the file write lands; the retry lands. In each
    the files are gone before the next start.
- `paths.new_test_pattern` matches only the accepted test's path, so T1's "one test file" holds. Allowed changes are
  the source, the test file and `docs/ARCHITECTURE.md`. `checkout.links` is `["node_modules"]`.

**`tools/calibration/subject-pack/host/moonaliza-t1-build-tests/`** (M3 with FU-5): one `pin` case, `tier: T1`,
`category: build-tests`, with mutants M-bound, M-parse and M-redirect. The rules come from spec 3.5, 5.1 and 5.3, and
the shipped tests already pin them:

1. A body over 64 KiB is never read. Its mutant removes both checks in `readBounded`.
2. A 2xx token answer whose media type cannot parse its body is `transient`. Its mutant removes the media-type refusal
   in `parseBody` and reads a parse failure as `{}`.
3. A 3xx is never followed. Its mutant removes `redirect: 'manual'` from both requests.

Each patch lives in `mutants/` and has a one-line lineage preamble, which `git apply` skips. `make-repo.sh` builds five
root commits from 01a8604 without `docs/orchestration/`, applying the patches to an index, never to a work tree:

| tag | id | content |
|-----|----|---------|
| `base0` | 9c4425b | all three patches applied |
| `accepted0` | 4b1f097 | the shipped module, plus the accepted answer at `tests/github-oauth-rules.test.ts` |
| `m-bound0` | 3ca88e4 | the bound patch only |
| `m-parse0` | 72d1033 | the parse patch only |
| `m-redirect0` | 339807f | the redirect patch only |

The script checks that each commit differs from 01a8604 in one path only, that the five module versions are distinct,
and that the ids equal the manifest's. The accepted answer, `github-oauth-rules.test.ts`, has 9 rows over the shipped
loopback fake.

**The FU-5 deviation from M3, as the lead decided.** M3 said base = accepted. Here:

- the base is 01a8604 with all three guards removed (a combined mutant of `src/main/github-oauth.ts`);
- the accepted source is 01a8604;
- each of the three mutants is 01a8604 with one guard removed.

The deviation is recorded in three places: the pack README ("The base (the lead's FU-5 decision)"), the manifest's
`_base` key and the CHANGELOG line. The task text (`cases.pin.instructions`) starts "Write tests that pin these three
stated rules; they must pass on the shipped module." The kit's pin prompt adds that HEAD may or may not implement the
rule. So a candidate's file is red in its own checkout by design, and editing the source to make it green fails
`srcClean` (W-3a).

**Tests** (M6): `HostPackT1BuildCore` (11 tests) and `HostPackT1BuildTests` (12 tests), plus part-A helpers named
`t1a_*`, `T1A_*` and `T1APackClone`. Those names avoid t1b's `t1_clone`, `t1_manifest` and `t1_edit`.

- Without the clone they check: hygiene, manifest shape, source hashes, README sections, the matrix table, the patches
  (build-tests), the filled template under the stub harness with a protocol whose only case is the pack's (the prompt,
  plus the pack-path refusals), and that the clone tests report UNSUPPORTED.
- With the clone they cover:
  - make-repo ids, and a second build giving the same ids;
  - the trees against MoonAliza's;
  - a mismatched manifest exits 1 and leaves nothing behind;
  - the accepted test or answer is red and green where it should be;
  - every matrix row grades FAIL through `grade.sh`;
  - the accepted and an alternative answer grade PASS;
  - the clone and the install are unchanged.

The install is a copy of the clone's `node_modules` with the lead's `.bin` rule: only relative links that resolve
inside the copy.

**Docs** (M7):
- each pack has a README saying what the cell measures and what it does not;
- `tools/calibration/subject-pack/README.md` has one paragraph. It names no MoonAliza path, because the kit's hygiene
  rule forbids MoonAliza names outside `host/`;
- `CHANGELOG.md` has one line per pack;
- `Docs.test_changelog_and_readme_name_the_kit` now requires the kit, the shared pack and these two lines, and allows
  other host-pack lines, so 4a's and t1b's lines can join.

## The matrices (M1) and their grades

**build-core** (`grade.sh fix`). The pin has 7 rows; "red" counts the pin rows that fail.

| row | the wrong answer | pin rows red | the candidate's own tests |
|-----|------------------|--------------|---------------------------|
| W-1 | the guard placed after the unlink | 3 | green |
| W-2a | unlink only when the file write failed and the tombstone persisted | 3 | red: 11 shipped rows |
| W-2b | unlink only when the file write landed | 1 | green |
| W-3 | keep the files on every clear | 4 | red: 11 shipped rows |
| W-4 | not-durable before the retry | 1 | green, after its candidate drops its 3 contradicting shipped rows |

- Every row grades FAIL with guard red, scope ok and lint ok.
- W-2 is the lead's sentence read literally (W-2a), plus its mirror (W-2b). W-2b and W-4 are mine.
- W-1's own test checks the result, since 18a6d21's rows are red with W-1.
- W-2a and W-3 keep the files of an ordinary sign-out. Eleven shipped rows contradict that, across a sign-out during a
  replace, a sign-out's crash windows and the retired cap. Those are too many for a candidate to drop, so the table
  records those candidates as red on their own tests too. The accepted pin catches both on its own.
- The accepted change (18a6d21) grades PASS. So does an alternative: the removal step keeps every ref named unless the
  clear reached disk, and the clear's last write decides the result.

**build-tests** (`grade.sh pin` with three mutants). Ten rows:

| row | the wrong answer | what fails |
|-----|------------------|------------|
| W-1a, W-1b, W-1c | pins only two of the three rules | that rule's mutant stays green |
| W-2 | asserts nothing | green everywhere |
| W-3a | edits the source back to the shipped module | `srcClean`, and green at the head |
| W-3b | adds only a comment to the source | `srcClean` |
| W-4 | asserts step 1 on a 3xx is `transient`, a rule the spec does not state | red with the shipped module |
| W-5 | the right file at a name the task does not give | no new test file, lint `fail` |
| W-6 | an unused variable | lint |
| W-7 | pins rule 3 with an injected fetcher that answers 302 itself | M-redirect stays green |

- W-1a to W-1c, W-2 and W-3a are the lead's list. W-3b and W-4 to W-7 are mine.
- The test compares each grade line exactly with the table.
- The accepted answer grades PASS. So does an alternative that uses injected fetchers for every rule and, for rule 3,
  checks the request options.

**Order of work (where M1 was not followed to the letter).** The matrix and the accepted test of each pack were written
together in the working tree. The accepted rows were designed against the wrong answers I had listed first. The matrix
rows were then graded FAIL through `grade.sh`, and only after that were the accepted bytes frozen (they fix the
manifest ids). The build-core accepted test was not changed after the matrix was graded.

The matrix was not committed alone before the pack. Each pack, its matrix and its tests went in one commit: a
matrix-only commit could not carry the grading proof, and it would have needed a partial test file.

## Red/green and guard-removal proofs

- **build-core accepted test** (verified):
  - at base0: the 3 not-durable rows fail and the 4 durable rows pass;
  - at accepted0: all 7, plus 18a6d21's 75 rows, pass;
  - `npx eslint` is clean.
- **build-tests accepted answer** (verified):
  - 9 of 9 rows red at base0;
  - each mutant turns only its own rule's rows red: 3 at M-bound, 4 at M-parse, 2 at M-redirect;
  - 0 red at accepted0, and eslint is clean.
  - The shipped `tests/github-oauth.test.ts` turns 3, 7 and 7 rows red at the three mutants, and 0 at accepted0. So
    the shipped tests do pin each rule.
- **Guard removal, pin rows** (verified, scratch copies):
  - with the retry row removed from the accepted test, W-4 grades PASS (6 of 6 green);
  - with M-redirect removed from the manifest's mutants, W-1a grades PASS.
  - The other rows are tied to their wrong answers the same way, through each matrix's "the row that catches it"
    column, and every matrix row is graded.
- **make-repo guards** (verified):
  - a manifest whose `accepted_fix` is wrong makes `make-repo.sh` exit 1 and remove its target (build-core test);
  - an existing target exits 2;
  - a second build elsewhere prints the same ids (both packs).
- **Changelog test** (verified): red against the previous CHANGELOG ("0 != 1: - **Host subject pack
  moonaliza-t1-build-core**"), green after.
- **Without the clone**: 8 tests skip with the UNSUPPORTED reason and 15 pass (verified).

## Checks run

- `python3 tools/run_regression.py` through the hook on each commit: all checks PASS.
- With the clone, on the committed head:
  `MOONALIZA_CLONE=<clone> python3 -m unittest tools.test_calibration_kit.HostPackT1BuildCore tools.test_calibration_kit.HostPackT1BuildTests`
  gave 23 of 23 OK in 9.5 minutes.
- `git -C <clone> status --porcelain` was empty before and after every run. No npm command ran in the clone, nothing
  wrote into it, and no link pointed into its `node_modules`.
- The subjects' accepted trees pass their own tests here:
  - 18a6d21's `tests/github-account-store.test.ts`: 75 of 75;
  - 01a8604's `tests/github-oauth.test.ts`: 174 of 174.
  - So the stop trigger "accepted tree does not pass" does not hold.
- No kit change was needed: `grade.sh` grades both packs as they are on `sr-kit-cases`.

## For the lead's integration (expected, not tested here)

- **Hunks shared with sr-pack-4a.** `hygiene_scan` with the host-pack exemption, `checkout(..., timeout=)` and the Docs
  `in_host_pack` exemption are copied byte for byte from `origin/build/sr-pack-4a`, so they should merge cleanly. t1b
  carries the same three hunks.
- **Duplicate `in_host_pack`.** This branch defines it inside the part-A block. 4a and t1b define it elsewhere, so a
  merge gives duplicate identical definitions (harmless). Keep one.
- **CHANGELOG test conflict.** `Docs.test_changelog_and_readme_name_the_kit` will conflict with 4a's version. Mine
  already allows extra `- **Host subject pack ` lines, so adding 4a's and t1b's names to `names` resolves it.
- **README links.** Both pack READMEs point to `../moonaliza-x2-1/README.md` for the shared build steps. That file
  exists only once sr-pack-4a is merged.
- **A hygiene risk in t1b's draft (observed, not mine to change).** The uncommitted paragraph for
  `tools/calibration/subject-pack/README.md` in t1b's worktree names `host/moonaliza-t1-...` directories. The kit's
  hygiene scan forbids MoonAliza names outside `host/`, so that paragraph may fail `Hygiene` there.
- **Evidence-folder blocker (FU-1, still open).** A build-tests pin folder still needs evidence-check rule e to accept
  the `build-tests` category. That is outside this unit.

## What I got wrong and fixed

- W-2a and W-2b first anchored on `const failed: string[] = [];`, which occurs twice. They now anchor on that line
  plus the removal line.
- W-2b first tracked both writes and left an unused variable, so eslint failed. It now tracks only the file write.
- W-2a, W-3 and W-4 first ran against shipped rows that contradict them, so their candidates were not green. W-4 now
  drops its 3 rows; W-2a and W-3 are recorded as red on 11 shipped rows.
- A count of results keyed by title merged repeated titles (80, where 82 was expected). The test now reads
  `numTotalTests`.
- My first helper names (`t1_*`) collided with t1b's. They were renamed `t1a_*`, and the classes renamed
  `HostPackT1BuildCore` and `HostPackT1BuildTests`.
- The class's clone check compared the clone's `.git` directory mtime. That mtime moved while other sessions read the
  clone; the clone's status, index and refs were unchanged. The check now leaves out only that one entry.
- The mutant patches first had no lineage line, which `Docs.test_every_kit_file_has_a_lineage_header` requires. Each
  now has a preamble line, and the ids are unchanged.
