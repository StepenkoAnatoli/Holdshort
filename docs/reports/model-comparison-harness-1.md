# Model comparison harness, report 1

Branch `build/model-comparison` from `main` 1f832be. Harness commit `136daf7`.
No provider was contacted: every test and the dry run use mock transports, and
every authorization record ships `unqualified`. The owner's steps are in
[the model comparison runbook](../MODEL_COMPARISON_RUNBOOK.md).

## What was built

- A frozen task set of 19 new cases (U01-U16 policy, T01-T03 code traces;
  none of the published pilot's texts or ids) and a separate sealed answer key,
  both pinned by LF-normalized sha256 in the manifest.
- A trial manifest with 8 profiles (3 GPT, 3 Claude, Gemini and local
  unresolved), 5 repeats, 2 order conditions, a seeded schedule of 80 cells, run
  limits and pinned price sheets, with a freeze/check tool.
- A runner (dry run by default; `--live` plus key plus qualified,
  digest-bound record per provider), four transports reusing `dispatch_adapter`,
  `gemini_adapter` and the DeepSeek usage parser, per-call `usage_attribution`
  records, private raw storage outside any git work tree, and a report generator.
- `tools/test_model_comparison.py` (77 tests, a guard-removal proof for each of
  14 guards) and `comparison_manifest.py check` in the regression gate.

## Issue acceptance

| Issue | Met offline | Remains live-only |
| --- | --- | --- |
| #57 | key frozen and sealed; identical packet per order condition (digest test); separate dimensions; every cell recorded, no retries or feedback; report with variation, intervals, no winner; CI synthetic only | the 5-repeat GPT runs themselves; OpenAI price rows (template ships unpriced) |
| #58 | pins policy sources, packet, key, profile, adapter scope; equivalent single-message prompts, harness differences disclosed; positive delegate, escalation and speculative cases, reservation arithmetic, code traces; counters and elapsed-time definitions; failed responses kept privately with scores exported | confirming deployed model ids (recorded as `observed_model` at run time); qualifying `live_billing_qualification.json`; no reasoning control exists in the approved Claude scope (disclosed) |
| #59 | mapping and mock tests (existing 38); unknown price, destination or model blocks; same packet and oracle as the other arms; null usage, no double-counted subsets; egress gated by a qualified record and off in CI; bindings documented | resolving the Gemini model id and prices; qualifying both Gemini records |
| #60 | artifact, quantization, runtime, context, tool/output and hardware fields required before a local profile can resolve; identical text, frozen answers, explicit order and repeats; full scoring; errors and truncations recorded; elapsed time defined; local dollars stay unknown | choosing and pinning the model and recording its values; warmup and runtime cache state are the operator's to record (not captured automatically) |
| #61 | record bound to run, cell, requested and observed model, packet digest, settings; `utc+monotonic` clock over the `transport` boundary; counters null when not exposed; subset and malformed-counter refusal; interrupted runs; raw logs private, metadata export only; dollars dated by price revision | first real records; `tools/live_dispatcher.py` (the pilot dispatcher) still does not emit them |

## Verification

- Verified: the 77 new tests pass; the full gate passed in the pre-commit hook
  for `136daf7`; `check_secrets` is clean.
- Verified: the new suite is red on the base tree. Several base-tree errors come
  from the tests' network trap naming the new Gemini helper rather than from the
  missing behavior alone.
- Verified: a dry run of the shipped manifest records 80 of 80 cells (60
  mock-completed, 20 recorded refusals for the unresolved profiles).
- Untested: every live transport against a real provider. The OpenAI Responses
  and local response shapes are modeled from their documented formats.

## Changes to existing modules

- `tools/dispatch_adapter.py`: `dispatch_fn.complete()` returns the checked
  response document. `_http_transport` now wraps `_http_complete`. The request
  payload, its key-set check and the cache-usage refusal are unchanged; no
  `system` or `cache_control` field was added (CLAUDE.md).
- `tools/gemini_adapter.py`: `live_transport()`, which refuses unless its record
  is qualified. `build_dispatch_fn` still requires an explicit transport.

## Fixed during the build

- `perfect_answers()` shared the key's dicts, so a test mutated the key. It now
  deep-copies.
- The code-trace ids collided with the stress pilot's C01-C03. They are now
  T01-T03.
- The run-id check accepted non-ASCII letters. It now uses an ASCII regex.
- `preflight` did not show the adapter-record refusals. It now reports them.
