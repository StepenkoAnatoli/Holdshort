# Model comparison report: `mc-20261129T191940Z-1f3c4b`

Manifest `holdshort-router-exhibit-1` (`64bcc71737e7849a52b8954703144dd8344f63e70a0c56a01f7bb4a0368fd5ea`), task set `b9fd82bd7f349f6a6ca93b74fd14b8c5009e4c3905aac88343b4487039bbcb0a`, sealed answer key `8f1d9eaec56427f022738a743ed5aae26b6e5c5adb588092487f78138701ed9d`. Started 2026-11-29T19:19:40.973418+00:00.

Recorded 10 of 10 scheduled cells: completed 1, failed 1, interrupted 0, not-run 0, refused 8, truncated 0.

## Sample size and limits

No production model is selected or ranked from this sample. Differences that fit inside the intervals below, or that rest on a few cells, are not evidence that one model is better.

Each profile has at most 5 fresh-context repeats x 2 order condition(s) = 10 cells. One cell moves a per-cell rate by 10 percentage points. The unit of uncertainty is the case: the case-clustered intervals take each case's mean correctness over the profile's scored cells (a cell with no scored answer is counted apart, never as a wrong answer) and a 95% t interval over those case means; when every case mean is equal the interval is marked degenerate, which is not certainty. There are 16 policy cases; 5 for accounting, 2 for objects and 3 for code traces, so those three dimensions are nearly uninformative. The pooled Wilson intervals treat every item of every cell as independent; items inside one response and repeats of one case are correlated, so they are too narrow and are shown only for comparison. Both are conditional on this one frozen task set. Order conditions and ordinary run-to-run variation are separated only as far as the declared conditions allow. The task set is one synthetic packet; it is not a workload sample.

This run holds a black-box router exhibit (`arena-router`): it is reported under "Black-box router (not a model)", never as a model.

## Protocol and harness differences

- answer_key: sealed: pinned by sha256 and never read while a prompt is built; a prompt carrying key material refuses
- cold_cache: each prompt begins with a one-line cell header, so no two prompts share a cacheable prefix; cached-input counters are recorded and no warm-prefix credit is claimed
- feedback: none
- fresh_context: True
- ordering: every repeat block holds each profile once per order condition, interleaved in an order derived from schedule_seed
- recording: every scheduled cell is recorded: completed, truncated, failed, refused, interrupted or not-run
- retries: none
- arena: OpenAI Responses API at https://api.arena.ai/v1/responses: one input string, store false, reasoning.effort as declared; no tools, no system or developer message, no caching fields; the requested model is the router coding-router-preview, which picks the serving model
- exposure: the packet was already exposed to Arena by the 2026-11-29 format probe (two owner-approved router calls); Arena retains prompts under its 30-minute prompt cache and writes the prompt cache automatically although no caching field is sent
- preview: coding-router-preview is a preview; its routing and model pool may change without notice, so a result is dated to its run; rerun in 1-2 weeks to measure drift
- router: a black-box exhibit: excluded from model tables and model-versus-model paired differences; reported in its own section with per-cell dispersion, the order-condition split and response fingerprints (id, service_tier, x-arena-trace-id where present)

## Per-profile results

No model profile in this run.

## Paired per-case differences

For two profiles, each shared case's mean correctness over that profile's scored cells is subtracted, A minus B, and a 95% t interval is taken over those per-case differences, in percentage points. Cells with no scored answer (failed, truncated, refused, interrupted, not run or unscored) are not counted as wrong answers: each row names how many each profile has. A row with non-answered cells compares answered cells only and is not a model-quality difference for the cells that produced no answer. This is not a ranking: an interval that includes 0, a degenerate one, or one resting on 2 or 3 cases shows no difference.

Fewer than two profiles have scored cells; no paired difference is computed.

## Black-box router (not a model)

### `arena-router` (arena, requested `coding-router-preview`, expected to answer as `arena-router`)

Arena's router chooses a model for each request and answers as `arena-router`, so which model served a cell is unobservable. It is a black box, **not a model**: it is excluded from the model tables, the model usage table and every model-versus-model paired difference, and nothing here is evidence about any model.

Run date: 2026-11-29 (started 2026-11-29T19:19:40.973418+00:00).

Status: `coding-router-preview` is a **preview**. Arena may change its routing, its pool of models and their versions at any time, so this describes the router on the run date only. Rerun the exhibit in 1-2 weeks, as a new run id, to measure drift.

