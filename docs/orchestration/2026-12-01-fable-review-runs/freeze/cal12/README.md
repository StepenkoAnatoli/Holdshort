# Fable review runs, calibration-12: freeze

Frozen 2026-12-02T00:33:27Z at Holdshort `7ecc68b387c4a921737b7b239db40c5cf5224f7c`, from the owner's reading and go (LAUNCH.md; the recalibration
LAUNCH.md sections 1 to 4). Review only, on the wire pack (`moonaliza-t1-u1-wire`): fable-medium, fable-high, fable-xhigh and fable-max, judged by
cc-opus-high under G-3.

- **Reading:** 2026-12-02T00:28:00Z: the owner's screenshot of the Claude usage page: This week (all models) 0.71, resets Saturday 8:00 PM UTC+2 (2026-12-05T18:00Z); Fable 0.38 (not modelled), the same reset. The page shows no five-hour window; five_hour is recorded as 0 with a nominal reset, as in run 4. The owner's go followed at 00:33Z, in a message of its own; `launch_authorization.owner_message` joins the two (the reading message's two replies about pull requests are omitted, and the record says so). `message_at` is the reading message's time, rounded down to the minute. Recorded with `route.mjs usage` in
  `hosts/claude-code/trace/usage.jsonl` in this commit.
- **Gate 4 and weekly Fable (Item 3.6):** calibration-12 alone (`launches_from_this_reading` 1, upper 3.98 Mtok): seven_day headroom 6 Mtok, five_hour 13 Mtok (`route.mjs usage`, the reading 5 minutes old); admitted at seven_day up to 0.740. The pair from this reading is not admitted (0.71 is above 0.708), so calibration-11 waits for a later reading (admitted up to 0.768). Weekly Fable 0.38 is below 0.65.
- **Price:** the pricing page (platform.claude.com/docs/en/about-claude/pricing), read 2026-12-02 at the freeze, lists Claude Fable 5.2 at $8 / $40 per MTok and Claude Opus 5.5 at $4 / $20: the protocol's `accounting` rates, unchanged.
- **Relayed operator text and `launch_authorization.owner_message`:** the owner's message, verbatim.
- **run.js:** filled from `tools/calibration/run.template.js` at the revision above, kept outside this folder; its sha256 is
  in `protocol.json` `sources`. Replayed under the kit test's stub harness before this commit: the launch step admitted the
  authorization and started the four review cells.
- **Run id:** `wf_1681bcc5-74d`, launched 2026-12-02T00:39:00Z with the Workflow tool (`args.launched_at` that time), 11 minutes
  after the reading. The tool reads a script only from the session's own directories, so it loaded a byte-identical copy of
  the filled run.js from the session scratchpad (sha256 `8c47f956...`, the hash in `sources`).

This folder moves to `docs/evidence/<date>/claude-code-calibration-12/` with the results, the protocol's blob unchanged.
