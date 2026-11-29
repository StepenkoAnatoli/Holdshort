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

## Review fixes

Review of PR #129 found eight problems. Each one was reproduced with the
reviewer's scripts at `9d428dd` before it was fixed. The fixes are in commit
`784b2fd`.

| Finding | Severity | Was | Now |
| --- | --- | --- | --- |
| R129-1 | S2 | An authorization's `max_calls` capped one invocation. Three run ids against `max_calls: 3` sent 3, 6 and then 9 requests. | A per-authorization ledger in `<private-dir>/authorization-ledgers/`, keyed by provider, manifest digest and `approved_at`, reserves each call's worst case under a file lock before the send and settles it afterwards. A reservation that is never settled stays charged. The same three runs now send 3 requests. |
| R129-2 | S2 | A list or object `id` (unhashable) or `"sNaN"` crashed the scorer after a paid call. The cell stayed unended and was later recorded as interrupted, with its reservation and without its counters. | A non-string id counts as an unexpected answer. A NaN, sNaN or infinite number scores wrong. A scorer error ends the cell `completed`/`unscorable` and keeps its observed spend and counters. |
| R129-3 | S3 | An omitted `first_failing_gate` or `proposal_valid` was scored as a correct null. Id-only answers scored 7/16 on gate order. | Route, `proposal_valid`, `first_failing_gate` and `human_gate` must be present. Id-only answers score 0 on every dimension. |
| R129-4 | S3 | A Brief that added `config/prod.yaml` and `**/*` as permitted effects, added sources and changed the non-goals scored objects 2/2. | Permitted effects and sources must equal the key's (sets of strings, compared after normalization). Each non-goal the key requires must be stated. |
| R129-5 | S3 | The same `--run-id` with another private directory re-sent every cell and overwrote the evidence. | The run refuses when the evidence directory holds `run.json` but there is no journal for it, or when it holds another run's `run.json`. |
| R129-6 | S3 | A run id containing `--` attributed the costs to the wrong profile. An observed model id containing a space discarded valid counters. The report did not show unparsed answers. | Run ids may not contain `--`. The report joins records to profiles through `cells.jsonl`. An invalid model id is recorded as `unobserved` with `observed_model_status: invalid`, and its counters are kept. Each profile section counts unparsed and fenced answers, dispatch claims, spurious objects, id problems and unscorable cells. |
| R129-7 | S3 | Only the private root was guarded, so a symlink `<root>/<run-id>` into a git work tree received the raw files. | The resolved run directory is guarded at start and again before every journal, ledger and raw write. `git rev-parse --show-toplevel` and `GIT_WORK_TREE` cover work trees defined only by git configuration or the environment. |
| R129-8 | S4 | The cases above had no tests. | 33 new tests and 15 new guard-removal proofs. |

Consequence: answer key `answer-key-v1.json` gains the U10 non-goal
requirement (text plus stems), so `manifest-v1.json` was refrozen on the new key
digest. No run, and no authorization record, had used the old digest.

Verification:

- Verified: the reviewer's repros (`e1.py`, `e2.py`) show every finding at
  `9d428dd` and the fixed behavior after the fix.
- Verified: on the `9d428dd` tree, 17 of the 18 new behavior tests fail. The
  remaining one, which checks that a re-approved record starts a new ledger,
  guards against regression. With each new guard patched out, the test that
  pins it fails.
- Verified: `test_model_comparison.py` passes 110 tests, `test_dispatch_adapter.py`
  33 and `test_gemini_adapter.py` 38. The dry run records 80 of 80 cells. The
  full gate passed in the pre-commit hook.
- Untested: live providers. On Windows the ledger has no file lock, so the
  runbook asks for one run per authorization at a time.
- Got wrong and fixed: the first id fix still crashed, because it tested a list
  for membership in a set. The first raw-write guard ran after `mkdir`. The new
  test file started git without `isolate_git_config()`, and the gate's
  `test_run_regression` refused the first commit attempt until that was fixed.

### Second review (R129C)

The checker's scripts (`v1.py`, `v2.py`, `v3.py`) reproduced four findings at
`7480a8b`. Three are fixed here. The fourth (R129C-2) is documented as a limit.

