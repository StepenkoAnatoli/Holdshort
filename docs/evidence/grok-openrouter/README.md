# Evidence: Grok via OpenRouter on Holdshort (PR #186)

Sanitized evidence for branch `feat/grok-openrouter-real-dispatch`. Times are Asia/Jerusalem (UTC+2).

**Not in this folder, on purpose:** the API key, gh token, Authorization headers and OpenRouter key labels; hidden tests, reference solutions, poison overlays, the original task files, and raw prompts/logs that embed them. Those stay in the private folder and are cited here only by sha256 (see `private-manifest-summary.json` and `hosts/grok/calibration-tasks/MANIFEST.json`).

## After the split of PR #186 (read this first)

**No result in this folder comes from the current grader or protocol.** Protocol version 12 runs every candidate twice and has the outcome `needs-review`; everything here is older:

| evidence | graded by |
|---|---|
| `run-1/`, `run-2/` | the unsandboxed grader from before PROTOCOL-66 existed |
| `validation/`, `regrade/regrade.json` | #186's first sandboxed grader (`regrade.json` names no commit; it was committed at `b21dd89`, before `b7dfe04`), each candidate run once |
| `validation-grader-v3/` to `-v8/` | #186's two-process graders (`b7dfe04` to `1e485e8`), each candidate run once |

So a "pass" here is not a pass of version 12, and nothing here says how these tasks, references or models would be graded today. Nothing was re-run for this note.

PR #186 was split into three stacked PRs: dispatch and spend ledger (#187), the sandboxed grader and calibration (#188), and this evidence pack. The code and these files arrived in the split as file snapshots of #186's head `b68667e`, not as #186's commits. So the commit hashes in the tables below name commits on #186's branch (`feat/grok-openrouter-real-dispatch`), and they do not appear in `main`'s history. The early ones on that branch (`44576c0` to `c6b8ba4`) committed the hidden tests and reference solutions in plain text, and this repository is public. That is why the 66 tasks are labelled public-smoke.

