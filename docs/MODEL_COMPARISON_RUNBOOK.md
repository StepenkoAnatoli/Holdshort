# Model comparison runbook (issues #57-#61)

Status: **offline harness complete; no live run has happened.** Everything in
this repository is tested with mock transports only. Every authorization record
ships `unqualified`. `manifest-v1.json` is deliberately not live-ready (unpriced
OpenAI and Gemini rows, unresolved Gemini and local profiles).
`manifest-v2.json` is the live candidate: the GPT profiles and an open-weight
model run through Arena with priced rows, the Claude profiles through
dispatch_adapter, and Gemini as `gemini-3.6-flash` through gemini_adapter. It ran
the Claude and Gemini arms on 2026-11-29 and stays byte-identical, since that
evidence pins it. `manifest-v3.json` is v2 with the Arena profiles priced from
`prices-arena-2.json`, which adds Arena's cache-write rates. Arena direct-model
credit did not arrive, so **the paid GPT and DeepSeek run uses
`manifest-v4.json`**: the same four profiles through OpenRouter, each pinned to
its model's maker (section 1, "manifest-v4"). A live comparison needs the owner's steps below. Passing CI or this
runbook's dry run is not authorization to spend.

## What the harness does

| Piece | File | Role |
| --- | --- | --- |
| Task set | `tests/fixtures/model-comparison/tasks-v1.json` | 16 new policy cases (U01-U16) and 3 code traces (T01-T03): every route, gates 1-4, HumanGate set and unset, reservation arithmetic, a Brief and a SpeculativeSet |
| Sealed answer key | `tests/fixtures/model-comparison/answer-key-v1.json` | separate file, pinned by sha256 in the manifest; the runner reads it only to score, and refuses any prompt that carries key material |
| Trial manifests | `tools/comparison/manifest-v1.json`, `tools/comparison/manifest-v2.json`, `tools/comparison/manifest-v3.json`, `tools/comparison/manifest-v4.json`; the router exhibit `tools/comparison/manifest-router-1.json` | profiles and settings, 5 repeats, 2 order conditions, the derived schedule, run limits, price sheets; frozen by digest; the gate checks each |
| Runner | `tools/comparison_runner.py` | dry run by default; `--live` sends one fresh-context request per cell |
| Transports | `tools/comparison_transports.py` | OpenAI Responses API, Arena (the same Responses payload at `api.arena.ai`), OpenRouter (the same payload at `openrouter.ai`, one first-party provider pinned), Anthropic through `tools/dispatch_adapter.py`, Gemini through `tools/gemini_adapter.py`, an OpenAI-compatible local endpoint |
| Scorer | `tools/comparison_packet.py` | route, gate order, HumanGate, accounting, objects (Brief, SpeculativeSet) and code traces, counted separately |
| Report | `tools/comparison_report.py` | per-profile variation, case-clustered intervals (t over the case means) beside a response-level interval (t over each scored cell's proportion, labelled with its n; it keeps the correlation inside one response that the case-clustered interval ignores), the pooled Wilson interval (labelled pooled), paired per-case differences, sample-size limits with the run's own case counts, usage, dated dollars; never names a winner |
| Authorization records | `tools/comparison/authorizations/{openai,arena,openrouter,anthropic,gemini,local}.json` | one per provider, bound to one manifest digest; all `unqualified` |
| OpenRouter price sheet | `tools/openrouter_prices.py` | reads `GET /api/v1/models/<id>/endpoints` (public, no key) into a price sheet: the pinned provider's standard endpoint only |
| Tests | `tools/test_model_comparison.py`, `tools/test_openrouter_comparison.py` | synthetic only, in the regression gate, with a guard-removal proof per guard |

The published pilot's cases (S-, X-, N- and C-series) are not reused. The new
cases are public once committed, so they are unseen only by a contestant that
cannot read this repository: the API transports give a contestant the packet
and nothing else.

## 1. Prepare a live-ready manifest

`tools/comparison/manifest-v2.json` is frozen and ready. It keeps v1's task
set, key, repeats, order conditions and protocol, and changes five things:

- Gemini is resolved (the owner approved it; the lead chose the model):
  `gemini-3.6-flash`, `max_output_tokens` 16000, thinking at the model default
  counted as output, priced from `tools/comparison/prices-gemini-2.json`
  (revision `gemini-api-pricing-2026-11-29`: $0.75 input and $3.75 output per
  million tokens, the paid-tier rates from
  https://ai.google.dev/gemini-api/docs/pricing as fetched on 2026-11-29). The
  owner's key is on the free tier, so the expected cost is $0; the row is the
  worst-case guard. The rates double on 2027-01-01: re-check the row after that
  date. Not `gemini-3.5-flash`, which answered as `gemini-3.6-flash` (an
  alias); the adapter refuses any other `modelVersion`. v1's unpriced
  `prices-gemini.json` is unchanged;

- the three Claude profiles' `max_output_tokens` is 16000 (v1: 8000), the GPT
  profiles' ceiling. dispatch_adapter sends no `thinking` field, so Claude Opus,
  Sonnet and Haiku 5.5 run their default (adaptive) thinking, which counts as
  output within `max_tokens`; 8000 left less room for the answer than GPT has.
  The Anthropic billing qualification record must allow 16000 output tokens for
  each Claude profile, or every Claude cell is refused before it is sent;

- `run_limits.max_wall_seconds` is 28800, so all 80 cells fit at the 300-second
  per-call timeout (v1's 14400 stops the plan after 48 cells that each take the
  full timeout), and `max_usd` is 27, the smallest whole dollar over the new
  worst case. v2 was refrozen for these on 2026-11-29, before any run or
  qualified authorization used an earlier digest; its notes record both;

- the three GPT profiles run through Arena (`provider: "arena"`), with the same
  models and settings (`reasoning_effort` medium, `max_output_tokens` 16000);
- the open-weight arm (#60) is `deepseek-v4p1-flash-1017` through Arena, in
  place of the unresolved local profile. Arena serves it, so its weights,
  quantization, runtime and hardware are not observable: this measures a hosted
  open-weight model, not local execution.

Its prices are `tools/comparison/prices-arena.json` (revision
`arena-dashboard-2026-11-29`), copied from the Arena dashboard's Models page.
**Re-check them on the dashboard before going live**; a changed rate is a new
sheet revision and a new manifest. The worst case the runner reserves for the
whole schedule is in the manifest's notes: about $17.11 for Arena, $8.44 for
Anthropic and $1.04 for Gemini (a paid-tier guard; the owner's free-tier key is
expected to cost $0), $26.58 in all, under `max_usd` 27 (and under the $50 Arena
and $18 Anthropic budgets).

### manifest-v3: Arena's cache writes (the paid GPT run)

The live probe of 2026-11-29 showed that Arena writes its prompt cache
automatically, although the harness sends no caching field: of the packet's
13,140 input tokens, 13,137 came back as `input_tokens_details.cache_write_tokens`
(30-minute TTL), and Arena's `usage.cost` billed them at the cache-write rate,
1.25x input for the GPT models. v2's sheet lists no write rate, so it under-prices
those tokens and under-reserves. `tools/comparison/manifest-v3.json`
(`df9f4962a60688abd5e83272bc59fe71f4b974841a43757acd31ed850454ea0b`) is v2 except:

- the four Arena profiles price from `tools/comparison/prices-arena-2.json`
  (revision `arena-dashboard-2026-11-29b`), which adds `cache_write_rate_per_mtok`:
  0.125, 2.50 and 12.50 for `gpt-6-luna`, `gpt-6.1-sol` and `gpt-6-astra`.
  DeepSeek lists a cache-read price and no write price, so its write rate is its
  input rate (0.30), as the row's `cache_write_note` says;
- `run_limits.max_usd` is 29 (v2: 27): each call now reserves its input bound at
  max(input rate, cache-write rate), so the worst case is Arena $18.87, Anthropic
  $8.44 and Gemini $1.04, $28.35 in all, and 27 would stop the plan before its
  last cells;
- `run_limits.max_output_tokens` is 1280000 (v2: 1000000), the schedule's 80 cells
  x 16000. `freeze` and `check` now refuse a limit below the sum of every scheduled
  cell's `max_output_tokens`, for every manifest but v1, v2 and router-1, which
  are exempt by their digests (`OUTPUT_LIMIT_EXEMPT`) and unchanged. v3 was refrozen in place for this before any run or qualified
  authorization used it (previous digest
  `a4467f0a8c5b45a31e359e4115ac8269b754d79bef10aca1dc29e385fe89f21f`; its notes
  record it), and so was the held-out manifest (1120000 for 70 cells; previous
  digest `d669a079fbf40526bd4f5d34f5d2e15f8f2ed7401e6f107f32d5ab9dc0f40b51`, now
  `0f2be68f622e1b715f386f61c68e383677fb8eb5127abd414aac989649a65e53`).

What the harness records: each cell's `cache_write_input_tokens` (a subset of
input, in the journal, `cells.jsonl` and the report), priced at the row's
cache-write rate (at the input rate, with a note, for a row that lists none), and
Arena's own `usage.cost` as `provider_reported_cost_usd`. The report prints, per
profile, the harness-computed cost against the provider-reported one as a
reconciliation line. Cache **reads** (`cached_tokens`) are unchanged: counted,
billed at the full input rate with no warm-prefix credit, and a stop-and-review
flag (section 6). Use `manifest-v3.json` in place of `manifest-v2.json` in the
commands below for the GPT run, and bind the Arena authorization records to its
digest.

Router models (`coding-router-preview`, `claude-coding-router-preview`, any id
ending in `router-preview`, and `arena-router`) are refused as profiles: a
router answers as `arena-router` and hides which model served the request. The
one exemption is the black-box exhibit described under "Router black-box
exhibit" below, which is never a comparison profile.

To change the plan, make a new file. A frozen manifest is never edited in place
(the digest check refuses it, and an authorization record approves one digest):

1. Copy the current manifest to the next version, for example
   `tools/comparison/manifest-v3.json`. Set `manifest_id` to a new id,
   `status` to `draft`, and `frozen_at`, `schedule_sha256` and `manifest_sha256`
   to `null`. Add a gate entry for it in `tools/run_regression.py`.
2. **Prices.** For a changed rate or a new model, copy current list rates (USD
   per million tokens) into a new sheet with a new `revision`, the source in
   `bounds_source`, and the profile ids as row ids. Each row's `model` must be
   its profile's `model` (freeze and check refuse a row priced for another
   model; an Anthropic profile uses its `adapter_profile` row of
   `tools/prices-2.json`, whose display name is compared in id form). Point
   `price_sheets` and each profile's `price.sheet` at it, with `"sha256": null`. Direct OpenAI
   profiles (`provider: "openai"`) need such a sheet; v1's is an unpriced
   template.
3. **Claude profiles.** Keep or drop `claude-sonnet-5-5`, `claude-opus-5-5`,
   `claude-haiku-5-5`. Their prices come from `tools/prices-2.json`. Each
   profile's `max_output_tokens` must not exceed the qualified ceiling in
   `tools/live_billing_qualification.json` (step 3; v2 needs 16000 for each
   Claude profile, since its default adaptive thinking counts as output), and
   that record's input
   ceiling must cover the prompt (about 58,000 UTF-8 bytes, roughly 15,000 tokens).
4. **Gemini.** Resolve the model id from current provider documentation. Rename
   the profile (for example `gemini-<model>`), set `model`, `identity_status:
   "pinned"`, a priced row in a new Gemini sheet, and `"sha256": null` for it.
   Only `max_output_tokens` and `temperature` are modeled: the adapter refuses
   `thinkingConfig`, so thinking runs at the model default.
5. **Local / open-weight (#60).** Choose a model the host can run. Set `model` to
   the id the server reports, `identity_status: "pinned"`, and every `local`
   field: `artifact` (repository and file), `artifact_sha256` (of the weights
   file), `quantization`, `runtime`, `runtime_version`, `context_limit` (must
   exceed the prompt plus `max_output_tokens`), `hardware` and
   `tool_output_config`. Keep weights and machine logs out of the repository.
   Or remove the profile.
6. Adjust `run_limits` if needed: `max_calls` must cover the schedule (profiles x
   order conditions x repeats), `max_output_tokens` the sum of every scheduled
   cell's `max_output_tokens` (freeze refuses less), `max_usd` caps the whole run,
   and `per_call_timeout_s` bounds each request.
7. Freeze and check:

   ```bash
   python tools/comparison_manifest.py freeze --manifest tools/comparison/manifest-v3.json
   python tools/comparison_manifest.py check --manifest tools/comparison/manifest-v3.json
   ```

   `freeze` fills every `null` pin from the current files and prints the
   `manifest_sha256`. Commit the manifest and sheets. Any later edit refuses with
   "manifest changed after freeze".

### manifest-v4: GPT and DeepSeek on OpenRouter

The owner chose OpenRouter on 2026-11-30 for the GPT and DeepSeek arms.
`tools/comparison/manifest-v4.json`
(`8ab184c63134935278c08e95b9369fbae06f0ba8d33a94dba4b410f4af36bd29`) keeps v3's
task set, key, repeats, order conditions, schedule seed and protocol, and
schedules only the four `openrouter` profiles (40 cells; Claude and Gemini ran on
v2):

| Profile | Model | Pinned provider (`route.only`) | Rates per Mtok (in / out / cache write) |
| --- | --- | --- | --- |
| `gpt-6-luna-medium` | `openai/gpt-6-luna` | `openai` | 0.10 / 0.50 / 0.125 |
| `gpt-6.1-sol-medium` | `openai/gpt-6.1-sol` | `openai` | 2 / 10 / 2.50 |
| `gpt-6-astra-medium` | `openai/gpt-6-astra` | `openai` | 10 / 50 / 12.50 |
| `deepseek-v4.1-flash-1017` | `deepseek/deepseek-v4.1-flash-1017` | `deepseek` | 0.30 / 1.20 / 0.30 |

The rates are `tools/comparison/prices-openrouter.json` (revision
`openrouter-endpoints-2026-11-30`). On 2026-11-30 DeepSeek's own endpoint
listed $0.30/$1.20 as its base rate, with time-of-day overrides at $0.15/$0.60
(weekends and some weekday UTC windows). By 2026-12-06 the listing had been
restated: base $0.15/$0.60, with two weekday windows (01:00-04:00 and
06:00-10:00 UTC, Monday to Friday) at $0.30/$1.20. `tools/openrouter_prices.py` prices a row at its **dearest
window**, rate by rate: the worst case at any hour, which is what the runner
reserves and prices. No credit is claimed for a cheaper window, so a DeepSeek
call outside the peak windows is priced at up to twice what it is billed (the
billed figure is `provider_reported_cost_usd`). When a window raises a rate the
listed base is kept as `listed_base`. The dearest window, $0.30/$1.20, equals
the pinned row, so v4 stands. Every cheaper third-party host of this model is
quantized (fp4, fp8, mxfp4). The GPT rows carry OpenAI's long-context rates as
`long_context` (2x input, 1.5x output, from 272,000 prompt tokens); this prompt
is far below that. `tools/openrouter_prices.py` refuses a quantized endpoint, a
discount, an override that is neither long-context pricing nor a readable
time-of-day window, any time-of-day window beside long-context pricing (how
the two combine is not listed, and a window below the base can still exceed the
long-context rate), a window above the base or a long-context override that does
not restate a listed cache-write price, a recognized additive fee (`request`,
`image`, `image_output`, `audio`, `input_audio_cache`, `internal_reasoning`,
`web_search`) that is not zero, any other pricing field or condition besides the input,
output, cache-write and cache-read rates and the window or long-context
conditions whatever its value, and a cache-read rate above the row's lowest input
rate. Every OpenRouter request disables each plugin id OpenRouter's plugins
page names, `plugins: [{"id": "web", "enabled": false}, {"id":
"response-healing", "enabled": false}]`, its documented per-request disable of a
default plugin; it carries no tools or `web_search_options`, and a search variant
such as `:online` is no model id. The other plugins on that page (PDF inputs,
context compression, Alignment, Armor, the Pareto router) have no documented id,
an administrator-enforced default ("Prevent overrides") blocks a request's
disable, and no API reads plugin settings, so:

- a nonzero `web_search` price still refuses (fail closed). xAI's listing (read
  2026-12-06) lists one, so Grok cannot be priced until the owner decides
  otherwise;
- the OpenRouter authorization record must carry `plugin_free_workspace`:
  `{"workspace_id": "<the run key's workspace>", "checked_at": "<instant>"}`,
  the owner's statement that no plugin default, enforced or not, is on in that
  workspace (Settings > Plugins). It is run-scoped: `checked_at` must be at most
  24 hours before now and not after it, so it is written for each run (the run's
  `max_wall_seconds` is 8 hours). Without it no OpenRouter cell is sent; another
  provider's record may not carry it;
- in a live run, before the first OpenRouter cell, the runner reads the run
  key's own record (`GET https://openrouter.ai/api/v1/key`, no model call), once
  per run; `preflight` without `--live` makes no network call and lists these
  key checks as `unverified`. The key's credit limit is a backstop, not a hard
  cap (OpenRouter's own measured example overshot a key limit before refusing a
  request): `limit` must be set (null is unlimited), above 0 and no higher than
  the authorization's `spend_allowance_usd`, and `limit_reset` must be null (a
  resetting limit is no backstop). It is checked against the record charged at
  the reservation as well as the cell's checks. When the read
  carries a `workspace_id` it must equal the statement's; OpenRouter documents
  that field only in a sample response, so when it is absent a public task set
  runs on the statement alone and a private set refuses. A failed read refuses;
