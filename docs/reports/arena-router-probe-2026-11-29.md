# Arena response shape, checked with two router probes (2026-11-29)

Until now no Arena response had been seen: the harness's Arena transport was tested with synthetic documents only.
The owner approved two calls to Arena's `coding-router-preview`, paid from the router-only promotional credit, to
check the real format before a paid GPT or DeepSeek run. They are not comparison results: the router hides which
model answered, and its cells would be unscored `identity-mismatch`. The calls used the harness's own payload builder,
POST helper and parser, outside the runner, because `arena_transport` refuses router ids before sending. The raw
bodies are kept privately and not committed.

## What was found

| Check | Result |
| --- | --- |
| First attempt (2 calls) | **HTTP 403 at Arena's edge**, Cloudflare error 1010: urllib's default `Python-urllib/3.x` User-Agent is refused. The same key with any other agent gets 200 on `/v1/models`. Nothing was answered or charged. A paid run would have stopped the Arena provider at its first cell. **Fixed:** the transports now send `holdshort-model-comparison/1`. |
| Short prompt, after the fix | `completed`, `model: arena-router`, 20 input and 9 output tokens, answer `{"ok": true}`. Reasoning effort echoed `medium`. |
| Full packet (canonical order) | `completed`, `model: arena-router`, 13,140 input tokens (Anthropic's count for the same packet is 21,112), 8,194 output tokens (5,866 of them reasoning), an 8.7k-character JSON answer. Reasoning effort echoed **`max`** although `medium` was requested. |
| `parse_openai` on both | Counters parsed, `total_tokens` consistent, answer text extracted, `identity-mismatch` raised as designed. No parsing gap. |
| Fields the parser ignores | `usage.cost` and `usage.cost_details` (Arena's own dollar figure: $0.1148 for the packet call), `input_tokens_details.cache_write_tokens` (13,137, inside `input_tokens`), `prompt_cache_retention: "24h"`, `tool_usage`, and twelve reasoning items before the message. |

Router-reported cost of the two calls: about $0.115, from the promotional credit.

## What it means for a direct-model run

- The format is handled. `tools/test_model_comparison.py` (`ArenaResponseShape`) pins it with a synthetic copy of
  the real envelope.
- An echoed effort that differs from the request is flagged in the report, as designed. The router's `max` says
  nothing about how direct models behave. The first direct smoke run shows whether `medium` is kept.
- Arena writes a prompt cache and keeps it for 24 hours. Each cell's prompt opens with its own cell id, so no cell
  shares a cached prefix with another (pinned by a test). A nonzero `cached_input_tokens` still triggers the
  runbook's stop-and-review rule.
- Arena's `usage.cost` is a gateway figure. The harness's dollars stay list price × reported tokens from the pinned
  sheet.
