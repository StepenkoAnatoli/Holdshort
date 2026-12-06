# Claude through OpenRouter (host transport)

This lets the Grok host's routing and dispatch path (`hosts/grok/brief_route.py`, `hosts/grok/dispatch.py`) send a
task to Anthropic's Claude models through OpenRouter. It has the same guarantees as the Grok path, plus the
repository's cold-cache rule.

**Status (honest):** tested offline only. No paid call has been made. No Claude profile is qualified, and no Claude
calibration exists. Every real (paid) run needs the owner's explicit go, each time.

## Design

- **The provider is a property of the profile.** A policy profile already carries `"provider"`. Gate 1
  (`brief_route.gate1`) requires the authorization to name that provider as a destination. `dispatch.py` now
  chooses the real-mode transport from the decided profile's provider:

  | provider | transport | `provider.only` | reported provider |
  |---|---|---|---|
  | `xai` | `hosts/grok/openrouter.py` (unchanged) | `["xai"]` | `xAI` |
  | `anthropic` | `hosts/openrouter-claude/claude_openrouter.py` | `["anthropic"]` | `Anthropic` |

  Any other provider is refused in real mode (`real mode has no OpenRouter transport for provider ...`). Real mode
  also needs the destinations `openrouter` and the decided provider. Mock mode is unchanged.
- **Why a sibling module instead of a provider parameter in `openrouter.py`.** `hosts/grok/openrouter.py` is pinned
  by `PROTOCOL-66.json` (`execution-path-sha256`) and checked by `calibrate66.py` before any paid Grok run.
  Editing it would invalidate the Grok protocol, which is not to be changed. `claude_openrouter.py` therefore loads
  `openrouter.py` as a private module instance and reuses these pieces, without copying or mutating them:
  - integer-microdollar money with the `PRICE_MARGIN` of 1.25;
  - the prompt upper bound;
  - snapshot freshness (24 h);
  - the hash-chained, `flock`ed spend ledger;
  - `STOP_AT_USD` and `HARD_CAP_USD`;
  - the opener that never follows a redirect or a proxy.

  A Grok call and a Claude call can share one spend ledger and one stop-at (test C7d). Only `chat()`, the price
  lookup and the settlement are Claude-specific.
- **Routing between Grok and Claude** is the existing Gates 1-5 walk. The cheapest eligible profile by
  `bound_usd` wins, whichever provider serves it (tests C7-C7c).

## Guarantees (each tested in `tools/test_openrouter_claude.py`)

| Guarantee | Grok (`openrouter.py`) | Claude (`claude_openrouter.py`) |
|---|---|---|
| Provider pinned, no fallbacks | `only: ["xai"]` | `only: ["anthropic"]`: Anthropic's own API. Claude is also served by Vertex, Bedrock, Azure and Claude Platform on AWS, and those are excluded (C1). |
| Identity check | model and `provider == "xAI"` | model and `provider == "Anthropic"`, exact. A dated model id or a lower-case provider fails (C2). |
| Live price at most the snapshot | dearest xAI endpoint | dearest rate on Anthropic's endpoints and the listing, including cache writes and long-context overrides (C6, C6b) |
| Worst case reserved before the call | yes | yes, the same function |
| Integer microdollars, rounded up | yes | yes, the same code |
| Redirects never followed, no proxy | yes | yes, the same opener |
| Key from the environment only, logs redacted | yes | yes (C1) |
| Cache usage is a violation | n/a | yes (C3) |
| Reasoning inside the bound | adds reasoning tokens above completion | budget must be below `max_tokens`; reasoning above completion is a violation (C4, C4b) |

### Cold-cache rule

The rule comes from `CLAUDE.md`, `docs/PHASE3_PREREGISTRATION.md` and `docs/PHASE4_LIVE_START_PACKET.md`.

