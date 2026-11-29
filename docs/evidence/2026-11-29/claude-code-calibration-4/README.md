# Calibration run 4, stage 4a re-run (D-1): freeze

Frozen 2026-11-29T21:33:06Z at Holdshort `6ee779e29248945a6f0cfd08da16b1f6d91d826e`, from the owner's reading of 2026-11-29T21:32:00Z (weekly 0.36, Fable 0.19, no five-hour window). Gate 4: 4a's upper estimate 9.6M against seven_day headroom 29.3 Mtok. Admitted. Launched alone (R4-2). The protocol is `launch/protocol-4a.json` unchanged; each of the 12 cells links its own install copy (`installs-4a2/<k>`, each sealing equal to `seal-4a2.json`, node_modules `42f933d4…`). The first 4a run is `../4a/` (invalid, D-1).

- **Run id:** `wf_6ce5465a-ba1`, launched 2026-11-29T21:36:40Z with the workflow tool (Task `wdqjlv59j`).

## Results notes

- **12 of 12 PASS** on the frozen pass rule. Each cell linked its own install copy, and every grade has `linksIntact`
  true (`seal-4a2.json`).
- **haiku-low:** the agent's structured return failed the harness's schema check five times (`StructuredOutput retry
  cap (5) exceeded`: greenProof, codeChange and mistakes missing). Its usage state is `error` and its self-report is
  null. `observations.json` reads `harness-retries` 0, because the run file records no attempt count for that
  failure: read it as five harness retries, never as model retries (retry limit 0, no relaunch). The cell's committed
  fix (`832dcfb`) is graded mechanically like every other cell, and passes.
- This run replaces 4a's first run (`wf_b034499b-fee`, `../../../orchestration/2026-10-19-calibration-run-4/freeze/4a/`,
  invalid for qualification, D-1).
