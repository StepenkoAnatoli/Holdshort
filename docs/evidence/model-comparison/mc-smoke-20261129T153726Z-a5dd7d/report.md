# Model comparison report: `mc-smoke-20261129T153726Z-a5dd7d`

> **Smoke run.** Only the first scheduled cell of each resolved profile was sent; every other cell is recorded `not-run` (`smoke-only`). It checks keys, model ids, settings and identity before the full run; its figures are not a comparison.

Manifest `holdshort-model-comparison-v2` (`1195105b3148510d93d4bdfa37eea816aafd6f027b8f0422971cddb71487790e`), task set `b9fd82bd7f349f6a6ca93b74fd14b8c5009e4c3905aac88343b4487039bbcb0a`, sealed answer key `8f1d9eaec56427f022738a743ed5aae26b6e5c5adb588092487f78138701ed9d`. Started 2026-11-29T15:37:26.477445+00:00.

Recorded 80 of 80 scheduled cells: completed 0, failed 4, interrupted 0, not-run 72, refused 4, truncated 0.

## Sample size and limits

No production model is selected or ranked from this sample. Differences that fit inside the intervals below, or that rest on a few cells, are not evidence that one model is better.

Each profile has at most 5 fresh-context repeats x 2 order condition(s) = 10 cells. One cell moves a per-cell rate by 10 percentage points. The unit of uncertainty is the case: the case-clustered intervals take each case's mean correctness over the profile's scored cells (a cell with no scored answer is counted apart, never as a wrong answer) and a 95% t interval over those case means; when every case mean is equal the interval is marked degenerate, which is not certainty. There are 16 policy cases; 5 for accounting, 2 for objects and 3 for code traces, so those three dimensions are nearly uninformative. The pooled Wilson intervals treat every item of every cell as independent; items inside one response and repeats of one case are correlated, so they are too narrow and are shown only for comparison. Both are conditional on this one frozen task set. Order conditions and ordinary run-to-run variation are separated only as far as the declared conditions allow. The task set is one synthetic packet; it is not a workload sample.

## Protocol and harness differences

- answer_key: sealed: pinned by sha256 and never read while a prompt is built; a prompt carrying key material refuses
- cold_cache: each prompt begins with a one-line cell header, so no two prompts share a cacheable prefix; cached-input counters are recorded and no warm-prefix credit is claimed
- feedback: none
- fresh_context: True
- ordering: every repeat block holds each profile once per order condition, interleaved in an order derived from schedule_seed
- recording: every scheduled cell is recorded: completed, truncated, failed, refused, interrupted or not-run
- retries: none
- anthropic: Messages API through tools/dispatch_adapter.py: one user message, no system prompt, no cache_control and no thinking field (outside its qualified plain-text scope), so the model runs its default (adaptive) thinking, which counts as output within max_output_tokens 16000; service_tier standard_only, inference_geo global
- arena: OpenAI Responses API at https://api.arena.ai/v1/responses: one input string, store false, reasoning.effort as declared; no tools, no system or developer message, no caching fields; Arena does no fallback to another model
- cohort_difference: the published pilot ran Codex subagents reading a packet file; this harness sends the packet inline over each provider API with no tool access
- gemini: generateContent through tools/gemini_adapter.py: one user text part, no systemInstruction and no thinkingConfig (the adapter refuses it), so thinking runs at the model default and counts as output within max_output_tokens 16000; the response's modelVersion must equal the qualified model
- reasoning_controls: reasoning settings are provider-specific and not equivalent: medium effort for the GPT profiles, the model default for DeepSeek, default (adaptive) thinking with no control sent for Claude, and none for Gemini in these scopes (the adapter refuses thinkingConfig)

## Per-profile results

### `gpt-6-luna-medium` (arena, requested `gpt-6-luna`)

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: not-run 9, refused 1.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

### `gpt-6.1-sol-medium` (arena, requested `gpt-6.1-sol`)

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: not-run 9, refused 1.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

### `gpt-6-astra-medium` (arena, requested `gpt-6-astra`)

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: not-run 9, refused 1.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

### `claude-sonnet-5-5` (anthropic, requested `claude-sonnet-5-5`)

