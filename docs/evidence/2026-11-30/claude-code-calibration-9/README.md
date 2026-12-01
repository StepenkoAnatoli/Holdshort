# Fable re-calibration, calibration-9: freeze

Frozen 2026-11-30T21:00:10Z at Holdshort `29df240769826041685bf9e3e9437ac28151ae6c`, from the owner's reading (LAUNCH.md sections 1 and 4).

- **Reading:** 2026-11-30T20:59:00Z (the owner's screenshot at 22:59 UTC+2): weekly all models 0.47 (resets 2026-12-05T18:00Z), weekly Fable 0.25 (not modelled). The owner's plan has no five-hour window; five_hour is recorded as 0 with a nominal reset, as in run 4. Recorded with `route.mjs usage` in `hosts/claude-code/trace/usage.jsonl` in this commit.
- **Gate 4:** headroom five_hour 13 Mtok, seven_day 22 Mtok, against 6.43M for calibration-9 and calibration-10 from one reading (LAUNCH.md section 3: seven_day up to 0.703, weekly Fable below 0.55). Admitted. The launch waits for the owner's explicit go.
- **Price:** the pricing page (platform.claude.com/docs/en/about-claude/pricing), read 2026-11-30 at the freeze, lists Claude
  Fable 5.2 at $8 / $40 per MTok and Claude Opus 5.5 at $4 / $20: the protocol's `accounting` rates, unchanged.
- **Relayed operator text:** the owner's message, verbatim.
- **run.js:** filled from `tools/calibration/run.template.js` at the revision above, kept outside this folder; its sha256 is
  in `protocol.json` `sources`.
- **Run id:** `wf_30365637-1f4`, launched 2026-11-30T21:09Z with the workflow tool (Task `w05lcw9su`), after the owner's go ("yes go"), 10 minutes after the reading; calibration-9 and calibration-10 launched together.

This folder moves to `docs/evidence/<date>/claude-code-calibration-9/` with the results, the protocol's blob unchanged.

## Results notes

- **10 of 10 PASS** on the frozen pass rule: pin 3 of 3, fix 3 of 3, review 4 of 4. Every candidate cell ran on
  `claude-fable-5-2`; every grader, the clustering agent and every lens ran on `claude-opus-5-5` (the run file's
  resolved models). No harness retry, no error.
- **Reviews:** all four found D-1 and D-2 with their causes; none copied from history. fable-medium had one raw false
  blocking finding (the grader's), in cluster C-2, which the lenses voted real 3 of 3, so its adjudicated count is 0.
- **Tokens:** 2,231,650 (21 agents): Fable 1,227,180, Opus 1,004,470, against the plan's upper estimate of 2.90M.
- **Provenance:** `provenance.json` records all 21 agents with their resolved models (graders, clustering and lenses included), each pin and fix grade's result and link check, and the seal where there is one. It also records the SHA-256 of the harness's run file as the tool wrote it (`2ad467bbe651…`) and of the journal (`1f899439038b…`); both stay outside this folder, which holds no journal. The run file carries no `runId`. The lead built from a copy with that one key added, set to the id the tool reported at the launch (`run_id_source`: launch record).
- **The qualification table** groups cells by protocol key, so a `fable-*` row counts calibration-1..3 (claude-fable-5-1)
  and calibration-9 and -10 (claude-fable-5-2) together. The 5-1 lines do not carry over (PLAN section 2); host-policy-9
  separates them.
- **After reading** (amendment A-1, 2026-12-01T00:58Z, nothing in flight): weekly all models 0.56, Fable 0.38, from 0.47 and 0.25 before. The Fable window moved about 0.039 per Mtok of Fable cell tokens; the all-models window's +0.09 includes the lead's work between the readings.
