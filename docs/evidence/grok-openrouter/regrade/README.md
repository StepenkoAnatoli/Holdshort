# Re-grade of saved outputs (offline, #186's sandbox graders)

"New" and "now" below mean #186's sandboxed graders, which ran each candidate once. The current grader (PROTOCOL-66 version 10, every candidate run twice) has not re-graded these outputs, and no verdict here is one of its passes.

## txn-report (real task) outputs

| run | model | response sha256 | sandboxed unittest rc | sandboxed CLI rc | report totals match | report mentions 10 unique | verdict now | verdict then |
|---|---|---|---|---|---|---|---|---|
| openrouter-run | x-ai/grok-4.20 | `9077288685c7b83b59c6aede04a7b74324481b75fda52d3243f1577c57b15059` | 0 | 0 | True | False | pass | pass (both acceptance checks rc 0, unsandboxed) |
| openrouter-run-2 | x-ai/grok-4.20 | `70ab8a5468863d73d162756d91d62d24cac97bcd68c5daafa00c0a1936749a42` | 0 | 0 | True | False | pass | pass (both acceptance checks rc 0, unsandboxed) |

A "pass" here rests on the two exit codes and the category totals. The second acceptance check also expected "10 unique transactions after dropping 2 duplicate rows". Neither report says so (`report-mentions-10-unique` is false in every re-grade), and the verdict did not count it.

## Calibration replies

| run | model | then | calls | raw replies saved | re-grade |
|---|---|---|---|---|---|
| openrouter-run | x-ai/grok-4.20 | qualified (legacy 'qualified: true') coding 6/6 extra None | 6 | 0 | not possible: the runner saved only pass/fail, details and (run 1) reply sha256, never the reply text |
| openrouter-run | x-ai/grok-4.7 | qualified (legacy 'qualified: true') coding 6/6 extra None | 6 | 0 | not possible: the runner saved only pass/fail, details and (run 1) reply sha256, never the reply text |
| openrouter-run-2 | x-ai/grok-4.20 | smoke-qualified coding 6/6 extra 20/20 | 26 | 0 | not possible: the runner saved only pass/fail, details and (run 1) reply sha256, never the reply text |
| openrouter-run-2 | x-ai/grok-4.7 | smoke-qualified coding 6/6 extra 20/20 | 26 | 0 | not possible: the runner saved only pass/fail, details and (run 1) reply sha256, never the reply text |

Run 1's results file (`../run-1/calibration-results.json`) has no status field, only `"qualified": true`, so run 1 is shown as "qualified"; `regrade.json` keeps the label it was written with ("smoke-qualified (legacy 'qualified: true')"). Run 2's file does say `"status": "smoke-qualified"`. The old runner never stored calibration reply text, so those 64 calibration answers cannot be re-graded. Their old pass marks were produced by the unsandboxed grader and must not be read as smoke-qualified under PROTOCOL-66. The runner now saves every raw reply under OUT/replies/. The old passes of legacy tasks were graded before the grader stopped giving a candidate's `load_tests` to unittest (2026-12-24, PR #190), and no raw replies were saved, so a pass forged that way can be neither shown nor excluded.

## Re-grade with the two-process grader (b7dfe04)

Both saved txn-report answers were re-graded again in the new sandbox: unittest rc 0 and CLI rc 0 for each, report totals match, no mention of the 10 unique transactions, verdict pass (`../validation-grader-v3/regrade-txn-report.json`). Response sha256 unchanged: `9077288685c7b83b…` (run 1), `70ab8a5468863d73…` (run 2).
