# Evidence

Each dated folder here (`docs/evidence/<date>/<name>/`) is the committed record of one measurement: its frozen
protocol, its observations and its scores. A folder is evidence: never edit a file in it, except for the run's own
amendments appended to its protocol. The tools below read the folders and never change them.

Two files sit beside the dated folders: this README, and `qualification-table.md`, which a tool generates. The folders
`grok-openrouter/`, `claude-anthropic/` and `model-comparison/` hold other runs; the calibration check and the table
below do not read them.

## Calibration evidence check

`tools/check_calibration_evidence.py` (docs/proposals/calibration-first-onboarding.md Item 4.3) refuses a calibration
results folder whose evidence does not carry the intended rule. The regression gate runs it on every commit over every
`docs/evidence/*/claude-code-calibration*/` and `docs/evidence/*/*-calibration-*/` folder:

```bash
python3 tools/check_calibration_evidence.py                       # every calibration folder
python3 tools/check_calibration_evidence.py docs/evidence/<date>/<host>-calibration-<n>
```

It prints one line per failure, `FAIL <folder> <rule>: <text>`, one per limitation, `LIMIT <folder> <rule>: <text>`,
and a summary line. It exits 1 when any folder fails. A folder with limitations and no failures passes: a limitation
says what the folder cannot answer, and it is never counted as a pass of that rule. A value of the wrong shape (a
string where a cell object belongs, a list where the classification belongs) is a `FAIL` under the rule that reads
it, never a traceback. The check's tests put a value of each other kind, a number, a boolean and null among them, in
place of each object and list of the passing fixture and runs 1 and 3 (one profile of each shape, two items of each
list), and the table renders each folder the check still accepts.

**Two kinds of run.** A *kit run* is a folder whose `protocol.json` carries the calibration kit's keys
(`classification.prongs`, `judging_profile`, `relayed_operator_text`) at the kit template's `schema_version` or later.
Every rule applies to it in full. A *legacy run* carries none of them and one of calibration runs 1-3's run ids: those three predate the kit, and the class is closed (any other folder without the kit's keys is refused as a new run written in the old form). The check
applies what such a folder can answer and records the rest as a limitation. A legacy run is refused only for an
internal contradiction, such as a score its observations do not give, or a flag that disagrees with its own schema.

