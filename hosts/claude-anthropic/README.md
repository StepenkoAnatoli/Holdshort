# Claude straight to Anthropic's API (host transport)

This lets the Grok host's routing and dispatch path (`hosts/grok/brief_route.py`, `hosts/grok/dispatch.py`) send a
task to a Claude model directly at `https://api.anthropic.com`. It follows the owner's routing decision of
2026-12-06: Claude goes through Anthropic's API, and Grok and every other model stay on OpenRouter.

**Status (honest):** tested offline only, against a loopback mock of the Messages API. No paid call has been made.

A real Claude send is refused today, for two reasons:

- The tracked `tools/live_billing_qualification.json` is unqualified. The owner must supply a host-reviewed record
  (below).
- No Claude profile has calibration evidence for Gate 2.

Every paid run needs the owner's explicit go, each time.

## Design

- **The provider is a property of the profile.** `dispatch.py` picks the real-mode transport from the decided
  profile's `provider` (`TRANSPORTS`). Any other provider is refused.

  | provider | transport | base URL (`--base-url`) | destinations | key | spend ledger |
  |---|---|---|---|---|---|
  | `xai` | `hosts/grok/openrouter.py` (unchanged) | `https://openrouter.ai/api/v1` | `openrouter`, `xai` | `OPENROUTER_API_KEY` | this user's `~/.local/state/holdshort/grok/spend.jsonl` |
  | `anthropic` | `hosts/claude-anthropic/claude_anthropic.py` | `https://api.anthropic.com` | `anthropic` | `ANTHROPIC_API_KEY`, else `Antropic_API` | this user's `~/.local/state/holdshort/anthropic/spend.jsonl` |

- **Routing.** A brief is routed between Grok and Claude profiles by the existing Gates 1-5: the cheapest eligible
  bound wins (tests C7-C7c).