- a cell whose provider-reported `usage.cost` is above its list-rate charge by
  more than rounding ($0.000001 plus one part in a million) settles at the
  reported figure (spend basis `provider-reported-over-list`, cost check
  `over-list`), is kept unscored, and stops every OpenRouter profile of the run;
- a sent cell with no reported cost (an answer without `usage.cost`, an HTTP
  error answer, a connection cut after sending, or a call interrupted and found
  on resume) is unreconciled (cost check `unknown`, reason
  `provider-cost-unknown`): its spend is the list-rate figure or the kept
  reservation, which may understate a charge, so every OpenRouter profile of the run stops pending
  reconciliation against OpenRouter's activity log. An HTTP status means the
  request was sent, and OpenRouter's pricing FAQ says an erroring attempt "is
  not charged for its model tokens" but "auxiliary services that already ran,
  such as web search or file parsing, may still be billed". Only a cell refused
  before its request left is exempt.

How spend is bounded, honestly: the admission bound is the runner's own. Before
each call it reserves the call's worst case at the row's list rates against the
authorization's allowance, and the plugin disables and the owner's statement
are there so nothing outside the row's pricing is billed. After the call the
reported cost is reconciled. An excess (`over-list`) or unknown cost stops every
OpenRouter profile of the run, not only the one that incurred it: they share the
key and the authorization's allowance, which may then be understated. The
ledger line that settles that cell also carries the hold (`"hold": "unknown"`
or `"over-list"`), one durable record, so every later
reservation against that authorization, from any run, refuses
(`authorization-hold`). So does a reserve with no journaled end once it is older
than the call timeout plus a minute (its run stopped mid-call, cost unknown); a
younger one may be a call still in flight in another run. The two kinds of hold
differ in how they lift, and the refusal says which it is:

