# Claude straight to Anthropic's API (host transport)

This lets the Grok host's routing and dispatch path (`hosts/grok/brief_route.py`, `hosts/grok/dispatch.py`) send a
task to a Claude model directly at `https://api.anthropic.com`. It follows the owner's routing decision of
2026-12-06: Claude goes through Anthropic's API, and Grok and every other model stay on OpenRouter.

**Status (honest):** real mode for Claude is unproven live. It is ported onto #188's dispatcher
(`hosts/grok/dispatch.py` real mode: deadline and recheck, outcome classes, settlement, evidence and record bundle)
and tested offline only, against a loopback mock of the Messages API. The paid calls so far did not go through
`dispatch.py`: three one-word `smoke` calls (Haiku, Sonnet and Opus 5.5, 2026-12-06, $0.000275 together), made with this
transport as it was at `ceb5d2e`, before the port; and the smoke calibrations of 2026-12-29 (nine runs, 711 calls,
$9.050454 together). The owner gave an explicit go for each.

A real Claude send is refused today, for two reasons:

- The tracked `tools/live_billing_qualification.json` is unqualified. The owner must supply a host-reviewed record
  (below).
- No tracked policy for `dispatch.py` has a Claude profile. The evidence for one exists since 2026-12-29 (all six models are
  `smoke-qualified`, `docs/evidence/claude-anthropic/`); `calibrate66_claude.py policy` makes a
  policy from the folders of runs under the current protocol version.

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
    - the hash-chained, `flock`ed ledger's primitives (this module's own `reserve()` and `settle()` use them:
      `openrouter.py`'s write only to the OpenRouter ledger);
    - #188's call machinery: one absolute deadline, the bounded pre-send log line and recheck, deadline-tracked
      connections (never via an environment proxy, redirects refused), the bounded body reader.
