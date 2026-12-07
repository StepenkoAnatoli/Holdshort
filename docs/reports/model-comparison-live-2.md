# Model comparison, GPT rerun and DeepSeek runs (2026-12-07)

These are the live OpenRouter runs of 2026-12-07: the GPT profiles of manifest `holdshort-model-comparison-v4`
(`8ab184c6…`) on main, then DeepSeek V4.1 Flash on its own first-party endpoint, through manifests v5 (`6643d10e…`,
PR #196) and v6 (`1513086d…`, PR #198). Every call went through OpenRouter, pinned to the model's maker, on the
owner's key, with the owner's go for each run.

The evidence for each run is in `docs/evidence/model-comparison/<run-id>/`: `run.json`, `cells.jsonl`,
`attribution.jsonl` and `report.md`. Each run's `report.md` holds the full tables, the intervals and the limits. The
raw responses are kept privately and not committed.

## Runs

| Run id | Manifest, code | Kind | Outcome | Provider-reported cost |
| --- | --- | --- | --- | --- |
| `mc-20261207T090340Z-a40450` | v4, main at b3d108e | full | 30 GPT cells completed (luna, sol, astra; 10 each). The 10 DeepSeek cells were refused before sending (`live-preconditions`: the run's authorization record approved only the GPT profiles, so this rerun sent GPT alone). | $3.0509 |
| `mc-smoke-20261207T091443Z-d21d96` | v5, #196 at 64632e9 | smoke | DeepSeek's cell got **HTTP 404** before any model ran (`http-error`), and the profile stopped. The evidence shows the 404 and the refusals that followed. The cause comes from a separate diagnostic that this evidence does not record: comparing free endpoint listings, the keyed one had 54 endpoints and the unauthenticated one 55, so a training filter in the OpenRouter account or workspace privacy settings hid DeepSeek's own endpoint from the key. The owner then allowed training-permitted providers, and the next smoke run reached the endpoint. | none reported |
| `mc-smoke-20261207T104831Z-ed7f11` | v5, #196 at 64632e9 | smoke | Reached DeepSeek's endpoint, identity exact, but **truncated**: no `reasoning_effort` was declared, the response echoed `high` (the model's default), and 15,273 of its 16,000 output tokens were reasoning. | $0.0116 |
| `mc-smoke-20261207T130400Z-e322b7` | v6, a local merge of #196 at 90c911a and #198 at 9c3b061 (06cf893, not pushed) | smoke | Completed, identity exact, 13,078 output tokens. | $0.0099 |
| `mc-20261207T130457Z-3b4b58` | v6, the same local merge | full | 8 completed, **2 truncated** at 16,000 output tokens (16,000 and 15,573 of them reasoning). | $0.0971 |

Total provider-reported cost of the day's runs: about $3.17. For DeepSeek the harness's own dollars are list price ×
reported tokens at the dearest window of the pinned sheet, so they are about twice the provider-reported figure, which
was billed at the off-peak rate.

## Results (full runs)

Correct / total items. "Completed" counts only the cells that returned an answer; "all scheduled" counts every
scheduled cell, a truncated cell scoring zero.

| Profile | Cells | route | gate order | HumanGate | accounting | objects | code trace |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gpt-6-luna-medium | 10 completed | 157/160 (98%) | 157/160 (98%) | 160/160 (100%) | 170/190 (89%) | 18/20 (90%) | 30/30 (100%) |
| gpt-6.1-sol-medium | 10 completed | 160/160 (100%) | 160/160 (100%) | 160/160 (100%) | 190/190 (100%) | 13/20 (65%) | 30/30 (100%) |
| gpt-6-astra-medium | 10 completed | 160/160 (100%) | 160/160 (100%) | 160/160 (100%) | 190/190 (100%) | 15/20 (75%) | 30/30 (100%) |
| deepseek-v4.1-flash-1017-medium, completed cells | 8 of 10 | 128/128 (100%) | 128/128 (100%) | 125/128 (98%) | 137/152 (90%) | 16/16 (100%) | 24/24 (100%) |
| deepseek-v4.1-flash-1017-medium, all scheduled | 10 | 128/160 (80%) | 128/160 (80%) | 125/160 (78%) | 137/190 (72%) | 16/20 (80%) | 24/30 (80%) |

The GPT run's paired per-case differences all have intervals that include 0 or are degenerate; objects (2 cases),
code traces (3) and accounting (5) are nearly uninformative at this size. DeepSeek's v6 full run started later the same UTC day
(2026-12-07), under a different manifest and not interleaved with the GPT run, so its run is not paired with the GPT run.

## Findings that bear on the comparison's settings

- **DeepSeek's reasoning effort is not what was requested.** v6 declares `reasoning_effort: "medium"`, as the GPT
  profiles do, but every v6 call (the smoke and all 10 cells) echoed `low`. The report flags it (flagged, not failed).
  The echo is gateway-reported; whether OpenRouter or DeepSeek maps the setting is not established. With no effort
  declared (v5) the echo was `high`. So DeepSeek's v6 cells did not run at the GPT profiles' nominal effort.
- **16,000 output tokens is too small for DeepSeek here.** Reasoning took 7,945 to 16,000 output tokens per cell, and
  2 of 10 cells ran out. Manifest v7 (PR #199) raises DeepSeek's cap to 32,000; its budget then differs from the GPT
  profiles' 16,000. No v7 result exists yet.
- **A privacy filter can hide an endpoint.** In the d21d96 smoke run OpenRouter answered 404, not a policy error. A
  separate diagnostic (keyed against unauthenticated endpoint listings, not recorded in this evidence) attributed it to
  the account's training filter, which excluded the only endpoint the request pinned; after the owner changed that
  setting, the next run reached the endpoint. The runbook's manifest-v6 section says to check the keyed
  endpoint list before a live run.
- GPT's echoed effort matched the request (`medium`) on all 30 calls, and the harness's dollars matched the
  provider-reported cost exactly.

## Limits

- One frozen synthetic task set (16 policy cases and 3 code traces), 10 cells per profile.
- No model is selected or ranked from this sample.
- DeepSeek's two truncated cells have no scored answer. The "completed" row compares answered cells only; the "all
  scheduled" row counts them as failures, as the protocol records a truncated output.