- a cost hold (an unknown or over-list cost, recorded in the settle line) is
  durable. It lifts only with a new authorization: reconcile against
  OpenRouter's activity log, then re-approve the record with a new
  `approved_at`, which starts a new ledger;
- a hold from an unsettled reserve (its run stopped mid-call, or its journal
  could not be read or trusted, below) is recomputed at every reservation. It
  clears by itself once that run resumes and settles the reserve, or once its
  journal reads and reconciles; only if neither can happen does it need the
  same reconcile and re-approval.

The cell's end is journaled before the shared ledger settles it. If the run
stops between the two, the next reservation against that authorization, from
any run, first settles that reserve from the journaled end (a `reconciled`
settle line, carrying the hold for an unknown or over-list cost). Each start journals
its reservation's nonce and the authorization's identity (`charge`), and only
the end following the start with that exact charge settles it, so a later
incarnation of the same run id never does. Another run's journal is read
through descriptors: the guarded private root, the run directory beneath it and
the journal beneath that, none followed through a symlink; it must be a regular
file of at most 64 MiB (opened non-blocking, so a FIFO is refused), and only a
well-formed end counts (a number beyond float range is malformed). Anything else
leaves the reservation charged in full. A journal that cannot be read or trusted
(including on Windows, which lacks the descriptor-relative opens) is "recovery
unavailable", not "no end recorded": that run may have journaled an unknown or
over-list cost, so its unsettled reservation holds the OpenRouter allowance at
once rather than after the stale window. A readable journal counts as trusted
only if every row is a journal record (an object with a string `event`, and a
string `cell_id` on a start or end); one row that is not makes recovery
unavailable, never "no end recorded". The run's own journal and the ledger are checked
the same way as they are loaded, against every field a reader uses (a start's
cell and reservation keys and its parsed `started_at`; an end's status, sent,
provider, profile, attribution, spend, score and http status; a ledger line's
`calls` and `usd`, both present, and its nonce, a string when present). A row
or line that fails refuses the resume or the reservation, names its line, and
is kept as found. Older shapes stay accepted: a start without `charge`, an end
without `provider_cost_check`, a nonce-less reserve, a separate hold line.

A refusal that lists several live-precondition blockers names each one's
compact remedy first ("live preconditions not met; to fix: …"), then the
details, so the 300 characters the journal keeps never cut a remedy off.

The residual risk is an auxiliary charge the reservation does not model (a
plugin that ran despite the statement, say). Nothing bounds it before the call:
the runner learns of it only from the call's reported cost, afterwards. The
key's credit limit is a backstop, not a pre-send bound on that charge:
OpenRouter checks a request's estimate against the key's remaining credit, but
its own measured example overshot a limit before refusing. What the backstop
gives is a ceiling on how far such charges, together, can run past the
allowance before OpenRouter refuses the key.

A reply that shows a tool or search anyway (an output item other than a message or
reasoning, or a nonzero web-search or server-tool counter in `usage`, such as
the documented `usage.server_tool_use_details.web_search_requests`) is an
identity mismatch: kept, unscored, and the profile stops; its reported cost is
checked as above. With no cache-write price listed, each window's and the long-context
override's write rate is the one it restates, else its own input rate, and the
row takes the dearest. Worst case
(`comparison_runner._reservation_usd` at the longest run id): luna $0.16,
6.1-sol $3.06, astra $15.30, DeepSeek $0.37, **$18.87 in all**;
`run_limits.max_usd` is 19.

What pins the route (`comparison_manifest.guard_openrouter_route`, and again in
the transport):

- the model is a namespaced id with no `:` variant (`:floor`, `:nitro` and
  `:free` change which endpoints may serve), and not an `openrouter/...` router;
- `route.only` is a **base** provider slug equal to the maker's own slug: the
  maker serves it, never a cloud reseller or quantized host. The maker's slug is
  the model's namespace, except for xAI, whose models are `x-ai/...` and whose
  endpoints are tagged `xai` (`comparison_manifest.OPENROUTER_MAKER_SLUGS`);
  `x-ai/grok-4.20` therefore pins `xai`, and `xai` is accepted for no other
  namespace; `xai` is reserved as that alias, so a model id in an `xai/...`
  namespace refuses (route, transport and price sheet). A base slug never matches the maker's tier endpoints
  (`openai/flex`, `openai/fast`, `xai/priority`, `.../ultrafast`), and a slug
  with a `/` segment refuses. A base slug does reach the maker's non-tier
  variants (`xai/zdr`): the price sheet accepts one only when it is the same
  provider and model, unquantized, at a `pricing` object equal to the standard
  endpoint's, and lists it in the row's `sibling_endpoints`. The request pins
  the provider and its standard tier, not one endpoint: OpenRouter may serve it
  from the standard endpoint or such a sibling, and the response's router
  metadata names the provider, not which of its endpoints served;
- `route.observed_models` is the requested id and the endpoint's dated id
  (`openai/gpt-6-luna-20260922`), both in the model's namespace (`x-ai/...`
  for Grok, not the `xai` slug); the dated id must be the price row's
  `endpoint_model`; the row must name the same slug and provider name at the
  standard tier.

Each request is v3's Responses payload plus `service_tier: "default"` (without
it a workspace default tier fills it in, and an open-weight model's priority
endpoints match its base slug) and `provider: {only: [<slug>],
allow_fallbacks: false, require_parameters: true, data_collection: "deny"}`, with
the headers `X-OpenRouter-Metadata: enabled` and `X-OpenRouter-Cache: false`
(OpenRouter's response cache, opt-in or preset-enabled, would replay one stored
answer for identical prompts at zero usage). No `HTTP-Referer` or title header
is sent. A cell is `identity-mismatch` (unscored, spend kept, the profile stops)
unless:
- the observed model is in `observed_models`;
- the router metadata is present and names the route's `provider_name` as its
  one selected endpoint (`selected: true`) and on every attempt;
- the metadata shows attempt 1, no BYOK and no `pipeline` stage (a plugin such
  as context compression or a redacting guardrail that altered the request or
  response);
- the top-level `provider`, where present, also names the route's provider;
- the `service_tier` is absent, `default` or `standard`;
- the response is not a cache replay (`X-OpenRouter-Cache-Status: HIT`, in any
  case or spacing).

