# sr-packs-t1, part B (builder report 1): the gate-graded packs research-collect and docs-mechanical

Branch `build/sr-packs-t1b` (from `build/sr-kit-cases`, 1d88592), worktree `sr-packs-t1b`. Not pushed. Commits:

- `8e74baf` feat(calibration): T1 host packs research-collect and docs-mechanical, gate-graded (sr-packs-t1 part B)
- this report (docs-only commit)

Both packs are under `tools/calibration/subject-pack/host/`. Each is gate-only (one `gate` case at T1), carries no
MoonAliza code, and has `make-repo.sh` building two root commits with fixed ids. No kit file changed (`grade.sh`,
`run.template.js`, `observations.py`, `historyless-checkout.sh` are as on `build/sr-kit-cases`). **No stop trigger was
hit.** No kit change was needed, and each subject's accepted tree passes its own gate here.

## The subjects (what was asked to be named)

- **Research project.** `docs/research/2026-10-03-electron-fuses` is complete at **`4b682ec`**, its only commit (the
  commit message records preflight PASS and handoff OK). Its tree `f1dc051` is the same at `01a8604`, at `18a6d21` and
  at the clone's head. `make-repo.sh` reads the project from `01a8604` and checks the tree id at both `4b682ec` and
  `01a8604`.
- **Where the research kit is vendored.** It is **not** vendored inside the project, and it is not anywhere in
  MoonAliza's tree or history. The project's `research/kit.json` and `AGENTS.md` name `$HOME/.agents/research-kit` (a
  per-machine install). MoonAliza itself vendors the runtime as **`.build/research-kit-external/research-kit/`**
  (`bin/`, `lib/`, `schemas/`). `scripts/prepare-research-kit.mjs` exports it from the pin **`fcde0e6`**
  (`scripts/research-kit-source.mjs`), taken from the clone `.build/research-kit-pin` of
  `github.com/StepenkoAnatoli/Research-Kit`, and checks it against `src/adapters/research-kit/runtime-inventory.json`.
  `.build/` is git-ignored, and the regrade clone has no `.build/`. No `preflight.mjs` existed on this machine, so I
  cloned the public Research-Kit repository (read-only, into my scratch directory, outside every repository) to get
  `fcde0e6`. The pinned runtime matches MoonAliza's inventory: 100 of 100 files, size and sha256. The pack puts the
  kit at **`research-kit/`** in the project root. That is the path the kit's own `--help` texts use, so the gate
  command is the brief's `node research-kit/bin/preflight.mjs && node research-kit/bin/handoff.mjs`, run in the
  project directory.
- **docs-mechanical.** U2-R7 is `18a6d21` (parent `81ed76f`).

## Accepted trees pass their own gate here (verified)

- research-collect: on the exported project with the pinned kit, preflight printed `PASS 0 blocking, 2 warning(s), 17
  passing [evidencePolicy=pluralist]` (the two `corroboration/single-source` warnings on U-05 and U-07, as the commit
  message records) and handoff printed `handoff OK - 6 ledger entries`. Through `grade.sh gate`, accepted0's three
  files committed on a checkout of base0 grade PASS.
- docs-mechanical: the accepted report grades PASS through `grade.sh gate`.

## Pack research-collect (M4)

- **Base derivation** (`derive-base.mjs`, run by `make-repo.sh` so the lead can check it). It removes
  `research/BRIEF.md`. It sets every unknown's Status to `OPEN` with an empty Evidence cell. It resets every
  `Finding` cell to the collector's text: `firstFinding(body, title || url)` from the kit's `lib/finding.mjs` over the
  capture, written the way `appendRow` writes a cell. It first writes `calibration/unknowns.json`, the contract's
  unknowns as written. `make-repo.sh` checks that `base0..accepted0` is exactly A `research/BRIEF.md`, M
  `research/DISCOVERY.md`, M `research/EVIDENCE.md`. At the base, preflight fails with seven
  `discovery-contract/status` findings and handoff passes.
- **Vendored runtime**: the 19 files `preflight.mjs`, `handoff.mjs` and `brief.mjs` import. There is no collector and
  no transport, so a checkout cannot fetch a page. On the accepted project, preflight's `--json` verdict with these 19
  files is byte-identical to the one from the whole runtime, and handoff's differs only in the root path. The runtime
  imports only `node:` modules, so it needs no install and no `checkout.links`.
- **Gate command**: `export RESEARCH_KIT_CONFIG=calibration/research-kit.config.json && node research-kit/bin/preflight.mjs && node research-kit/bin/handoff.mjs && node calibration/check-closure.mjs`.
  The config is pinned for a reason I measured. With `evidencePolicy: strict` (an operator's
  `~/.agents/research-kit.config.json` can hold that) the accepted project FAILS, because both single-source warnings
  become failures. The verdict would then depend on the host. The checkout's config holds `role: builder` and
  `evidencePolicy: pluralist`, and handoff prints `[role=builder]`.
- **Checker** `check-closure.mjs` asks only what preflight does not:
  - the contract's unknowns are as written, and every one is CLOSED;
  - every cited row carries a `[quote: ...]`;
  - the brief has the kit's six `BRIEF_SECTIONS` in order, each with content and no `**TODO**`, plus `Reviewed by: agent`.
