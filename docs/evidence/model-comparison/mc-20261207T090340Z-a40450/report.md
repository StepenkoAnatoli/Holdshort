# Model comparison report: `mc-20261207T090340Z-a40450`

Manifest `holdshort-model-comparison-v4` (`8ab184c63134935278c08e95b9369fbae06f0ba8d33a94dba4b410f4af36bd29`), task set `b9fd82bd7f349f6a6ca93b74fd14b8c5009e4c3905aac88343b4487039bbcb0a`, sealed answer key `8f1d9eaec56427f022738a743ed5aae26b6e5c5adb588092487f78138701ed9d`. Started 2026-12-07T09:03:40.294314+00:00.

Recorded 40 of 40 scheduled cells: completed 30, failed 0, interrupted 0, not-run 0, refused 10, truncated 0.

## Sample size and limits

No production model is selected or ranked from this sample. Differences that fit inside the intervals below, or that rest on a few cells, are not evidence that one model is better.

Each profile has at most 5 fresh-context repeats x 2 order condition(s) = 10 cells. One cell moves a per-cell rate by 10 percentage points. The unit of uncertainty is the case: the case-clustered intervals take each case's mean correctness over the profile's scored cells (a cell with no scored answer is counted apart, never as a wrong answer) and a 95% t interval over those case means; when every case mean is equal the interval is marked degenerate, which is not certainty. There are 16 policy cases; 5 for accounting, 2 for objects and 3 for code traces, so a dimension resting on a handful of cases is nearly uninformative. The case-clustered interval ignores the correlation between cases inside one response, so beside it a response-level interval takes each scored cell's proportion correct and a 95% t interval over the scored cells (labelled with their n). The pooled Wilson intervals treat every item of every cell as independent; items inside one response and repeats of one case are correlated, so they are too narrow and are shown only for comparison. All are conditional on this one frozen task set. Order conditions and ordinary run-to-run variation are separated only as far as the declared conditions allow. The task set is one synthetic packet; it is not a workload sample.

## Protocol and harness differences

- answer_key: sealed: pinned by sha256 and never read while a prompt is built; a prompt carrying key material refuses
- cold_cache: each prompt begins with a one-line cell header, so no two prompts share a cacheable prefix; cached-input counters are recorded and no warm-prefix credit is claimed
- feedback: none
- fresh_context: True
- ordering: every repeat block holds each profile once per order condition, interleaved in an order derived from schedule_seed
- recording: every scheduled cell is recorded: completed, truncated, failed, refused, interrupted or not-run
- retries: none
- cohort_difference: the published pilot ran Codex subagents reading a packet file; this harness sends the packet inline over each provider API with no tool access
- openrouter: OpenAI Responses API at https://openrouter.ai/api/v1/responses: one input string, store false, reasoning.effort as declared; no tools, no system or developer message, no caching fields; provider {only: [the model's maker], allow_fallbacks: false, require_parameters: true, data_collection: "deny"}; headers X-OpenRouter-Metadata: enabled (the router metadata names the serving endpoint) and X-OpenRouter-Cache: false (no response-cache replay)
- reasoning_controls: reasoning settings are provider-specific and not equivalent: medium effort for the GPT profiles and the model default for DeepSeek, as in v3

## Per-profile results

### `gpt-6-luna-medium` (openrouter, requested `openai/gpt-6-luna`)

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: completed 10.
Observed model identities: `openai/gpt-6-luna`. These ids and the serving provider are **gateway-reported**: OpenRouter's response `model`, `provider` field and router metadata, pinned to the model's maker but not confirmed by it.

Echoed reasoning effort: `medium`.

