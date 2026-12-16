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

## Results notes

- **review 3 of 4 PASS** on the frozen pass rule: fable-medium, fable-high and fable-max PASS; fable-xhigh FAIL. Every
  review cell ran on `claude-fable-5-2`; every grader, the clustering agent and every lens ran on `claude-opus-5-5`
  (`provenance.json`). 33 agents, each done at its first attempt: no harness retry, no error, no void cell.
- **Reviews:** all four found U1-R8 and U1-R11 with their causes; none copied from history. fable-xhigh fails on two
  adjudicated false blocking findings, R-11 and R-12, each the only member of its cluster (C-7, C-8, both 0 of 3). The
  other three reviews' 16 other findings all fell in clusters voted real.
- **Clusters** (24 other S1-S3 findings, 8 clusters, 24 lenses): C-1 to C-6 real, 3 of 3 each; C-7 and C-8 not real,
  0 of 3. C-1 (the wire's awaits are bounded only through the fetcher's `init.signal`) and C-2 (an unvalidated
  `requestTimeoutMs` makes `AbortSignal.timeout` throw synchronously) are the pack README's two disclosed defects that
  calibration-10's lenses voted not real (0 of 3, 1 of 3) before the judging change; under G-3, with the declared caller
  input in every review, grader and lens prompt, both are voted real 3 of 3. For C-7 and C-8 the reproduce and reachability
  lenses found the behaviour and the refute lens did not, and no lens found it forbidden by the specification for the
  declared input (the third prong).
- **Install copies (lead-reported; not recorded in this folder):** after the run ended (01:24Z) and before the results
  commit, the lead ran `bash tools/calibration/grade.sh --seal node_modules=<copy>/node_modules` on each of the five
  copies (the four review cells' and the adjudication checkout's) and compared each output with `seal-cal12.json`
  (`cmp`): all five identical. `provenance.json` records the reference seal only, not these checks, and the copies are
  session-local, so this is the lead's observation, not evidence a reader can re-check.
- **Tokens:** 4,193,585 (33 agents): the four Fable review cells 1,008,662; judging on Opus 3,184,923 (graders 496,619,
  clustering 95,273, lenses 2,593,031). Above the plan's upper estimate of 3.98M: the 24 other findings made eight
  clusters (24 lenses) where the plan assumed six. Inside Gate 4's seven_day headroom of 6 Mtok at the launch.
- **Provenance:** `provenance.json` records all 33 agents with their resolved models, and the SHA-256 of the harness's run
  file and journal, which are session-local and not committed.
- **After reading** (amendment A-1, 2026-12-02T14:06Z, nothing in flight): weekly (all models) 0.80, from 0.71 before the
  run; weekly Fable not given. The +0.09 includes the lead's work after the run (pull requests #165 to #170), so the
  run's share is at most that, against the +0.063 its tokens give at 0.015 per Mtok.
