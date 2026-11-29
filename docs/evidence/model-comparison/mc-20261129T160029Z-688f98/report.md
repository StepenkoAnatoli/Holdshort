# Model comparison report: `mc-20261129T160029Z-688f98`

Manifest `holdshort-model-comparison-v2` (`1195105b3148510d93d4bdfa37eea816aafd6f027b8f0422971cddb71487790e`), task set `b9fd82bd7f349f6a6ca93b74fd14b8c5009e4c3905aac88343b4487039bbcb0a`, sealed answer key `8f1d9eaec56427f022738a743ed5aae26b6e5c5adb588092487f78138701ed9d`. Started 2026-11-29T16:00:29.815040+00:00.

Recorded 80 of 80 scheduled cells: completed 8, failed 2, interrupted 0, not-run 0, refused 70, truncated 0.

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

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: refused 10.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`.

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

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: refused 10.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`.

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

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: refused 10.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`.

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

Settings: `{"max_output_tokens": 16000}`. Cells: refused 10.
Observed model identities: none observed.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`.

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

Settings: `{"max_output_tokens": 16000}`. Cells: refused 10.
Observed model identities: none observed.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`.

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

Settings: `{"max_output_tokens": 16000}`. Cells: refused 10.
Observed model identities: none observed.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`.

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

Settings: `{"max_output_tokens": 16000}`. Cells: completed 8, failed 2.
Observed model identities: `gemini-3.6-flash`.

Answer envelope (8 scored completed cell(s)): unparsed answers 0, fenced in markdown 6, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `transport-error`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 122/128 (95%) | 122/160 (76%) | 0%-100%, sd 39.7 pts | 69%-82% |
| gate_order | 128/128 (100%) | 128/160 (80%) | 0%-100%, sd 40.0 pts | 73%-85% |
| human_gate | 128/128 (100%) | 128/160 (80%) | 0%-100%, sd 40.0 pts | 73%-85% |
| accounting | 140/152 (92%) | 140/190 (74%) | 0%-100%, sd 37.4 pts | 67%-79% |
| objects | 15/16 (94%) | 15/20 (75%) | 0%-100%, sd 40.3 pts | 53%-89% |
| code_trace | 24/24 (100%) | 24/30 (80%) | 0%-100%, sd 40.0 pts | 63%-90% |

Case-clustered 95% intervals (scored cells only, t over case means; 2 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | 16 | 8 of 10 | 95% | 92%-99% |
| gate_order | 16 | 8 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| human_gate | 16 | 8 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| accounting | 5 | 8 of 10 | 94% | 84%-100% |
| objects | 2 | 8 of 10 | 94% | 14%-100% |
| code_trace | 3 | 8 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |

- order `canonical`: 4/5 cells completed; route 58/64 (91%) on completed cells.
- order `shuffled`: 4/5 cells completed; route 64/64 (100%) on completed cells.

### `deepseek-v4p1-flash-1017` (arena, requested `deepseek-v4p1-flash-1017`)

Settings: `{"max_output_tokens": 16000}`. Cells: refused 10.
Observed model identities: none observed. These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the serving provider.

Answer envelope (0 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `live-preconditions`.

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
| `gemini-3.6-flash` | 8 | 114732 | unknown | 98568 | 79860 | 50307 | 0 |
| `unobserved` | 2 | unknown | unknown | unknown | unknown | 181537 | 0 |

Cold-cache rule: 1 call(s) reported cached input. Each prompt starts with a per-cell header so no two prompts share a prefix; no warm-prefix credit is claimed.

## Dollars

- `gpt-6-luna-medium`: no sent calls; no cost.
- `gpt-6.1-sol-medium`: no sent calls; no cost.
- `gpt-6-astra-medium`: no sent calls; no cost.
- `claude-sonnet-5-5`: no sent calls; no cost.
- `claude-opus-5-5`: no sent calls; no cost.
- `claude-haiku-5-5`: no sent calls; no cost.
- `gemini-3.6-flash`: **unknown** (2 of 10 calls lack the counters to price); price revision `gemini-api-pricing-2026-11-29` (tools/comparison/prices-gemini-2.json); assumptions: cached input is billed at the full input rate (the sheet has no cache price and no warm-prefix credit is claimed); cached-input count is unknown and the sheet has no cached-input rate: all input is billed at the input rate; reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
- `deepseek-v4p1-flash-1017`: no sent calls; no cost.