- **Request.** `request_problem` accepts only `model`, plain-text `user`/`assistant` messages, `max_tokens`,
  `reasoning` and `temperature`. It refuses the following before any reservation (C5):
  - `cache_control`, at the top level or on a message or content block;
  - a `system` field or system message;
  - `tools`;
  - a caller-supplied `provider` or `usage`;
  - a non-Anthropic or variant model id (`:batch`).

  `dispatch.py` folds its instructions into the one user message for a Claude profile, so a Claude call carries no
  system prompt (C7b). A Grok call keeps its system message (C7c).
- **Reply.** Any nonzero or unreadable value in these usage fields is a contract violation:
  - `prompt_tokens_details.cached_tokens` and `cache_write_tokens`;
  - `cache_discount`;
  - `cache_read_input_tokens`, `cache_creation_input_tokens` and `cache_creation`.

  The call settles at the largest of the worst case, (prompt + completion + reasoning) tokens × the bound price, and
  `usage.cost`. It is not a successful call: `contract-ok: false`, the child exits 5, and the content goes to
  `response-content.UNVERIFIED.txt` (C3, C7d).
- **Prices.** The input bound includes the cache-write rates: a 1-hour write costs 2× input. A cache write, if
  one ever happens, can therefore never cost more than the reservation assumed. This makes the Claude bound
  conservative for routing. The price for that is about 2× on the prompt part of `bound_usd`.

### Reasoning (extended thinking)

**What the code does:**

- **Accepted shapes.** Only these `reasoning` shapes are accepted:
  - `{"max_tokens": n}` with 1024 ≤ n < `max_tokens`;
  - `{"effort": e}` with `max_tokens` > 1024;
  - `{"enabled": false}`;
  - each of the above with `exclude`.

  These are refused:
  - `{"enabled": true}` with no budget (adaptive thinking): no documented bound;
  - a budget at or above `max_tokens`;
  - temperature together with thinking (C4b, C8c).
- **Worst case.** prompt upper bound × input + `max_tokens` × output, × 1.25. Thinking is inside `max_tokens`.
- **Settlement.**
  - The cost is the larger of `usage.cost` and tokens × the bound price.
  - Without `usage.cost` the call settles at the worst case. Unlike Grok, it does not fall back to tokens alone.
  - These are violations, settled at no less than the worst case:
    - reasoning tokens above completion tokens;
    - completion or reasoning tokens above the `max_tokens` sent;
    - prompt tokens above the prompt upper bound.
  - (C4)

**Verified** from OpenRouter's docs, read 2026-12-06:

- "Reasoning tokens are considered output tokens and charged accordingly." The Chat Completions example says to
  "subtract `usage.completion_tokens_details.reasoning_tokens` from `usage.completion_tokens`", so reasoning sits
  inside `completion_tokens`.
- "For Anthropic models, `max_output_tokens` must be strictly higher than the reasoning budget."
- Prompt caching for Anthropic needs an explicit `cache_control`, either one top-level field (automatic) or
  per-block breakpoints. The Chat Completions usage fields are `prompt_tokens_details.cached_tokens` and
  `cache_write_tokens`.
- `provider.only` takes provider slugs. A base slug also matches that provider's variants and regions.

**Verified** from a free `GET /api/v1/models` and `/models/<id>/endpoints`, with no key, on 2026-12-06:

- Anthropic's endpoint tag is `anthropic`, and its `provider_name` is `Anthropic`.
- Claude Sonnet 5.5 and Haiku 5.5 are also served by `google-vertex`, `amazon-bedrock`, `azure` and `claude-on-aws`.
- 5-minute and 1-hour cache writes cost 1.25× and 2× input.
- Haiku 5.5 has a long-context override at 100k prompt tokens, at 5× its prices.

**Read from a model summary of the truncated reasoning page** (only partly verified): `reasoning.max_tokens` is
used directly, with a minimum of 1024. An effort budget is `max(min(max_tokens × ratio, 128000), 1024)`, with
ratios 0.1-0.95.

**Assumptions** (not verified; the first approved smoke run must confirm them):