- **Its own limits: `STOP_AT_USD` $45.00 and `HARD_CAP_USD` $50.00** (the owner's decision, 2026-12-28). They bound the
  spend recorded in **one ledger**, so they hold per account, for every use of it: dispatches as well as the calibration.
  No argument, policy or environment variable raises them. OpenRouter's stay $4.50 and $5.00 in `openrouter.py`. **There
  is no joint cap** (the owner's decision, 2026-12-06), so one user can record up to $49.50 on the two (break test of
  #192, H-7).

## Guarantees (each tested in `tools/test_claude_anthropic.py`)

- **Cold-cache rule** (`CLAUDE.md`, PHASE3 preregistration, PHASE4 live-start packet):
  - The request carries only `model`, one user message and `max_tokens`. These are refused before any reservation
    or request: `cache_control`, `system`, `thinking`, `reasoning`, `temperature`, `tools`, a system message or
    content blocks (A6, C8c).
  - `dispatch.py` folds its instructions into that one user message for a Claude profile (C7b).
  - A reply reporting a nonzero or non-integer `cache_read_input_tokens`, `cache_creation_input_tokens` or `cache_creation`
    is refused by the adapter. It is settled at no less than the worst case and is not a success (A3, C7d).
- **Thinking.** No `thinking` field is sent. Opus 5.5 thinks adaptively by default. Thinking is billed as output
  inside `output_tokens`, which the adapter refuses above `max_tokens`, so the worst case
  (`max_tokens` × output price) covers it (A4). Thinking tokens above output tokens are refused.
- **Money:**
  - **The policy's limits.** With `policy=`, as `dispatch.py` passes it, the calls and the money in this ledger since the
    policy was made count against its `calls-limit`, per-task cap and remaining allowance, under the reservation's lock
    (`openrouter.py` `policy_problem`; review of 2026-12-24, A2).
  - **Reservation.** The worst case is reserved before the call: prompt upper bound × input + `max_tokens` ×
    output, × 1.25, at the policy price. That price must not be below the pinned rate.
  - **Settlement.** Anthropic reports no cost, so a call settles at its tokens × the pinned rate. Haiku's
    long-context tier applies when the reported input passes 100,000 tokens.
  - **Unknown usage.** A refusal, a transport or HTTP error, prompt tokens above the bound, or no tokens reported for
    a prompt or content that is there (A21) settle at no less than the worst case (A1, A5), and a reply the adapter refuses (another model, cache usage) at no less than what its
    readable usage proves either (A10; counts above 10^12 prove nothing). Cache writes count as the higher of
    `cache_creation_input_tokens` and the sum of the parts in `cache_creation` (A10h).
  - **Error bodies.** The usage in an HTTP error's body counts wherever it stands: the body is read as far as a reply is
    (16 MiB). Only its first 12,288 bytes are used for what is shown, and only a shorter body is an explicit rejection
    (A10d). `openrouter.py` (pinned) reads no more than those 12,288 bytes for the usage too: a follow-up.
  - **Limit.** A refused reply that reports server-tool use (such as `web_search_requests`) books no per-request fee,
    because no such price is pinned. This transport sends no tools.
- **Strict replies.** The body is decoded strictly before the adapter reads it: a member named twice anywhere
  (`usage` or a field in it, `stop_reason`, `content`, `model`, `id`), NaN, Infinity or a number too large to be
  finite (`1e400`) refuses the reply. It is not kept, never a success, and settles at the larger of the worst case
  and what any copy of its usage proves, read member by member as `openrouter.py` reads evidence (A10e, A10f, A10g).
  `openrouter.py` itself (pinned) still reads `1e400` as an infinity: a follow-up, not changed here.
- **Sent once.** A connection that breaks after the request went out is never retried: the call may have been billed, so
  it books the worst case (A14). The stop-at holds with several processes at once (A15). Two calls at once in one
  process take turns; one that cannot start before its deadline sends nothing (A18).
- **One host.** No redirect is followed and no proxy setting is read, so the key goes to `api.anthropic.com` only (A17).
- **Named causes.** A reply the adapter refuses says why: "model reported X, requested Y" or "cache usage reported:
  N cache-read / M cache-write tokens" (A10c, C7h, C7d). It stays unresolved.
- **Price file.** A missing, unreadable or malformed `tools/prices-3.json`, or one without the model's rates, refuses
  before anything is reserved, logged or sent (A11); a failure pricing a reply after the send settles at the worst
  case (A11b).
- **Qualification lapse.** The billing qualification is re-validated after the recheck and again as the request is
  opened; a lapse (or any refusal) before the connection opens releases the reservation and raises `RecheckRefused`,
  nothing sent. Once the connection may have carried bytes, the call settles at the worst case, never 0 (A12, A12b).
- **Deadline and recheck.** `chat(deadline_at=, recheck=)` refuses with `RecheckRefused`, nothing sent, where
  `openrouter.py`'s does: a deadline passed before preparing, while the ledger lock is waited for, or before the send,
  and a recheck that returns a reason, fails or does not finish in time (the reservation is then released). A reply
  still arriving at the deadline is cut there and settles at the worst case (A9, A9b, A9c).
- **`stop_reason: "refusal"`** is not a successful dispatch. Its tokens are still settled, its raw `stop_reason` is
  kept, and `dispatch.py` classifies it `content_filtered` (final), not as a contract violation (A5, E1).
- **Any other `stop_reason`** (`tool_use`, `pause_turn`, `stop_sequence`, null or missing, unknown) leaves the
  dispatch unresolved, as an unknown OpenRouter `finish_reason` does (E2).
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
  - Every entry carries `"account": "anthropic-api"`. A Claude call (`claude_anthropic.chat()`) writes only to this
    user's Anthropic ledger and refuses one with any other account's entry, and `dispatch.py` binds each decision to
    its own account's ledger (A6, A6b, C7d, C8d). Since #188, `hosts/grok/openrouter.py`'s `reserve()` and
    `settle()` write only to this user's OpenRouter ledger, so a direct caller that passes it the Anthropic ledger
    (such as the calibration runner given that path) is refused before anything is written (break test of #192,
    H-5, now closed by #188).
  - The `smoke` CLI uses the same per-user ledger by default and refuses another path.
- **Key.** It is read only inside `chat()`: `ANTHROPIC_API_KEY` first, then `Antropic_API`. It is sent only in
  `x-api-key` by the adapter, with `anthropic-version: 2023-06-01`. It is never logged: logs say
  `"x-api-key": "[REDACTED]"`, and the mock records only a sha256 (A1, A1b). The parent's preflight check uses a
  placeholder, never the key.
  - A reply that echoes it is scrubbed on its decoded values, so a key spelled with JSON escapes is still the key,
    and case-insensitively. Model output (the reply's `content`) and the request lose only the whole key.
  - Everything else taken from a reply is scrubbed before it is cut: the reported model, the id, the `stop_reason`,
    counts, `usage` and any other member (names as well as values), the error, the cause, the rejection's error type
    and the kept response headers. It loses every piece of the key 8 or more characters long, in any case. So, but for
    model output and the text of our own request in the log, no such piece reaches the ledger, the request log, the
    record or the report, even when the key straddles a cut (A13) or a text is put together from parts (A23).
    Anthropic's own fixed words (`REPLY_WORDS`, such as `end_turn`, and in header names `anthropic-ratelimit` and
    `request-id`) stay as they are.
  - The scrub decides nothing and loses nothing: success, stop reason, identity, usage and cost are read from the reply
    as it came, and members whose names become equal are kept as `name`, `name (2)`... (A24).
  - The `stop_reason` in the ledger, the log and the record's own field is bounded to 200 characters (A13b).
  - A piece of the key shorter than 8 characters can remain. A fragment of the key in model output, short of the
    whole key, stays as written.
- **Pinned prices.** `tools/prices-3.json` is pinned by sha256 (`PRICES_SHA256`), and the billing qualification
  binds the same bytes. It is `prices-2.json` with three rows more; no older row changed, and `prices-2.json` stays what the
  pilot's tools read. Read from Anthropic's pricing page on 2026-12-29:

  | Model | Input / output per MTok |
  |---|---|
  | Fable 5.2 | $8 / $40 |
  | Opus 5.6 and Opus 5.5 | $4 / $20 |
  | Sonnet 5.6 and Sonnet 5.5 | $2 / $10 |
  | Haiku 5.5 | $0.10 / $0.50 up to 100K prompt tokens; $0.50 / $2.50 above that, for the whole request |

  (A7)
- **Output ceiling.** `max_tokens` never exceeds the qualified `max_output_tokens` (`dispatch.py` caps it).

## What the owner must do before a real Claude call

1. **Billing qualification.** Follow `docs/QUALIFICATION_CAPTURE_RUNBOOK.md`:
   1. Capture `provider-limit`, `rate` and `request-scope` evidence as local files.
   2. Assemble a record like `tools/live_billing_qualification.json`, with:
      - `endpoint: https://api.anthropic.com`;
      - `request_mode: anthropic-messages-plaintext-standard-global-v1`;
      - `price_revision: prices-3` and `price_sha256: b0984787b1cb65d7970c54b6801ea91ad784866824e74da94958226d5173b6f9`;
      - a validity window;
      - per profile: `model_id`, `price_model`, `input_token_ceiling`, `max_output_tokens` (6000 or more for the
        calibration), `bound_kind: provider-enforced-token-ceiling`, and evidence refs of the kinds `provider-limit` and `rate`:

        | Profile | `model_id` | `price_model` |
        |---|---|---|
        | `cloud-C` | `claude-haiku-5-5` | `Claude Haiku 5.5` |
        | `cloud-S` | `claude-sonnet-5-5` | `Claude Sonnet 5.5` |
        | `cloud-O` | `claude-opus-5-5` | `Claude Opus 5.5` |
        | `cloud-S56` | `claude-sonnet-5-6` | `Claude Sonnet 5.6` |
        | `cloud-O56` | `claude-opus-5-6` | `Claude Opus 5.6` |
        | `cloud-F52` | `claude-fable-5-2` | `Claude Fable 5.2` |

      **A record made for `prices-2` is refused now**, also for the three older models: make a new one.
   3. Review the evidence and only then set `qualified: true`.
   4. Run `python tools/qualify_billing.py validate <record> --prices tools/prices-3.json`.
   5. Keep the record outside the repo and pass it with `--anthropic-qualification`.
2. **A Claude profile with evidence.** Gate 2 needs a fingerprint. This means a Claude smoke calibration (next
   section; done on 2026-12-29), or a profile the owner qualifies by other evidence.
3. **An explicit go** for each paid run, with its model, `max_tokens`, worst case and ledger path.

## Claude smoke calibration

The 66 public-smoke tasks that the Grok host has, for six Claude models: Haiku 5.5, Sonnet 5.5, Opus 5.5, Sonnet 5.6, Opus 5.6
and Fable 5.2.

- **Version 1 of the protocol: three runs.** Haiku 5.5, Sonnet 5.5 and Opus 5.5 each have one complete run, of 2026-12-29: 65, 66
  and 66 of 66 passed, all three `smoke-qualified` (`docs/evidence/claude-anthropic/`).
- **Version 2, now: six runs, of the same day.** It adds the three later models; tasks, grader, thresholds, request and `max_tokens` are
  the same. All six have one complete run under it, so that their results have one protocol: Sonnet 5.6 passed 65 of 66, the other
  five 66, all `smoke-qualified`, $7.273755 together. `plan --after` and `policy` take only version 2 runs.

A run gives a model the label `smoke-qualified`, `needs-review`, `not-qualified` or `invalid-run`, never a full
qualification: the tasks have been public in git history.

`calibrate66_claude.py` is the only way to start any part of it. It checks
`hosts/grok/calibration-tasks/PROTOCOL-66-CLAUDE.json` and the 15 files the protocol pins by sha256 (the Grok runner, grader and
ledger code, this transport, the adapter and what it loads, the prices), and runs no other code of this repository than the
bytes it checked. Any change to one of them needs a new protocol version and pin. A pinned Grok file is pinned by both hosts'
protocols. What is read from the repository after that check is data only:

- `MANIFEST.json`, read once and checked against the protocol, and the task files, checked against it;
- `tools/prices-3.json`, checked by sha256 at each use, and `tools/profiles/anthropic.json`, compared with the checked bytes;
- for `policy`, the text `OUTPUT_CONTRACT` of `hosts/grok/dispatch.py`, which is not pinned: it is parsed, never run, and only
  enters the profile's `config-revision`.

### One run per model, in the protocol's order

A run that is cut off spoils only its own model that way. Each `run` line is **paid** and needs the owner's explicit "run",
each time. Before the first: the reviewed billing record and the key (section above), and
`python3 tools/validate_calibration_tasks.py` passed on the private tasks, on the machine of the run.

```bash
C="python3 hosts/claude-anthropic/calibrate66_claude.py"; D=~/claude-calibration-v2; mkdir -p "$D"   # not the folder of older runs
RUN="--qualification /path/to/record.json --request-log $D/requests.jsonl"
# RUN="$RUN --private-dir /path/to/calibration"               # if the private tasks are not in the default folder

$C plan                                                      # offline, no key: read it before each run
$C run --models claude-haiku-5-5  --out "$D/haiku55"  --budget-usd 0.40  $RUN
$C run --models claude-sonnet-5-5 --out "$D/sonnet55" --budget-usd 7.00  $RUN
$C run --models claude-opus-5-5   --out "$D/opus55"   --budget-usd 14.00 $RUN
$C run --models claude-sonnet-5-6 --out "$D/sonnet56" --budget-usd 7.00  $RUN
$C run --models claude-opus-5-6   --out "$D/opus56"   --budget-usd 14.00 $RUN
$C plan --models claude-fable-5-2 --after "$D"/*55 "$D"/*56   # what is left, and what the others measured
$C run --models claude-fable-5-2  --out "$D/fable52"  --budget-usd 27.00 $RUN
```

The block is for bash: zsh does not split `$C` and `$RUN` into words. Start nothing else that spends from this ledger during a
run: near the stop-at, another run's or dispatch's open reservation can stop it.

`--private-dir` names the private tasks. The default is `$HOLDSHORT_PRIVATE_DIR` or, without it,
`/workspace/holdshort-private/calibration`; `run --help` shows it. The path must have no spaces, since `$RUN` is split into words.

`plan --after` and `policy --calibration` take several folders after one flag, as above. If the flag is given twice, only the
last one's folders are read, without a warning.

### What it costs

`plan` prints this from the pinned prices, less what the spend ledger already holds. 79 calls per model: the headroom probe,
66 tasks and 12 repeats, `max_tokens` 6000 each. On an empty ledger:

| Model | Reserved in all (x1.25 margin) | Realistic | Finishes under the $45.00 stop-at? |
|---|---|---|---|
| Haiku 5.5 | $0.33 | $0.03 to $0.11 | yes, always |
| Sonnet 5.5 | $6.69 | $0.57 to $2.16 | yes, always |
| Opus 5.5 | $13.37 | $1.13 to $4.32 | yes, always |
| Sonnet 5.6 | $6.69 | $0.57 to $2.16 | yes, always |
| Opus 5.6 | $13.37 | $1.13 to $4.32 | yes, always |
| Fable 5.2 | $26.75 | $2.27 to $8.65 | yes, always |
| all six, one ledger | $67.20 | $5.70 to $21.73 | not guaranteed; the realistic range fits |

- Before the six runs, with the $1.78 of the first three in the ledger, `plan` said that the six together finish for certain while each
  model's replies average 4,576 output tokens or less. The ledger holds $9.05 now. So `plan` before each run says whether that one is
  certain.
- **"Realistic" is an assumption, made before the runs**: 600 to 2,500 output tokens per call, thinking included. The runs of
  2026-12-29 under version 2 used 758 (Haiku 5.5), 525 (Sonnet 5.5), 619 (Opus 5.5), 417 (Sonnet 5.6), 445 (Opus 5.6) and 1,167
  (Fable 5.2) on average, over the 66 tasks and 12 repeats (`plan --after` counts the short headroom probe too, so its averages are 3 to
  12 lower), and cost $0.04, $0.53, $1.21, $0.45, $0.93 and $4.13.
- The stop-at and the $50.00 hard cap count everything in this user's Anthropic ledger, dispatches included: `plan` says what is left.
- The budgets in the commands above are a little more than what each model reserves in all, so none of them cuts a run off.
- `--budget-usd` limits what this run's own calls may cost. Other runs on the ledger do not change it; the stop-at holds as well.
- A call is sent only while its whole worst case still fits both, then settles at its real tokens. A run that is cut off
  qualifies nothing, and its money is spent.

### What differs from the Grok calibration

Tasks, grader, pass rule, repeat panel and labels are the same; the protocol lists what it changes.

- **Request.** One user message, led by the instructions that Grok gets as a system message. No system prompt, cache,
  thinking, effort or temperature field may be sent, so the models think as they do by default, within `max_tokens`. Grok ran at low
  effort and temperature 0: the two hosts' results are no like-for-like comparison.
- **A reply cut at `max_tokens`** is a model failure and is never graded. `results.json` counts such replies beside the label and by
  category (`cut-replies`), so a model that was cut can be told from one that was wrong.
- **A refusal** (HTTP 200 with `stop_reason: refusal`, often without any content) is a model failure too: never graded, never a pass,
  and still one of the 66. It is counted in `refused-replies`, and the attempt's `detail` has the reason the API gives. It is booked at the
  tokens it reports, although Anthropic does not bill every refusal, so the ledger can only be too high. A known limit: a refusal whose
  usage has `null` in `inference_geo`, `service_tier` or a cache token count, or a field that the adapter does not know, is an invalid call to
  the adapter and stops the run; the model must then be run again.
- **The later three models always think**: it cannot be turned off, and it counts within `max_tokens`. Opus 5.6 and Fable 5.2 need an
  account with 30-day data retention; without it their first call is an HTTP 400, and the run stops there as `invalid-run`.
- **The run stops at the first invalid call** (an HTTP error, another model, cache usage, a malformed reply, an unsettled
  call, a grader crash). The label is `invalid-run` by then, and each such call books its worst case, so a rejected key costs one
  headroom probe's worst case in the ledger, not 79. `stopped` in `results.json` names the call and the reason.
- **A run takes one model**, and `run` refuses more. Until `results.json` says `complete: true`, its label is `not-qualified` or `invalid-run`.
- **No run is resumed.** `--out` must be a new or empty folder; run the model again from the start.

`results.json` is written after every paid reply, before it is graded, and says `complete: true` only at the end. The
folders, and room for the results and for one more reply (space and inodes), are made in `--out` before the first call; once a full disk has
made the run use that room, no further call is paid for. Three gaps are left, as for Grok:

- A run killed between the ledger's entry for a reply and that write: the ledger is right then, `results.json` lacks the reply.
- The spend ledger has no such room. If its own disk fills up during a call, the reply is kept and the call's reservation stays in
  the ledger, but the ledger is refused, and no paid call can start, until a person has repaired it.
- Ctrl-C or SIGTERM in the short moment while the ledger is written can leave it refused in the same way. **Let a run end by itself.**

### The run policy

```bash
$C policy --calibration "$D"/*55 "$D"/*56 "$D/fable52" --out ~/claude-policy.json --workspace ... --tasks ... --actor ... \
  --granted ... --provenance ... --lead-model ... --lead-input-per-mtok ... --lead-output-per-mtok ... --direct-max-tokens ...
```

It takes one or several runs and refuses an incomplete one, one made under another protocol, and a model that is in two of them.
Only `smoke-qualified` puts the category in `qualified-for`. The policy is for `hosts/grok/dispatch.py --real`, whose gates decide as
for any other policy. The prices are the pinned base rates, so a Haiku prompt that may pass 100,000 tokens is refused.

**Data flow.** Only the public prompts and starting files go to Anthropic. Hidden tests, references and overlays stay in the
private store and are graded locally in the sandbox (bubblewrap; without it a run is refused).

## Files

- `claude_anthropic.py`: the transport. Its interface (`chat(..., deadline_at=, recheck=, qualification_path=,
  beside=)`, `snapshot_problem`, `live_price_problem`, `request_problem`, `preflight_problem`, `max_tokens_cap`,
  `success`, ...) is what `dispatch.py` calls; `dispatch.py` checks it at load against its own `NEEDS` entry.
- `claude_anthropic.py plan --model M --max-tokens N` prints the exact one-message smoke request and its worst
  case at the pinned price. It is offline and needs no key. `claude_anthropic.py smoke ...` makes **one paid call**
  with the same request, and needs the owner's go. It refuses in these cases:
  - a `--ledger` other than this user's Anthropic ledger, or a request log inside the repository;
  - `--approved-worst-case-usd` below the computed worst case, or it or `--stop-at` not a positive finite number;
  - an unqualified billing record (the adapter refuses it).

  It exits 0 only for a whole assistant message with text, 4 for a reply cut at `max_tokens`, and 5 for any other
  reply. Exit 5 is also a spend ledger that cannot be read after the call: the result and cost are printed all the
  same, with `ledger-after-micro` as `unreadable` (A19, A20). A whole reply without any text is no success here, while
  `dispatch.py` calls it completed, as it does an empty OpenRouter reply: a follow-up for both providers.
- `calibrate66_claude.py`, `calibrate_claude.py`, `claude_run_policy.py`: the smoke calibration's launcher, runner (with the
  cost plan) and run-policy generator (above).
- `mock_anthropic.py`: a loopback-only Messages API mock for tests. It records requests and keeps only a sha256 of
  `x-api-key`.

`hosts/claude-code/` is unrelated. It is the advisory router for Claude Code sub-agents (subscription windows); it
sends nothing and is unchanged.

## Tests

`python3 tools/test_claude_anthropic.py` and `python3 tools/test_claude_calibration.py` (both in `tools/run_regression.py`) run offline.
They use the loopback mock, a
SYNTHETIC qualification record in a temp folder, an OpenRouter recorder, and dummy keys set only in the test's own
environment.
