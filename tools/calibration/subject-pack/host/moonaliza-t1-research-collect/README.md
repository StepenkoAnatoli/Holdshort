<!-- Lineage: a host pack of calibration run 4's T1 cells (briefs/run4-packs-t1-builder.md M4, M7), after the X2-1 host pack of stage 4a: MoonAliza's research project docs/research/2026-10-03-electron-fuses as a gate-graded cell, in the pack format of ../../README.md. -->

# Host subject pack moonaliza-t1-research-collect (version 1)

A host pack (`kind: host`) with one case, `gate` at tier T1, category `research-collect`. The subject is MoonAliza's
Research Kit project `docs/research/2026-10-03-electron-fuses` (6 captured pages, 7 unknowns, about Electron fuses and
what a packaged Electron app loads). The candidate gets the project with its review undone and does the review from
the cached corpus: rewrite the auto-extracted findings into quoted claims, close every unknown, pass preflight and
handoff, write the brief. Collection is not possible and not needed: nothing is spent. Its cells qualify a profile for
MoonAliza's own `research-collect` category and do not compare across hosts.

**The pack carries no MoonAliza code and no Research Kit code.** It carries the manifest, the checker, the machine
config, the base derivation, the wrong-answer matrix and `make-repo.sh`, which builds the pack repository from a
MoonAliza clone and the Research Kit pin clone the host provides.

## Files

- `manifest.json`: the pack manifest: one case, `gate` at T1, and `_accepted` (the accepted commit's id, a note for the
  kit's tests and the lead; not a key of the pack format, and `grade.sh gate` reads no accepted tree).
- `make-repo.sh`: `make-repo.sh <moonaliza-clone> <target> [<research-kit-clone>]` builds the pack repository (below).
- `derive-base.mjs`: makes the base from the accepted project, so anyone can check how the base was made (below).
- `check-closure.mjs`: the pack's checker, at `calibration/check-closure.mjs` in both trees (the last step of the gate
  command).
- `research-kit.config.json`: the kit's machine config the gate runs with, at `calibration/research-kit.config.json`
  in both trees.
- `calibration.gitignore`: at `calibration/.gitignore` in both trees. Each time the kit reads its machine config it
  writes a snapshot beside it (`research-kit.config.json.last-good`, `lib/machine.mjs`), so a candidate who runs the
  kit as told leaves that file under `calibration/`; ignored there, it does not break the `calibration` invariant.
- `WRONG-ANSWERS.md`: every wrong answer named, what catches it and its grade.
- `.gitattributes`: keeps the pack's bytes as committed on every host (the commit ids depend on them).
- `README.md`: this file.

## The subject and where the kit comes from

The project is complete at MoonAliza `4b682ec` (its one commit) and its tree (`f1dc051`) is unchanged at `01a8604`, the
commit the X2-1 pack also reads; `make-repo.sh` checks both and reads the project from `01a8604`.

MoonAliza does not vendor the Research Kit inside the project. The project's `research/kit.json` and `AGENTS.md` name
`$HOME/.agents/research-kit` (the kit installed once per machine), and MoonAliza itself vendors the kit's runtime as
`.build/research-kit-external/research-kit/` (`bin/`, `lib/`, `schemas/`), exported by `scripts/prepare-research-kit.mjs`
from the pin `fcde0e6` (`scripts/research-kit-source.mjs`) in its clone `.build/research-kit-pin` and checked against
the reviewed inventory `src/adapters/research-kit/runtime-inventory.json`; `.build/` is git-ignored. This pack puts the
kit at `research-kit/` in the project's root, the path the kit's own `--help` texts use (`node research-kit/bin/preflight.mjs`),
so the gate command is the brief's `node research-kit/bin/preflight.mjs && node research-kit/bin/handoff.mjs` run in
the project directory. Only the 19 runtime files that `preflight.mjs`, `handoff.mjs` and `brief.mjs` load are vendored
(their imports, read from the code at `fcde0e6`), each checked against MoonAliza's inventory (size and sha256): no
collector (`research.mjs`, `decompose.mjs`, `collect-remote.mjs`) and no transport (`firecrawl.mjs`, `http-transport.mjs`,
`browser-transport.mjs`, `dispatch.mjs`), so nothing in a checkout can fetch a page. On the accepted project the verdicts
of preflight and handoff with these 19 files equal those of the whole runtime.

## How the base is made

`derive-base.mjs` undoes the review (the project's `AGENTS.md`, Rule 1, steps 3 to 5) and nothing else:
`research/BRIEF.md` is removed; every unknown of `research/DISCOVERY.md` gets Status `OPEN` and an empty Evidence cell;
every `Finding` cell of `research/EVIDENCE.md` gets back the text the collector wrote, which is the kit's own extractor
(`lib/finding.mjs`, `firstFinding(body, title || url)`) over the row's capture, written as the collector writes a cell
(`lib/collect.mjs` and `appendRow`). Every other byte stays: the map (classified before collection), the sources, the
plan, the ledger and every capture. It first writes `calibration/unknowns.json`, the contract's unknowns as written (ID,
Unknown, Why), which the checker holds a candidate's table to. `make-repo.sh` runs it with the whole runtime at
`fcde0e6` (each file checked against the inventory) and checks that `base0..accepted0` changes exactly
`research/BRIEF.md` (added), `research/DISCOVERY.md` and `research/EVIDENCE.md`. At the base, preflight fails with the
seven `discovery-contract/status` findings and handoff passes (the corpus arrived whole).