Settings: `{"max_output_tokens": 16000}`. Cells: failed 1, not-run 9.
Observed model identities: none observed.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `adapter-refused`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

### `claude-opus-5-5` (anthropic, requested `claude-opus-5-5`)

Settings: `{"max_output_tokens": 16000}`. Cells: failed 1, not-run 9.
Observed model identities: none observed.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `adapter-refused`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

### `claude-haiku-5-5` (anthropic, requested `claude-haiku-5-5`)

Settings: `{"max_output_tokens": 16000}`. Cells: failed 1, not-run 9.
Observed model identities: none observed.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `adapter-refused`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

### `gemini-3.6-flash` (gemini, requested `gemini-3.6-flash`)

Settings: `{"max_output_tokens": 16000}`. Cells: failed 1, not-run 9.
Observed model identities: `gemini-3.6-flash`.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `adapter-refused`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

### `deepseek-v4p1-flash-1017` (arena, requested `deepseek-v4p1-flash-1017`)

Settings: `{"max_output_tokens": 16000}`. Cells: not-run 9, refused 1.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`, `smoke-only`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| gate_order | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| human_gate | 0/0 (n/a) | 0/160 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| accounting | 0/0 (n/a) | 0/190 (0%) | 0%-0%, sd 0.0 pts | 0%-2% |
| objects | 0/0 (n/a) | 0/20 (0%) | 0%-0%, sd 0.0 pts | 0%-16% |
| code_trace | 0/0 (n/a) | 0/30 (0%) | 0%-0%, sd 0.0 pts | 0%-11% |

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

## Paired per-case differences

For two profiles, each shared case's mean correctness over that profile's scored cells is subtracted, A minus B, and a 95% t interval is taken over those per-case differences, in percentage points. Cells with no scored answer (failed, truncated, refused, interrupted, not run or unscored) are not counted as wrong answers: each row names how many each profile has. A row with non-answered cells compares answered cells only and is not a model-quality difference for the cells that produced no answer. This is not a ranking: an interval that includes 0, a degenerate one, or one resting on 2 or 3 cases shows no difference.

Fewer than two profiles have scored cells; no paired difference is computed.

## Usage and latency (attributed records)

Counters are provider-reported where exposed and null otherwise; cached input is inside input and reasoning inside output, never added twice. Latency is the `utc+monotonic` transport interval (see tools/comparison_runner.py), not provider-side inference time.

| Observed model | Calls | Input | Cached input | Output | Reasoning | Median latency ms | Interrupted |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.6-flash` | 1 | unknown | unknown | unknown | unknown | 44970 | 0 |
| `unobserved` | 3 | unknown | unknown | unknown | unknown | 31131 | 0 |

Cold-cache rule: 0 call(s) reported cached input. Each prompt starts with a per-cell header so no two prompts share a prefix; no warm-prefix credit is claimed.

## Dollars

- `gpt-6-luna-medium`: no sent calls; no cost.
- `gpt-6.1-sol-medium`: no sent calls; no cost.
- `gpt-6-astra-medium`: no sent calls; no cost.
- `claude-sonnet-5-5`: **unknown** (1 of 1 calls lack the counters to price); price revision `prices-2` (tools/prices-2.json); assumptions: input and output billed at the sheet rates. Provider-reported tokens times list rates, not a provider bill.
- `claude-opus-5-5`: **unknown** (1 of 1 calls lack the counters to price); price revision `prices-2` (tools/prices-2.json); assumptions: input and output billed at the sheet rates. Provider-reported tokens times list rates, not a provider bill.
- `claude-haiku-5-5`: **unknown** (1 of 1 calls lack the counters to price); price revision `prices-2` (tools/prices-2.json); assumptions: input and output billed at the sheet rates. Provider-reported tokens times list rates, not a provider bill.
- `gemini-3.6-flash`: **unknown** (1 of 1 calls lack the counters to price); price revision `gemini-api-pricing-2026-11-29` (tools/comparison/prices-gemini-2.json); assumptions: input and output billed at the sheet rates. Provider-reported tokens times list rates, not a provider bill.
- `deepseek-v4p1-flash-1017`: no sent calls; no cost.