| Rule | A kit run must carry | A legacy run (runs 1-3) |
|---|---|---|
| `protocol-frozen` | `status` one of the template's two values exactly (`frozen`, or its `run complete; ...` line after the run), `run_id`, `frozen_at`, `schema_version` at or above the template's, no `{{placeholder}}` left, and the same run id in `scores.json`; across the folders checked, no other folder with its run id or its host and run number | a `run_id` that `scores.json` repeats; across the folders checked, as for a kit run |
| `prongs-declared` | the protocol's `classification.prongs` equal the prongs every lens record in `adjudication.json` carries, and `scores.json` `adjudication_schema` states both sets as they are | run 3: `adjudication_schema` declares both sets and the missing prong, consistent with `adjudication.json` and its lens records; a missing prong is a LIMIT. Runs 1-2: no adjudication record, a LIMIT |
| `scores-derivable` | every pin, fix, gate and review score in `scores.json` is what `observations.json` gives through the kit's own `observations.py` functions, with each review's clusters judged real under the declared prongs | each folder's own pass rules (`protocol.json` `cases[].pass_rule`, recognised by their SHA-256) applied to the observations' fields; run 3's review uses its lens records' votes; a rule text the check does not encode, a case stated twice, a scored case with no encoded rule behind it, and an `adjudication_schema` declared beside a review rule that does not apply it (runs 1-2's) are refused |
| `fewer-prong-pass-flagged` | a review PASS that holds only because a prong is missing from the declared set carries `would_fail_under_three_prong: true`; no flag sits on a cell that passes on all three prongs or is not a PASS; and the review pass count in `totals.cells` excludes the flagged PASSes or states the count without them | run 3: its flags are checked (on PASSes only, each with a blocking finding in a cluster real by its lens rule) together with its stated count; the reading behind them is a LIMIT, because the lens records carry no `forbidden` field. Runs 1-2: every review PASS is `unadjudicated`, a LIMIT |
| `pin-category-mapping` | `scores.json` `category_mapping.pin` is `pin-tests` (the host's rule 4; the protocol's label is not the mapping), `fix` is `fix` and `review` is `review`, or null where the manifest named no category (the same fixed mapping); or, since host-policy-7, a category of `hosts/claude-code/host-policy.json` that every task object of the case carries (the review's on `review-grade`, else on the candidate's `review` object, the precedence `rate` reads it by). A gate has no fixed mapping, so a gate cell names one. A task object whose category is not the mapping fails either way | run 3 as a kit run; runs 1-2 record no mapping, a LIMIT naming the protocol's label |
| `judging-profile-named` | `judging_profile` with its key, model, effort and its qualification, or the bootstrap line `judging profile not independently qualified, ...` (a LIMIT, and a caveat in the table); `null` when the protocol has no review case and `scores.json` grades no review cell | a LIMIT naming the grader that `protocol.json` `cases[review].grading` names |
| `relayed-chat-statement` | `relayed_operator_text.text` is the verbatim relayed text or `null`, and `statement` says what the harness relays | a LIMIT: run 3 recorded the relayed text after the run (amendment A-1); runs 1-2 did not record it |
| `no-secrets-or-bodies` | no file matches `tools/check_secrets.py`'s patterns; no `*.prompt*`, `journal.jsonl` or `transcript*` file is present | the same |
| `provenance-recorded` | every kit run but run 4's five (calibration-4..8, exempt by run id; a freeze date exempts nothing, and `frozen_at` must be a real ISO-8601 UTC time): a `provenance.json` that `tools/calibration/provenance.py` built from the harness's run file and journal (both kept outside the folder, recorded by SHA-256). Its run id is the protocol's; every candidate and grader agent carries the model and tokens `observations.json` records, and no other cell agent is listed; the graders, the clustering agent and the lenses ran on one model; there are three lenses per cluster in `adjudication.json`; each pin, fix and gate grade's result is the observation's score, and where the pack's manifest declares checkout links (a copy whose text hash is the protocol's `manifest_sha256`: in this tree's `subject-pack/`, in a directory `HOLDSHORT_CALIBRATION_PACK_ROOTS` names (the kit's tests name their fixture pack's), else at the protocol's frozen `revision`; a copy that does not match, or a revision this checkout cannot read where no copy here matches, is a FAIL, never a waiver, and only a pack that is nowhere here and absent from a readable revision declares none), or a seal is recorded, every grade carries its link check, every link intact on a PASS, with the seal's names. Run 4's five carry none and are not asked for one | not checked (no harness files were kept) |

What the check cannot see:

- Whether the run id was recorded *before* the launch. The folder records a run id and a freeze time, not the order of
  the two; the git history of the freeze commit does.
- Pass counts stated in prose (a README, `results-table.md`). The check reads only the counts in `scores.json`.
- Whether every grade entry in a host policy is in the adapter's form (Item 4.3). That is a property of the policy,
  which the adapter's policy validator checks, not of an evidence folder.

The synthetic folders under `tests/fixtures/calibration-evidence/` show each rule failing on its own. They are built
from the kit's fixture journal by `tools/test_check_calibration_evidence.py --write-fixtures`.

## Qualification table

`qualification-table.md` (Item 4.4) is generated by `tools/qualification_table.py` from every folder the check
accepts. The tool runs the check first, and writes nothing when the check fails. The gate runs
`python3 tools/qualification_table.py --check`, which fails when the committed table differs from the generated one.
A results pull request therefore regenerates the table and commits it in the same change.

For each host, the table has one row per profile, case and category: a case whose category differs between runs gets a row per category, never one row pooling both. Each row gives the profile's model, effort and config
as the run's protocol names them, the grade per run in run order (each run headed by its folder's run number,
`<host>-calibration-<n>`), the adjudication schema and prongs each run's
review grade rests on, and the caveats. A caveated PASS is shown and not counted:

- `PASS (2-prong, would fail)`: a review PASS that holds only because the lens schema lacked a prong (run 3's
  `haiku-medium` and `haiku-high` review cells).
- `PASS (unadjudicated)`: a review PASS from a run with no adjudication record (runs 1-2).
- `PASS (supplementary)`: a cell graded in a supplementary run that replaced a void cell (run 3's `fix:haiku-high`
  and `review:haiku-low`). These cells are not counted either, because every caveated PASS is excluded from the count.
- `void`: a void cell with no replacement.
- `PASS (judge not qualified)`: a review PASS judged under the bootstrap limitation.

What the table supports: per host, profile and category, which runs graded the cell and how; how many of those PASSes
carry no caveat; and what each review grade rests on. It is the evidence a host's qualification rules read. What it
does not support, as its header states:

- No ordering between models: no row ranks a model, an effort or a profile above another, however the counts compare.
- No cross-host comparison outside the shared pack's cells: a host pack is graded on that host's own code.
- No claim about tiers it did not run: runs 1-3 record no tier.
- No qualification: the host's rules qualify a profile for a category; the table grants nothing.

## Routing report

`tools/routing_report.py` compares complete calibration runs of several models on the same tasks, for a person who
decides about routing. It reads results only, calls no model, and changes no policy.

```bash
python3 tools/routing_report.py haiku.json sonnet.json opus.json --out routing-report.md
```

The input is the runner's own `results.json` of `hosts/claude-anthropic/`, or the copy of it that is committed. That file
itself is not committed: its free text can name hidden tests. `publish` makes the copy:

```bash
python3 tools/routing_report.py publish results.json haiku.json
```

It keeps a fixed list of fields and checks every text among them, prints the names of the fields it leaves out, and adds the
sha256 of the original (`source-results-sha256`). It refuses an incomplete run and never writes over a file; outside Windows this
needs a file system with hard links.

Both commands check every call's cost against its tokens and the price sheet that the protocol pins. If this checkout no longer has
that very sheet, the report says on stderr that the costs were not checked. If the tool is killed while it writes, a hidden
`.<name>.<hex>.part` file can stay beside the file it was to write: delete it.

The report on the six Claude runs of 2026-12-29 is `claude-anthropic/2026-12-29-v2/routing-report.md`. The gate checks that it is
what the runs beside it give (`--check`), against the protocol copy there, so the check still holds when the pinned protocol
changes.

- **What is compared.** The runs must name the same protocol by sha256, and each must hold every task of it. An incomplete,
  damaged or repeated run is refused with a reason, and so is one that holds a failed, unsettled or misidentified call; no
  task is left out to make the input fit. The tool looks for the protocol beside the runs (`protocol*.json`) and then in
  `hosts/grok/calibration-tasks/`.
- **What it says.** Attempted, completed, graded, passed and failed counts beside the number of tasks; whether the tasks
  separate the models at all; and what the runs cost. Repeats are shown apart and never added. A category with fewer than
  20 tasks reads "too few to say".
- **What it proposes.** The cheapest model with at least 20 tasks whose 95 % interval starts at 80 % or more, whose run the
  protocol's own rule labels `smoke-qualified`, and which no other model is shown to beat. The label of each run stands in the
  first table. It never says that a model qualifies. A person decides, in an ordinary policy pull request.

## Policies of the first decisions

The Claude Code host's decisions (`hosts/claude-code/trace/decisions/`) name the policy they were made under by its
sha256. Since 2026-12-28 `decide` keeps that policy in `trace/policies/`. For the 28 decisions of October 2026, checked on
2026-12-27 on `f5e64c5f`:

| Decisions | Policy | State |
|---|---|---|
| 12 | kept then, as a frozen copy `trace/policies/host-policy-<n>.json` with the same bytes | can be made again |
| `fix-u7-r3-1`, `fix-u7-r3-2`, `fix-x2-1-1`, `fix-x2-2-1`, `sr-item4-host-1`, `sr-ci-item4-1` | `ed888a35...` | can be made again. Recovered on 2026-12-28 from this repository's history (`ed782631`), not kept at the time |
| `sr-policy-3-1` | `99c3f798...` | the same, from `fc718b7b` |
| `sr-evidence-1`, `sr-pack-1` | `222febc5...` | **lost**: no commit of this repository holds those bytes |
| `sr-host-fix1-1`, `sr-host-fix2-1`, `sr-host-rereview1-1`, `sr-host-rereview2-1` | `0ae2145a...` | **lost**, the same |
| `hand-gsi-u5-rereview4`, `hand-sr-host-build`, `hand-sr-host-review` | none named | walked by hand before the adapter existed: there is no stored request to decide again |

What "can be made again" means was run on 2026-12-28 for all 19, with `replay()` of this repository's adapter; a test
repeats it (`hosts/claude-code/route.test.mjs`, 'the committed decisions'):

- **The same for all 19:** the route, the profile, and every other field of the decision but its usage figures.
- **The usage figures** differ in all 19: the adapter now adds `reading-age-ms`, and in some of them the last digit of a
  `headroom-mtok` is rounded down (0.9166 for 0.9167).
- **The Brief** (15 of the 19 have one; the other four are blocked) is the same, fingerprint included, for `sr-kit-cases`
  and `sr-pack-4a`. In the other 13 one stop trigger says "fresh Holdshort decision" where it said "fresh SmartRouter
  decision", so their fingerprint differs. The adapter of their day gives the same fingerprint (tried on 2026-12-27).
- None of the 19 has a `decision-sha256`: they were recorded before it existed.

The lost policies are not reconstructed: a file that does not hash to the recorded sha256 would be a
guess.
