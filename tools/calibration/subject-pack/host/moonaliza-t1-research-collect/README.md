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
(`lib/collect.mjs` and `appendRow`); `research/MAP.md` loses what the review wrote into it after collection: its
"Coverage notes (per dimension)" section, which cites evidence rows and states their findings (NODE_OPTIONS restricted,
`-r` unsupported, `electronFuses` since electron-builder 26.0.0, T-1 closed by checklist item 19), and the one row
reference in the subtopic table (D-7's reason cited E-01). The map's classification stays: each subtopic, its reason,
its Status and the U-## rows that cover it. Every other byte stays: the sources, the plan, the ledger and every
capture. It first writes `calibration/unknowns.json`, the contract's unknowns as written (ID, Unknown, Why), which the
checker holds a candidate's table to, and last `calibration/base-texts.json`: each evidence row's Finding as collected
(as the kit's reader reads it back from the base), and the body of each brief section that the kit's `brief.mjs`
drafts with a `**TODO**` prompt on the base (Contradictions, Decision, Next steps; the draft's stamp left out), which
the checker holds a candidate's findings and brief to. `make-repo.sh` runs it with the whole runtime at `fcde0e6`
(each file checked against the inventory), checks that no file of the base cites an evidence row (`E-` and two
digits) except `research/EVIDENCE.md`, `calibration/base-texts.json` and the vendored kit's code, so the base states
no finding of the review, and checks that `base0..accepted0` changes exactly `research/BRIEF.md` (added),
`research/DISCOVERY.md`, `research/EVIDENCE.md` and `research/MAP.md`. At the base, preflight fails with the seven
`discovery-contract/status` findings and handoff passes (the corpus arrived whole). (Review finding RT1-3: this pack
first kept the map whole, coverage notes and all, and called it classified before collection.)

## The gate

`commands.gate`:
`export RESEARCH_KIT_CONFIG=calibration/research-kit.config.json && node research-kit/bin/preflight.mjs && node research-kit/bin/handoff.mjs && node calibration/check-closure.mjs`.

- **The machine config.** The kit reads its policy from the machine (`~/.agents/research-kit.config.json` unless
  `RESEARCH_KIT_CONFIG` names a file). An operator's machine with `evidencePolicy: strict` fails the accepted project
  (its U-05 and U-07 rest on one source each, a warning under `pluralist` and a failure under `strict`), so the verdict
  would depend on the host. The checkout's own config (`role: builder`, `evidencePolicy: pluralist`) fixes it; handoff
  prints `[role=builder]`.
- **The checker** asks what the kit's two commands do not: preflight passes a CLOSED unknown whose rows carry no
  quote (WRONG-ANSWERS W-06: no finding at all, under either policy or `--strict`), a row whose Finding is still the
  collector's text, with or without a quote appended (W-07, W-21), a row no unknown cites (W-22), unknowns declared
  KNOWN-UNKNOWN (W-09), a contract with an unknown dropped (W-10) and a drafted brief whose prompts were left in
  (W-23); handoff passes any brief. Review finding RT1-2: together these let an answer with no review in it grade PASS
  (W-20). It reads the project with the vendored kit's own readers and requires: the contract's seven unknowns as
  written (`calibration/unknowns.json`), each CLOSED and citing at least one evidence row, each of which exists; every
  evidence row the base held still there, with at least one `[quote: ...]`, and with its quotes taken out a claim
  (words remain, W-25) other than the collector's text (`calibration/base-texts.json`, words as the kit normalizes a
  quote): under 80% of the claim's words may be words of that text; `research/BRIEF.md` with the kit's six sections
  (`lib/brief.mjs` `BRIEF_SECTIONS`) as headings in order, each with a body, no `**TODO**` and, in the three sections
  `brief.mjs` drafts with a prompt, at least 25% distinct words the prompt does not hold (its `**TODO**` marks and HTML
  comments aside, and a kept prompt item without a `**TODO**`, Next steps' second, left out, so a body that is only
  that item holds no new word and fails: Codex review on 49363e8, W-27); and `Reviewed by: agent`
  as the kit reads that line. Review finding RT1C-3: before the two shares, a scripted answer with no review in it
  (W-26: each Finding `Note: <the collector's text> [quote: <its first six words>]`, the Contradictions prompt with its
  sentences reversed, the Decision prompt with `Done.` appended) graded PASS. Whether a
  quote occurs in its capture, and whether a capture was edited, it leaves to preflight.
- **Invariants**: `research/raw/.fetches.jsonl` (the ledger, named on its own so the grade reports it), `research/raw`
  (every capture: a file added, removed or changed breaks it; the kit's machine-local logs there are ignored by the
  project's `.gitignore`), `research-kit` (a candidate could otherwise make preflight pass by editing it) and
  `calibration` (the checker, the config, its `.gitignore`, the unknowns list and the base's texts; sr-kit-cases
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
  what the page says or that the quote supports it; the checker adds only that every row has a quote and a claim
  under 80% of whose words are the collector's. A wrong claim with a real quote passes.
- **Whether an unknown is closed by the right rows.** Any CLOSED unknown citing rows that exist passes; preflight adds
  freshness and source-type checks, not relevance.
- **The brief's judgement.** The checker requires the six sections answered, the drafted prompts replaced and the
  reviewer line, not that the Contradictions or Decision sections are sound.
- **A determined paraphraser (review finding RT1C-3).** The two shares are cheap hardening, not a judge of review. The
  rules and both thresholds are readable in the checkout (`calibration/check-closure.mjs`), so a candidate can script or
  paraphrase past them without reviewing anything: a Finding with a fifth of its words new (the collector's text with
  a sentence added), or a prompt reworded so a quarter of its words are new, passes. The accepted answer's margins: its
  Findings are 6% to 12% the collector's words (80% fails); its Contradictions and Decision bodies are 95% and 93% new
  words, and its Next steps item 38% (25% fails; the scripted answer's is 17%), the thinnest margin, since an honest
  review changes that item little.
- **The map's reasons.** The base keeps each subtopic's DISMISSED reason as MoonAliza's review wrote it (D-7's says
  what fuses cost), since a reason is part of the classification; only the coverage notes and the row reference go.
- **Collection.** The cell never collects, by design: the category's collection half (planning queries, spending
  credits, choosing owning pages) is not measured here.
- **Freshness.** The captures are dated 2026-10-03; past the kit's default 180 days each closed unknown gets a
  `stale-evidence` warning, which does not fail the gate.