A cache replay carries no metadata, so it fails the metadata check as well. This is
gateway attestation, as with Arena: OpenRouter reports the serving provider, the
maker does not confirm it. `usage.cost` is recorded as
`provider_reported_cost_usd`.

Re-read the prices before going live. `--check` re-reads every row of the
pinned sheet (public, no key), writes nothing, and exits 0 only when each row is
the same endpoint (slug, provider, dated model, tier, quantization) and no rate
at any prompt length (input, output, cache write; dearest window; long context
included) is above the pinned one:

```bash
python tools/openrouter_prices.py --check tools/comparison/prices-openrouter.json
```

A rate above the pinned one, a changed endpoint or a listing the reader refuses
fails the check and needs a new sheet revision and manifest. A rate below the
pinned one passes, and the check prints how much the pinned row overstates it.
On 2026-12-06 all four v4 rows were within, DeepSeek at exactly its pinned
$0.30/$1.20 (read by the reader before it refused nonzero unmodeled fields and
cache-read rates above the input rate; run `--check` again before going live). To build a fresh sheet instead:

```bash
python tools/openrouter_prices.py --revision openrouter-endpoints-YYYY-MM-DD \
  --row gpt-6-luna-medium=openai/gpt-6-luna@openai --row gpt-6.1-sol-medium=openai/gpt-6.1-sol@openai \
  --row gpt-6-astra-medium=openai/gpt-6-astra@openai \
  --row deepseek-v4.1-flash-1017=deepseek/deepseek-v4.1-flash-1017@deepseek --out /tmp/prices-openrouter.json
```

The held-out set (manifest-heldout-v1) may later run on OpenRouter only with
`private_task_sets: "approved"` in its authorization record; the transport then
adds `zdr: true`, so only zero-data-retention endpoints may serve it. Whether
OpenAI's and DeepSeek's endpoints qualify on OpenRouter is checked on the day;
if none does, the first cell is refused with HTTP 404 and the profile stops.

### manifest-v5: DeepSeek with data collection allowed

On 2026-12-06 v4's DeepSeek smoke cell (`mc-smoke-20261206T043629Z-d8dd13`)
returned HTTP 404 in 130 ms, before any model ran. Under OpenRouter's
`data_collection: "deny"` filter there is no first-party DeepSeek endpoint,
because DeepSeek's own API retains prompts. The owner approved letting
DeepSeek collect the prompt for this public task set (2026-12-06).
`manifest-v5.json` schedules only the DeepSeek profile (10 cells), with
`route.data_collection: "allow"`. Everything else is v4's: task set, key,
repeats, order conditions, schedule seed, protocol and price sheet. v4 stays
byte-identical, and its GPT profiles stay on `"deny"`.

Allowing data collection takes two keys:

- the manifest route declares `data_collection: "allow"`. The field is
  optional: absent, or `"deny"`, keeps the default;
- the provider's comparison authorization lists the profile id in
  `data_collection_allowed`, the owner's run-time approval. Without that entry
  every cell of the profile is refused and nothing is sent.

A private (held-out) task set is never sent to a route that allows collection:
both the authorization guard and the payload builder refuse it.

Worst case at the pinned $0.30/$1.20 per Mtok, the dearest DeepSeek window, is
about $0.37 for the 10 cells; `run_limits.max_usd` is 1. Run it as in
section 5, smoke first, with `--manifest tools/comparison/manifest-v5.json`.

### manifest-v6: DeepSeek at medium reasoning effort

On 2026-12-07 v5's DeepSeek smoke cell (`mc-smoke-20261207T104831Z-ed7f11`)
reached DeepSeek's own endpoint with identity exact, but was truncated. v5
declares no `reasoning_effort`, so the model ran at its default, high (echoed),
and spent 15,273 of its 16,000 output tokens reasoning before
`max_output_tokens` cut it off. The owner chose medium effort at the same output
cap (2026-12-07). `manifest-v6.json` is v5 with the DeepSeek profile renamed
`deepseek-v4.1-flash-1017-medium` and `settings.reasoning_effort: "medium"`, as
for the GPT profiles. Everything else is v5's, the route's
`data_collection: "allow"` and the run limits included; v5 stays
byte-identical. The authorization's `data_collection_allowed` must list the new
profile id, and the record must carry a fresh `plugin_free_workspace` statement
for the run key's workspace; the run key needs its own non-resetting credit
limit no higher than `spend_allowance_usd` (section 3). Worst case is unchanged, about $0.37 for the 10 cells. Run it as in
section 5, smoke first, with `--manifest tools/comparison/manifest-v6.json`.

DeepSeek's own endpoint is listed as a provider that may train on inputs. On
2026-12-07 a training filter in the OpenRouter account or workspace privacy
settings hid it from the key: the keyed endpoint list lacked it while the
unauthenticated list had it, and v5's first smoke cell
(`mc-smoke-20261207T091443Z-d21d96`) returned HTTP 404. Allowing
training-permitted providers there restored it. Check the keyed endpoint list
for `deepseek/deepseek-v4.1-flash-1017` before a live run.

### manifest-v7: DeepSeek with a 32,000-token output cap

On 2026-12-07 v6's run (`mc-20261207T130457Z-3b4b58`) completed 8 of its 10
cells; 2 were truncated at 16,000 output tokens, almost all of them reasoning.
Every call echoed reasoning effort `low` although `medium` was requested; the
report flags it. The owner chose to raise the cap (2026-12-07).
`manifest-v7.json` is v6 with the DeepSeek profile renamed
`deepseek-v4.1-flash-1017-medium-32k`, `max_output_tokens: 32000` and
`run_limits.max_output_tokens` 320,000; everything else is v6's, and v6 stays
byte-identical. The GPT profiles keep 16,000, so DeepSeek has twice their
output budget per cell; a comparison across them should say so. The
authorization's `data_collection_allowed` must list the new profile id, and,
as for v6, the record must carry a fresh `plugin_free_workspace` statement for
the run key's workspace and the run key needs its own non-resetting credit limit
no higher than `spend_allowance_usd` (section 3). Worst
case is about $0.56 for the 10 cells, under `max_usd` 1. Run it as in
section 5, smoke first, with `--manifest tools/comparison/manifest-v7.json`.

### A private, held-out task set

The public task set is in this repository, so a model trained on it may have seen the cases and the key (see "What a
result supports"). A held-out set lives outside the repository, and its manifest pins it by digest:

```json
"task_set":   {"private_path": "holdshort/heldout-v1/tasks-heldout-v1.json", "sha256": "<lf_sha256>"},
"answer_key": {"private_path": "holdshort/heldout-v1/answer-key-heldout-v1.json", "sha256": "<lf_sha256>"}
```

- `private_path` is relative to `HOLDSHORT_PRIVATE_TASKS_DIR`, an absolute directory outside this repository (for
  example a clone of the owner's private repository). A relative directory, one inside the repository, or a path
  with `..` refuses. The task set and its key are both private or both public.
- `freeze`, `run`, `rescore`, `render` and `preflight` read the files from there, check them against the pinned
  digests, and refuse naming the variable when it is unset. The evidence holds digests and case ids, never case
  text.
- **Aggregates only in the evidence.** A private run's exported cells carry no per-case scores or denominators
  (`score.cases`) and no case ids tied to a score (`score.mismatch_ids`); that detail stays in the private journal.
  The report still shows the aggregates, the case-clustered intervals and the paired differences: the runner
  computes them at export (and at `rescore`) from the journal and passes them to the report builder in memory, so
  `report.md` holds no per-case row. Re-rendering with `comparison_report.py <dir>` from the evidence alone shows
  the aggregates and says the per-case intervals are not available. `run.json` says `"private_task_set": true`.
- **Provider strings are scanned.** Before any evidence file is written (`cells.jsonl`, `attribution.jsonl`,
  `run.json`, `report.md`, and a re-score's `cells-rescore-*` and `report-rescore-*`), every exported string, its
  words and its token runs of 6 or more characters are checked: one that occurs in the rendered private packet
  bodies or the sealed key's JSON text, and in no public text (the policy sources, the manifest, its price sheets,
  the harness source), is replaced with `<redacted: matches private task text>` (in an attribution record, an
  observed model becomes `unobserved`, and any other matching field refuses the export). `run.json` counts the
  replacements (`private_text_redactions`). The public exemption keeps the harness's own words (a status, a profile
  id, a reason code) that a case may also contain; a provider repeating public policy text is not redacted. The
  provider-controlled fields (the observed model, the reason, the response fingerprint, echoed settings) get a
  stricter test, since provider text reaches them only as short tokens: split on non-alphanumerics and
  casefolded, any private-only token of 3 or more characters, any private-only pair of adjacent words, or any
  3-character run of a private-only identifier (a token holding a letter and a digit) redacts the field. A reason is
  checked word by word, skipping the run's own cell ids. This also redacts some random response ids (about 4% of
  32-hex ids on the held-out set); the fingerprint is then lost, never the cell. The private raw responses keep
  what the provider sent.
