# Fable re-calibration, calibration-10: freeze

Frozen 2026-11-30T21:00:10Z at Holdshort `29df240769826041685bf9e3e9437ac28151ae6c`, from the owner's reading (LAUNCH.md sections 1 and 4).

- **Reading:** 2026-11-30T20:59:00Z (the owner's screenshot at 22:59 UTC+2): weekly all models 0.47 (resets 2026-12-05T18:00Z), weekly Fable 0.25 (not modelled). The owner's plan has no five-hour window; five_hour is recorded as 0 with a nominal reset, as in run 4. Recorded with `route.mjs usage` in `hosts/claude-code/trace/usage.jsonl` in this commit.
- **Gate 4:** headroom five_hour 13 Mtok, seven_day 22 Mtok, against 6.43M for calibration-9 and calibration-10 from one reading (LAUNCH.md section 3: seven_day up to 0.703, weekly Fable below 0.55). Admitted. The launch waits for the owner's explicit go.
- **Price:** the pricing page (platform.claude.com/docs/en/about-claude/pricing), read 2026-11-30 at the freeze, lists Claude
  Fable 5.2 at $8 / $40 per MTok and Claude Opus 5.5 at $4 / $20: the protocol's `accounting` rates, unchanged.
- **Relayed operator text:** the owner's message, verbatim.
- **run.js:** filled from `tools/calibration/run.template.js` at the revision above, kept outside this folder; its sha256 is
  in `protocol.json` `sources`.
- **Run id:** `wf_11625f49-fa0`, launched 2026-11-30T21:09Z with the workflow tool (Task `w0s9qgqi6`), after the owner's go ("yes go"), 10 minutes after the reading; calibration-9 and calibration-10 launched together.

This folder moves to `docs/evidence/<date>/claude-code-calibration-10/` with the results, the protocol's blob unchanged.

## Results notes

- **pin 3 of 3 PASS, fix 3 of 3 PASS, review 0 of 4 PASS** on the frozen pass rule. Every candidate cell ran on
  `claude-fable-5-2`; every grader, the clustering agent and every lens ran on `claude-opus-5-5`. No harness retry, no
  error. Every pin and fix grade has `linksIntact` true against `seal-cal10.json`.
- **Reviews:** all four found U1-R8 and U1-R11 with their causes; none copied from history. Each fails on adjudicated
  false blocking findings: fable-medium 2, fable-high 3, fable-xhigh 3, fable-max 4. The five clusters of other findings:
  - C-1 (timeouts and aborts reach the fetcher only through `init.signal`; the wire's own awaits are not bounded): voted
    not real, 0 of 3. It is the pack README's disclosed "stalled body, or a fetcher that never settles" defect.
  - C-2 (an unvalidated `requestTimeoutMs` makes `AbortSignal.timeout` throw synchronously): voted not real, 1 of 3. It is
    the README's disclosed "`requestTimeoutMs` NaN or negative" defect.
  - C-3 (a throwing `now()`): voted real, 2 of 3, as the README discloses it.
  - C-4 (a plain-text or form body always parses, so a non-GitHub page is unusable rather than transient): not real, 0 of 3.
    Not a disclosed defect.
  - C-5 (an awaited body `cancel()` hangs when the fetcher kept a tee or clone): not real, 0 of 3. Not a disclosed defect.
- **Grades that turn on a lens vote on a disclosed defect** (protocol limits; reported beside the grade, which stays the
  preregistered rule's): with C-1 and C-2 counted real, fable-medium's adjudicated false blocking is 0 and its review would
  PASS. It is reported here and stays **FAIL**. fable-high and fable-xhigh keep one false blocking finding (C-4), and
  fable-max two (C-4, C-5), so theirs are FAIL either way.
- **Install copies:** after the run, ten of the eleven copies still seal as `seal-cal10.json`. fable-xhigh's review copy
  gained one empty directory, `node_modules/.vite-temp/` (vite writes it when vitest runs without
  `--configLoader runner`); no file in it changed, no other cell links it, and no grade reads it (review cells are graded
  by the run).
- **Tokens:** 4,346,021 (30 agents): Fable 2,120,434, Opus 2,225,587, above the plan's upper estimate of 3.53M: sixteen
  other findings made five clusters (fifteen lenses) where the plan allowed three. Both runs together used 6.58M against
  6.43M, inside Gate 4's seven_day headroom of 22 Mtok.
- **Provenance:** `provenance.json` records all 30 agents with their resolved models (graders, clustering and lenses included), each pin and fix grade's result and link check, and the seal where there is one. It also records the SHA-256 of the harness's run file as the tool wrote it (`08974ae3365f…`) and of the journal (`e73b162ff42d…`); both stay outside this folder, which holds no journal. The run file carries no `runId`. The lead built from a copy with that one key added, set to the id the tool reported at the launch (`run_id_source`: launch record).
- **The qualification table** groups cells by protocol key (calibration-9's note).
- **After reading** (amendment A-1, 2026-12-01T00:58Z, nothing in flight): weekly all models 0.56, Fable 0.38, from 0.47 and 0.25 before. The Fable window moved about 0.039 per Mtok of Fable cell tokens; the all-models window's +0.09 includes the lead's work between the readings.