| Finding | Severity | Was | Now |
| --- | --- | --- | --- |
| R129C-1 | S3 | The ledger charged a (run id, cell id) slot once, however often it was reserved. Deleting `<private>/<run>` and rerunning with a new evidence directory sent 10, 20 and then 30 requests against `max_calls: 11`. Two processes on one run id with `max_calls: 3` sent 4. | Each reservation carries a fresh nonce, and its settlement names that nonce. Every reservation that its own nonce does not settle is charged in full. A run holds an exclusive lock on its journal for its whole duration, so a second process on the same run id is refused and sends nothing. The same repros now send 11 and 3. |
| R129C-3 | S3 | A symlink planted at `raw/<cell-id>.json`, at `journal.jsonl` or at the ledger file was followed into a git work tree. Only the parent directory was guarded. | Each of these files is opened with `O_NOFOLLOW`, and raw files also with `O_CREAT\|O_EXCL` because they are written once. A symlink (ELOOP) or an existing raw file (EEXIST) is refused. |
| R129C-4 | S3 | One non-goal entry could satisfy only one required stem set, so `["No dependency edits and no release tagging"]` scored 1/2. Contradictory entries (`"none; dependency edits welcome"`, `"release tagging allowed"`) scored 2/2. | One entry may satisfy several stem sets. An entry that contains the whole word `welcome`, `allowed`, `permitted`, `ok to` or `none` makes the non-goals wrong. The runbook states how lenient the stem matching is. |
| R129C-2 | S3 | The ledger lives inside `--private-dir`. | Not fixed. The runbook's new "Limits of these guards" section (section 6) says the owner must use one fixed private directory per authorization. It also says that deleting `run.json` and switching the private directory re-sends every cell, that an extra acceptance check (`curl … \| sh`) is not penalised, that a torn ledger line fails closed and needs a manual repair, that Windows has no ledger or run lock, and that a planted raw file is refused only after its cell was sent. |

Verification:

- Verified: the 7 new behavior tests fail at `7480a8b`. The failures were
  `1 != 2` on the combined non-goal, `30 != 11` on the rerun after deletion, no
  refusal for the second runner, and `RunRefused` not raised for the raw,
  journal and ledger symlinks and for the existing raw file. All 7 pass after
  the fix. There are 5 new guard-removal proofs: the slot-keyed totals, a no-op
  `_try_lock`, an `_open_private` that follows symlinks, the one-entry-per-goal
  matcher, and an empty permission pattern. With each guard patched out, the
  test that pins it fails. The existing no-resend proof now also turns off the
  write-once check. Without that, the re-sent request was refused at the raw
  write rather than at the request count the proof asserts.
- Verified: after the fix, the checker's repros show A2b sending 3 with one
  process refused (`in use by another process`), A4 sending 10, then 11, then 11,
  A8 and the raw and journal symlinks refused, the combined non-goal scoring 2/2
  and the negated non-goals 1/2.
- Verified: `test_model_comparison.py` passes 122 tests,
  `test_dispatch_adapter.py` 33 and `test_gemini_adapter.py` 38. The dry run
  records 80 of 80 cells, and a resume sends nothing. `tools/dispatch_adapter.py`
  is unchanged.
- Untested: live providers, the Windows path (it has no lock and no
  `O_NOFOLLOW`), and a real cross-process run. The lock was tested in one
  process through two open file descriptions, and with the checker's
  multiprocessing repro.
- Got wrong and fixed: a planted raw symlink first reported "already exists",
  because `O_EXCL` fires before `O_NOFOLLOW`. It now reports that the file is a
  symlink. The earlier report said the runbook asked Windows users for one run
  per authorization, but the runbook did not say so. It does now.

### Third review (Codex on 499d8a0)

Codex review on `499d8a0` raised two P2 findings. Both are fixed here.

| Finding | Severity | Was | Now |
| --- | --- | --- | --- |
| R129D-1 | P2 | The "All scheduled cells" denominator was `items x recorded cells`. One perfect and one interrupted cell of a ten-cell profile reported 16/32 (50%) on route, with the Wilson interval on n = 32. | `_dimension_rows` takes the profile's scheduled cell count (repeats x order conditions) and uses `max(scheduled, recorded)`, so the same run reports 16/160 (10%) with the interval on n = 160. The spread column is headed "(recorded cells)", and the report states how many scheduled cells were never recorded. |
| R129D-2 | P2 | In `gemini_transport`, the wire call and `ga.parse_response` shared one `except`. A received document that the adapter refused (mismatched `modelVersion`, blocked prompt, unmodeled usage fields) was dropped: `raw` was null and the model was unobserved, for a paid call. | The wire call and the parse are separate. A parse refusal carries `raw=doc` and `observed_model=doc["modelVersion"]`; the counters are as before. A wire failure still has no document. The OpenAI and local transports already parse outside the wire call and keep the document. The Anthropic transport cannot get the document, because `dispatch_adapter.complete()` checks it before returning, and that file stays unchanged (CLAUDE.md). |

Verification:

- Verified: both new tests failed before the fix (`16/32 (50%)` in the report;
  `(None, 'unobserved')` for the Gemini cells) and pass after it. Two new
  guard-removal proofs: `_dimension_rows` with the scheduled count forced to 0,
  and `_gemini_received` returning nothing. With each patched in, the test
  that pins it fails.
- Verified: `test_model_comparison.py` passes 126 tests,
  `test_dispatch_adapter.py` 33 and `test_gemini_adapter.py` 38. The dry run of
  `manifest-v1.json` records every cell and the report re-renders.
  `tools/dispatch_adapter.py` is unchanged.
- Untested: a live Gemini refusal.