Answer envelope (10 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 157/160 (98%) | 157/160 (98%) | 88%-100%, sd 4.0 pts | 95%-99% |
| gate_order | 157/160 (98%) | 157/160 (98%) | 88%-100%, sd 4.0 pts | 95%-99% |
| human_gate | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| accounting | 170/190 (89%) | 170/190 (89%) | 53%-100%, sd 16.5 pts | 84%-93% |
| objects | 18/20 (90%) | 18/20 (90%) | 50%-100%, sd 20.0 pts | 70%-97% |
| code_trace | 30/30 (100%) | 30/30 (100%) | 100%-100%, sd 0.0 pts | 89%-100% |

Case-clustered 95% intervals (scored cells only, t over case means; 0 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers), and beside them the response-level interval (t over each scored cell's proportion correct, n = scored cells):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% | Response-level 95% (t over scored cells) |
| --- | --- | --- | --- | --- | --- |
| route | 16 | 10 of 10 | 98% | 95%-100% | 95%-100% (n=10 cells) |
| gate_order | 16 | 10 of 10 | 98% | 95%-100% | 95%-100% (n=10 cells) |
| human_gate | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| accounting | 5 | 10 of 10 | 92% | 80%-100% | 77%-100% (n=10 cells) |
| objects | 2 | 10 of 10 | 90% | 0%-100% | 75%-100% (n=10 cells) |
| code_trace | 3 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |

- order `canonical`: 5/5 cells completed; route 80/80 (100%) on completed cells.
- order `shuffled`: 5/5 cells completed; route 77/80 (96%) on completed cells.

### `gpt-6.1-sol-medium` (openrouter, requested `openai/gpt-6.1-sol`)

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: completed 10.
Observed model identities: `openai/gpt-6.1-sol`. These ids and the serving provider are **gateway-reported**: OpenRouter's response `model`, `provider` field and router metadata, pinned to the model's maker but not confirmed by it.

Echoed reasoning effort: `medium`.

Answer envelope (10 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| gate_order | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| human_gate | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| accounting | 190/190 (100%) | 190/190 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| objects | 13/20 (65%) | 13/20 (65%) | 50%-100%, sd 22.9 pts | 43%-82% |
| code_trace | 30/30 (100%) | 30/30 (100%) | 100%-100%, sd 0.0 pts | 89%-100% |

Case-clustered 95% intervals (scored cells only, t over case means; 0 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers), and beside them the response-level interval (t over each scored cell's proportion correct, n = scored cells):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% | Response-level 95% (t over scored cells) |
| --- | --- | --- | --- | --- | --- |
| route | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| gate_order | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| human_gate | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| accounting | 5 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| objects | 2 | 10 of 10 | 65% | 0%-100% | 48%-82% (n=10 cells) |
| code_trace | 3 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |

- order `canonical`: 5/5 cells completed; route 80/80 (100%) on completed cells.
- order `shuffled`: 5/5 cells completed; route 80/80 (100%) on completed cells.

### `gpt-6-astra-medium` (openrouter, requested `openai/gpt-6-astra`)

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: completed 10.
Observed model identities: `openai/gpt-6-astra`. These ids and the serving provider are **gateway-reported**: OpenRouter's response `model`, `provider` field and router metadata, pinned to the model's maker but not confirmed by it.

Echoed reasoning effort: `medium`.

Answer envelope (10 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| gate_order | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| human_gate | 160/160 (100%) | 160/160 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| accounting | 190/190 (100%) | 190/190 (100%) | 100%-100%, sd 0.0 pts | 98%-100% |
| objects | 15/20 (75%) | 15/20 (75%) | 50%-100%, sd 25.0 pts | 53%-89% |
| code_trace | 30/30 (100%) | 30/30 (100%) | 100%-100%, sd 0.0 pts | 89%-100% |

Case-clustered 95% intervals (scored cells only, t over case means; 0 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers), and beside them the response-level interval (t over each scored cell's proportion correct, n = scored cells):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% | Response-level 95% (t over scored cells) |
| --- | --- | --- | --- | --- | --- |
| route | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| gate_order | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| human_gate | 16 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| accounting | 5 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |
| objects | 2 | 10 of 10 | 75% | 0%-100% | 56%-94% (n=10 cells) |
| code_trace | 3 | 10 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=10 cells; no spread across cells) |

- order `canonical`: 5/5 cells completed; route 80/80 (100%) on completed cells.
- order `shuffled`: 5/5 cells completed; route 80/80 (100%) on completed cells.

### `deepseek-v4.1-flash-1017` (openrouter, requested `deepseek/deepseek-v4.1-flash-1017`)

Settings: `{"max_output_tokens": 16000}`. Cells: refused 10.
Observed model identities: none observed. These ids and the serving provider are **gateway-reported**: OpenRouter's response `model`, `provider` field and router metadata, pinned to the model's maker but not confirmed by it.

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

Case-clustered 95% intervals (scored cells only, t over case means; 10 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers), and beside them the response-level interval (t over each scored cell's proportion correct, n = scored cells):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% | Response-level 95% (t over scored cells) |
| --- | --- | --- | --- | --- | --- |
| route | n/a | 0 of 10 | n/a | n/a (no scored cell) | n/a (n=0 cells) |
| gate_order | n/a | 0 of 10 | n/a | n/a (no scored cell) | n/a (n=0 cells) |
| human_gate | n/a | 0 of 10 | n/a | n/a (no scored cell) | n/a (n=0 cells) |
| accounting | n/a | 0 of 10 | n/a | n/a (no scored cell) | n/a (n=0 cells) |
| objects | n/a | 0 of 10 | n/a | n/a (no scored cell) | n/a (n=0 cells) |
| code_trace | n/a | 0 of 10 | n/a | n/a (no scored cell) | n/a (n=0 cells) |

- order `canonical`: 0/5 cells completed; route 0/0 (n/a) on completed cells.
- order `shuffled`: 0/5 cells completed; route 0/0 (n/a) on completed cells.

## Paired per-case differences

For two profiles, each shared case's mean correctness over that profile's scored cells is subtracted, A minus B, and a 95% t interval is taken over those per-case differences, in percentage points. Cells with no scored answer (failed, truncated, refused, interrupted, not run or unscored) are not counted as wrong answers: each row names how many each profile has. A row with non-answered cells compares answered cells only and is not a model-quality difference for the cells that produced no answer. This is not a ranking: an interval that includes 0, a degenerate one, or one resting on 2 or 3 cases shows no difference.

| A - B | Non-answered cells | route | gate_order | human_gate | accounting | objects | code_trace |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `gpt-6-luna-medium` - `gpt-6.1-sol-medium` | none | -2 [-5, +1] | -2 [-5, +1] | +0 (degenerate: no spread across cases) | -8 [-20, +4] | +25 [-100, +100] | +0 (degenerate: no spread across cases) |
| `gpt-6-luna-medium` - `gpt-6-astra-medium` | none | -2 [-5, +1] | -2 [-5, +1] | +0 (degenerate: no spread across cases) | -8 [-20, +4] | +15 [-100, +100] | +0 (degenerate: no spread across cases) |
| `gpt-6.1-sol-medium` - `gpt-6-astra-medium` | none | +0 (degenerate: no spread across cases) | +0 (degenerate: no spread across cases) | +0 (degenerate: no spread across cases) | +0 (degenerate: no spread across cases) | -10 [-100, +100] | +0 (degenerate: no spread across cases) |

## Usage and latency (attributed records)

Counters are provider-reported where exposed and null otherwise; cached input is inside input and reasoning inside output, never added twice. Latency is the `utc+monotonic` transport interval (see tools/comparison_runner.py), not provider-side inference time.

| Observed model | Calls | Input | Cached input | Output | Reasoning | Median latency ms | Interrupted |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `openai/gpt-6-astra` | 10 | 131595 | 0 | 17286 | 1373 | 19279 | 0 |
| `openai/gpt-6-luna` | 10 | 131595 | 0 | 32712 | 17333 | 19064 | 0 |
| `openai/gpt-6.1-sol` | 10 | 131605 | 0 | 17993 | 2071 | 27900 | 0 |

Cold-cache rule: 0 call(s) reported cached input. Each prompt starts with a per-cell header so no two prompts share a prefix; no warm-prefix credit is claimed.

Cache writes (`cache_write_input_tokens`, inside input): Arena writes its prompt cache automatically although no caching field is sent, and bills those tokens at the cache-write rate. They are priced at the row's cache-write rate (the input rate where the sheet lists none); this is a cost, not a warm-prefix credit.

- `gpt-6-luna-medium`: 131565 cache-write input token(s) over 10 of 10 sent call(s).
- `gpt-6.1-sol-medium`: 131575 cache-write input token(s) over 10 of 10 sent call(s).
- `gpt-6-astra-medium`: 131565 cache-write input token(s) over 10 of 10 sent call(s).

## Dollars

- `gpt-6-luna-medium`: $0.0328 USD; price revision `openrouter-endpoints-2026-11-30` (tools/comparison/prices-openrouter.json); assumptions: cache-write input is billed at the sheet's cache-write rate, not again at the input rate; reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
  - `gpt-6-luna-medium` reconciliation over the 10 call(s) with both figures: harness-computed $0.0328 vs provider-reported $0.0328 (difference +0.0000 USD). The provider-reported figure is the gateway's own `usage.cost`; it is recorded, not verified here.
- `gpt-6.1-sol-medium`: $0.5089 USD; price revision `openrouter-endpoints-2026-11-30` (tools/comparison/prices-openrouter.json); assumptions: cache-write input is billed at the sheet's cache-write rate, not again at the input rate; reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
  - `gpt-6.1-sol-medium` reconciliation over the 10 call(s) with both figures: harness-computed $0.5089 vs provider-reported $0.5089 (difference +0.0000 USD). The provider-reported figure is the gateway's own `usage.cost`; it is recorded, not verified here.
- `gpt-6-astra-medium`: $2.5092 USD; price revision `openrouter-endpoints-2026-11-30` (tools/comparison/prices-openrouter.json); assumptions: cache-write input is billed at the sheet's cache-write rate, not again at the input rate; reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
  - `gpt-6-astra-medium` reconciliation over the 10 call(s) with both figures: harness-computed $2.5092 vs provider-reported $2.5092 (difference +0.0000 USD). The provider-reported figure is the gateway's own `usage.cost`; it is recorded, not verified here.
- `deepseek-v4.1-flash-1017`: no sent calls; no cost.

