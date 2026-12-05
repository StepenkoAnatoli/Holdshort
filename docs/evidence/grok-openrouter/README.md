# Evidence: Grok via OpenRouter on Holdshort (PR #186)

Sanitized evidence for branch `feat/grok-openrouter-real-dispatch`. Times are Asia/Jerusalem (UTC+2).

**Not in this folder, on purpose:** the API key, gh token, Authorization headers and OpenRouter key labels; hidden tests, reference solutions, poison overlays, the original task files, and raw prompts/logs that embed them. Those stay in the private folder and are cited here only by sha256 (see `private-manifest-summary.json` and `hosts/grok/calibration-tasks/MANIFEST.json`).

## Commits

| commit | what |
|---|---|
| `c6b8ba4` | Sandboxed grader (bubblewrap, HMAC/nonce per-test record, rlimits, whole-tree kill, fails closed) + `tools/test_grading_sandbox.py` |
| `b4e101c` | Private hidden material + sha256 manifest, unified validator (`--repeat 3`), adversarial overlays, spec-gap fixes, pinned `PROTOCOL-66.json` |
| this folder's commit | Evidence only (no code change) |

## Paid runs (both before the sandbox and privatization fixes)

| | run 1 (`openrouter-run`) | run 2 (`openrouter-run-2`) |
|---|---|---|
| settled calls | 15 | 55 |
| billed on key | $0.13590855 | $0.26029505 |
| ledger total | $0.135909 | $0.621437 |
| calibration x-ai/grok-4.20 (as recorded then) | legacy qualified=true: coding 6/6 | smoke-qualified: coding 6/6, extra 20/20 |
| calibration x-ai/grok-4.7 (as recorded then) | legacy qualified=true: coding 6/6 | smoke-qualified: coding 6/6, extra 20/20 |
| calibration protocol.json sha256 | `721fadc28da6739122f3112ab66c9ae709a3b5e712bd7bf113b82b01d5c3ce78` | `6e942ab9c29dbace192fdb731fb0267d3ae61602be44b89353a2d6195c069816` |
| calibration results.json sha256 | `748fc90066d13c761edf70dfe06723a0a0d9ab31c38752775180f75415a91a7e` | `e6e57b3eba72e272ea2ddc6bcc96c832b6ec7033adf5610165e41bb67350ecf5` |
| real task (txn-report) | x-ai/grok-4.20, both acceptance checks rc 0 | x-ai/grok-4.20, both acceptance checks rc 0 |

Those calibration labels came from the old, unsandboxed grader with hidden tests in git. They are **not** smoke-qualified under PROTOCOL-66, and the replies were not saved, so they cannot be re-graded (see `regrade/`). No model has been qualified under the new protocol; no paid run was made for these fixes.

## Index

| path | contents |
|---|---|
| `private-manifest-summary.json` | Private folder path, artifact counts, MANIFEST.json and PROTOCOL-66.json sha256 |
| `regrade/README.md` | Re-grade summary of saved outputs with the new sandbox grader |
| `regrade/regrade.json` | Re-grade raw results |
| `reviews/calibration-set-review.txt` | External (GPT) calibration-set review of 3990656; 4 quoted lines of an old reference solution redacted (sha256 noted inline) |
| `reviews/pr186-security-review.txt` | External (GPT) adversarial security review of #186, verbatim |
| `run-1/acceptance-checks-txn.txt` | Acceptance check output |
| `run-1/calibration-protocol.json` | Calibration protocol as run (prompts only) |
| `run-1/calibration-results.json` | Calibration results as recorded then |
| `run-1/calibration.log` | Calibration run log |
| `run-1/decision-txn-report.json` | Dispatch decision block for the real task |
| `run-1/dispatch-txn.txt` | Real-task dispatch output |
| `run-1/hashes.txt` | sha256 of protocol, results, decision and response content |
| `run-1/key-usage.md` | Key usage before/after (numbers only) |
| `run-1/model-written-report.txt` | Report written by the model in the real task |
| `run-1/refusal-replay.txt` | Refusal: replay of a spent transaction |
| `run-1/refusal-route-risky-wipe.txt` | Refusal: risky wipe task |
| `run-1/route-csv-summary.txt` | Routing decision, CSV summary task |
| `run-1/route-txn-report.txt` | Routing decision, real task |
| `run-1/spend-table.md` | Per-call spend table |
| `run-2/acceptance-checks-txn.txt` | Acceptance check output |
| `run-2/calibration-protocol.json` | Calibration protocol as run (prompts only) |
| `run-2/calibration-results.json` | Calibration results as recorded then |
| `run-2/calibration.log` | Calibration run log |
| `run-2/decision-txn-report.json` | Dispatch decision block for the real task |
| `run-2/dispatch-txn.txt` | Real-task dispatch output |
| `run-2/guard-fake-missing.txt` | Guard check: fake/missing model |
| `run-2/hashes.txt` | sha256 of protocol, results, decision and response content |
| `run-2/key-usage.md` | Key usage before/after (numbers only) |
| `run-2/model-written-report.txt` | Report written by the model in the real task |
| `run-2/refusal-blocked.txt` | Refusal: blocked dispatch |
| `run-2/refusal-replay.txt` | Refusal: replay of a spent transaction |
| `run-2/refusal-route-risky-wipe.txt` | Refusal: risky wipe task |
| `run-2/refusal-send-child.txt` | Refusal: send-child guard |
| `run-2/route-csv-summary.txt` | Routing decision, CSV summary task |
| `run-2/route-txn-report.txt` | Routing decision, real task |
| `run-2/spend-table.md` | Per-call spend table |
| `validation/ci-simulation-no-private-no-sandbox-test_calibration_tasks.txt` | CI simulation without the private dir or sandbox (skips + fail-closed tests) |
| `validation/ci-simulation-no-sandbox-test_grading_sandbox.txt` | CI simulation of the sandbox tests with the sandbox disabled |
| `validation/green-1-attack-outcome-classes.txt` | Outcome class of each attack (pass / model-failure / security-failure / invalid-run) |
| `validation/green-1-test_grading_sandbox.txt` | GREEN: same tests against the new grader |
| `validation/green-2-3-6-test_calibration_tasks.txt` | GREEN: tools/test_calibration_tasks.py (33 tests) |
| `validation/red-1-old-grader-attack-tests.txt` | RED: new sandbox attack tests against the old grader (16 failures) |
| `validation/red-2-3-6-old-store-validator-runner.txt` | RED: new store / validator / protocol tests against 3990656 |
| `validation/red-green-4-5-overlays-and-spec-gaps.txt` | Overlay outcomes under old vs new hidden tests; old vs new references; original6 assertion counts (names only) |
| `validation/run_regression-final.txt` | Full pre-commit regression gate output for b4e101c (all PASS) |
| `validation/validate_calibration_tasks-repeat3.txt` | Full validator run over the 66 tasks with the private dir, repeat 3 |

## Sandbox limits (stated, not fixed)

- Candidate and harness share one interpreter inside the sandbox; the audit hook, identity checks and canaries raise the bar, but same-interpreter introspection is a residual risk.
- Legitimate use of logging/traceback/inspect frame APIs or threads by a candidate is graded security-failure.
- Without bubblewrap (e.g. CI) every grade is invalid-run; the sandbox tests skip and only the fail-closed tests run.
- The 66 tasks are public-smoke: prompts are public and frontier models hit the ceiling; a held-out pool is still needed. The gpt20 adversarial set has no overlays.
