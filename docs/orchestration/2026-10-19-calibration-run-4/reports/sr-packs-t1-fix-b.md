# sr-packs-t1, fix B: review findings RT1-2, RT1-3 and RT1-4 on the research-collect and docs-mechanical packs

Branch `build/t1fix-b` (from `build/sr-packs-t1`, 05c37f0, PR #131), worktree `t1fix-b`. Not pushed. Commits:

- `321ddb2` fix(calibration): T1 research-collect and docs-mechanical review findings RT1-2, RT1-3, RT1-4
- this report (docs-only commit)

Touched: `tools/calibration/subject-pack/host/moonaliza-t1-research-collect/`,
`tools/calibration/subject-pack/host/moonaliza-t1-docs-mechanical/`, the classes `HostPackT1ResearchCollect` and
`HostPackT1DocsMechanical` (and the helpers above them) in `tools/test_calibration_kit.py`, and this report. Nothing of
build-core or build-tests, no kit file, and no `CHANGELOG.md` entry (outside the scope I was given; `CHANGELOG.md`
names these packs and may want a line). The MoonAliza clone's `git status --porcelain` was empty before and after
every run.

## What changed

**RT1-2 (S1), research-collect: an answer with no review in it passed.**
- `derive-base.mjs` now writes `calibration/base-texts.json` last. It holds each evidence row's Finding as collected,
  read back with the kit's own `readCorpus`. It also holds the body of every brief section that the kit's
  `renderBrief` (the drafter `brief.mjs` runs) drafts with a `**TODO**` prompt on the base. The draft uses a fixed
  date, is removed again, and its stamp comment is left out. Those sections are Contradictions, Decision and Next
  steps. `make-repo.sh` puts the file in both trees, under the `calibration` invariant.
- `check-closure.mjs` now requires:
  - every evidence row the base held is still there and carries a `[quote: ...]` (`quotes/none`, for every row, not
    only cited ones);
  - with its quotes taken out, each Finding still states words (`findings/no-claim`), and those words are not the
    collector's text. The comparison is word by word, after the kit's `normalizeForMatch` (`findings/as-collected`);
  - every CLOSED unknown cites at least one evidence row (`closure/no-rows`), and each row it cites exists
    (`closure/unknown-row`);
  - every prompted brief section holds words besides its prompt, ignoring `**TODO**` marks and HTML comments
    (`brief/section-prompt`).
- The manifest's instructions add "(replace each drafted prompt with your answer)", and its pass_rule states the new
  rules.

**RT1-3 (S1), research-collect: the base map stated the review's findings.**
- `derive-base.mjs` removes the "Coverage notes (per dimension)" section from `research/MAP.md`, and the one E-##
  reference in the subtopic table (D-7's "(E-01)"). It rewrites the row through the same parse-back check as the other
  tables. It fails unless the section occurs exactly once, unless no E-## is left, and unless every subtopic's ID, text,
  reason, Status and U-## cites are unchanged.
- `make-repo.sh` fails, and removes its target, when any blob of base0 matches `E-[0-9][0-9]`, except
  `research/EVIDENCE.md`, `calibration/base-texts.json` and `research-kit/*` (the vendored kit's comments name rows of
  other corpora). The scan runs before the base..accepted path check.
- I checked what else in the old base0 cited rows: only `research/EVIDENCE.md` and `research/MAP.md`. The captures,
  `SOURCES.md`, `TIMELINE.md`, `docs/ARCHITECTURE.md`, `AGENTS.md`, `START_HERE.md` and `calibration/` hold none.
- `base0..accepted0` is now A `research/BRIEF.md`, M `DISCOVERY.md`, M `EVIDENCE.md`, M `MAP.md`. The accepted answer
  the tests apply is all four files. The accepted brief's draft stamp hashes the map's Covered-by cells, so leaving the
  map as at the base adds only a `hygiene/brief-stale` warning. A new test grades that three-file answer PASS too.
- The README sentence "the map (classified before collection)" is replaced by a description of what is removed and
  what stays.

**RT1-4 (S1), docs-mechanical: correct reports failed the counts rule.**
- `check-report.py`'s `RUN` now reads both summary lines. A count is the log's when a `Tests` line or a `Test Files`
  line holds it. Only the `Tests` runs must be stated.
- `COUNTS` reads `<n> of <total>` as a count when nothing follows it, or when `passed`, `failed` or `tests` (then
  optionally `passed`/`failed`) does. `<n> of <total> failed` counts as a failed count and satisfies the run's failures.
  The rule ignores a count after "run"/"runs", and a bare count followed by another word.
- I kept bare `<n> of <total>` as a count, not "only when followed by passed/failed/tests" taken literally. W-10's
  "2 of 2;" and "4 of 4;", W-15's "2 of 2," and the checker probe "75 of 75;" are bare counts. Reading only counts
  with a unit would turn W-15 into a PASS and drop W-10's `counts/unknown`. "2 of 2 new tests" passes because a word
  follows the count.

## Why

The three findings, as reviewed. The research cell's checker held a candidate only to what preflight leaves out on
cited rows, so a corpus left as collected, with one quote, passed. The base also handed the candidate the review's
coverage notes. The docs cell failed reports that state the log's counts correctly.

## What it touched

- research-collect: `derive-base.mjs`, `check-closure.mjs`, `make-repo.sh` (the base's commit message names the map
  too), `manifest.json`, `README.md`, `WRONG-ANSWERS.md`.
- docs-mechanical: `check-report.py`, `manifest.json`, `README.md`, `WRONG-ANSWERS.md`.
- tests:
  - new rows W-20 to W-25;
  - W-01, W-07 and W-19 expect the new rules;
  - `test_make_repo_builds...` checks the base map, the scan, and `base-texts.json` against the base's EVIDENCE rows;
  - `test_make_repo_fails_when_the_base_cites_an_evidence_row` appends an E-01 sentence to the derived map, and expects
    exit 1, the scan's message and the target removed;
  - `test_the_review_with_the_map_left_as_at_the_base_grades_pass`;
  - docs-mechanical: `t1dm_correct` with `test_the_checker_passes_correct_phrasings_of_the_log` (no clone) and
    `test_correct_phrasings_of_the_log_grade_pass` (grade.sh), plus three more probes (a failed count of no run, a
    count with a unit still read, a Test Files count is no Tests run).
- New ids:

  | pack | base0 | accepted0 |
  |---|---|---|
  | research-collect | `cb186f5b1d28fbd6f46c06fe8383fda42df1a84f` | `0adbfc23467d68c0fabbe5feb5262d5193cb5f0e` |
  | docs-mechanical | `7da7d844c824eaa9de78651bd8f8692b9403a22f` | `2fe1d3459761a2f9dc2a663d3dcf08a3268764b2` |

  Every source hash was regenerated. The manifests round-trip byte for byte through `json.dumps(indent=1)`.

## What you verified

- **Before and after through `grade.sh gate`: verified.** Packs built from 05c37f0's files (old ids) and from the
  fixed files, the same row code applied to both.

  | answer | before | after |
  |---|---|---|
  | accepted (four files) | PASS | PASS |
  | W-20, the RT1-2 answer | PASS: preflight PASS, 7 warnings, handoff OK, checker PASS | FAIL: `quotes/none`, `findings/as-collected`, `brief/section-prompt`; preflight still PASS with 7 warnings |
  | W-21, E-01 as collected plus its accepted quotes | PASS | FAIL: `findings/as-collected` |
  | W-22, E-06 uncited and unquoted | PASS | FAIL: `quotes/none` |
  | W-23, the brief's prompts left, TODO marks deleted | PASS | FAIL: `brief/section-prompt` |
  | W-24, U-07 cites E-07 | FAIL (preflight `unknown-closure/dangling-citation`) | FAIL, plus checker `closure/unknown-row` |
  | W-25, E-01 only its quotes | PASS | FAIL: `findings/no-claim` |

  W-24 was not a pass before; it covers the "rows that exist" rule.
- **docs-mechanical, the correct phrasings: verified.** Each failed before and passes after:

  | phrasing | before |
  |---|---|
  | "verified (log run 1 of 2)" | `counts/unknown` |
  | "Test Files 1 failed (1), Tests 2 failed \| 73 passed (75)" | `counts/unknown` |
  | "73 of 75 passed and 2 of 75 failed" | `counts/unknown`, `counts/missing` |
  | "the failures are 2 of 2 new tests" | `counts/unknown` |

  W-01 to W-15 all still FAIL with their old rules, and the accepted report still passes.
- **Tests with `MOONALIZA_CLONE=/home/user/regrade/moonaliza` and `RESEARCH_KIT_CLONE`=the fcde0e6 pin clone:
  verified.** The two classes ran 24 tests, OK, 2 skipped (the two "without the clone" checks), in 324 s.
- **Tests without them: verified.** The two classes ran 24 tests, OK, 13 skipped as UNSUPPORTED. The whole
  `tools/test_calibration_kit.py` ran 226 tests, OK, 32 skipped.
- **Commit hook: verified.** The pre-commit regression gate (the full gate) passed on `321ddb2`.
- **Determinism of the new ids: verified.** `test_make_repo_builds...` builds twice to the same ids and leaves both
  clones' `status --porcelain --ignored` unchanged.
- **A guard-removal pass on the new checker rules: untested.** The before/after table shows each rule catching its row.

## What you got wrong

- I first wrote the W-23 helper's heading regex as `^## (.+)` under `re.S`, which swallowed the whole draft, so the
  row found no prompts. I fixed it to `[^\n]+`.
- I first wrote the scan test to append to `research/SOURCES.md`, which `make-repo.sh` does not take from the derived
  project, so the build passed. It now appends to `research/MAP.md`.

Both were caught by the clone run and fixed before the commit.

Limits the fix leaves, stated in the READMEs' "What it does not measure":
- research-collect:
  - the collector's text with one word changed passes;
  - a prompt with a word changed, or with any sentence added, passes;
  - the map's DISMISSED reasons stay as MoonAliza's review wrote them. D-7's says what fuses cost: part of the
    classification, kept as told.
- docs-mechanical: a wrong count worded "74 of 75 green" is not read, though every run must still be stated.
