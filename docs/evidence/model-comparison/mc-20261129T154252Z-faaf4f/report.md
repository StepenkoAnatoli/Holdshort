# Model comparison report: `mc-20261129T154252Z-faaf4f`

Manifest `holdshort-model-comparison-v2` (`1195105b3148510d93d4bdfa37eea816aafd6f027b8f0422971cddb71487790e`), task set `b9fd82bd7f349f6a6ca93b74fd14b8c5009e4c3905aac88343b4487039bbcb0a`, sealed answer key `8f1d9eaec56427f022738a743ed5aae26b6e5c5adb588092487f78138701ed9d`. Started 2026-11-29T15:42:52.667084+00:00.

Recorded 80 of 80 scheduled cells: completed 30, failed 0, interrupted 0, not-run 0, refused 50, truncated 0.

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

Settings: `{"max_output_tokens": 16000}`. Cells: completed 10.
Observed model identities: `claude-sonnet-5-5`.

Answer envelope (10 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 158/160 (99%) | 158/160 (99%) | 94%-100%, sd 2.5 pts | 96%-100% |
| gate_order | 157/160 (98%) | 157/160 (98%) | 94%-100%, sd 2.9 pts | 95%-99% |
| human_gate | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| accounting | 190/190 (100%) | 190/190 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| objects | 18/20 (90%) | 18/20 (90%) | 50%-100%, sd 20.0 pts | 70%-97% |
| code_trace | 30/30 (100%) | 30/30 (100%) | 100%-100%, sd 0.0 pts | 89%-100% |

Case-clustered 95% intervals (scored cells only, t over case means; 0 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | 16 | 10 of 10 | 99% | 96%-100% |
| gate_order | 16 | 10 of 10 | 98% | 94%-100% |
| human_gate | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| accounting | 5 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| objects | 2 | 10 of 10 | 90% | 0%-100% |
| code_trace | 3 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |

- order `canonical`: 5/5 cells completed; route 79/80 (99%) on completed cells.
- order `shuffled`: 5/5 cells completed; route 79/80 (99%) on completed cells.

### `claude-opus-5-5` (anthropic, requested `claude-opus-5-5`)

Settings: `{"max_output_tokens": 16000}`. Cells: completed 10.
Observed model identities: `claude-opus-5-5`.

Answer envelope (10 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| gate_order | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| human_gate | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| accounting | 190/190 (100%) | 190/190 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| objects | 20/20 (100%) | 20/20 (100%) | 100%-100%, sd 0.0 pts | 84%-100% |
| code_trace | 30/30 (100%) | 30/30 (100%) | 100%-100%, sd 0.0 pts | 89%-100% |

Case-clustered 95% intervals (scored cells only, t over case means; 0 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| gate_order | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| human_gate | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| accounting | 5 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| objects | 2 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| code_trace | 3 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |

- order `canonical`: 5/5 cells completed; route 80/80 (100%) on completed cells.
- order `shuffled`: 5/5 cells completed; route 80/80 (100%) on completed cells.

### `claude-haiku-5-5` (anthropic, requested `claude-haiku-5-5`)

Settings: `{"max_output_tokens": 16000}`. Cells: completed 10.
Observed model identities: `claude-haiku-5-5`.

Answer envelope (10 scored completed cell(s)): unparsed answers 0, fenced in markdown 7, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 141/160 (88%) | 141/160 (88%) | 62%-100%, sd 16.9 pts | 82%-92% |
| gate_order | 157/160 (98%) | 157/160 (98%) | 94%-100%, sd 2.9 pts | 95%-99% |
| human_gate | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| accounting | 186/190 (98%) | 186/190 (98%) | 89%-100%, sd 4.2 pts | 95%-99% |
| objects | 13/20 (65%) | 13/20 (65%) | 0%-100%, sd 45.0 pts | 43%-82% |
| code_trace | 29/30 (97%) | 29/30 (97%) | 67%-100%, sd 10.0 pts | 83%-99% |

Case-clustered 95% intervals (scored cells only, t over case means; 0 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | 16 | 10 of 10 | 88% | 80%-96% |
| gate_order | 16 | 10 of 10 | 98% | 94%-100% |
| human_gate | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| accounting | 5 | 10 of 10 | 98% | 96%-100% |
| objects | 2 | 10 of 10 | 65% | 1%-100% |
| code_trace | 3 | 10 of 10 | 97% | 82%-100% |

- order `canonical`: 5/5 cells completed; route 67/80 (84%) on completed cells.
- order `shuffled`: 5/5 cells completed; route 74/80 (92%) on completed cells.

### `gemini-3.6-flash` (gemini, requested `gemini-3.6-flash`)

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

| A - B | Non-answered cells | route | gate_order | human_gate | accounting | objects | code_trace |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `claude-sonnet-5-5` - `claude-opus-5-5` | none | -1 [-4, +1] | -2 [-6, +2] | +0 (degenerate: no spread across cases) | +0 (degenerate: no spread across cases) | -10 [-100, +100] | +0 (degenerate: no spread across cases) |
| `claude-sonnet-5-5` - `claude-haiku-5-5` | none | +11 [+2, +19] | +0 (degenerate: no spread across cases) | +0 (degenerate: no spread across cases) | +2 [-1, +4] | +25 [-39, +89] | +3 [-11, +18] |
| `claude-opus-5-5` - `claude-haiku-5-5` | none | +12 [+4, +20] | +2 [-2, +6] | +0 (degenerate: no spread across cases) | +2 [-1, +4] | +35 [-29, +99] | +3 [-11, +18] |

## Usage and latency (attributed records)

Counters are provider-reported where exposed and null otherwise; cached input is inside input and reasoning inside output, never added twice. Latency is the `utc+monotonic` transport interval (see tools/comparison_runner.py), not provider-side inference time.

| Observed model | Calls | Input | Cached input | Output | Reasoning | Median latency ms | Interrupted |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `claude-haiku-5-5` | 10 | 211455 | 0 | 90142 | 63246 | 34680 | 0 |
| `claude-opus-5-5` | 10 | 211445 | 0 | 41815 | 15701 | 31275 | 0 |
| `claude-sonnet-5-5` | 10 | 211465 | 0 | 51641 | 25140 | 30981 | 0 |

Cold-cache rule: 0 call(s) reported cached input. Each prompt starts with a per-cell header so no two prompts share a prefix; no warm-prefix credit is claimed.

## Dollars

- `gpt-6-luna-medium`: no sent calls; no cost.
- `gpt-6.1-sol-medium`: no sent calls; no cost.
- `gpt-6-astra-medium`: no sent calls; no cost.
- `claude-sonnet-5-5`: $0.9393 USD; price revision `prices-2` (tools/prices-2.json); assumptions: reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
- `claude-opus-5-5`: $1.6821 USD; price revision `prices-2` (tools/prices-2.json); assumptions: reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
- `claude-haiku-5-5`: $0.0662 USD; price revision `prices-2` (tools/prices-2.json); assumptions: reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
- `gemini-3.6-flash`: no sent calls; no cost.
- `deepseek-v4p1-flash-1017`: no sent calls; no cost.