1. **OpenRouter passes `max_tokens` unchanged and never raises it for thinking.** If it did, one call could cost
   more than its reservation. The settlement would still record the full cost (a violation at no less than
   (completion + reasoning) × price), but the stop-at could be passed by that one call.
2. **The reply's top-level `provider` is `Anthropic` and `model` is the requested slug, not a dated id.** If not,
   every call fails the identity check and is settled at the worst case. That fails closed, but it costs money with
   no success.
3. **Nothing is cached without `cache_control`.** If something were, the call is a violation (above).
4. **Claude's tokenizer uses at most one token per UTF-8 byte, plus framing within the 2048 + 32-per-message
   overhead.** A larger reported prompt is a violation (C4).

## Design note: registering a Claude smoke calibration

PROTOCOL-66 is Grok-specific and pinned: its identity is "provider xAI", and its execution path pins
`openrouter.py`. It is **not** edited. A Claude smoke calibration would be registered as follows:

1. **A new protocol file, `hosts/grok/calibration-tasks/PROTOCOL-66-CLAUDE.json`.** It copies PROTOCOL-66's
   content and changes only:
   - **`name` and `version`** (its own);
   - **`identity`**: "every response reports exactly the requested model id and provider Anthropic", plus "no
     cache read or write in usage";
   - **`request`**: the reasoning shape (e.g. `{"max_tokens": 2048}` or `{"effort": "low"}`), no temperature with
     thinking, and no system message;
   - **`budget`**: its own spend cap, under the shared `STOP_AT_USD`;
   - **`execution-path-sha256`**: the Grok entries for `sandbox_grade.py` and `calibration_store.py`, plus
     `claude_openrouter.py`, `hosts/grok/openrouter.py` (which it loads), and the Claude runner and run-policy
     generator.

   It keeps the same `task-manifest-sha256` (the same 66 public-smoke tasks), the same grader (`sandbox_grade.py`,
   the same pin), the same outcome classes, repeat panel, per-category thresholds and no-silent-retry rule.
2. **A Claude runner and launcher.** `openrouter_calibrate.py` and `openrouter_run_policy.py` hard-code xAI (the
   identity text, `provider: "xai"`, `OR.chat`) and are pinned. So a Claude run needs:
   - a sibling runner (`calibrate_claude.py`) that calls `claude_openrouter.chat`;
   - a launcher (`calibrate66_claude.py`) that pins `PROTOCOL-66-CLAUDE.json` by sha256 and executes only the
     verified bytes, as `calibrate66.py` does;
   - a run-policy generator that writes `provider: "anthropic"` profiles and Claude live prices.

   None of these exist yet. They belong in their own PR, with the protocol file.
3. **Data flow.** Only the public-smoke prompts and starting files go to Anthropic via OpenRouter. Hidden tests,
   references and injection overlays stay in the private store and are graded locally in the sandbox, exactly as
   for Grok.

**What the owner must approve before any Claude run:**

1. The protocol text, and its sha256 pinned in the launcher.
2. The model list, e.g. `anthropic/claude-haiku-5.5` and `anthropic/claude-sonnet-5.5`.
3. The reasoning setting.
4. The budget, and the shared spend ledger it counts against.
5. The authorization destinations `openrouter` and `anthropic`.
6. Confirmation that the cold-cache rule holds: no `cache_control` is sent, and cache usage is a violation.
   Under this rule, warm-prefix credit stays unavailable until a cache-accounting amendment is ratified.
7. An explicit go for that paid run.

A Claude profile becomes eligible for routing only when its calibration says `smoke-qualified`, as for Grok.

## Relation to `hosts/claude-code/`

`hosts/claude-code/` is an advisory router for Claude Code sub-agents (subscription usage windows, Node). It
sends nothing and is unchanged. This directory is the paid OpenRouter API path.

## Tests

`python3 tools/test_openrouter_claude.py` (in `tools/run_regression.py`) runs offline. The transport is patched,
live prices come from a fake catalogue, and the subprocess cases are refused before any request is built.