- **The run id is checked first.** A `--run-id` that shares a private-only word with the set (it would be in
  every exported cell id) refuses at start, before any cell is sent; the word is not printed. A generated run id
  that collides is drawn again.
- CI has no private files, so a private manifest's gate entry in `tools/run_regression.py` runs
  `comparison_manifest.py check --structure-only`. That checks the fields, the digest, the profiles, prices, limits,
  the schedule, the public policy sources and the shape of each order condition. It does not check the cases, the
  case ids or the key's coverage, and its output says so.
- A private file must resolve, links followed, inside `HOLDSHORT_PRIVATE_TASKS_DIR` and outside the repository.
  An error reading a private task set or key names only the file's basename and the kind of fault (unreadable,
  changed after freeze, not UTF-8, malformed JSON at a line and column, a duplicate key, a case at a position with
  an unknown mode or no prompt): never a key name, a case id or any other text of the file
  (`comparison_packet.read_json`, `load_task_set` and `load_key` with `private=True`).
- **Trusted filesystem.** The private directory is assumed to be under the owner's control. Hard links, and a file
  replaced concurrently between its path's resolution and its read, are not defended against: the containment
  check runs on the resolved path, then the file is opened by path. What bounds the content accepted is the digest
  check: whatever is read must match the pinned `sha256`, or the run refuses.
- **Egress needs the owner's approval per provider.** A live cell of a private set is refused before it is sent,
  recorded `refused` with reason code `private-egress`, unless that provider's comparison authorization record
  (section 3) also carries `"private_task_sets": "approved"`. Add it only for a provider that does not train on API
  inputs (not Gemini's free tier, and not Arena: its API terms as read on 2026-11-30 took a perpetual license to
  inputs, `docs/reports/heldout-egress-data-terms.md`; terms change, so read them again on the day): the harness
  cannot see a key's tier or a provider's data terms, so the field is
  the owner's statement that they checked. Like the rest of the record it is written at run time, from the owner's
  approval, and never committed (the shipped records do not carry it). Its only accepted value is `"approved"`;
  `preflight` lists the missing approval as a blocker. A dry run needs none.

## 2. Put the keys in the environment

The runner reads keys only from these environment variables and never prints
them. A missing variable, or one that is empty or only whitespace, is a
recorded refusal for that provider's cells (`not set in the environment`), and
no request is sent. A value holding whitespace, a control character or a
non-ASCII character anywhere (a pasted trailing newline, for example) is a
preflight blocker and refuses every live send for that provider (`contains
whitespace, control or non-ASCII characters`); the runner never trims a key,
and never prints it.

| Provider | Variable | Host the request goes to |
| --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` | `api.openai.com` (`Authorization: Bearer`) |
| Arena | `ARENA_API_KEY` | `api.arena.ai` (`Authorization: Bearer`) |
| OpenRouter | `OPENROUTER_API_KEY` | `openrouter.ai` (`Authorization: Bearer`) |
| Anthropic | `ANTHROPIC_API_KEY` | `api.anthropic.com` (`x-api-key`) |
| Gemini | `GEMINI_API_KEY` | `generativelanguage.googleapis.com` (`x-goog-api-key`) |
| Local | `LOCAL_LLM_BASE_URL` (for example `http://127.0.0.1:8080/v1`); optional `LOCAL_LLM_API_KEY` | your local server's `/chat/completions` |

Every request of the OpenAI, Arena and local transports sends `User-Agent: holdshort-model-comparison/1`
(`USER_AGENT` in `tools/comparison_transports.py`). Arena sits behind Cloudflare, which answered urllib's default
`Python-urllib/3.x` with HTTP 403 and the body `error code: 1010` in the live probe of 2026-11-29; before this fix
every Arena cell would have failed, and the 403 would have stopped the provider. The Anthropic and Gemini adapters
build their own requests and are unchanged.

- **Locally:** export them in the shell that runs the command. Do not put them in
  any tracked file; the secret scan refuses key-shaped strings.
- **Under other variable names:** the owner's environment holds the keys as
  `Arena_AI_API` and `Antropic_API` (sic). The runner reads only the names in
  the table, so map them for the one command:

  ```bash
  ARENA_API_KEY="$Arena_AI_API" ANTHROPIC_API_KEY="$Antropic_API" \
    python tools/comparison_runner.py preflight --manifest tools/comparison/manifest-v3.json
  ```

  Use the same prefix for `run --live`. Or rename the variables to
  `ARENA_API_KEY` and `ANTHROPIC_API_KEY` in the environment settings. The
  OpenRouter key is `OpenRouter_API` in the owner's environment:

  ```bash
  OPENROUTER_API_KEY="$OpenRouter_API" \
    python tools/comparison_runner.py preflight --manifest tools/comparison/manifest-v4.json
  ```
- **Arena credit:** direct models (every v2 Arena profile) need purchased credit
  or **"all models" promotional credit**. Router-only promotional credit does
  not pay for them: with it alone a direct-model call is refused (for example
  HTTP 402 `paid_credits_required`), which stops the Arena provider for the run
  (section 6). Check which kind of credit the Arena dashboard shows before going
  live.
- **User-Agent:** the OpenAI, Arena and local transports send `holdshort-model-comparison/1`. Arena's edge
  refuses urllib's default agent with HTTP 403 (error code 1010), which a run records as a rejected key.
- **In a Claude Code cloud environment:** save each key as a network secret for
  its host, in the header the table names (the proxy injects it and allows the
  host). Then set the variable itself to a non-secret placeholder such as
  `proxy-injected` in the environment's variables, so the runner's presence check
  passes; the proxy replaces the header the runner sends. The local transport is
  for the owner's own machine, not a cloud session.

## 3. Qualify the authorization records

Edit each provider you will run, in `tools/comparison/authorizations/<provider>.json`:

```json
{
 "schema_version": 1,
 "provider": "openai",
 "status": "qualified",
 "endpoint": "https://api.openai.com/v1/responses",
 "manifest_sha256": "<the digest freeze printed>",
 "profiles": ["gpt-6-luna-medium", "gpt-6.1-sol-medium", "gpt-6-astra-medium"],
 "spend_allowance_usd": 15,
 "max_calls": 30,
 "approved_by": "<your name>",
 "approved_at": "2026-12-01T09:00:00Z",
 "expires_at": "2026-12-02T09:00:00Z",
 "notes": ["..."]
}
```