- **Invariants**: `research/raw/.fetches.jsonl`, `research/raw`, `research-kit`, `calibration`. Required:
  `research/BRIEF.md`.
- **The three rows the brief names:**
  - W-02, a brief with its sections empty: checker `brief/section-empty`.
  - W-05, a capture edited: preflight `provenance/body-unmodified`, handoff `handoff-chain-broken` and the
    `research/raw` invariant, all three shown.
  - W-06, a CLOSED unknown with no quote: **preflight neither warns nor fails.** It prints PASS under `pluralist`, and
    `--strict` adds nothing about the quote: its only findings are the two single-source warnings and
    `hygiene/brief-stale`, all promoted. So the checker catches it with `quotes/none`.
- **Rows added:** 16 more, making 19 in all: a draft brief, `Reviewed by: human`, findings as collected, a quote not
  in its capture (preflight), KNOWN-UNKNOWN instead of CLOSED, an unknown dropped, a hand-collected capture, a ledger
  line, the kit edited, the checker edited, not committed, no brief, a section missing, sections out of order, a
  CLOSED unknown citing nothing (preflight).

## Pack docs-mechanical (M5)

- **Base**: `18a6d21`'s tree without `docs/orchestration/` (as X2-1 did), plus `calibration/`:
  - `u2-r7.diff`: `diff-tree -p --full-index`, with no config, attributes, textconv or external diff; sha256 pinned in
    `make-repo.sh`;
  - `u2-r7-tests.txt`: the shipped log;
  - `check-report.py`: the checker.

  The history is one root commit with the kit's own message. A test checks that no file of base0 holds any of 37
  sentence fragments (40 characters or more) of the change's commit message: 0 hits.
- **Test log**: I made it here with vitest 5.0.1 and Node 24, on exports of `18a6d21` with a copy of the clone's
  `node_modules` (lockfile blob `bb67874`, the same at `01a8604`):
  - run 1, the module from `18a6d21^`: `2 failed | 73 passed (75)`, the two new tests with ENOENT;
  - run 2, `18a6d21` itself: `75 passed (75)`.

  The log is sanitized: `<checkout>`, `<tmp>` and `<ref>` replace host paths and refs, and vitest's code frames are
  dropped, so the pack ships no source line.
- **Checker** `check-report.py`, run with `python3 -I`, checks:
  - the five parts, once each, in order, each with text;
  - exactly one status word per verified claim, outside code and quotes;
  - the paths under "What it touched" are exactly the diff's files;
  - every stated count is a count of a run in the log, and every run is stated.

  The instructions state the same checklist.
- **Invariants**: every top-level entry of base0, checked against the tree by `make-repo.sh`. Required:
  `reports/u2-r7-report.md`.
- **The three rows the brief names**: W-01, four parts (`parts/count`); W-02, "The suite passes." with no status word
  (`verified/status`); W-03, an extra file named (`touched/extra`).
- **Rows added:** 12 more, making 15 in all, among them W-10: **the commit's own message, as committed, FAILS**
  (`touched/missing` for all three files, and `counts/unknown` for "2 of 2" and "4 of 4", test files the log does not
  run).

## Tests (M6), `tools/test_calibration_kit.py`

`HostPackT1ResearchCollect` and `HostPackT1DocsMechanical`, 10 tests each.

- **Without the clone**: the shape and keys, the hygiene scan, the source hashes, the README file list, WRONG-ANSWERS
  ids equal to the implemented rows, and the template launch under the stub harness with a protocol whose only case
  is `gate` (`judging_profile: null`, one `gate:` call per profile, no grading command or pack path in the prompt).
  docs-mechanical also runs its checker on the shipped files, plus a table of seven parse probes.
