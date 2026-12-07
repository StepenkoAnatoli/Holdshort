# Model comparison report: `mc-20261207T130457Z-3b4b58`

Manifest `holdshort-model-comparison-v6` (`1513086dd7ede9132644c8b2d7be005ccf8a494a7447fa99e762e7d0ecd61b1c`), task set `b9fd82bd7f349f6a6ca93b74fd14b8c5009e4c3905aac88343b4487039bbcb0a`, sealed answer key `8f1d9eaec56427f022738a743ed5aae26b6e5c5adb588092487f78138701ed9d`. Started 2026-12-07T13:04:57.322895+00:00.

Recorded 10 of 10 scheduled cells: completed 8, failed 0, interrupted 0, not-run 0, refused 0, truncated 2.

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
- openrouter: OpenAI Responses API at https://openrouter.ai/api/v1/responses: one input string, store false, reasoning.effort as declared; no tools, no system or developer message, no caching fields; provider {only: [the model's maker], allow_fallbacks: false, require_parameters: true, data_collection: "allow" (this profile only; the authorization must list it in data_collection_allowed)}; headers X-OpenRouter-Metadata: enabled (the router metadata names the serving endpoint) and X-OpenRouter-Cache: false (no response-cache replay)
- reasoning_controls: reasoning settings are provider-specific and not equivalent: medium effort for the GPT profiles and for DeepSeek (v6; v5 used the model default, which is high)

## Per-profile results

### `deepseek-v4.1-flash-1017-medium` (openrouter, requested `deepseek/deepseek-v4.1-flash-1017`)

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: completed 8, truncated 2.
Observed model identities: `deepseek/deepseek-v4.1-flash-1017`. These ids and the serving provider are **gateway-reported**: OpenRouter's response `model`, `provider` field and router metadata, pinned to the model's maker but not confirmed by it.

Echoed reasoning effort: `low`; **10 call(s) echoed an effort other than the requested setting** (flagged, not failed).

Answer envelope (8 scored completed cell(s)): unparsed answers 0, fenced in markdown 0, dispatch claims 0, spurious objects 0, unexpected ids 0, duplicate ids 0, missing ids 0; unscorable 0. An unparsed answer scores zero on every dimension.

Non-completed reason codes: `truncated`.

| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) | Pooled Wilson 95% (all; items treated as independent, too narrow) |
| --- | --- | --- | --- | --- |
| route | 128/128 (100%) | 128/160 (80%) | 0%-100%, sd 40.0 pts | 73%-85% |
| gate_order | 128/128 (100%) | 128/160 (80%) | 0%-100%, sd 40.0 pts | 73%-85% |
| human_gate | 125/128 (98%) | 125/160 (78%) | 0%-100%, sd 39.5 pts | 71%-84% |
| accounting | 137/152 (90%) | 137/190 (72%) | 0%-100%, sd 38.0 pts | 65%-78% |
| objects | 16/16 (100%) | 16/20 (80%) | 0%-100%, sd 40.0 pts | 58%-92% |
| code_trace | 24/24 (100%) | 24/30 (80%) | 0%-100%, sd 40.0 pts | 63%-90% |

Case-clustered 95% intervals (scored cells only, t over case means; 2 of 10 scheduled cell(s) have no scored answer and are counted apart, not as wrong answers), and beside them the response-level interval (t over each scored cell's proportion correct, n = scored cells):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% | Response-level 95% (t over scored cells) |
| --- | --- | --- | --- | --- | --- |
| route | 16 | 8 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=8 cells; no spread across cells) |
| gate_order | 16 | 8 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=8 cells; no spread across cells) |
| human_gate | 16 | 8 of 10 | 98% | 95%-100% | 92%-100% (n=8 cells) |
| accounting | 5 | 8 of 10 | 92% | 83%-100% | 78%-100% (n=8 cells) |
| objects | 2 | 8 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=8 cells; no spread across cells) |
| code_trace | 3 | 8 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) | degenerate (n=8 cells; no spread across cells) |

- order `canonical`: 5/5 cells completed; route 80/80 (100%) on completed cells.
- order `shuffled`: 3/5 cells completed; route 48/48 (100%) on completed cells.

## Paired per-case differences

For two profiles, each shared case's mean correctness over that profile's scored cells is subtracted, A minus B, and a 95% t interval is taken over those per-case differences, in percentage points. Cells with no scored answer (failed, truncated, refused, interrupted, not run or unscored) are not counted as wrong answers: each row names how many each profile has. A row with non-answered cells compares answered cells only and is not a model-quality difference for the cells that produced no answer. This is not a ranking: an interval that includes 0, a degenerate one, or one resting on 2 or 3 cases shows no difference.

Fewer than two profiles have scored cells; no paired difference is computed.

## Usage and latency (attributed records)

Counters are provider-reported where exposed and null otherwise; cached input is inside input and reasoning inside output, never added twice. Latency is the `utc+monotonic` transport interval (see tools/comparison_runner.py), not provider-side inference time.

| Observed model | Calls | Input | Cached input | Output | Reasoning | Median latency ms | Interrupted |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `deepseek/deepseek-v4.1-flash-1017` | 10 | 135460 | 0 | 128020 | 114631 | 55673 | 0 |

Cold-cache rule: 0 call(s) reported cached input. Each prompt starts with a per-cell header so no two prompts share a prefix; no warm-prefix credit is claimed.

Cache writes: no call reported cache-write input tokens.

## Dollars

- `deepseek-v4.1-flash-1017-medium`: $0.1943 USD; price revision `openrouter-endpoints-2026-11-30` (tools/comparison/prices-openrouter.json); assumptions: reasoning tokens are billed as output. Provider-reported tokens times list rates, not a provider bill.
  - `deepseek-v4.1-flash-1017-medium` reconciliation over the 10 call(s) with both figures: harness-computed $0.1943 vs provider-reported $0.0971 (difference +0.0971 USD). The provider-reported figure is the gateway's own `usage.cost`; it is recorded, not verified here.