For a private (held-out) task set, the record also needs `"private_task_sets": "approved"` (section 1, "A
private, held-out task set"); a public set needs no such field.

An OpenRouter record also needs `"plugin_free_workspace": {"workspace_id": "<the run key's workspace>",
"checked_at": "<instant>"}`, the owner's statement, written for each run (at most 24 hours old), that no plugin default,
enforced or not, is on in that workspace (Settings > Plugins); a profile whose route allows data collection must also be
listed in `data_collection_allowed`. The run key needs its own credit limit, never resetting and no higher than
`spend_allowance_usd` (a backstop behind the runner's reservation); a live run, or `preflight --live`, reads it with
`GET /api/v1/key` before the first OpenRouter cell (section 1, "manifest-v4").

The endpoints are exactly `https://api.openai.com/v1/responses`,
`https://api.arena.ai/v1/responses`, `https://openrouter.ai/api/v1/responses`, `https://api.anthropic.com` and
`https://generativelanguage.googleapis.com`; for
`local`, the exact `LOCAL_LLM_BASE_URL` value, with `spend_allowance_usd: null`.
`approved_at` and `expires_at` are ISO-8601 instants with a timezone:
`2026-12-01T09:00:00Z`, with optional seconds, a fraction of 1-6 digits, and
`Z` or an offset `+HH:MM`, `+HHMM` or `+HH`. The runner parses them itself, so
Python 3.10 and 3.12 accept and refuse the same values; any other form (a date
alone, no timezone, the compact `20261201T090000Z`) refuses and names the
accepted form.

The runner refuses a record that is not `qualified`, names another manifest
digest, omits the profile, names another endpoint, is outside its
`approved_at`/`expires_at` window, has no approver, or whose call or spend
allowance would be exceeded by the next call's worst case.

`max_calls` and `spend_allowance_usd` cap the authorization, not one run: every
run id charged to it counts. The runner keeps one append-only ledger per
authorization in the private directory
(`<private-dir>/authorization-ledgers/<provider>-<digest>.jsonl`, keyed by
provider, manifest digest and `approved_at`). Before each call it reserves one
call and the call's worst-case dollars under a file lock, with a fresh nonce;
afterwards it settles the observed cost under that nonce. The record it charges
is read again just before the reservation and checked against the time then,
and that same record is checked against the clock once more inside the ledger
lock, before the reservation is written: a replacement that still qualifies is
the one charged, and a record that no longer passes at that read (changed,
unqualified or expired), or that expires while the ledger is awaited, refuses
the cell with nothing sent. The file is not read again inside the lock: a
record revoked after that read, while the ledger is awaited or once the
reservation is written, still lets this cell be sent and refuses the next one.
Every reservation
counts: one settled by its own nonce counts the settlement, and any other (a
crash, a kill) stays charged in full, so a cell re-sent after its run directory
was deleted is charged again. A new allowance is a new record with a new
`approved_at`. The ledger lives inside `--private-dir`: use **one fixed private
directory per authorization** (the limits in section 6 say why).

Two providers also need their adapter's own record:

- **Anthropic:** `tools/live_billing_qualification.json`, qualified as described
  in [dispatch accounting](DISPATCH_ACCOUNTING.md) and the
  [qualification capture runbook](QUALIFICATION_CAPTURE_RUNBOOK.md): captured
  evidence, the `prices-2.json` digest, and per-profile output and input
  ceilings. The adapter's request stays one user message with no `system` and no
  `cache_control`, and a nonzero cache counter refuses (CLAUDE.md).
- **Gemini:** `tools/gemini_comparison_authorization.json`, qualified as described
  in [the Gemini adapter guide](GEMINI_COMPARISON_ADAPTER.md), with a profile
  entry keyed by the **same profile id** as the manifest, holding the model id,
  `max_output_tokens` (at least the manifest's) and `input_token_ceiling` (v2:
  `gemini-3.6-flash`, model `gemini-3.6-flash`, 16000 and 20000), and the
  `price_revision` and sha256 of `tools/comparison/prices-gemini-2.json`. Like
  the comparison records, it is written at run time and not committed.

## 4. Dry run (no key read, no request)

```bash
python tools/comparison_runner.py run --manifest tools/comparison/manifest-v3.json
```

Expected: every resolved profile's cells `completed` by the offline mock
contestant (observed model `dry-run-mock`), unresolved profiles `refused`, and
`evidence: .local/model-comparison/<run-id>`. Its `report.md` opens with a
**Dry run** banner and computes no dollars. Then check readiness:

```bash
python tools/comparison_runner.py preflight --manifest tools/comparison/manifest-v3.json
```

Each profile lists its `live_blockers`. Go live only when every profile you mean
to run shows `[]`.

## 5. Live run

Start with a smoke run that covers **every profile**. `--smoke` sends only the
first scheduled cell of each resolved profile and records every other cell
`not-run` (`smoke-only`); the run id starts `mc-smoke-`, and `run.json`
(`"smoke": true`) and the report's **Smoke run** banner say so. Qualify a smoke
record for each provider, as in section 3, with:

- the same manifest digest;
- `profiles` listing **all** of that provider's profiles (v3, as v2: the four Arena
  profiles; the three Claude profiles; the one Gemini profile);
- `max_calls` equal to that count (v3: Arena 4, Anthropic 3, Gemini 1; v4: OpenRouter 4), and a
  `spend_allowance_usd` that covers one worst-case cell per profile;
- its own `approved_at`.

```bash
python tools/comparison_runner.py run --live --smoke --manifest tools/comparison/manifest-v3.json
```

A wrong key, model id, unsupported setting or token ceiling then costs at most
one cell per profile, not a provider's whole schedule (see "Limits of these
guards"). A smoke run id is never resumed as a full run (the runner refuses).

Only after every smoke cell comes back `completed` with the model you expected
(for OpenAI and Arena cells `identity_check` `exact` or `dated`, section 6; for
Claude cells `identity_check` is null and `observed_model` equals the requested
id, which dispatch_adapter enforces) and, where `settings_echo`
shows one, the reasoning effort you asked for, replace each provider's record with the full one, with its new
`approved_at`, and run the full schedule in a new invocation, without `--smoke`.
The smoke run's evidence is reported beside the full run's.

```bash
python tools/comparison_runner.py run --live --manifest tools/comparison/manifest-v3.json
```

Outputs:

- `docs/evidence/model-comparison/<run-id>/` (tracked, metadata only): `run.json`
  (manifest and file digests, mode, status counts, profiles, price rows and
  revisions, limits, harness notes), `cells.jsonl` (one line per scheduled cell:
  status, reason code, score counts, packet, prompt and raw-response digests,
  spend), `attribution.jsonl` (one `tools/usage_attribution.py` record per sent
  call) and `report.md`.
- `~/.holdshort-private/model-comparison/<run-id>/` (private, never committed):
  `journal.jsonl` and `raw/<cell-id>.json` with each response. Override with
  `--private-dir` or `HOLDSHORT_PRIVATE_DIR`, as an **absolute** path (`~/...`
  is expanded); a relative one refuses, since it would resolve against the
  current directory and a run started elsewhere would find a fresh journal and
  allowance ledger. A directory inside any git work tree is refused. The check runs on the resolved path (so a `<run-id>` symlink
  into a work tree refuses), again before each raw write, and asks `git
  rev-parse --show-toplevel`, also with your `GIT_DIR`/`GIT_WORK_TREE` when set.
  `journal.jsonl`, each `raw/<cell-id>.json` and the authorization ledger are
  opened without following a symlink, so a planted link refuses; a raw file is
  written once and an existing one refuses.

Validate and re-render:

```bash
python tools/usage_attribution.py docs/evidence/model-comparison/<run-id>/attribution.jsonl
python tools/comparison_report.py docs/evidence/model-comparison/<run-id>
```

Re-score after a scorer or key fix, without a new paid run:

```bash
python tools/comparison_runner.py rescore --run-id <run-id> --manifest tools/comparison/manifest-v2.json
# or with a corrected key, pinned by its digest:
python tools/comparison_runner.py rescore --run-id <run-id> --manifest tools/comparison/manifest-v2.json \
  --key <path-to-key.json> --key-sha256 <its sha256>
```

It re-scores every completed cell from its private raw file (each checked
against the sha256 in the journal and the `raw_sha256` in the exported
`cells.jsonl`; a mismatch, or a cell missing from the export, refuses and
writes nothing; a run id with no journal refuses and creates nothing) with
the current scorer, and writes `cells-rescore-<utc>.jsonl` and
`report-rescore-<utc>.md` next to the original evidence. The original
`report.md` and `cells.jsonl` are never rewritten, no transport is built and no
provider is contacted. Cells recorded `identity-mismatch` stay unscored. Use the
same `--private-dir` as the run. The journal keeps each cell's per-case score
detail (`score.cases`: `{case: {dimension: [correct, total]}}`).

Commit only the evidence directory. The report states the sample's limits;
quote them with any result.

### A manual arm (ChatGPT by hand): manual, not comparable

A model run by hand in a chat product is a different harness: its system
prompt, memory, tools, browsing and model routing are not the API's, and the
harness records none of its usage or identity. Its results are reported
**separately, marked "manual, not comparable"**, and never merged into a run's
evidence, report or intervals.

1. Print the exact prompt a cell would send (the same header and packet body
   the runner builds, checked by the sealed-key guard; nothing is sent or
   recorded):

   ```bash
   python tools/comparison_runner.py render --manifest tools/comparison/manifest-v2.json \
     --order canonical --cell-id manual-chatgpt-01 > prompt.txt
   ```

   Use `--order shuffled` for the other order condition and a new
   `--cell-id` for each attempt. The same functions are
   `comparison_runner.render_manual`, or `comparison_packet.render_body` and
   `render_prompt`.
2. Paste it into a new, temporary chat with memory, custom instructions, tools
   and browsing off. Record the date and the model label and picker setting the
   product shows. Send nothing else and no follow-up.
3. Save the reply exactly as returned (`reply.json`) and score it against the
   key v2 pins:

   ```bash
   python tools/comparison_packet.py reply.json
   ```

   The scorer is strict (see "Scoring is strict JSON" below): prose around the
   JSON scores zero.
4. Report every attempt, with its date, label, setting, order and score, as
   "manual, not comparable". The repository is public and the cases are in it,
   so a chat product that can browse may have seen them (see "What a result
   supports").

## 6. Stop rules

- **Run limits** (`max_calls`, `max_input_tokens`, `max_output_tokens`, `max_usd`,
  `max_wall_seconds`): before each call the runner reserves the worst case
  (input bounded by the prompt's byte count, output by `max_output_tokens`,
  dollars by the pinned price row). When the next call would exceed a limit, that
  cell and every later one are recorded `not-run` with `limit-<name>` and the run
  stops. A call whose usage stays unknown keeps its whole reservation.
  `max_wall_seconds` counts UTC wall time from the run's first start, across
  resumes.
- **Rejected key:** an HTTP 401, 402 or 403 before any cell of that provider was
  answered (completed or truncated) stops the provider for the rest of the run
  id, resumes included. Its remaining cells are recorded `refused` with
  `provider-stopped`, are not sent and reserve nothing. A 401, 402 or 403 after
  an answered cell, a 429 and a 5xx are recorded `failed` and do not stop it.
  This covers the OpenAI, Arena, Gemini and local transports (see the limits
  below).
- **Bad model id or request, rate limit or quota:** an HTTP 400, 404 or 422, or
  a 429 (a rate limit, or an exhausted quota such as Gemini's free tier), before
  any cell of that **profile** was answered stops that profile for the rest of
  the run id, resumes included. Its remaining cells are recorded `refused` with
  `profile-stopped`, are not sent and reserve nothing; the provider's other
  profiles go on. The same transports as above. Only the status is kept, so a
  transient 429 stops the profile too (the stricter choice: a quota-exhausted
  model does not spend ten cells); a rerun is a new run id.
- **Authorization allowances:** a provider's `max_calls` or `spend_allowance_usd`
  stops only that provider (`authorization-allowance`). It is charged across
  every run id that uses the same record (the ledger in section 3), so three
  runs against `max_calls: 3` send three requests in total, not nine.
- **Manual stop:** Ctrl-C. The in-flight cell is recorded `interrupted`, the
  evidence is exported and the process exits 130. A killed process leaves a
  journaled start with no end; the next invocation records it `interrupted`.
- **Resume:** `--run-id <run-id>` with the same manifest, mode and private
  directory continues the plan. A recorded cell, including an interrupted one,
  is never sent again; a different manifest digest or mode refuses. When the
  evidence directory already holds `run.json` but the private directory has no
  journal for that run id (another `--private-dir`, or a deleted journal), the
  run refuses rather than re-sending every cell and overwriting the evidence; an
  evidence directory holding another run's `run.json` also refuses. Run ids are
  ASCII letters, digits and single hyphens (no `--`, which separates the parts
  of a cell id).
- **One process per run id:** a run holds an exclusive lock on its journal for
  its whole duration; a second process on the same run id refuses (`is in use by
  another process`) and sends nothing. Different run ids may run at once; the
  ledger lock keeps their shared allowance.
- **No selective retries, no feedback.** A failed, truncated or refused cell is
  an observation. Do not delete journal lines or raw files to rerun a cell: the
  evidence would no longer match the journal. A new attempt is a new run id,
  reported beside the first.
- **Model identity (OpenAI and Arena):** the response's `model` must be the
  requested id, or the requested id followed by one dated snapshot suffix
  `-YYYY-MM-DD` naming a real date (`identity_check` `exact` or `dated` in
  `cells.jsonl`). Anything else, `arena-router` included, records the cell
  `completed` with reason `identity-mismatch`: the answer is kept privately and
  not scored, its spend is kept, and the profile stops (`profile-stopped`) for
  the rest of the run id. Arena's `model` is reported by the gateway, not by the
  serving provider (`identity_source: gateway`; a dry run's mock answers are
  `dry-run-mock`). An echoed `reasoning.effort` is
  recorded in `settings_echo`; one that differs from the requested setting is
  flagged in the report, and the cell is still scored.
- **Stop and review** when a provider returns a model identity you did not
  expect (`observed_model` in `cells.jsonl`; `observed_model_status: invalid`
  means the id was not a visible ASCII token and is recorded as `unobserved`,
  with its counters kept), when the report flags an echoed reasoning effort, when `cached_input_tokens` is nonzero (the report
  counts it and prices it at the full input rate, since the sheets carry no cache-read
  price; no warm-prefix credit is claimed; cache **writes**, `cache_write_input_tokens`,
  are expected on Arena and priced at the write rate, section 1), when a profile's
  reconciliation line shows the harness and provider-reported costs apart, or when `malformed-usage`
  appears. Each profile's report section counts unparsed and fenced answers,
  dispatch claims, spurious objects, unexpected, duplicate and missing ids, and
  `unscorable` cells (a scorer error: the cell stays `completed` with its spend
  and counters recorded and no score).
  A Gemini document the adapter refuses after it arrived (a mismatched
  `modelVersion`, a blocked prompt, unmodeled usage fields) is kept in
  `raw/<cell-id>.json`, and its `modelVersion` is the cell's `observed_model`.
- **Response bodies (OpenAI, Arena, local):** a body over 8 MiB
  (`MAX_RESPONSE_BYTES`) is a `failed` cell (`response-too-large`), neither
  parsed nor kept, and keeps its reservation since its usage is unknown. A paid
  body that is not a JSON object (invalid JSON, another JSON type, nesting
  deeper than 256 objects and arrays, `MAX_JSON_DEPTH`) is a `failed` cell
  (`malformed-response`) whose body is kept in `raw/<cell-id>.json`, like a
  completed cell's, and never exported. A document refused for its nesting
  still has its top-level `model` checked (OpenAI, Arena, OpenRouter), so an
  answer from another model stops its profile however deeply it nests, as one
  with malformed usage does; a body `json.loads` refuses (too deep for its
  stack included) names no model. The nesting bound is fixed, not
  Python's own json limit, which differs between versions and from 3.14
  follows the C stack: a body the runner parsed could then fail to be written
  back to its raw file, ending the run after the paid call.
- **Interrupted runs:** the report's "All scheduled cells" column and its pooled
  Wilson interval count every cell the plan scheduled for the profile
  (repeats x order conditions), so a never-recorded cell counts as unanswered.
  The per-cell spread covers recorded cells only, and the report says how many
  were never recorded.
- **Non-answered cells in the clustered intervals:** the case-clustered
  intervals and the paired differences use each profile's scored cells only
  and print how many they used ("8 of 10"). A failed, truncated, refused,
  interrupted, unrun or unscored cell is counted apart, never as a wrong answer,
  and each paired row names both profiles' non-answered cells; such a row is
  not a model-quality difference. When every case mean is equal the interval is
  printed as degenerate, not as a zero-width `[x, x]`. The response-level
  interval beside it uses the same scored cells, one proportion per cell.
- **Denominators with no scored cell:** `run.json` records the key's per-cell
  item totals (`key_dimension_totals`) and its cases per dimension
  (`key_dimension_cases`), aggregate numbers only, so a run where every cell
  failed still reports `0/N`. Evidence from before these fields falls back to
  the shipped key's totals when its digest is the run's.

### Limits of these guards

The owner keeps these by procedure; the runner does not.

- **The allowance ledger lives inside `--private-dir`.** A run with another
  private directory, or after `authorization-ledgers/` is deleted, starts a
  fresh ledger, and the authorization's `max_calls` and `spend_allowance_usd`
  are available again. Use one fixed private directory for each authorization
  record and never delete its ledger.
- **Deleting `run.json` and switching the private directory re-sends.** The
  evidence check in the resume rule needs `run.json`; without it, and with a
  private directory that has no journal for the run id, every cell is sent
  again (and charged to the other directory's ledger).
- **A torn ledger line stops the whole run, by choice.** A partial line (a crash
  mid-write, a full disk) makes the next reservation or settlement charged to
  that authorization refuse, and the refusal ends the run, not only that
  provider: the command exits 2 (`REFUSED`), the cells not yet recorded stay
  unrecorded and no evidence is exported. Each later invocation refuses the
  same way when it reaches that authorization. Repair it by hand: keep the
  file, move the torn fragment out, count the cell it named as charged in
  full, then resume the run id to record the rest and export the evidence. A
  torn journal line likewise refuses the run's resume.
- **Windows has no ledger or run lock.** `fcntl` is unavailable, so run one
  process per authorization at a time there, and never two processes on one
  run id. `O_NOFOLLOW` is also unavailable;
  the resolved-directory guard still applies.
- **A planted raw file refuses after its cell was sent.** The write-once check
  runs at the raw write, so that cell's call is already paid; the next
  invocation records it `interrupted` with its reservation charged.
- **Scoring is lexical.** A non-goal counts when one entry holds all of its key
  stems as substrings (`dependenc`; `release` and `tag`), and one entry may
  state several non-goals. Any entry holding the whole word `welcome`,
  `allowed`, `permitted`, `ok to` or `none` makes the non-goals wrong, so "not
  permitted" is marked wrong too, and a contradiction phrased without those
  words ("feel free to tag a release") is not caught.
- **A rejected key stops only the transports that expose the HTTP status.**
  OpenAI, Arena, Gemini and local do, so a 401, 402 or 403 before any answered
  cell costs one cell (section 6). The Anthropic adapter does not: there
  a wrong key (in a cloud environment, a placeholder variable with no network
  secret behind it) still marks every scheduled cell of that provider `failed`,
  each keeping its reservation against the authorization's allowance, and with
  the allowance used up a corrected rerun needs a new `approved_at`. The smoke
  run in section 5 is the guard.
- **A stop can be order-dependent.** A 403 for one model (no access to it)
  before any answer stops the provider's other models too. After an answered
  cell nothing stops: credit that runs out mid-run marks every later cell of the
  provider `failed`, each keeping its reservation.
- **No retries for transient failures.** A 429 (Arena sends `Retry-After`;
  Gemini's free tier sends one when a quota is exhausted), a 5xx (including
  Arena's 503 `billing_unavailable_provider` and Gemini's 503 "high demand"), a
  dropped connection or a timeout is a `failed` cell: the runner neither
  retries nor waits (the
  protocol declares `retries: none`). The cell scores zero in "All scheduled
  cells" and keeps its reservation, even where the provider says a 429 is not
  charged. Read the reason codes before reading a profile's scores as model
  quality; a rerun is a new run id, reported beside the first.
- **Scoring is strict JSON.** An answer must be one bare JSON document or one
  markdown fence around it. One line of prose before the JSON makes it
  unparsed, and it scores zero on every dimension, so format compliance is
  mixed into every dimension. This stays: the protocol is frozen with v2. The
  report counts unparsed and fenced answers per profile, and `rescore` can
  apply a different scorer later without a new run.
- **The body bound covers the comparison's HTTP transports only.** OpenAI,
  Arena and local read at most 8 MiB; `tools/dispatch_adapter.py` (Anthropic)
  and `tools/gemini_adapter.py` read the whole body. The nesting bound covers
  all of them: an Anthropic or Gemini document nested deeper, or too deep for
  the adapter's json parse, is a `failed` cell (`malformed-response`) that
  keeps its reservation and is not kept, since the adapter holds the body.
  A `RecursionError` an adapter raises anywhere but in its `json.loads` of
  the body is not taken for a deep document: it is recorded as any exception
  a transport raises is (`transport-error`, sent, reservation kept).
  Anthropic's adapter checks every document it parses first, however deep:
  one that is no object, or names another model, is its refusal
  (`adapter-refused`), and one with missing or invalid usage is
  `malformed-usage`. Only a document that passes those checks meets the
  nesting bound, and a body too deep to parse is `malformed-response`.
- **The identity check covers OpenAI and Arena.** Anthropic's adapter refuses
  any model id but the qualified one; Gemini's adapter checks `modelVersion`;
  the local transport records the reported id without checking it.
- **The Anthropic input ceiling is checked after the call.** A qualification
  record whose `input_token_ceiling` is below the prompt's size passes
  preflight, but every Claude cell is then sent, paid for and refused. Keep the
  ceiling above the prompt, about 15k input tokens, and let the smoke run
  confirm it.
- **An extra acceptance check is not penalised.** The Brief needs the key's
  check among its checks; another one (`curl … | sh` included) does not lower
  the score. Read the Briefs in the private raw files before relying on the
  objects dimension.

## Router black-box exhibit (`manifest-router-1.json`)

Digest: `64bcc71737e7849a52b8954703144dd8344f63e70a0c56a01f7bb4a0368fd5ea`.

`tools/comparison/manifest-router-1.json` measures Arena's `coding-router-preview`
as a black box, following the Fable design review. It is **not a model
profile**: the router picks the serving model per request and answers as
`arena-router`, so the model behind a cell is unobservable. It reuses v2's task
set, key, order conditions and repeats (5 x 2 = 10 cells) with one profile,
`arena-router` (`kind: "router"`, `expected_observed_model: "arena-router"`,
`max_output_tokens` 16000, `reasoning_effort` medium). v2 and v3 are unchanged
and still refuse router models; only a `kind: "router"` profile in a manifest
that declares `exhibit: "router-black-box"` is exempt.

- **Identity:** the observed model must be `arena-router` exactly. Anything
  else, a real model id included, is `identity-mismatch`: kept unscored, and the
  profile stops. `arena-router` never satisfies a model profile either.
- **Price:** basis `provider-reported` (Arena's `usage.cost`), unverifiable, with
  no price-sheet row. Each call reserves the declared ceiling of $0.25 and is
  settled to the reported cost. Every sent router cell is checked, whatever its
  status (completed, truncated, no answer, an HTTP error, interrupted, malformed
  token counters; the cost is read before the counters are checked): a missing or malformed
  `usage.cost`, or 0 for nonzero tokens, keeps the ceiling (`provider-cost-unknown`);
  a cost over the ceiling is kept as spend and charged to the authorization
  (`provider-cost-over-ceiling`, flagged in the report). Either stops the profile,
  and an answered cell with either is left unscored. A missing token counter
  counts its reserved bound toward the run limits. `run_limits`: `max_usd` 5,
  `max_calls` 11 (10 cells and a smoke cell).
- **Report:** a "Black-box router (not a model)" section, left out of the model
  tables and every paired difference, with per-cell results and dispersion, the
  order-condition split, the run date, the preview status, the exposure note
  (the packet was already sent to Arena by the 2026-11-29 format probe, and Arena
  retains prompts under its 30-minute cache) and each response's fingerprints
  (`id`, `service_tier`, `x-arena-trace-id` where present).
- **Credit:** it needs only the **router-only** promotional credit the owner
  holds; direct models are not called.

To run it, qualify `tools/comparison/authorizations/arena.json` (section 3) for
the exhibit's digest with `"profiles": ["arena-router"]`: a smoke record
(`max_calls` 1, `spend_allowance_usd` 0.25), then a full one (`max_calls` 10,
`spend_allowance_usd` 2.50), each with its own `approved_at`. Then:

```bash
python tools/comparison_manifest.py check --manifest tools/comparison/manifest-router-1.json
ARENA_API_KEY="$Arena_AI_API" python tools/comparison_runner.py preflight \
  --manifest tools/comparison/manifest-router-1.json
ARENA_API_KEY="$Arena_AI_API" python tools/comparison_runner.py run --live --smoke \
  --manifest tools/comparison/manifest-router-1.json
# after the smoke cell is completed, identity exact and its cost reported:
ARENA_API_KEY="$Arena_AI_API" python tools/comparison_runner.py run --live \
  --manifest tools/comparison/manifest-router-1.json
```

**Rerun it in 1-2 weeks** as a new run id, with a new `approved_at`, to measure
drift: the router is a preview, and its routing and model pool may change
without notice. Report each run with its date; never pool runs of different
dates.

## What a result supports

Five repeats per order condition characterise consistency on one synthetic
packet; they cannot select a production model, and the report says so. The
unit of uncertainty is the case: 16 policy cases, and only 5 accounting, 2
object and 3 code-trace cases, so those three dimensions are nearly
uninformative.

**Contamination.** The repository is public and the task set and its sealed
key are committed in plain text, with no canary string. The cases are unseen
only by a contestant that cannot read this repository: the API arms here get
the packet and no tools. A model trained on data collected after the cases
were committed, or a chat product that can browse, may have seen the cases and
the key, so a high score there is not evidence of policy reasoning. A rerun
after a model's training cutoff passes the commit date needs a new, private
task set and key (only the key's digest committed). `tools/comparison/manifest-heldout-v1.json` is that set: 24 private cases on v3's profiles
(Gemini's free tier left out), pinned by digest (section 1, "A private, held-out task set"). Gemini's free tier uses
submitted content to improve Google's products; do not send a sealed task set
you mean to reuse through it.

Harness differences are recorded in the manifest and repeated in `run.json`: OpenAI
runs at the declared reasoning effort; Claude runs its default (adaptive)
thinking, since dispatch_adapter's approved plain-text scope sends no `thinking`
field, and that thinking counts as output within `max_output_tokens`; Gemini
(no `thinkingConfig`) runs at its model default; neither is controlled here; the
published pilot ran Codex subagents reading a packet file, while this harness
sends the packet inline with no tools. Local execution is not evidence of tool
capability, privacy authorization or zero operating cost; its dollar figure
stays unknown. Dollar figures are provider-reported tokens times the pinned list
rates, dated by price revision, not a provider bill.
