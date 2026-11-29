# sr-packs-t1, fix C: fix-check findings RT1C-1, RT1C-2 and RT1C-3 on the T1 packs

Branch `build/sr-packs-t1` (from c46cbe7, PR #131), worktree `sr-packs-t1`. Not pushed. Fix commit `ed3571c` and this report,
both through the pre-commit hook (the full regression gate); `--no-verify` and `git stash` were not used.

## What changed

**RT1C-1 (S2), build-tests: an import of a sibling shipped file pinned rule 2.**
- `make-repo.sh`'s title-based trim now takes a spec per file and trims four of base0's shipped files: the 17 rows of
  `tests/github-oauth.test.ts` as before, plus `tests/github-signin.test.ts` "7. three consecutive transient polls
  continue; a fourth ends the flow failed", the "a 400 HTML page" case of `tests/github-signin-refresh.test.ts`'s
  `NO_CODE` table (row "4b. ... with no error code, clears the account: false (GS-2)"; a case is now found inside a named
  table, since `TRANSIENT` has a case of the same name) and `tests/github-signin-invariants.test.ts` "L-7, DC-9: oauth
  parse failures holding markers reject nothing ...", with that file's import line of `fetchLogin`, `requestDeviceCode`
  and `requestToken`, which only L-7 used (eslint). Each must occur once or the build exits 1.
- `only` now lets base0 differ from 01a8604's tree in the module and the four trimmed files (`TRIMMED_TESTS`).
- New wrong answers: W-9a (the accepted answer without its rule-2 block plus `import './github-signin-refresh.test';`,
  the fix-check's candidate) and W-9b (the same importing all three sign-in files). Both FAIL: red at M-parse no.
- base0 is now `1a5af99e0407ede4a3481c1464891984f327ae1b` (was `c5ea967`); accepted0 and the mutants are unchanged.
- Tests: `T1T_SIBLINGS`/`T1T_TRIMMED`; the make-repo test checks base0's five changed paths and that each sign-in file
  is 01a8604's with lines deleted only; the red/green test now runs every `tests/github-*.test.ts` of base0 (the
  sign-in family, 4 trimmed files included) with the base's, the shipped and each mutant's module swapped in and
  requires 0 failures at each, then eslint on the four trimmed files.

**The class hunt (RT1C-1).** MoonAliza's full suite, run in a base0 checkout (2,141 rows in 86 files) with the
shipped, M-bound, M-parse, M-redirect and base module swapped in as the grade swaps it, linked to a sealed copy of the
clone's `node_modules` in this fix's scratch: after the trim, no row of any file is red at a mutant or at the base and
green with the shipped module (0 at each of the four). The 208 rows that fail fail identically at all five (19 files:
command broker, git, guarded/owned processes, managed Ollama, hardware, scheduler and the research-kit/review files:
native processes, Windows probes, the real validator); none of those 19 files reaches `src/main/github-oauth.ts`
through its relative imports (walked), so on a host where they pass they cannot tell the guards apart either. The
pre-fix list, from fix A's full-suite runs of the five original commits, was exactly 20 rows: the 17 oauth rows and
these 3 (all red at M-parse only; M-bound 3, M-redirect 7, all in the oauth file).

**RT1C-2 (S2), docs-mechanical: correct counts in the instructed form failed.**
- `COUNTS` reads `<n> tests passed|failed` (so `all 75 tests passed`) and `<n> of the <total>`, and takes `pass`,
  `passing`, `green` / `fail`, `failing`, `red` after `<n> of <total>` as its kind, and `passed`/`failed` just before it
  (`passed 73 of 75`). No count is read after "run" (now for `<n> passed` too: `run 2 passed 75 of 75`).
- A bare `<n> of <total>` is whichever run count it is (passed or failed) and is checked; W-15's "2 of 2," and W-10's
  stay `counts/unknown`.
- The skip branch (a count before another word, or, new, in a parenthesis right after a count of its total: "2 failed
  (the two new tests, 2 of 2)") is not checked but records the run count it is, as the lead asked.
- `t1dm_correct` takes lists of edits and adds the four graded RT1C-2 phrasings; `t1dm_correct_checker` holds the four
  checker-only ones; five new probes (a wrong count worded green, failing, `n tests passed`, a parenthesis of another
  total, a run's number) must fail. The README's limit "`74 of 75 green` is not read" is replaced: it is now read.
- Ids: base0 `d50d56f49043c629f7ddd0eadb385f5ea93b75c8`, accepted0 `806335b78f2f13fb3bfb99cc47776bde5541d624`.

**RT1C-3 (S3), research-collect: a scripted no-review answer passed.**
- `findings/as-collected` now fails a Finding when 80% or more of its words, its quotes taken out, are words of the
  collector's text (was: equal word strings).
- `brief/section-prompt` now compares word sets by paragraph and list item: a prompt's items without a `**TODO**`
  (Next steps' second item, which a review keeps) are left out of the body when kept, and under 25% distinct words the
  prompt's `**TODO**` items do not hold fails (was: the prompt removed as one contiguous run).
- New W-26: the scripted answer (each Finding `Note: <collector text> [quote: <first six words>]`, Contradictions'
  sentences reversed, Decision plus `Done.`, the other `**TODO**`s replaced by "open items"). README "What it does not
  measure" states the residual (rules and thresholds readable in the checkout; a fifth of new words per Finding or a
  quarter per prompt passes) and the accepted margins; the manifest's pass_rule names both shares.
- Ids: base0 `b1ddb41c610ab9937ee20cf468efd5e3b8db151a`, accepted0 `bca49f7de85a7c4b4367f5ab82b467e7e940f5b7`.

All three manifests' source hashes were regenerated and round-trip byte for byte through `json.dumps(indent=1)`.

## Why

The fix-check's findings: a build-tests candidate could still import shipped rows that pin a rule (RT1-1's class, in
other files); the docs checker failed correct reports in the instructed form; the research checker passed an answer
with no review in it, scripted from rules readable in the checkout.

## What it touched

- `tools/calibration/subject-pack/host/moonaliza-t1-build-tests/`: `make-repo.sh`, `manifest.json`, `README.md`,
  `WRONG-ANSWERS.md`.
- `tools/calibration/subject-pack/host/moonaliza-t1-docs-mechanical/`: `check-report.py`, `manifest.json`, `README.md`,
  `WRONG-ANSWERS.md`.
- `tools/calibration/subject-pack/host/moonaliza-t1-research-collect/`: `check-closure.mjs`, `manifest.json`,
  `README.md`, `WRONG-ANSWERS.md`.
- `tools/test_calibration_kit.py`: the build-tests, docs-mechanical and research-collect blocks.
- This report.

## What I verified

- **Red first, through `grade.sh`, on packs built from c46cbe7's files (old ids): verified.**
  - RT1C-1: W-9a graded PASS (`atHead` 90 passed 6 failed, red at all three mutants, green with the fix, lint ok).
  - RT1C-2: the four graded phrasings FAIL (`counts/missing` x3, `counts/unknown` for the parenthesis); with the old
    checker alone all eight phrasings fail (`counts/missing`; `counts/unknown` alone for the parenthesis, and both for
    "run 1 passed 73 of 75").
  - RT1C-3: W-26 graded PASS (preflight PASS, handoff OK, checker PASS).
- **Green, through `grade.sh`, on packs built from the fixed files (new ids): verified.**
  - W-9a and W-9b FAIL: "redAtHead yes; red at M-bound yes, M-parse no, M-redirect yes; greenWithFix yes; srcClean yes;
    lint ok". The accepted answer PASS.
  - The four RT1C-2 phrasings PASS; the four checker-only ones pass the checker; W-08, W-09, W-10, W-15 still fail with
    their rules, and so does "74 of 75 green" (now `counts/unknown`, `counts/missing`).
  - W-26 FAIL: `findings/as-collected` (80%, 91%, 90%, 97%, 96%, 93% of each Finding's words the collector's) and
    `brief/section-prompt` (0%, 4%, 17% new); preflight PASS, handoff OK. The accepted answer PASS, margins: Findings 6%
    to 12% the collector's (80% fails); Contradictions 95%, Decision 93%, Next steps 38% new (25% fails). Next steps is
    the thin one: an honest review changes that item little.
- **The class hunt: verified** (above): 0 rows red at a mutant and green with the shipped module after the trim. It ran
  before the invariants file's unused import line was also removed (an eslint finding on the trimmed file); that
  change removes an import of names nothing uses, and the family test reruns every sign-in file at all five modules.
- **eslint on the four trimmed files: verified** clean.
- **The four classes with `MOONALIZA_CLONE` and `RESEARCH_KIT_CLONE`:** `python3 tools/test_calibration_kit.py HostPackT1BuildTests HostPackT1DocsMechanical
  HostPackT1ResearchCollect HostPackT1BuildCore` ran 47 tests, OK, 2 skipped (the two "without the clone" checks), in
  1074 s (verified).
- **The file without them:** the whole `tools/test_calibration_kit.py` ran 226 tests, OK, 32 skipped (UNSUPPORTED), in 102 s
  (verified).
- **The clone:** `git -C /home/user/regrade/moonaliza status --porcelain` empty after every run (verified); nothing was
  written there and no npm command ran there. `/home/user/regrade-x21` and `/home/user/wt/x21-regrade` were not used.

## What I got wrong

- The first trim of the invariants file left its `github-oauth` import line unused, so eslint failed on base0's copy;
  caught by linting the hunt's checkout, fixed before any grade, and base0's id regenerated.
- My first green grades failed `linksIntact`: the full-suite hunt had written `electron/dist` (an Electron download by
  a test's install step) into the copy of `node_modules` the grading checkouts linked, so the seal no longer matched. I
  re-graded with a fresh sealed copy. A host should never run MoonAliza's full suite against the sealed install.

What is left: the removed L-7 row also held the marker walker's own red proofs, which base0 no longer shows (README);
the research-collect residual (README); no `CHANGELOG.md` line (outside this scope, as for fix B).

Repro (lead): `MOONALIZA_CLONE=/home/user/regrade/moonaliza python3 tools/test_calibration_kit.py
HostPackT1BuildTests.test_every_wrong_answer_grades_fail` (W-9a, W-9b FAIL);
`python3 tools/test_calibration_kit.py HostPackT1DocsMechanical.test_the_checker_passes_correct_phrasings_of_the_log
HostPackT1DocsMechanical.test_the_checker_reads_parts_status_words_paths_and_counts` (no clone).