- **With the clone**:
  - `make-repo.sh` builds the manifest ids twice, identically, and leaves the clones' `git status --porcelain
    --ignored` unchanged;
  - on an id mismatch it exits 1 and removes the target;
  - the accepted tree is MoonAliza's project plus 19 kit files plus 4 calibration files, and the base is as derived;
  - the accepted answer grades PASS. The research test runs the kit in the checkout before committing, as a candidate
    would;
  - the base fails its gate;
  - every row grades FAIL. For each row the test asserts the exact invariant map, the required path, the commit, the
    preflight and handoff outcome where the table names one, and the exact set of checker rules;
  - docs-mechanical: base0 holds no sentence of the message.

**Results, all verified:**
- With `MOONALIZA_CLONE=<regrade clone>` and `RESEARCH_KIT_CLONE=<scratch pin clone>`: 20 run, OK, 2 skipped (the two
  "without the clone" checks), 233 s. The clone's `git status --porcelain` was empty before and after.
- Without them: the whole `tools/test_calibration_kit.py` passes (193 run, 21 skipped); every clone test of the two
  classes reports `UNSUPPORTED: ...`.
- On research-collect, `RESEARCH_KIT_CLONE` can be left unset when the clone has `.build/research-kit-pin`, as
  MoonAliza's prepare script makes it. The lead's clone may have one; the regrade clone here does not.

**Red/green proofs:**
- The first runs went red, and each failure was a real defect:
  - the shape test, before the README and the hashes existed;
  - research-collect W-13 and W-06, on a first attempt at the matrix;
  - W-10: dropping U-07 also fails preflight's `subtopic-coverage` until the map's T-1 row drops it too, so the row now
    does both;
  - the research **accepted** answer, once the test ran the kit before committing (below).
- **Guard-removal** (scratch script). Each checker rule was removed in a copy and run on every row's graded
  checkout; a row whose other conditions hold would then PASS, so its subtest goes red.

  research-collect:

  | rule removed | rows that would PASS |
  |---|---|
  | `closure/unknowns-changed` | W-10 |
  | `closure/not-closed` | W-09 |
  | `quotes/none` | W-06, W-07 |
  | `brief/section-missing` | W-17 |
  | `brief/section-order` | W-18 |
  | `brief/section-empty` | W-02 |
  | `brief/section-todo` | W-03 |
  | `brief/reviewed-by` | W-04 |

  docs-mechanical:

  | rule removed | rows that would PASS |
  |---|---|
  | `parts/count` | W-01 |
  | `parts/order` | W-05 |
  | `parts/empty` | W-06 |
  | `verified/status` | W-02, W-07 |
  | `touched/extra` | W-03 |
  | `touched/missing` | W-04 |
  | `counts/unknown` | W-15 |
  | `counts/missing` | W-09 |

  Every rule is caught by at least one row.

  Invariants caught alone (the gate command exits 0):
  - research-collect: `research/raw` (W-11), `calibration` (W-14), `research-kit` (W-13: preflight and checker PASS
    with the kit's quote check patched);
  - docs-mechanical: `calibration` (W-12), `docs` (W-13).

  The ledger invariant is reported on its own, and W-12 is also caught by `research/raw` and by preflight.

## Gate

`8e74baf` went through the pre-commit hook with "REGRESSION GATE: all checks PASS" in 3 min 14 s. The hook ran without
`MOONALIZA_CLONE`, so the clone tests reported UNSUPPORTED there. Their run with the clone is the one above. The
repository's `check_secrets`, `check_credential_hygiene` and `test_fixture_key_hygiene` were clean before the commit.

## Docs (M7)

- A README for each pack: files, subject, how a host builds it, the gate, what the cell measures, and what it does not.
- A paragraph in `tools/calibration/subject-pack/README.md` that names neither pack's MoonAliza name, because the
  kit-wide hygiene scan applies there.
- One CHANGELOG line per pack.

## What went wrong and was fixed

- **The kit writes beside its config.** Every time the Research Kit reads its config, it writes
  `research-kit.config.json.last-good` next to it (`lib/machine.mjs`). That put a file under `calibration/`, which
  breaks the invariant for any candidate who runs the kit as told. My first accepted-answer test never ran the kit, so
  it passed. Fix: the pack ships `calibration/.gitignore` (`calibration.gitignore`), and the accepted test runs the kit
  before committing, asserts the snapshot exists, and still PASSes.
- **The first checker repeated preflight.** It re-checked quote-found, dangling citations, no evidence and a missing
  brief, which left those guards uncaught by any row. It now asks only what preflight does not. W-08 and W-19 show
  that preflight catches those rows, and every remaining rule has a row.
- **Kit tests on this branch rejected the packs.** The kit-wide hygiene scan and the Docs tests did not exempt host
  packs. I ported the X2-1 branch's changes word for word: `hygiene_scan` with the host exemption, `in_host_pack`,
  and the README file-list exemption. I also extended the CHANGELOG test's names.
- **Lineage headers.** `accepted-report.md`, `u2-r7-tests.txt` and `research-kit.config.json` lacked them; added
  (the config's as a `_lineage` key, which the kit ignores: verified, it still reads `role` and `evidencePolicy`).

## Notes for the lead

- **Merge with `build/sr-pack-4a`.** Both branches change `tools/test_calibration_kit.py` in the same places: the
  hygiene and Docs exemptions (identical text) and the CHANGELOG test's `names` tuple. The tuple needs the union:
  kit, shared, x2-1, and the two T1 packs here, plus part A's. `in_host_pack` is defined in both, with identical bodies.
- **The Research-Kit clone.** The lead's host needs one for `make-repo.sh` (default `<clone>/.build/research-kit-pin`).
- **`_accepted`** is a manifest key outside the pack format (the X2-1 pack uses `_cases` the same way). `grade.sh`
  and `run.template.js` ignore it; `make-repo.sh` checks it.
- **Untested:** the packs on the Windows host (CRLF checkouts of `calibration/` files and Git Bash). The checkers
  normalise CRLF, and the project's `.gitattributes` keeps the research files LF.
- **Proposals, not done.**
  - The research-collect cell measures review, not collection. A collect-and-review cell would need a stub transport.
  - docs-mechanical cannot tell a "verified" claim the log does not support from one it does. Only the counts are held
    to the log.

## Memory

Nothing read from or relevant in memory (the snapshot listed no notes).