- **What is reused, unchanged:**
  - `tools/dispatch_adapter.py`, the Row-4 contract:
    - api.anthropic.com only, stdlib urllib, redirects refused;
    - the one request shape: a single plain-text user message, `max_tokens`, `service_tier: standard_only`,
      `inference_geo: global`, `stream: false`;
    - the model identity check;
    - the usage checks, which refuse cache, server-tool, tier, region and over-ceiling usage;
    - the billing qualification (`tools/billing_qualification.py`), checked before every send.
  - `hosts/grok/openrouter.py`, loaded privately and never mutated (it is pinned by PROTOCOL-66):
    - integer microdollars;
    - the prompt upper bound and `PRICE_MARGIN` (1.25);
    - the hash-chained, `flock`ed ledger;
    - `STOP_AT_USD` $4.50 and `HARD_CAP_USD` $5.00. These bound the spend recorded in **one ledger**, so they hold
      per account. **The owner's decision (2026-12-06): separate caps, no joint cap.** The Anthropic ledger and the
      OpenRouter ledger each have their own $5.00 hard cap and $4.50 stop-at, so one user can record up to $4.50 on
      each, $9.00 in all (break test of #192, H-7).

## Guarantees (each tested in `tools/test_claude_anthropic.py`)

- **Cold-cache rule** (`CLAUDE.md`, PHASE3 preregistration, PHASE4 live-start packet):
  - The request carries only `model`, one user message and `max_tokens`. These are refused before any reservation
    or request: `cache_control`, `system`, `thinking`, `reasoning`, `temperature`, `tools`, a system message or
    content blocks (A6, C8c).
  - `dispatch.py` folds its instructions into that one user message for a Claude profile (C7b).
  - A reply reporting a nonzero or non-integer `cache_read_input_tokens`, `cache_creation_input_tokens` or `cache_creation`
    is refused by the adapter. It is settled at the worst case and is not a success (A3, C7d).
- **Thinking.** No `thinking` field is sent. Opus 5.5 thinks adaptively by default. Thinking is billed as output
  inside `output_tokens`, which the adapter refuses above `max_tokens`, so the worst case
  (`max_tokens` × output price) covers it (A4). Thinking tokens above output tokens are refused.
- **Money:**
  - **Reservation.** The worst case is reserved before the call: prompt upper bound × input + `max_tokens` ×
    output, × 1.25, at the policy price. That price must not be below the pinned rate.
  - **Settlement.** Anthropic reports no cost, so a call settles at its tokens × the pinned rate. Haiku's
    long-context tier applies when the reported input passes 100,000 tokens.
  - **Unknown usage.** A refusal, a transport or HTTP error, or prompt tokens above the bound settle at no less than
    the worst case (A1, A5).
- **`stop_reason: "refusal"`** is not a successful dispatch. Its tokens are still settled (A5).
- **`stop_reason: "max_tokens"`** (a reply cut at the limit) is **incomplete**, not a success. This is the owner's
  decision of 2026-12-06.
  - Its true cost (tokens × the pinned rate) is settled, and the ledger's settle entry records `incomplete`.
  - `dispatch.py --real` exits 7 and files the text as `response-content.INCOMPLETE.txt`, and its report prints
    `INCOMPLETE`.
  - `smoke` exits 4.
  - Tests: A5e, C7g.
- **Its own account, one ledger per user (break test BT4).** The Anthropic account is funded separately from
  OpenRouter, so its spend ledger is its own: `<home>/.local/state/holdshort/anthropic/spend.jsonl`, beside the
  OpenRouter ledgers' `grok/` directory. `<home>` comes from the password database. The directory is 0700 and the
  files 0600, never opened through a symlink.
  - `dispatch.py --real` uses only that file for a Claude decision. A given `--spend-ledger` must be that file; the
    other account's ledger or any other path is refused (C7d).
  - The replay ledger (`grok/decisions-used.txt`) is one per user for both providers.
  - Reservations also carry `"account": "anthropic-api"`. A Claude call (`claude_anthropic.chat()`) refuses a
    ledger with any other account's entry, and `dispatch.py` refuses to put an OpenRouter call into an Anthropic
    ledger (A6, C7d). `hosts/grok/openrouter.py`'s `chat()` itself does not check the account (it is pinned by
    PROTOCOL-66): a direct caller that passes the Anthropic ledger to it, such as the calibration runner given that
    path, writes OpenRouter entries there, after which Claude calls refuse that ledger until it is repaired (break
    test of #192, H-5).
  - The `smoke` CLI uses the same per-user ledger by default and refuses another path.
- **Key.** It is read only inside `chat()`: `ANTHROPIC_API_KEY` first, then `Antropic_API`. It is sent only in
  `x-api-key` by the adapter, with `anthropic-version: 2023-06-01`. It is never logged: logs say
  `"x-api-key": "[REDACTED]"`, and the mock records only a sha256 (A1, A1b). The parent's preflight check uses a
  placeholder, never the key.
- **Pinned prices.** `tools/prices-2.json` is pinned by sha256 (`PRICES_SHA256`), and the billing qualification
  binds the same bytes. The owner's figures match it with no mismatch:

  | Model | Input / output per MTok |
  |---|---|
  | Opus 5.5 | $4 / $20 |
  | Sonnet 5.5 | $2 / $10 |
  | Haiku 5.5 | $0.10 / $0.50 up to 100K prompt tokens; $0.50 / $2.50 above that, for the whole request |

  (A7)
- **Output ceiling.** `max_tokens` never exceeds the qualified `max_output_tokens` (`dispatch.py` caps it).

## What the owner must do before a real Claude call

1. **Billing qualification.** Follow `docs/QUALIFICATION_CAPTURE_RUNBOOK.md`:
   1. Capture `provider-limit`, `rate` and `request-scope` evidence as local files.
   2. Assemble a record like `tools/live_billing_qualification.json`, with:
      - `endpoint: https://api.anthropic.com`;
      - `request_mode: anthropic-messages-plaintext-standard-global-v1`;
      - `price_revision: prices-2` and `price_sha256: 8373519c39e6075bd9d223648c058785c302e9fffa728e153e58bd10ad2e96c4`;
      - a validity window;
      - per profile (`cloud-C` Haiku, `cloud-S` Sonnet, `cloud-O` Opus): `input_token_ceiling`,
        `max_output_tokens` and evidence refs.
   3. Review the evidence and only then set `qualified: true`.
   4. Run `python tools/qualify_billing.py validate <record>`.
   5. Keep the record outside the repo and pass it with `--anthropic-qualification`.
2. **A Claude profile with evidence.** Gate 2 needs a fingerprint. This means a Claude smoke calibration (next
   section), or a profile the owner qualifies by other evidence.
3. **An explicit go** for each paid run, with its model, `max_tokens`, worst case and ledger path.

## Design note: registering a Claude smoke calibration

PROTOCOL-66 is Grok-specific and pinned (identity "provider xAI"; its execution path pins `openrouter.py`). It is
not edited. A Claude smoke calibration would be registered as follows:

1. **A protocol file of its own, `hosts/grok/calibration-tasks/PROTOCOL-66-CLAUDE.json`.** It copies PROTOCOL-66
   and changes only:
   - `name` and `version`;
   - `identity`: the requested model id from Anthropic's API, and no cache read or write;
   - `request`: one user message, no system and no thinking field;
   - `budget`: against the Anthropic ledger;
   - `execution-path-sha256`: `sandbox_grade.py` and `calibration_store.py` as pinned now, plus
     `claude_anthropic.py`, `tools/dispatch_adapter.py`, `hosts/grok/openrouter.py` (money and ledger), and the
     Claude runner and run-policy generator.

   It keeps the same `task-manifest-sha256` (the same 66 public-smoke tasks), the same grader and pin, and the same
   outcome classes, repeat panel, thresholds and no-silent-retry rule.
2. **A Claude runner and launcher.** `openrouter_calibrate.py` and `openrouter_run_policy.py` are pinned and
   xAI-specific, so a Claude run needs:
   - `calibrate_claude.py`, calling `claude_anthropic.chat`;
   - `calibrate66_claude.py`, which pins the new protocol by sha256 and runs only verified bytes;
   - a run-policy generator writing `provider: "anthropic"` profiles at the pinned prices.

   These belong in their own PR, with the protocol file.
3. **Data flow.** Only the public-smoke prompts and starting files go to Anthropic. Hidden tests, references and
   overlays stay in the private store and are graded locally in the sandbox, as for Grok.

**The owner approves:**

- the protocol text and its pin;
- the models;
- `max_tokens`;
- the budget and the Anthropic ledger path;
- the destination `anthropic`;
- the cold-cache confirmation;
- an explicit go for the run.

## Files

- `claude_anthropic.py`: the transport. Its interface (`chat`, `snapshot_problem`, `live_price_problem`,
  `request_problem`, `preflight_problem`, `max_tokens_cap`, `success`, ...) is what `dispatch.py` calls.
- `claude_anthropic.py plan --model M --max-tokens N` prints the exact one-message smoke request and its worst
  case at the pinned price. It is offline and needs no key. `claude_anthropic.py smoke ...` makes **one paid call**
  with the same request, and needs the owner's go. It refuses in these cases:
  - a `--ledger` other than this user's Anthropic ledger, or a request log inside the repository;
  - `--approved-worst-case-usd` below the computed worst case;
  - an unqualified billing record (the adapter refuses it).
- `mock_anthropic.py`: a loopback-only Messages API mock for tests. It records requests and keeps only a sha256 of
  `x-api-key`.

`hosts/claude-code/` is unrelated. It is the advisory router for Claude Code sub-agents (subscription windows); it
sends nothing and is unchanged.

## Tests

`python3 tools/test_claude_anthropic.py` (in `tools/run_regression.py`) runs offline. It uses the loopback mock, a
SYNTHETIC qualification record in a temp folder, an OpenRouter recorder, and dummy keys set only in the test's own
environment.