The split then changed the graded path several times, so `PROTOCOL-66.json` was **version 10** when #188 was merged, and is now **version 13**. Its sha256 is the `PROTOCOL_66_SHA256` in `hosts/grok/calibrate66.py`. No run has used version 7, 8, 9, 10, 11, 12 or 13. The version numbers are the split's own: #186 also numbered a "v7" (`930ea065…`, below), which is a different file.
- **Version 7** (`c1c990fa…`, supersedes #186's version 6 `54dd362e…`). Four findings in #188's review, each with a red-first test:
  - **Legacy tasks** (the 20 gpt20 tasks): a candidate could define `sorted`, `len` or `ValueError` and replace the builtins the hidden test calls, so a wrong answer graded pass. Builtin names are no longer copied into the test's namespace.
  - **Hash flooding:** a forged reply whose set members all share one hash value stalled the runner into `invalid-run`. It is now a `security-failure`.
  - **Counter:** a returned `Counter` decoded with its pairs counted instead of its counts.
  - **`run_checks.py`:** acceptance checks ran model-written code unsandboxed, with only the environment scrubbed. **Both paid runs' acceptance checks (`run-1/`, `run-2/` `acceptance-checks-txn.txt`) ran that way, on the operator machine.** Checks now run only inside the bubblewrap sandbox, or not at all.
- **Version 8:** break-test fixes across the stack, re-pinned in place before any run:
  - a redirect is never followed, so the key stays on openrouter.ai;
  - `http.client.HTTPException` settles at the worst case;
  - BT4: real mode keeps one spend ledger and one replay ledger per OS user, so the $4.50 stop-at cannot be split across ledger files.
- **Version 9** (F3): a trusted runner stalled by candidate data no longer turns a failing answer into `invalid-run`: an authenticated candidate-interaction record decides. The exact text is in `outcome-classes`.
- **Version 10:** every candidate also runs in plain Python, and a pass needs both runs. A candidate that passes only the plain run is `needs-review`: never a pass, and never a qualification. A run says whether it is `complete`, and `openrouter_run_policy.py` refuses one that does not say so. That includes both `calibration-results.json` files here, which were written before the field existed.
- **Version 11:** follow-ups of #188 in the grader. A date crosses between the test and the candidate with its zone, the zone's name and `fold`, and a Python installed where the candidate can write is refused with that reason.
- **Version 12:** a test, or a candidate, that mocks the clock, `os.read` or another function that the grader uses changes only what it sees itself, and a request that is cut off in its middle ends the split run without a pass.
- **Version 13:** the grader is version 12's. The private folder was lost and restored with new hidden tests for 14 tasks and new overlays (`hosts/grok/calibration-tasks/PROVENANCE.md`). The raw files in this folder are unchanged. They record what the old private files gave, and the hashes they name are those of the old manifests, not of today's.
- **#186's review 8** (`4ed0e81`, `1e485e8`, `df21638` on #186's branch; rows below) was ported into #188, with its code changes under the split's version 9, not #186's "v7".
- The membership fix (the operand of `in` never reaches candidate code) is #186's own review 7, carried into #188 unchanged.

Not in this folder: a run of the split's grader by the validator over the 66 private tasks (`python3 tools/validate_calibration_tasks.py --private-dir <private folder> --repeat 3`). `validation-grader-v7/` ran on #186's grader at `a6cea41`, and `validation-grader-v8/` on #186's grader at `1e485e8`. Neither ran on #188's grader. Before any paid run, the validator must show every reference passing (both runs; `needs-review` is refused) and every overlay failing under the current protocol version. For version 13 it did on 2026-12-28, in the container where the folder was restored; no log is kept here.

## Commits

| commit | what |
|---|---|
| `c6b8ba4` | Sandboxed grader (bubblewrap, rlimits, whole-tree kill, fails closed) + `tools/test_grading_sandbox.py`. Wording fix: it produced **one** HMAC/nonce-authenticated final record holding a dict of per-test outcomes, not a separately authenticated record per test (the commit message says "per-test record") |
| `b4e101c` | Private hidden material + sha256 manifest, unified validator (`--repeat 3`), adversarial overlays, spec-gap fixes, pinned `PROTOCOL-66.json` |
| `b21dd89` | Evidence only (no code change) |
| `b7dfe04` | Review 3 F-01/F-02/F-03/F-05/F-06/F-07: two-process grader (candidate only in a seccomp-filtered executor without network or `/proc`; a trusted runner owns the tests, assertions and verdict), PROTOCOL-66 v2 pinning the grader files, headroom-probe errors are invalid-run |
| `bd8ce11` | Review 3 F-04: strict AST policy in the validator |
| `b2c1ab4` | Review 3 F-08: review labels, review 3, grader-v3 validation (evidence only) |
| `f5f79f5`, `f524917` | Review 4 F-01: candidate equality / hashing run in the executor; an expected value is compared with the candidate's builtin data value, never its `__eq__` (a universal AlwaysEqual candidate passed 8/66 after the first fix, 0/66 after the second) |
| `d6c6c1d` | Review 4 F-02: the candidate cannot change the trusted runner's environment (`candidate_environ()` mirror; one private hidden test changed) |
| `2d2e425` | Review 4 F-03: every candidate protocol violation, and a runner crash, ends in an authenticated final record |
| `d0f4fc2` | Review 4 F-04: validator rejects reflective access hidden in strings, attrgetter/methodcaller, format fields |
| `df95ab0` | Review 4 F-05: repeated references and cycles inside a returned value keep their identity |
| `f469dbc` | Review 4 F-07: seccomp BPF interpreter test, live kill tests, wider start-up probe |
| `7baddf3` | Review 4 F-06: complete paid-run execution path pinned; real runs only through `calibrate66.py` |
| `6976dc0` | Follow-up: the forbidden-system-call reason survived only ~2 runs in 3 (race with the process-tree kill) |
| `fe8a7f6` | Review 4 evidence (review 4, grader-v4 validation, hashes; no code change) |
| `559c77e` | Review 5 N-03: spend-ledger settlements / reservations must be exact non-negative integers (settle() and _verify()); PROTOCOL-66 v4 |
| `46e2e5f` | Review 5 N-01 / N-02: recursive structural comparison of candidate values with expected values (no candidate `__eq__` / `__ne__` / `__hash__` at any depth); tuple / frozenset identity, a cycle through a tuple is a deterministic error |
| `a20e68b` | Review 5 evidence (review 5, grader-v5 validation, hashes; no code change) |
| `8831ca1` | Review 6 G-01 / G-02: candidate-vs-expected comparison in the trusted runner on a plain-data snapshot; expected operands never sent to the executor; PROTOCOL-66 v5 |
| `945c00a` | Review 6 G-03 / G-04: headroom probe first; `openrouter_run_policy.py` on the pinned execution path |
| `321ed56` | Review 6 evidence (review 6, grader-v6 validation, hashes; no code change) |
| `f61e691` | Review 7 P1: runner-owned membership operands never sent to candidate `__contains__`; snapshots documented as untrusted; PROTOCOL-66 v6; public starting `LRUCache` gained `__iter__` |
| `a6cea41` | Review 7 P2: run-policy requires exact execution-path hash dict equality, the exact file set, and no missing entry; `budget_usd` must be finite and > 0 before any request |
| `b68667e` | Review 7 evidence (review 7, grader-v7 validation, hashes; no code change) |
| `4ed0e81` | Review 8 P2-01: membership on str / bytes / bytearray subclass snapshots is builtin containment in the runner; candidate `__contains__` is never called and the operand is never sent |
| `1e485e8` | Review 8: run-policy hashes the actual execution-path files (and the bytes it executes) and re-verifies right before writing; paid runs refuse without a usable provider key limit unless `--allow-no-provider-limit`; spend-guard tests A-E; PROTOCOL-66 v7 |
| `df21638` | Review 8 evidence (review 8, grader-v8 validation, hashes; no code change); ported into the split's evidence pack (#189) |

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

What this folder cannot prove, because its raw files were never committed: the key-usage numbers (`key-before.json` and `key-after.json` are not here), the per-call times in the spend tables (`calibration-results.json` records none, apart from the finish times), the response-content sha256 values (`response-content.txt` is not here), the decision sha256 values (binding hashes over a brief and policy that are not here), and which commit a grader or AlwaysEqual-probe run used where its file records none. Run 1's billed $0.13590855 is exactly the sum of the costs OpenRouter reported for its 15 calls.

In the regression gate, `tools/check_grok_evidence.py` compares with the committed raw files: the paid-run table above, the index's file names, numbers and test results, the spend, key-usage and re-grade tables, and the calibration, dispatch, acceptance, validator and test logs, by whole lines. One sha256 over all raw files shows that none has changed since; it does not show that they were right. The rest of the text is not checked; the output lists what is left out.

## Index

| path | contents |
|---|---|
| `private-manifest-summary.json` | Private folder path, artifact counts, MANIFEST.json and PROTOCOL-66.json sha256, as recorded at #186: protocol v7 and the execution-path hashes of that time (the PROTOCOL-66.json in this repository is a later version, with other hashes) |
| `regrade/README.md` | Re-grade summary of saved outputs with the new sandbox grader |
| `regrade/regrade.json` | Re-grade raw results |
| `reviews/b68667e-sandbox-review.txt` | External (GPT) review 8 of b68667e (two parts concatenated); checked line by line against the private folder, nothing redacted; findings addressed in 4ed0e81 and 1e485e8 |
| `reviews/321ed56-sandbox-review.txt` | External (GPT) review 7 of 321ed56; checked line by line against the private folder, nothing redacted; the membership finding addressed in f61e691, the run-policy pins and finite budget in a6cea41 |
| `reviews/a20e68b-sandbox-review.txt` | External (GPT) review 6 of a20e68b; checked against the private folder, nothing redacted; findings G-01..G-04 addressed in 8831ca1 and 945c00a |
| `reviews/fe8a7f6-sandbox-review.txt` | External (GPT) review 5 of fe8a7f6 (two parts; line-number prefixes and a 'continue?' marker removed); checked line by line against the private folder, nothing redacted; findings N-01..N-03 addressed in 559c77e and 46e2e5f |
| `reviews/b2c1ab4-sandbox-review.txt` | External (GPT) review 4 of b2c1ab4 (grader, IPC, environment, validator, pinning); checked line by line against the private folder, nothing redacted; findings F-01..F-07 addressed in f5f79f5..6976dc0 |
| `reviews/b21dd89-sandbox-review.txt` | External (GPT) review 3 of b21dd89 (grader, confidentiality, protocol, evidence); checked against the private folder, nothing to redact; findings F-01..F-08 addressed in b7dfe04, bd8ce11 and this commit |
| `reviews/calibration-set-review.txt` | SUPERSEDED. External (GPT) calibration-set review of 3990656; 4 quoted lines of an old reference solution redacted (sha256 noted inline) |
| `reviews/pr186-security-review.txt` | SUPERSEDED. External (GPT) adversarial security review of #186 at 8e3d7ed (inferred from git history; fixed in 70723b4), verbatim below a label |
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
| `run-2/guard-fake-missing.txt` | Guard check: a policy whose `"FAKE": false` flag is missing or a string: `route.py` still decides, real dispatch refuses |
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
| `validation/green-1-test_grading_sandbox.txt` | GREEN: the 20 tests of `red-1-old-grader-attack-tests.txt` and one more (S06, test constants through the subclass registry) against the new grader |
| `validation/green-2-3-6-test_calibration_tasks.txt` | GREEN: tools/test_calibration_tasks.py (33 tests) |
| `validation/red-1-old-grader-attack-tests.txt` | RED: 20 new sandbox attack tests against the old grader (16 failures) |
| `validation/red-2-3-6-old-store-validator-runner.txt` | RED: new store / validator / protocol tests against 3990656 |
| `validation/red-green-4-5-overlays-and-spec-gaps.txt` | Overlay outcomes under old vs new hidden tests; old vs new references; original6 assertion counts (names only) |
| `validation/run_regression-final.txt` | Full pre-commit regression gate output for b4e101c (all PASS) |
| `validation/validate_calibration_tasks-repeat3.txt` | Full validator run over the 66 tasks with the private dir, repeat 3 (b4e101c grader) |
| `validation-grader-v3/red-F01-F02-F03-F05-test_grading_sandbox-on-b21dd89.txt` | RED: review-3 attack tests (S13-S19) against the b21dd89 grader: 4 failures (json.dumps forgery, selective assertion helper, /proc/self/mem, legitimate features flagged) |
| `validation-grader-v3/red-F04-F06-F07-test_calibration_tasks-on-b21dd89.txt` | RED: T7 strict AST, T8 headroom probe, T9 grader pin against b21dd89 |
| `validation-grader-v3/green-test_grading_sandbox-first-run.txt` | GREEN: sandbox tests against the two-process grader (before S20 was added; S20 runs in the gate) |
| `validation-grader-v3/green-test_calibration_tasks.txt` | GREEN: tools/test_calibration_tasks.py (38 tests) |
| `validation-grader-v3/validate_calibration_tasks-repeat3.txt` | Validator over the 66 tasks with the private dir, repeat 3, new grader and strict AST policy |
| `validation-grader-v3/refs-and-overlays-summary.json` | 66 references pass x3; 38 overlays all fail (outcome per overlay) |
| `validation-grader-v3/regrade-txn-report.json` | Re-grade of the two saved txn-report answers in the new sandbox |
| `validation-grader-v3/run_regression-before-commit-1.txt` | Full regression gate on the working tree before b7dfe04 (all PASS) |
| `validation-grader-v4/red-*.txt` | 6 RED logs, on b2c1ab4 (F-01/02/05/07 S21-S26, F-03 S23, F-04 T10, F-06 T11), on f5f79f5 (F-01 follow-up) and on 7baddf3 (sigsys race) |
| `validation-grader-v4/always-equal-probe-*.json` | A universal AlwaysEqual candidate over all 66 tasks: 0/66 on b2c1ab4, 8/66 on f5f79f5, 0/66 on 6976dc0 |
| `validation-grader-v4/validate_calibration_tasks-repeat3.txt`, `refs-and-overlays-summary.json` | 66 references pass x3; 38 overlays all fail (6976dc0) |
| `validation-grader-v4/green-test_grading_sandbox.txt`, `green-test_calibration_tasks.txt` | 46 and 44 tests OK |
| `validation-grader-v4/regrade-txn-report.json` | The two saved txn-report answers re-graded: both pass |
| `validation-grader-v5/red-N01-N02-S27-S28-on-fe8a7f6.txt`, `red-N03-on-fe8a7f6.txt` | RED on fe8a7f6: nested-equality attacks (S27), tuple identity (S28) and negative settlements |
| `validation-grader-v5/always-equal-probe-*.json` | Universal AlwaysEqual candidate and a nested variant (container subclasses holding AlwaysEqual elements, keys, values) over all 66 tasks: 0/66 each on 46e2e5f (the nested variant also scored 0/66 on fe8a7f6, so those tasks never exposed the defect; S27 is the red proof) |
| `validation-grader-v5/validate_calibration_tasks-repeat3.txt`, `refs-and-overlays-summary.json` | 66 references pass x3; 38 overlays all fail (46e2e5f) |
| `validation-grader-v5/green-N01-N02-test_grading_sandbox-before-gate.txt` | GREEN: test_grading_sandbox, 52 tests, on the working tree before the gate |
| `validation-grader-v5/green-test_*.txt` | test_grading_sandbox 52, test_calibration_tasks 44, test_grok_openrouter 20: all OK, 0 skipped (the live seccomp / process tests ran) |
| `validation-grader-v5/regrade-txn-report.json` | The two saved txn-report answers re-graded: both pass |
| `validation-grader-v6/red-G01-G02-S27-S29-on-a20e68b.txt`, `red-G03-G04-T11-T12-on-8831ca1.txt` | RED: comparator replacement, metaclass / frame inspection, expected operands on the channel (a20e68b); probe order and run-policy pin (8831ca1) |
| `validation-grader-v6/always-equal-probe-*.json` | Flat and nested AlwaysEqual candidates over all 66 tasks: 0/66 each (945c00a) |
| `validation-grader-v6/validate_calibration_tasks-repeat3.txt`, `refs-and-overlays-summary.json`, `green-test_*.txt`, `regrade-txn-report.json` | 66 references pass x3, 38 overlays fail; 57 + 47 + 20 tests OK, 0 skipped; txn-report answers pass (945c00a) |
| `validation-grader-v7/red-S30-S31-T13-on-321ed56.txt`, `red-T13-on-321ed56.txt` | RED on 321ed56: GPT's `__contains__` reproducer and the membership channel-marker test (S30); run-policy exact pins and non-finite budget (T13). S31 (untrusted snapshots) already held on 321ed56 |
| `validation-grader-v7/always-equal-probe-*.json` | Flat and nested AlwaysEqual candidates over all 66 tasks: 0/66 each (a6cea41) |
| `validation-grader-v7/validate_calibration_tasks-repeat3.txt`, `refs-and-overlays-summary.json`, `green-test_*.txt`, `regrade-txn-report.json` | 66 references pass x3, 38 overlays fail; 62 + 50 + 20 tests OK, 0 skipped; txn-report answers pass (a6cea41) |
| `validation-grader-v8/red-S32-on-b68667e.txt`, `red-T14-SpendGuard-on-b68667e.txt` | RED on b68667e: str / bytes / bytearray subclass membership (S32, 2 failures); run-policy actual-file hashing, TOCTOU and provider-limit check (T14). SpendGuard A, B, D, E already held on b68667e (tests only); C is new code |
| `validation-grader-v8/always-equal-probe-*.json` | Flat and nested AlwaysEqual candidates over all 66 tasks: 0/66 each (1e485e8) |
| `validation-grader-v8/validate_calibration_tasks-repeat3.txt`, `refs-and-overlays-summary.json`, `green-test_*.txt`, `regrade-txn-report.json` | 66 references pass x3, 38 overlays fail; 64 + 54 + 24 tests OK, 0 skipped; txn-report answers pass (1e485e8) |

## #186's grader (b7dfe04 to 1e485e8) and its limits

This section describes the grader that produced `validation-grader-v3/` to `-v8/`, not the current one. #188 has changed it since: every candidate runs twice, containers are shared by identity and more. The current grader and its limits are in `hosts/grok/README.md` (`sandbox_grade.py`).

Two processes in separate bubblewrap sandboxes. The **executor** is the only process that runs candidate code: no network, no `/proc`, read-only system, a seccomp filter (installed before the candidate is imported) that kills it on network sockets, fork/exec, non-thread clone, ptrace, process_vm_*, mount/namespace calls, bpf and io_uring, plus rlimits. It holds no hidden test, expected value, key or verdict. The **trusted runner** gets the hidden tests on stdin, never imports candidate code (candidate modules are proxies) and evaluates every assertion on observations returned over a size-limited, schema-checked tagged-JSON channel. The grade is one HMAC-authenticated final record from the runner (a dict of per-test outcomes); the HMAC is defence in depth, since the trust comes from the record being written by a process that runs no candidate code. From 6976dc0 the whole paid-run path (`openrouter_calibrate.py`, `openrouter.py`, `sandbox_grade.py`, `calibration_store.py`) is pinned in PROTOCOL-66 (`execution-path-sha256`, including `openrouter_run_policy.py`; v7 was #186's version; the split's later versions are listed at the top); a real run starts only through `hosts/grok/calibrate66.py`, which holds the protocol sha256 and executes the bytes it verified. The launcher is the trust root and cannot pin itself.

Remaining limits (stated, not fixed):
- Test **inputs** (call arguments, item keys, values set with mock.patch on candidate objects, files a test writes to `/work` or `/tmp`) enter the executor by design; expected values used only in assertions do not.
- From 8831ca1 the comparison runs in the trusted runner on a plain-data snapshot sent by the executor; no expected operand is sent to the executor, including as the operand of `in` (f61e691): membership is decided in the runner from a snapshot or by enumerating the object (`__iter__`, then `keys()`); a non-enumerable custom container is a deterministic `model-failure`, never a pass. Snapshots are untrusted executor output (a forged or malformed node is unequal, or a protocol violation if it cannot be decoded). A candidate value compared with an expected value is compared structurally and recursively by the trusted comparison (builtin containers and scalars read through the builtin slots; no candidate `__eq__` / `__ne__` / `__hash__` at any depth; an unknown object equals nothing in runner data); candidate-vs-candidate uses the candidate's own `__eq__`. A candidate object's `__hash__` runs once, when it is handed to the runner. `OrderedDict` order is respected; other mapping / set types compare as dict / set. Containers the candidate returns are snapshots (identity of lists / dicts / sets / bytearrays / tuples / frozensets, and cycles through mutable containers, inside one returned value are kept; identity across separate calls is not; a cycle through a tuple or frozenset cannot be rebuilt and is an error in the candidate call).
- The runner never inherits the candidate's environment; the candidate's own is visible to hidden tests as `holdshort_grade.candidate_environ()`.
- Network or process creation kills the executor; the remaining tests then error (`model-failure`, detail "forbidden system call"), not `security-failure`.
- File-system side effects are observed by the runner (inotify on `/work` and `/tmp` plus listdir); other paths are read-only or private to the executor's mount namespace.
- `calibrate66.py` is the trust root. The headroom probe runs first (945c00a). The run-policy writer requires exact equality of the execution-path hash dicts (a6cea41). A paid run requires a finite `budget_usd > 0` before any request (a6cea41). From 1e485e8 the run-policy writer hashes the actual execution-path files itself (and, for `openrouter_run_policy.py` and `openrouter.py`, the bytes it executes) and re-verifies them immediately before writing. The validator's AST policy is a lint, not a security boundary.
- Provider-side limit is an operator action: the operator must set a credit limit on the OpenRouter key. From 1e485e8 a paid run refuses unless the key endpoint reports a finite positive `limit` and `limit_remaining` (or `--allow-no-provider-limit` is given); this checks what the endpoint reports, it does not set a limit, and no limit is claimed to be set on any account.
- The local spend ledger (hash-chained, with a `.head` file) protects against accidents and concurrent processes, not against the same OS user: deleting both the ledger and its head starts a fresh ledger (SpendGuard D documents this).
- Without bubblewrap or seccomp every grade is invalid-run; the sandbox tests skip and only the fail-closed tests run. That was so on all of CI then; #188 has since added the `grader-sandbox` job, where a missing sandbox fails.
- The 66 tasks are public-smoke: prompts are public and frontier models hit the ceiling; a held-out pool is still needed. The gpt20 adversarial set has no overlays.
