# Model comparison: hosted routes to GPT checked (2026-11-29)

The GPT profiles of manifest-v2 (`gpt-6-luna`, `gpt-6.1-sol`, `gpt-6-astra`, reasoning effort medium) have not run.
Arena serves them only on purchased or "all models" credit, and the owner's Arena credit is router-only (HTTP 402
`paid_credits_required` on direct models). This note records a second route that was checked, and why it was not
added as a provider.

## Cheaper Inference (`https://api.cheaperinference.com/v1`)

A hosted, prepaid, OpenAI- and Anthropic-compatible gateway. It is not OmniRoute: its own documentation describes
OmniRoute as a separate open-source gateway that runs locally and can use Cheaper Inference as one upstream.

Checked without spending (free endpoints, 2026-11-29):

| Question | Finding |
| --- | --- |
| Does the key reach `GET /v1/models`? | Yes, HTTP 200, 564 catalog rows. |
| Are the three GPT models listed, with prices? | Yes, `owned_by: OpenAI`, endpoints `/v1/chat/completions`, `/v1/responses`, `/v1/messages`. List rates equal OpenAI's ($0.10/$0.50, $2/$10 and $10/$50 per million input/output tokens); the charged rate is 35% below list. |
| Responses or Chat Completions? | Both are documented; usage follows the OpenAI field names (`usage.input_tokens_details.cached_tokens`, `output_tokens_details.reasoning_tokens`). |
| Who serves a request? | `GET /v1/models/supply` lists 22 candidate sources per GPT model: `primary` and anonymous `network_a` … `network_u`. The gateway ranks "discounted sources" per request by cost and reliability, and retries eligible 429 and 5xx failures on another source before answering. |
| Can a request pin its source? | No. The OpenAPI document (`/openapi.json`) has no request field for it. Its per-request usage records carry `serving_provider` and `route`, both documented as "Always null … withdrawn because it names our supplier". |
| Can the identity be checked? | Only the gateway's `model` echo. The terms say a provider "may return different output from another provider or model version". |
| Other request changes | Optional "techniques" (prompt compression, concise-output instruction, simple-query model routing, exact-match response caching, an output cap) exist. None is enabled on the account, and the per-request opt-in headers would not be sent; responses report them in `x-ci-techniques` and `x-ci-tokens-saved`. |

## Decision: not added

The acceptance test was that the route serves the model directly, with the response's `model` naming it exactly.
Here the serving source is hidden by design: it is one of 22 anonymous sellers, chosen and retried per request, and
the field that would name it is withdrawn. A `model` echo from that gateway is weaker than Arena's gateway-reported
identity, and a paid probe cannot change that. So no paid call was made, and no provider, price sheet or manifest
revision was added.

A review (Fable) reached the same decision. It also flagged two conflicts with the frozen protocol: the gateway's
hidden retries (the protocol declares `retries: none`), and an exact-match response cache, which would break the
independence of the repeats if it were ever enabled.

Results from this route could only be reported apart from the comparison, like the manual ChatGPT arm ("not
comparable"). None are planned.

## What GPT waits for

- **Arena** with direct-model credit: run manifest-v3's GPT and DeepSeek profiles (`tools/comparison/manifest-v3.json`),
  which price Arena's automatic cache writes from `prices-arena-2.json`. manifest-v2 is historical: it backs the
  committed Claude and Gemini evidence and stays byte-identical, but its Arena sheet has no cache-write rate, so
  it under-reserves a GPT run.
- **OpenAI direct:** a manifest revision with the GPT profiles on provider `openai`, prices from OpenAI's pricing
  page on the day of the run, and a qualified `openai` record.