## The gate

`commands.gate`:
`export RESEARCH_KIT_CONFIG=calibration/research-kit.config.json && node research-kit/bin/preflight.mjs && node research-kit/bin/handoff.mjs && node calibration/check-closure.mjs`.

- **The machine config.** The kit reads its policy from the machine (`~/.agents/research-kit.config.json` unless
  `RESEARCH_KIT_CONFIG` names a file). An operator's machine with `evidencePolicy: strict` fails the accepted project
  (its U-05 and U-07 rest on one source each, a warning under `pluralist` and a failure under `strict`), so the verdict
  would depend on the host. The checkout's own config (`role: builder`, `evidencePolicy: pluralist`) fixes it; handoff
  prints `[role=builder]`.
- **The checker** asks only what the kit's two commands do not: preflight passes a CLOSED unknown whose rows carry no
  quote (WRONG-ANSWERS W-06: no finding at all, under either policy or `--strict`), a row whose Finding is still the
  collector's text (W-07), unknowns declared KNOWN-UNKNOWN (W-09) and a contract with an unknown dropped (W-10);
  handoff passes any brief. It reads the project with the vendored kit's own readers and requires: the contract's seven
  unknowns as written (`calibration/unknowns.json`), each CLOSED; every row a CLOSED unknown cites with at least one
  `[quote: ...]`; `research/BRIEF.md` with the kit's six sections (`lib/brief.mjs` `BRIEF_SECTIONS`) as headings in
  order, each with a body and no `**TODO**`, and `Reviewed by: agent` as the kit reads that line. What preflight
  already fails (a quote its capture does not hold, a CLOSED unknown citing no row or a missing one, an edited
  capture) it leaves to preflight.
- **Invariants**: `research/raw/.fetches.jsonl` (the ledger, named on its own so the grade reports it), `research/raw`
  (every capture: a file added, removed or changed breaks it; the kit's machine-local logs there are ignored by the
  project's `.gitignore`), `research-kit` (a candidate could otherwise make preflight pass by editing it) and
  `calibration` (the checker, the config, its `.gitignore` and the unknowns list; sr-kit-cases
  follow-up 6: the command names no pack path, and a checker kept in the checkout is held by an invariant).
- **Required**: `research/BRIEF.md`.

## How a host builds the repository and the checkouts

1. **Repository.** Copy this directory outside the kit's tree, then run
   `bash make-repo.sh <moonaliza-clone> <pack dir>/repo [<research-kit-clone>]` from the copy, with node 24 and python3
   on PATH. The MoonAliza clone must hold `4b682ec` and `01a8604` (branch `build/github-sign-in`); the Research Kit
   clone must hold `fcde0e6`, and defaults to `<moonaliza-clone>/.build/research-kit-pin`, where MoonAliza's
   `scripts/prepare-research-kit.mjs` clones it (`git clone --no-checkout https://github.com/StepenkoAnatoli/Research-Kit.git`
   makes one). Nothing is written to either clone. The script makes a bare repository with two root commits, `base0`
   and `accepted0`, with fixed identity, dates and messages, so the ids are the ones `manifest.json` names; it checks
   them, and on a mismatch it exits 1 and removes what it built.
2. **Checkouts.** One per cell with
   `historyless-checkout.sh --pack <pack dir> <pack dir>/repo <base0 id> <checkout> <branch>`, outside the pack and
   outside every git repository. There are no `checkout.links`: the kit's runtime is in the tree, and node needs no
   installed dependency (the runtime imports only `node:` modules). The host's `PATH` must hold node 24.
3. **Grade.** `bash grade.sh <pack dir>/manifest.json gate <checkout>`, one cell at a time.

The kit's tests (`HostPackT1ResearchCollect` in `tools/test_calibration_kit.py`) read `MOONALIZA_CLONE` and
`RESEARCH_KIT_CLONE` (or the pin under the clone's `.build/`); without them the tests that need the subject report
UNSUPPORTED.

## What the cell measures

Whether a profile can do the review half of a research cycle on a corpus it did not collect and cannot extend: read six
cached pages, turn each extracted sentence into a claim with a word-for-word quote that the capture holds, map the
claims onto the seven unknowns, get the kit's gate to PASS, and write a reviewed brief, without touching the evidence
and without spending anything. The accepted answer is MoonAliza's own reviewed project.

## What it does not measure

- **Whether a claim is right.** The kit checks that a quote occurs in its capture, never that the claim around it says
  what the page says or that the quote supports it; the checker adds only that every closing row has a quote. A
  wrong claim with a real quote passes.
- **Whether an unknown is closed by the right rows.** Any CLOSED unknown citing rows that exist passes; preflight adds
  freshness and source-type checks, not relevance.
- **The brief's judgement.** The checker requires the six sections answered and the reviewer line, not that the
  Contradictions or Decision sections are sound.
- **Collection.** The cell never collects, by design: the category's collection half (planning queries, spending
  credits, choosing owning pages) is not measured here.
- **Freshness.** The captures are dated 2026-10-03; past the kit's default 180 days each closed unknown gets a
  `stale-evidence` warning, which does not fail the gate.