Exposure: this packet was already exposed to Arena by the 2026-11-29 format probe (two owner-approved router calls), and Arena retains prompts under its 30-minute prompt cache (the probe's usage reported its cache writes with a 30-minute TTL). The router's answers are not fresh-context answers to unseen material in the sense the protocol intends.

Price basis: provider-reported (Arena's `usage.cost`), **unverifiable**: no price-sheet row exists, since the serving model is unknown. Each call reserved the declared ceiling of $0.25 and was settled to the reported cost; a call without a valid reported cost keeps its ceiling and stops the profile (`provider-cost-unknown`).

Settings: `{"max_output_tokens": 16000, "reasoning_effort": "medium"}`. Cells: completed 1, failed 1, refused 8.
Identity: 1 cell(s) answered exactly as `arena-router`; 0 answered as anything else (`identity-mismatch`: unscored, and the profile stopped). Observed: `arena-router` (gateway-reported).

Reason codes: `profile-stopped`, `transport-error`.

### Per-cell results

Each row is one fresh-context request, in schedule order. Response fingerprints are the response `id`, its `service_tier` and the `x-arena-trace-id` header where the response carried them.

| Seq | Order | Repeat | Status | route | gate_order | human_gate | accounting | objects | code_trace | Output tokens | Cache-write input | Reported cost | Response id | Service tier | Trace id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `canonical` | 1 | completed | 16/16 | 16/16 | 16/16 | 19/19 | 2/2 | 3/3 | 3304 | 13155 | $0.0033 | `resp_098e01a0e07554f5016b0c7acd9c2087d1a2384facb5a72620` | `default` | `8d739a37-6ace-4743-88e0-52c59065eef4` |
| 2 | `shuffled` | 1 | failed (`transport-error`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 3 | `canonical` | 2 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 4 | `shuffled` | 2 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 5 | `shuffled` | 3 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 6 | `canonical` | 3 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 7 | `shuffled` | 4 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 8 | `canonical` | 4 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 9 | `canonical` | 5 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |
| 10 | `shuffled` | 5 | refused (`profile-stopped`) | - | - | - | - | - | - | n/a | n/a | n/a | n/a | n/a | n/a |

### Dispersion across cells

Over the scored cells: each dimension's per-cell fraction correct, its range and its standard deviation. A non-answered cell is counted apart, never as a wrong answer.

| Dimension | Scored cells | Mean | Min-max | SD (pts) |
| --- | --- | --- | --- | --- |
| route | 1 | 100% | 100%-100% | 0.0 |
| gate_order | 1 | 100% | 100%-100% | 0.0 |
| human_gate | 1 | 100% | 100%-100% | 0.0 |
| accounting | 1 | 100% | 100%-100% | 0.0 |
| objects | 1 | 100% | 100%-100% | 0.0 |
| code_trace | 1 | 100% | 100%-100% | 0.0 |

9 of 10 scheduled cell(s) have no scored answer.

Case-clustered 95% intervals (scored cells only, t over case means):

| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% |
| --- | --- | --- | --- | --- |
| route | 16 | 1 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| gate_order | 16 | 1 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| human_gate | 16 | 1 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| accounting | 5 | 1 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| objects | 2 | 1 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |
| code_trace | 3 | 1 of 10 | 100% | degenerate (no spread across cases; not a zero-width interval) |

### Order-condition split

Pooled correct / total items over each order condition's scored cells. A difference between the rows is an order effect only as far as five repeats allow.

| Order | Scored cells | route | gate_order | human_gate | accounting | objects | code_trace | Reported cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `canonical` | 1 of 5 | 16/16 (100%) | 16/16 (100%) | 16/16 (100%) | 19/19 (100%) | 2/2 (100%) | 3/3 (100%) | $0.0033 over 1 call(s) |
| `shuffled` | 0 of 5 | 0/0 (n/a) | 0/0 (n/a) | 0/0 (n/a) | 0/0 (n/a) | 0/0 (n/a) | 0/0 (n/a) | $0.0000 over 0 call(s) |

**1 sent call(s) had no valid reported cost** (the ceiling is kept; the profile stopped).

Cost: provider-reported $0.0033 over 1 of 2 sent call(s), unverifiable; $0.2500 more is kept as reservations for calls whose cost is unknown (budget, not observed cost).

## Usage and latency (attributed records)

Counters are provider-reported where exposed and null otherwise; cached input is inside input and reasoning inside output, never added twice. Latency is the `utc+monotonic` transport interval (see tools/comparison_runner.py), not provider-side inference time.

| Observed model | Calls | Input | Cached input | Output | Reasoning | Median latency ms | Interrupted |
| --- | --- | --- | --- | --- | --- | --- | --- |

The black-box router's calls are left out of this table (see its own section).

Cold-cache rule: 0 call(s) reported cached input. Each prompt starts with a per-cell header so no two prompts share a prefix; no warm-prefix credit is claimed.

Cache writes (`cache_write_input_tokens`, inside input): Arena writes its prompt cache automatically although no caching field is sent, and bills those tokens at the cache-write rate. They are priced at the row's cache-write rate (the input rate where the sheet lists none); this is a cost, not a warm-prefix credit.

- `arena-router`: 13155 cache-write input token(s) over 1 of 2 sent call(s) (1 call(s) did not report the counter).

## Dollars

No model profile in this run; the black-box router's provider-reported cost is in its own section.

