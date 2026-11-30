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
