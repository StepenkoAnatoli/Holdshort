# Grok / xAI host adapter (template)

Skeleton for integrating Holdshort into a host that routes tasks to Grok
models. Per the owner's provider decision, real calls to Grok go only through
OpenRouter (model slugs such as `x-ai/grok-4.20` and `x-ai/grok-4.7`,
requested from xAI's own endpoints only, with no fallback; a reply that
reports another model or provider is recorded as an identity mismatch and not
counted as a success, and the spend ledger books it at the larger of the
reservation's worst case (computed from xAI prices) and what the reply's own
usage proves); nothing here calls the xAI API directly. Per the owner's routing
decision of 2026-12-06, a decision bound to a Claude profile (provider
`anthropic`) goes straight to Anthropic's API instead, never through
OpenRouter (**Providers**, below).

This is a starting point only. The policy and tools live in `skills/` and
`tools/`; this adapter shows where to wire model calls, billing, and
supervision. It never calls the xAI API directly. Live calls happen only in the
opt-in real mode described below.

## Status (honest)

- **Real mode (opt-in; OpenRouter for Grok).** `dispatch.py --real-openrouter` sends one
  chat completion to `https://openrouter.ai/api/v1` for a decision bound to an `xai` profile (a decision bound to
  a Claude profile goes to `https://api.anthropic.com` instead, see **Providers** below; no other real host is
  accepted), routed to xAI's own endpoints only (`provider.only: ["xai"]`, no
  fallbacks). Every request sends `plugins: [{"id": "web", "enabled": false}]`,
  so an account or organization default cannot add a web search the
  reservation does not cover; an admin's "Prevent overrides" setting on the
  web plugin would defeat this. Other default plugins are not overridden: the
  Alignment plugin (beta) can add instruction tokens and billed retries, and
  OpenRouter does not document disabling it per request (an unknown field in
  its entry is a 400). So before a live run, check that no plugin is enabled
  by default at openrouter.ai/settings/plugins (owner check). A model slug with a variant suffix (`:online`,
  `:nitro`, any `:`) is refused. It needs a policy with `"FAKE": false` exactly (missing, null,
  true or a string is refused) whose authorization names destinations
  `openrouter` and `xai`, and `OPENROUTER_API_KEY` in the environment (read in
  Python only, never printed or logged; request logs say `Bearer [REDACTED]`,
  the exact key is removed from the request body before it is logged,
  and an error body that echoes the key or a bearer token is redacted before it
  reaches the ledger, the log or the response file; the exact key is also removed
  from a successful reply before it is returned or written).
  The watchdog `--timeout` defaults to, and
  must be at least, 330 s (`chat()` waits up to 300 s for a reply; that is one
  deadline for the whole call, counted from the sending child's start, so its
  verification, the spend-ledger lock wait and the request-log write use it up
  too. The deadline is checked before the log is opened, before the ledger is
  locked (a free lock past the deadline is not taken), after the pre-send log
  line (written by a worker given only the time left) and after the request is
  built; the network then gets the absolute deadline, not a fresh timeout.
  After the waits, if time is left, the child re-runs Gates 1-5, the decision
  and the authorization's lifetime, in a worker given only the time left; only
  an explicit result passes (a worker that ends without one, fails or cannot
  start refuses). A failure, a recheck that does not finish or an exhausted
  deadline releases the reservation, sends nothing and is a child refusal
  (exit 3), not a budget refusal (exit 6). Only a recheck that returns `None`
  passes; any other result refuses. Any other failure between the
  reservation and the send (building the log line or the request, a missing
  key, the timer), of any type, releases the reservation the same way: one
  guard owns that release, and it releases before formatting anything about
  the failure. The release waits for
  the ledger until 15 s past the deadline at most, an absolute ceiling inside
  the watchdog's 30 s margin; if it cannot be recorded, the refusal names the
  reservation's call id and says it stays charged at its worst case (fail
  closed), and that the spend ledger may be inconsistent if the release was
  partly written (every later read then refuses until it is repaired). A
  reservation that cannot be written refuses with a ledger error, nothing
  sent. A request log that is not a regular file (a FIFO, say) refuses at once
  instead of blocking, and so does a spend ledger lock file (`<ledger>.lock`)
  that is a link, a FIFO, a directory or anything but a regular file of this
  user that group and others cannot write: it is opened without blocking and
  checked before the flock, and after the flock its name must still name it
  (else it is taken again), as #185's replay-ledger locks are. Before the decision is used, a spend ledger file or a
  request log that is one of the supervisor's files in `--state-dir` (its
  state, lock, escalation packages, or a name like its temporary files) is
  refused, as #185 refuses it for the replay ledger. A transport failure of any type settles the call at
  its worst case. An abandoned log worker writes through its own duplicate of the
  log's descriptor, so a late line can only land in the request log. A single local ledger write or fsync
  that the kernel blocks cannot be interrupted from Python; the watchdog is the
  backstop there, and the reservation then stays charged; connection set-up is included, not per socket read:
  a DNS lookup or TCP connect still running at the deadline is abandoned and
  its socket closed unused, and at 300 s the call's connections are shut down
  (through a duplicate of each descriptor, so this reaches the TLS socket too),
  and the deadline is checked again after connecting and before every send, so
  a late timer cannot let the POST start: nothing is sent after the deadline, a reply dripped slowly cannot outlast
  the watchdog, and the call settles at its worst case. A body shorter than
  its `Content-Length`, or larger than 16 MiB, is a transport failure and
  settles at the worst case, never as a complete reply). Redirects are
  never followed (the key stays on openrouter.ai). Every mock-mode check still applies. In
  addition, `max_tokens` is set so the worst case fits the decision's
  reservation, and the call is refused when that worst case plus the user's
  spend ledger (below) would pass `allowances.stop-at-usd` (a limit rounds down to
  whole microdollars; charges round up). That limit can never exceed
  `openrouter.py` `STOP_AT_USD` ($4.50) under `HARD_CAP_USD` ($5.00).
  The policy's other limits are counted from the spend ledger too, before the
  decision is used and again under the ledger's lock with the reservation
  (review of 2026-12-24, A2: with a `calls-limit` of 1, four dispatches of one
  task were sent). A dispatch with an unknown outcome counts at its
  reservation, one that was released unsent not at all.
  `cash-cap-per-task-usd` counts every dispatch of the task in the ledger,
  however old: a new policy does not give a task its cap again, so whoever
  wants to spend more on a task raises the cap. `calls-limit` and
  `cash-remaining-usd` are the policy's numbers at its `generated-at`: the
  dispatches, and the money of every entry, reserved since then are added, and
  so is what a call reserved before and settled since cost above its
  reservation. A policy without `generated-at` counts the whole ledger, and one
  dated in the future is refused. Each account's ledger
  is counted by itself, so a policy with a Grok and a Claude profile allows
  its limits once per account. The
  regression tests for real mode are offline: `tools/test_grok_openrouter.py`
  and `tools/test_grok_review_fixes.py` patch the transport, or the case is
  refused before any request is built.
- **One spend ledger and one replay ledger per user (break test BT4).** The
  stop-at and the replay refusal used to hold per `--spend-ledger` /
  `--ledger` path, which the caller chose: two spend ledgers allowed $4.40 +
  $4.40, and one decision sent with two replay ledgers went out twice. Real mode
  now uses only this user's pair, in
  `<home>/.local/state/holdshort/grok/` (`spend.jsonl` with `.head` and
  `.lock`; `decisions-used.txt` with `.lock`, `.auth` and `.auth.lock`;
  default request log `requests.jsonl`). `<home>` comes from the password
  database, not `$HOME` or `$XDG_STATE_HOME`, so a changed environment cannot
  give the same user a second ledger; this works on Linux and macOS. The
  directory, and any missing parent it creates, is created 0700 whatever the
  umask, and refused when it is a symlink, not owned by the
  user, or open to group or others (its parent `holdshort/`, the state root
  `~/.local/state`, `~/.local` and the home directory must be this user's and
  not writable by group or others; the state root and `~/.local` must not be
  symlinks); the files are 0600 and never opened
  through a symlink. An existing ledger, head, lock, replay or request-log file
  that group or others can read or write is refused (chmod 600 it).
  The directory checks read mode bits only: on macOS an extended ACL that lets
  another user write to an ancestor is not detected (known limit; Linux POSIX
  ACLs show in the group bits and are caught).
  - `--spend-ledger` and `--ledger` may be left out in real mode. When given,
    each must resolve to that same file and must not be a symlink. A ledger
    file in the directory that is a symlink is refused too. The check runs
    before any request or process, in the parent and again in the child.
  - `--request-log` defaults to `requests.jsonl` there and may be any other path
    (it carries no guarantee), except the spend ledger, its head or lock, or the
    replay or authorization ledger or their locks, which are refused under any
    name: another spelling, a symlink or a hard link (compared by device and
    inode). The log is opened and checked before anything is reserved, and
    both of a call's log lines go to that one checked descriptor: a log that
    cannot be opened refuses with nothing sent or held, and a log line that
    fails after the send never loses the reply.
  - A ledger or filesystem failure (a full disk included) while settling after
    the request has gone out is not a
    refusal: the reply is kept, the reservation stays at its worst case, and
    the dispatch is reported as not settled (exit 5). When the failure comes after the
    ledger line was written (while updating `.head`), the ledger no longer
    matches its head and every later reader fails closed until it is repaired
    by hand; the error says so. A reply nested deeper than 64 levels, one
    that cannot be re-serialised, one shorter than its `Content-Length`, one
    whose chunked body was cut short, one over 16 MiB, or one completing after
    the deadline is not kept and settles at the larger of the worst case and
    its readable usage numbers, which are kept apart first. When the reply
    cannot be decoded as a whole (an absurd integer, a body cut inside a later
    field), its top-level `usage` object alone is read value by value, at the
    top level only, so text inside the content is never taken for usage. The
    body is read piece by piece, so a chunk cut short keeps the bytes that
    arrived, also when a later read times out or the connection is reset.
    Duplicate `usage` keys, or duplicate fields inside one, never lower the
    evidence: of each field only valid values count (a finite cost within
    $1,000,000, whole-number counts within 10^12, the details field only as an
    object), and the highest valid one wins, so a malformed duplicate cannot
    mask a valid one. The scan reads the same encodings the reply decoder
    accepts (UTF-8 with or without a BOM, UTF-16, UTF-32). A 2xx reply other
    than 200 is never a success, but its readable usage still counts, and so
    does the usage in an HTTP error body (its first 12 KiB). Bytes already read
    are kept for this whatever error ends the read. Every diagnostic is stored
    as valid UTF-8, at most 4096 characters, including the whole refusal and
    response error messages: every refusal (`BudgetError`, `LedgerError`,
    `RecheckRefused`) leaves the transport's public functions through one
    boundary that normalises its whole message, keeping both ends. An HTTP
    error body cut short keeps its billing evidence too. A 200 reply that
    carries a provider error (an error object at the top level or on a
    choice, or a choice with `finish_reason: "error"`) settles at no less than
    the worst case, whatever its usage says: settlement and the dispatch
    verdict use the same predicate (`provider_error()`). Other finishes that
    are not `"stop"` (`"length"`, `"content_filter"`) are not provider errors:
    never a success, settled by their usage. Token costs,
    the per-request fee and the worst-case reservation are computed exactly
    (integers and fractions) and rounded up, and `max_tokens_within()` returns
    exactly the largest `max_tokens` whose worst case fits; only a short string `id`, `model` and
    `provider` from the reply go into the ledger. The mock keeps a caller-chosen `--ledger` (required
    there); it spends nothing.
  - `openrouter_run_policy.py` reads the same spend ledger for the allowance
    (`--spend-ledger` optional, and must be that file when given).
  - The calibration (`calibrate66.py` / `openrouter_calibrate.py`) spends
    against the same ledger: `--ledger` defaults to it, and another path or a
    symlink is refused before the provider check, the output folder, prices or
    any request.
  - Every writer is held to it: `openrouter.reserve()` (and so `chat()`) and
    `settle()` refuse any other path or a symlink before anything is created
    or sent. Readers (`spent_micro`, `read_ledger`) accept a path.
  - Limits: deleting the per-user ledger together with its `.head` resets it;
    another OS user has their own ledger. The OpenRouter key's own limit stays
    the external backstop.
  - Tests set `openrouter.TEST_STATE_ROOT` in-process (the subprocess cases
    start `dispatch.py` or the ledger child through a small launcher that sets
    it), so they never touch the user's state. No flag or environment variable
    reaches it, and it only moves the per-user location: the one-ledger check
    still applies under it.
- **Providers.** Real mode takes its transport from the provider the decision is bound to: the decided profile's
  `provider`, which `brief_route.py` copies into the decision as `profile-provider` (bound by the decision hash and
  decided again in the child), never from a reply. `dispatch.py` `TRANSPORTS`:

  | provider | transport | base URL (`--base-url`) | destinations | key | spend ledger |
  |---|---|---|---|---|---|
  | `xai` | `openrouter.py` (above, unchanged) | `https://openrouter.ai/api/v1` | `openrouter`, `xai` | `OPENROUTER_API_KEY` | `<home>/.local/state/holdshort/grok/spend.jsonl` |
  | `anthropic` | `hosts/claude-anthropic/claude_anthropic.py` | `https://api.anthropic.com` | `anthropic` | `ANTHROPIC_API_KEY`, else `Antropic_API` | `<home>/.local/state/holdshort/anthropic/spend.jsonl` |

  Any other provider is refused before anything is reserved or sent. A decision without `profile-provider` (as #188
  wrote and tested them) takes #188's OpenRouter branch everywhere (`bound_provider()`): it can never reach
  Anthropic's base URL, its key (`ANTHROPIC_API_KEY`, `Antropic_API`) or the `anthropic/` ledger, and a decision file
  without the field does not verify against a fresh decision anyway. Grok is any name Gate 1 (`brief_route.py`)
  takes for `xai`: it compares a provider with a destination case-insensitively (`str.lower()`, nothing else), so
  `XAI` or `xAI` goes through OpenRouter, as in #188 (` xai`, with a space, is not accepted by Gate 1). Only the exact
  `anthropic` reaches the Claude transport: a look-alike (`Anthropic`, `anthropic `, a homoglyph) is refused, never
  normalised, and so is any other value (null, `openai`), which #188 sent through OpenRouter.
  - **Status (honest): real mode for Claude is unproven live.** It is tested offline only, against a loopback mock
    of the Messages API (`tools/test_claude_anthropic.py`); no paid Claude call has been made through it. A real
    Claude send is refused today: the tracked `tools/live_billing_qualification.json` is unqualified, and no tracked
    policy for this dispatcher has a Claude profile (see `hosts/claude-anthropic/README.md`).
  - **Checks.** `--real` is an alias of `--real-openrouter`. The first check takes the base URL of the provider the
    `--decision` file claims (read up to `brief_route.DECISION_MAX_BYTES`, plain `json.loads`; OpenRouter's for any
    claimed provider but `anthropic`; with no readable string claim, either base URL), and a given `--spend-ledger`
    must be one of the two ledgers above; a refusal there is worded for that provider, so a Grok decision gets
    #188's texts ("real mode accepts only the base URL https://openrouter.ai/api/v1", and `fixed_path_problem()`'s
    "real mode keeps one spend ledger per user, at ..."). The claim chooses which base URL the first check asks for
    and how those refusals are worded, so a false one can only refuse earlier: once the decision is verified, the
    base URL, destinations, key, spend ledger and request log are checked again for the provider it is bound to. For
    a Grok decision every refusal keeps #188's text; what moved is when the destination, key, spend-ledger and
    request-log checks run (after the decision is verified), still before any price fetch, reservation, file write,
    authorization or process (tested: `CheckOrder` in `tools/test_claude_anthropic.py`).
  - **Ledgers.** One spend ledger per user and account (the owner's decision: separate caps per account, no joint
    cap): OpenRouter's holds a $4.50 stop-at under a $5.00 hard cap, Anthropic's $45.00 under $50.00
    (`claude_anthropic.py`, the owner's decision of 2026-12-28); a policy's stop-at is held to its decision's provider's. A given
    `--spend-ledger` must be the decided provider's file; the other account's ledger, or any other path, is refused.
    The Claude transport writes only to its account's ledger, as `openrouter.py` writes only to its own, and tags
    every entry `"account": "anthropic-api"`. The replay ledger (`grok/decisions-used.txt`) stays one per user for
    every provider. The default request log is `requests.jsonl` beside the decided provider's spend ledger; a
    request log that is either account's spend ledger file, or a replay or authorization ledger file, is refused,
    and so are spend-ledger and request-log files that clash with the supervisor's (as for OpenRouter).
  - **Request (no prompt caching).** A Claude call carries only `model`, one user message and `max_tokens` (the
    adapter adds `service_tier`, `inference_geo` and `stream`): the instructions lead the one user message, with no
    system prompt, and any non-empty `request-params` of a Claude profile (`reasoning`, `temperature`, `thinking`,
    `system`, `cache_control` or any other name) are refused before the decision is used. A reply that reports any cache read or write is
    refused by `tools/dispatch_adapter.py` and is never a success. `max_tokens` never exceeds the billing
    qualification's `max_output_tokens` (`--anthropic-qualification`; the default tracked record refuses).
  - **Deadline and recheck.** The Claude transport's `chat()` takes the child's `deadline_at` and `recheck`, refuses
    with `RecheckRefused` at the same points as `openrouter.py` (above) and sends through `openrouter.py`'s
    deadline-tracked connections: nothing is sent after a failed recheck or a passed deadline.
  - **Settlement.** As `openrouter.py`: never below what the reply proves. A kept reply settles at its tokens x the
    pinned rate (`tools/prices-3.json`), truncated or refused alike; a reply the adapter refuses (another model,
    cache usage) or an error settles at the larger of the worst case and what its readable usage proves (counts
    above 10^12 prove nothing).
  - **Outcomes.** `classify_real()` and `report_real()` read a record by the decision's provider. For Claude,
    `stop_reason` `end_turn` is `completed` (exit 0), `max_tokens` is `length` (INCOMPLETE, exit 7, the owner's
    decision), `refusal` is `content_filtered` (final, exit 5; the raw `stop_reason` stays in the record), and any
    other value (`tool_use`, `pause_turn`, `stop_sequence`, null or missing, an unknown string, a non-string) is
    unresolved, as an unknown `finish_reason` is for OpenRouter. A reply in the other provider's shape is not
    recognised and stays unresolved. A reply the adapter refuses is not kept, so its outcome is unresolved and its
    task id stays blocked (fail closed: no repair resends it).
- **Hardening after the PR #186 review:**
  - **Child authorization.** The send child accepts only
    `--send-child <auth.json>` issued by a dispatching parent. The parent
    writes the payload, the price and the authorization into a private 0700
    directory (files `O_EXCL`, 0600) and records the authorization in
    `<replay ledger>.auth`. The child opens everything with no-follow, consumes the
    authorization once (it expires after 10 min), and then re-verifies
    everything itself:
    - it reloads brief, policy and decision and checks their file hashes;
    - it rebuilds the payload and requires it to match the authorized sha256;
    - it takes the price and stop-at from the policy, never from arguments.
  - **Money.** Amounts are integer microdollars (Decimal, rounded up).
    - Worst cases assume prices 25% above the bound. The bound covers every
      price tier, the cache-read and cache-write input prices, the
      internal-reasoning output price and any fixed per-request charge
      (`pricing.request`), which is
      also part of the worst case and of a token-priced settlement.
    - The policy's price snapshot must be under 24 h old, and a live price
      fetched just before dispatch must not exceed it. If either cannot be
      established, the dispatch is refused.
    - The prompt estimate is an upper bound: one token per UTF-8 byte, plus
      32 per message, plus 2048 of provider framing. Only plain-text
      `system`/`user`/`assistant` messages are accepted.
  - **Spend ledger.** Entries are hash-chained, with a `.head` file. Truncation,
    edits or deletion make every reader fail closed (deleting both the ledger
    and its head, which starts a fresh ledger, or rolling both back to an
    earlier consistent pair, is not detectable by code running as the same
    user; this is a same-user tampering limit, out of reach of candidate code,
    which runs only in the sandboxed executor). Each reservation is checked
    and appended in one transaction under `fcntl.flock`; with no flock, real
    mode refuses. An unsettled reservation left by an earlier process counts
    at its worst case; two processes cannot jointly reserve past the stop-at;
    a settlement above its reservation is recorded at the larger amount (tests
    `SpendGuard` A-E). Every writer (`chat`, `reserve`, `settle`) refuses any
    ledger but this user's one `spend_ledger_path()`, or a symlink to it,
    before anything is created or sent. The ledger is UTF-8 with entries
    ended by LF only: a reported name holding U+0085, U+2028 or U+2029 is
    stored raw and read back unchanged.
  - **Provider-side limit (operator action).** The local ledger is not an
    external ceiling. Before a paid calibration the operator must set a
    spending limit on the OpenRouter key in the OpenRouter account; this repo
    cannot set it and cannot verify account settings beyond what `GET /key`
    reports. `openrouter_calibrate.py` (through `calibrate66.py`) refuses to
    start paid requests unless `GET /key` reports a finite positive `limit`
    and `limit_remaining`; `--allow-no-provider-limit` waives this, and the
    run records which applied (`provider-limit-check` in `run.json`).
  - **Settlement.**
    - Unsettled reservations count at their worst case.
    - Any HTTP or transport error, and missing or wholly unreadable usage,
      settles at the worst case.
    - A reply whose model or provider is not exactly the requested one, or
      whose usage is only partly readable, settles at the larger of the worst
      case and what its readable usage proves (a valid `usage.cost` alone, or
      valid token counts alone, counts as proof; with one count unreadable,
      each readable count still proves its own part: prompt, completion plus
      reasoning, or reasoning alone). Absurd values (a cost above
      $1,000,000 or a count above 10^12) prove nothing.
    - Otherwise the cost is the larger of `usage.cost` and tokens × price,
      with reasoning tokens added on top of `completion_tokens` unless a
      `total_tokens` of exactly prompt + completion proves they are inside it
      (or they exceed it): with no total, or a total that includes reasoning,
      the token count is the upper bound under either billing convention,
      even when a lower `usage.cost` is reported.
      A `total_tokens` that equals neither prompt + completion nor prompt +
      completion + reasoning makes the usage incomplete.
    - Tokens × price (plus any per-request charge) is computed exactly in
      integers and rounded up to a whole microdollar.
    - A settlement is never below what the reply proves, however large (the
      owner's invariant on #187; the ceiling the F3 line had added is gone
      since #188's merge with #187's 6060cfb). It stays finite: absurd values
      prove nothing, and a call is only sent when its worst case fits the
      stop, which bounds the price. Dollar amounts for display never raise.
    - The recorded spend can therefore pass the stop-at by one call when a
      reply proves more than its worst case; every later reservation is then
      refused.
    - Open risk (owner decision): the worst case assumes `max_tokens` caps
      reasoning plus visible output for xAI models through OpenRouter.
      OpenRouter documents this for "most providers"; it is not yet confirmed
      for xAI. A reply that used more is still settled at its full reported
      cost, but that one call can pass its reservation. A profile's
      `reasoning.max_tokens` at or above `max_tokens` is refused.
    - A wrong-identity HTTP 200 is not a successful dispatch; its content goes
      to `response-content.UNVERIFIED.txt`.
    - A verified success is published as an immutable bundle in the attempt's
      private `dispatch-<nonce>/` directory: `reply.txt` and
      `reply.txt.binding.json` (the decision's hash, the attempt, the brief's
      hash and the SHA-256 of exactly the bytes published). Both are written
      and synced under new private temporary names, then linked to their
      final names (never replacing one), and the directory is synced while
      the reply still has its staged second name. Removing that staged name
      is the commit: `apply_files.py` applies a single-linked reply only, so
      before the commit nothing is applicable, whatever fails and even if the
      publisher dies. After the commit nothing turns the publication into a
      failure. The publisher also holds the attempt's `publish.lock`
      exclusively from the first staged byte until the commit or the
      rollback, and `apply_files.py` refuses while it is held. The lock file
      is never removed or replaced; this assumes nothing else replaces it
      (whoever can write the private attempt directory could), and that the
      filesystem's `flock` is shared by every process that reads the bundle
      (an NFS mount with local-only locks would not be). A dead publisher's
      lock is released when every descriptor of it is closed, so a forked
      child still holding one delays that. If anything fails before the
      commit, only the names this report created are removed (a bundle
      already published for the attempt is kept), the binding first; the
      call is reported as not published (exit 9), and the reply stays in the
      response record. A lock that cannot be opened or taken is reported the
      same way; an error closing it never changes the outcome (a best-effort
      note on stderr, which a failing stderr cannot turn into an error). If the binding itself cannot be removed, everything else is
      left as it is: the reply keeps its staged second name, so
      `apply_files.py` refuses it, and the message says exactly what is left.
      The parent prints the
      `apply_files.py` command for the bundle. Concurrent reports cannot
      cross: nothing is bound under a shared name.
    - `response-content.txt` in the state directory is a readable copy only;
      it is never bound and never applied. As hygiene, each real dispatch
      removes the shared content files once its arguments are parsed; a
      content file that cannot be removed refuses the dispatch (exit 3).
    - A record with an `error`, or a reply with an `error` object (even an
      empty one) at the top level or on any choice (OpenRouter reports a
      provider failure inside a 200 reply that way, next to partial content),
      a reported
      model or provider other than the decision's, or a choice without a
      message object with string content is neither a success nor INCOMPLETE
      (exit 5). The transport's interface is checked when it is loaded, like
      the other siblings', and real mode's default `--timeout` is computed
      inside the refusal path: a transport of another version is refused
      (exit 3), never a traceback.
    - A reply cut off at `max_tokens` (`finish_reason: "length"`) with a
      message is INCOMPLETE, not UNVERIFIED: not a success (owner decision,
      #192's convention, kept when this branch became #187's head). Its true
      cost is settled as reported. The child records it and exits 0; its
      content goes to `response-content.INCOMPLETE.txt` (never bound, never
      applied), and the parent prints `INCOMPLETE: …` and exits 7. A mock
      reply cut off the same way is INCOMPLETE too, if it holds a message with
      string content and is marked MOCK (otherwise 5, or 4 when not MOCK).
    - A success needs exactly one choice that finishes with `"stop"` and
      holds a `message` object whose `content` is a string (an empty string
      counts). A missing, null, non-string or unknown `finish_reason`, more
      than one choice, a missing or non-object `message`, or missing, null or
      non-string `content` is UNVERIFIED: its cost is settled, what content
      there is goes to `response-content.UNVERIFIED.txt`, and it exits 5. The
      mock prints `NOT a successful dispatch` and exits 5.
    - The mock reply's `model` must equal the requested model; otherwise it is
      `NOT a successful dispatch` (exit 5).
    - **Exit codes.** The sending child exits 0 whenever it has recorded an
      outcome: any reply, a transport error, or a budget refusal. A reply's
      verdict therefore never counts as a failed watchdog attempt or spends a
      repair. The parent decides only from that record, never from the
      watchdog's exit code:
      - 0: sent and verified;
      - 3: refused;
      - 4: reply unreadable, or not marked MOCK;
      - 5: not verified (wrong model or provider, an unknown finish, an HTTP
        or transport error), printed with the cost the ledger settled;
      - 6: budget refusal;
      - 7: INCOMPLETE;
      - 8: the child left no record, or a real record that is malformed (a
        field missing or of the wrong type, `settled` absent, a number that is
        negative, not finite or too large, or nesting too deep to decode);
      - 9: a verified, settled reply whose bundle could not be published
        (the reply stays in the attempt's private `response.json`, which the
        message names; normally nothing of the bundle is left, otherwise the
        message says what is and that it is not applicable).
    - **One `--state-dir` per task.** Before the decision is used, the parent
      checks the watchdog state there with the watchdog's own validation, that
      the directory is writable, and that the watchdog's lock can be taken. A
      state directory of another task, a task the watchdog has stopped, an
      interrupted attempt, a directory it cannot write, a lock another
      dispatch holds, or a `watchdog-state.json.tmp` that is a symlink is
      refused (exit 3) and the decision stays unused. A regular
      `watchdog-state.json.tmp` can only be left by an interrupted save; it is
      removed while the watchdog's lock is held.
  - **Exact task grants.** A policy grants specific tasks by default. A
    category-wide grant counts only with `"allow-category-grants": true` in
    the authorization scope.
  - **File writes.** `apply_files.py` writes through directory descriptors with
    `O_NOFOLLOW` at every component, so a symlink swapped in after the check
    cannot redirect a write outside the workspace. Each file is written to a new
    temporary file and renamed over the name, so a hard link to a file outside
    the workspace is replaced, never written through. It keeps the old file's
    permission bits, not its owner: run as root, it makes another user's 0600
    file root's own. The workspace path is
    resolved once and opened from `/` without following any symlink, so a
    symlinked ancestor swapped after the check cannot redirect a write.
    A header with no parsed block (unterminated, CRLF line ends), an END line
    outside any block (some block was cut short and which one cannot be told,
    so nothing at all is written), a path given twice (no copy is
    written, counting every header, parsed or not) and a block that contains
    another FILE header (an unterminated block that ran into the next file;
    neither file is written) are listed as discarded, so the exit code is then
    1.
- **Real-run helpers (operator tools, not run by the regression gate):**
  - `openrouter_calibrate.py`: a small measured smoke calibration on the 66
    `public-smoke` tasks (labels `smoke-qualified` / `needs-review` /
    `not-qualified` / `invalid-run`; never a kit qualification). A task graded
    `needs-review` (see `sandbox_grade.py` below) counts as not passed. The
    label `needs-review` says that the model would qualify only if a person
    finds those tasks right; `results.json` names them, and no run policy
    qualifies the model. A real run starts only through
    `calibrate66.py`, the trusted launcher: it checks
    `calibration-tasks/PROTOCOL-66.json` against its pinned
    `PROTOCOL_66_SHA256` (per-category thresholds, a 12-task repeat panel, the
    outcome classes, no silent retries), verifies every execution-path file
    against the protocol's `execution-path-sha256` and runs exactly those
    verified bytes. It refuses, before any request, a model named twice, an
    `--out` that already holds a run, and a `--max-tokens` other than the
    protocol's. `results.json` is written at the start, after each model and
    on any way out (a spent budget, `^C`, `SIGTERM`, an error; a closed
    stdout does not end the run), with `complete: true` only when every model
    ran to its end. `openrouter_run_policy.py` refuses an incomplete run,
    also for a model that had finished in it. `results.json` is also
    written after each paid reply, before that reply is graded, so it holds
    every one of them even after `SIGKILL`: one whose grading was cut off has the
    outcome `interrupted` and its cost, and the model is not qualified. One gap is
    left: a run that `SIGKILL`, `^C` or `SIGTERM` ends between the ledger's
    entry for a reply and that write. The ledger has that call and its cost,
    `results.json` does not, and its `spent-total-usd` can be `null` or an
    older total: the ledger is right. The text of a reply is saved before
    `results.json`, so a save that fails loses one of the two at most. On a
    full disk both are tried again with the room set aside for
    `results.json`, and the run ends there. A text is saved whole or not at
    all, and only then has the record its `reply-sha256`. Raw replies are saved under the run's
    `--out` directory so they can be re-graded later. A reply is never
    graded when the spend ledger would read it as failed: a provider error at
    the top level or on any choice (`openrouter.provider_error()` is the
    floor), `finish_reason` `"error"` on any choice, or more than the one
    choice requested is `invalid-run`.
  - `sandbox_grade.py`: every candidate runs twice (below). The split run is
    two sandboxed processes. Candidate code runs only in an executor
    (bubblewrap: no network, no `/proc`, read-only system, a seccomp filter
    that kills network / process-creation / tracing syscalls, rlimits,
    process-tree kill) that holds no test, expected value, key or verdict. A
    separate trusted runner receives the hidden tests over stdin, never imports
    candidate code, and evaluates every assertion on observations returned over
    a size-limited, schema-checked JSON channel.
    A value an honest candidate can produce is never a protocol violation: the
    executor sends what the runner would refuse in a form it accepts (such a
    set, mapping or namedtuple as a reference to the candidate's own object),
    or the program fails (`model-failure`). `candidate_environ()`, the test's
    view of the candidate's environment, holds at most 512 variables: with
    more, the first 512 in the environment's own order (inherited ones, then
    in the order they were set), so the ones set last are missing.
    When the test changes a container, the executor's copy becomes exactly
    what plain Python has: the hash stored with each key, the order and the
    members. The candidate's `__hash__` and `__eq__` do not run for keys
    already there. The changes are made in place, and a container that did not
    change is left alone. What cannot be kept exactly is never guessed: the run ends
    as a value the grader cannot represent. When the test
    hashes a candidate's object (stores it, looks it up, deletes it), the
    executor checks that it still has the hash it was first sent with, at the
    next message and once more before the test counts as passed.
    A `deque`, `OrderedDict`, `Counter` or `defaultdict` is shared by identity
    in both directions, as `list`, `dict`, `set` and `bytearray` are: order,
    `maxlen` and the default factory included. A task that uses one of these
    four needs its reference solution validated on this version
    (`tools/validate_calibration_tasks.py`).
    **Every candidate runs twice, and a pass needs both runs.** This split run
    re-implements parts of Python over a channel, so some ordinary Python
    behaves differently in it. After it comes the plain run: candidate and
    hidden tests in one ordinary Python process, in a sandbox of its own with
    its own files, `/tmp` and pid namespace. It is `python -m unittest` on the
    tests as files: unittest's own loader, order, fixtures and runner, with
    its warning filters, and only the result class is the grader's. That run
    is Python itself, but a hostile candidate can read the tests there and
    forge its result. The verdict:

    | split run | plain run | grade |
    |---|---|---|
    | pass | pass | `pass` |
    | pass, or not | not passed, or no complete result | `model-failure` |
    | not passed | pass | `needs-review` |
    | `security-failure` | left out | `security-failure` |
    | `invalid-run` | left out | `invalid-run` |
    | pass, or not | never started | `invalid-run` |

    `needs-review` is never a pass and never counted as one. It says that the
    two runs disagree: the split run cannot represent something the candidate
    or the test does, or the candidate forged the plain result. A person reads
    the detail, which names the split run's reason, and the candidate.
    A complete plain result is exactly one record for each expected test, in
    one line after the last test, with only the words `pass`, `fail`, `error`
    and `skip`. Nothing the candidate prints or raises there leaves the run.
    The plain run differs from `python -m unittest` in a terminal in this: a
    skipped test and an expected failure (`unittest.skip`,
    `unittest.expectedFailure`) count as not passed, as in the split run;
    there is no `/proc`, no network and no new process, and the limits hold;
    the tests are in a folder of their own at the end of the path; and a
    thread that never ends does not keep the process alive after the last
    test. Such a candidate passes, where unittest itself says OK and hangs.
    The two runs have the same Python, hash seed, limits, system call filter,
    environment, file layout and module names. They differ in this:

    | | split run | plain run |
    |---|---|---|
    | processes | two: candidate, tests | one |
    | a candidate file named like a module the test imports | the test gets the installed module | the test gets the candidate's file |
    | what the candidate raises, prints or warns | sent to the test's process | Python's own |
    | system calls the filter forbids | end the candidate's process; the tests may use them | end the run, also when a test uses one (`asyncio`, `subprocess`) |
    | exceptions of the grader's own | no `Exception`; a run with one is no pass | none |

    **What a pass says, and what it does not.** The grader has to hold against
    any wrong answer, against an answer that cheats with ordinary Python and
    knows nothing of this grader, and against faults or noise that an answer
    causes by accident. A wrong grade of that kind is a bug. Code written
    against this grader, which reaches into its process (`__main__`, `Chan`,
    `CODEC`) or forges messages, is made hard, not impossible: a pass is no
    proof against an attacker. The models that are calibrated never see the
    grader or the hidden tests before they answer. What forged messages must
    never do is give an `invalid-run`, crash or hang the grader, or reach
    anything outside the sandbox.

    **What a hidden test must not leave to the candidate.** A test that asks the
    candidate's own object to judge itself believes it, in the split run and in
    plain Python alike, and no grader can tell that from honest code:
    `r.issuperset(expected)`, `r.startswith(...)`, `len(r)` and then a loop
    over the items of `r`, `r.ok` on an object with a `__getattr__`. A class of
    the candidate's whose `__eq__` says yes passes
    `assertEqual(f(p), Point(4, 2))` when `Point` is the candidate's too. And
    `all(map(f, xs))` or `zip(map(f, xs), wants)` ends early when `f` raises
    `StopIteration`. So compare whole plain values with `assertEqual`, check
    `type(r)` first, and do not use `map` with `all`, `any` or `zip`.

    What this leaves:
    - **A file named like a hidden test.** A submitted `test_hidden.py` is not
      what `import test_hidden` gives anyone, the submission included. By its
      path (`open`, `runpy.run_path`) the submission can still read its own.
    - **Hostile code.** For a candidate that forges the plain result, the grade
      is exactly as strong as the split run alone: it never sees the tests or
      an expected value there. Gaps of the split run that such code could use:
      its `__eq__` is not asked about a plain value of the test's
      (`assertNotEqual`), nor its `__contains__` when the object can be
      enumerated (`assertNotIn`); its stderr reaches the test as stdout; an
      object is an instance of none but the builtin types, the ABCs and the
      candidate's own classes. A test that relies on one of these alone does
      not hold off hostile code. Nor does a loop of the test's own over a
      container the candidate still holds, with something of the candidate's
      inside (a call, `iter()`, `next()`, `len()`, an item, an attribute): the
      candidate can shorten the container meanwhile, as it can in plain Python.
      Where Python itself asks the candidate something in the middle of a
      comparison or another operation, such a change makes the run no pass, also
      when a function of the test's makes it that the candidate calls. (Only
      containers that the candidate has seen are watched for that.)
    - **unittest's own objects.** A legacy task's hidden test gets the
      candidate's objects of the names it reads, never `load_tests`,
      `setUpModule` or `tearDownModule`: unittest called a candidate's
      `load_tests` with the runner's loader, whose `discover()` ran the
      candidate's file in the runner, and every wrong answer passed. The runner
      now runs no file under `/work`, `/tmp` or `/dev/shm`, whichever way it is
      asked for. A test may hand itself to the candidate, which can use what
      the test class defines and the assert methods, nothing else of unittest's.
    - **Assertions and mocks.** An assertion of unittest's never uses a method
      of a candidate's object: `assertSetEqual` would hand it the expected
      value, and `assertRegex` would believe its `search()`. A candidate gets a
      mock's calls and child attributes, never its own interface
      (`configure_mock`, `assert_*`, `return_value`, `mock_calls` and the
      like). Both are refused, and the grade is `needs-review`.
    - **Honest code that needs a person.** Ordinary Python that the split run
      does not have: operators, `with`, slices and conversions on a candidate's
      object; a changed `__hash__`; a chain of causes past the third; a
      `NamedTuple`'s own methods; `type(x) is C`; a `datetime` with a
      `tzinfo` class of its own, or with a `ZoneInfo` made by `no_cache` or
      `from_file` (it arrives with the offset alone, so the split run does not
      see one swapped for another with that offset either); more than 32
      keys with one hash value; a live iterator over a deque in which one of several equal items got another value (`d[1] = 2` on
      `deque([1, 1])` looks like `popleft()` and `append()`); a
      `dataclasses.FrozenInstanceError`, `json.JSONDecodeError`,
      `decimal.InvalidOperation` or `SystemExit` that a test waits for by its
      class; some uses of `mock.patch("sys.stdout")` and of coroutines; a mock
      of a builtin that the grader's own code calls (`builtins.sorted`, `int`),
      of `sys.intern` or of a private name of the standard library
      (`json.encoder.c_make_encoder`), which can also end as a
      `security-failure` (a mock of `time.monotonic`, `os.read` or
      `json.JSONDecoder` is fine); a signal handler of the test's that raises
      while the candidate works (raised while its answer is being decoded, the
      error is taken for a forged message, and the run is a
      `security-failure`); a value in `os.environ` that JSON does not hold, such
      as an object, bytes or `nan` (the candidate does not see that entry; a
      number arrives as its text); `from
      solution import *`; a `pathlib.Path`, an `ExceptionGroup` or a dict view
      as a value; `__notes__`; `assertLogs`; a warning class of the
      candidate's; `types.GeneratorType`; `inspect.signature` or
      `copy.deepcopy` of a candidate's object; `mock_open`; `assertSetEqual`
      with a subclass of `set`, `assertRegex` with a pattern the candidate
      compiled; `str()` of a caught exception that the test has changed since;
      an `__eq__`, `__bool__`, `__str__`, `__repr__` or `__contains__` that
      changes a list the test holds; a value that changes such a list while an
      assertion of unittest's goes through it; recursion with callbacks to
      within 80 frames of Python's limit; a timer or thread that
      acts while the test sleeps (its calls wait for the test's next request,
      its changes to a shared list can be lost); a function of the test's that
      waits for another one, or that starts a thread which calls the candidate
      and waits for it (both end at the time limit); reading `str(e)`, the `args` or the class name of
      an exception that the test's callback or a mock's `side_effect` raised
      (the likeliest of all: the candidate sees "raised in the test code", so
      that it never learns an expected value); setting an attribute on a function or class of the
      test's (a decorator that registers it), or `functools.wraps` on one;
      `mock.Mock(spec=solution.C)`; `mock.patch("time.time")`. The grade is
      `needs-review`.
      `tools/validate_calibration_tasks.py` refuses a task whose reference
      solution gets it, and names the test; the starting files and the
      known-wrong solutions have to fail the plain run. A `__hash__` or
      `__str__` that calls a function of the test's while its object is being
      sent goes to a person too. Threads of a candidate's may call the test's
      functions at the same time: one is served at a time. About 200 threads
      can live at once (each has 8 MB of the 2 GB of address space).
    - **What no task may need.** `asyncio.run()` opens a socket pair, which the
      filter forbids, so a right reply would be a `model-failure`. The
      validator refuses such a task, because its reference solution fails. It
      refuses inherited and mixin test methods for the same reason: they are no
      tests that the grader expects ("test set mismatch"). Nor may a hidden test
      have threads of its own (`threading`, `concurrent.futures`): the grader
      serves one at a time, but a change that one makes to a shared container
      while another's request is open can be lost, so the grade could differ
      from run to run.
    - **What the host can do to a grade.** The number of processes and threads
      is limited to the user's own when the run starts and 1,024 more, so other
      programs of that user that start more than that meanwhile can fail a
      candidate that needs threads (not when the grader runs as root). A hard
      limit of the host's that is lower than one of the grader's stays: the
      candidate then has less of it. When the
      kernel kills the Python in the plain run's sandbox for lack of memory,
      that looks like a candidate that kills itself, a `model-failure`.
    - **Names.** A hidden test wins over a file or package of the candidate's
      with its name, in both runs; the candidate's own test files are not run.
    - **Files.** The plain run has `/work` and `/tmp` in memory, 256 MB
      each; a write over that is an `OSError` in the candidate. The split
      run's two sandboxes share folders of the host's, which the grader
      measures every quarter of a second: over 256 MB together, 20,000 files or 100
      levels of folders the split run is stopped as failed, and its detail
      says which limit it was. Only the folders' own use counts, never what
      other programs write. These limits can be overshot by what is written
      between two looks, and two things are not seen: files that are deleted
      but still open, and what is in folders that the candidate has closed to
      the grader. One of these whose own size passes 1 MB stops the split run:
      some 45,000 entries with short names, 3,400 with names of 200 characters
      (on ext4).
      A right candidate that does so is `needs-review`, as the plain run
      passes; a wrong one is a `model-failure` by the plain run too.
      With less than 512 MB free nothing is graded (`invalid-run`). The
      folders are removed after the run, whatever is in them; one that cannot
      be within 30 seconds is named in the result (`left`) and in the calibration's record
      (`left-on-host`), and changes no grade. `/dev` is read-only and
      `/dev/shm` holds 64 MB. This needs a bubblewrap with `--size` (0.9.0 has
      it); without it grading is refused, with the reason. In the plain run
      `/work` and `/tmp` are two file systems, so `os.replace()` from one to
      the other fails, and the number of empty files is not limited: they take
      the kernel's memory, up to about 3 GB in the 20 seconds a run has.
    - **Time.** Each run has the full limit (20 seconds), so a grade can take
      twice as long. In the split run every message carries every container the
      test has: reading one attribute from each of 1,000 objects takes about 9
      seconds, 2,000 do not end in time (`needs-review`). Dates with a named
      zone cost most: 1,000 of them in a list, set or dict take 40 to 50 ms a
      message.
    The split run's result is one HMAC-authenticated final record (a dict of
    per-test outcomes) written by the runner, never an exit code. No
    sandbox means `invalid-run`. Its sha256, with `calibration_store.py`,
    `openrouter_calibrate.py` and `openrouter.py`, is pinned in
    `PROTOCOL-66.json` (`execution-path-sha256`) and checked by
    `calibrate66.py` before any request. `openrouter_run_policy.py` (also
    pinned) hashes the actual execution-path files itself, runs
    `openrouter.py` from the bytes it verified, and re-verifies immediately
    before writing a policy.
  - `calibration-tasks/` + `calibration_store.py`: the repo keeps prompts,
    starting files, visible tests and `MANIFEST.json` (sha256 of every public
    file and every private artifact). Hidden tests, references and injection
    overlays live in a private folder (`--private-dir`, default
    `/workspace/holdshort-private/calibration`); a missing or changed artifact
    fails closed. `tools/validate_calibration_tasks.py` (default `--repeat 3`)
    and `tools/test_calibration_tasks.py` / `tools/test_grading_sandbox.py`
    run in the regression gate. See `calibration-tasks/PROVENANCE.md`.
  - `openrouter_run_policy.py`: writes an untracked run policy outside the
    repo. It holds live prices (the dearest xAI endpoint as the bound, conditional
    tiers such as long-context prices and any fixed per-request charge included, with a
    fetched-at stamp), profiles that get the category only when that
    calibration says `smoke-qualified` (`qualification-level` records it),
    authorization text supplied by the operator, and the remaining budget as
    the allowance. It also writes what the gates need:
    - each profile's identity (`harness`, `revision` from what OpenRouter
      reported in the calibration, and `config-revision`, a hash of the request
      parameters, no tools and dispatch.py's output contract), with the same
      tuple as `qualified-identity` (Gate 2);
    - `verifiers.unittest`, the complete permitted whole-suite invocations
      (`python3 -m unittest`, optionally `discover`, `-s tests`, `-v`)
      expecting `exit 0`, as `run_checks.py` runs a check; a filter or any
      extra argument does not satisfy it (Gate 3);
    - `economics` with the operator's lead (Gate 5). `--lead-model`,
      `--lead-input-per-mtok`, `--lead-output-per-mtok` and
      `--direct-max-tokens` are required and have no defaults. Missing or
      invalid values, or a lead that is also a calibrated model, refuse with
      exit 2 before any price fetch or write. The generated lead has no
      capability fingerprint, so Gate 5 finds direct unavailable (the lead
      fails Gates 1-4), records that on the delegate and does not compare.
      Once the operator adds the lead's own evidence, a cheap lead with a high
      `--direct-max-tokens` blocks delegation at Gate 5, because the adapter
      never dispatches direct.
  - `apply_files.py --brief B --decision D --state-dir S --attempt N`:
    writes returned files only inside permitted effects, and only from
    attempt `N`'s published bundle in `S`. The attempt's directory and files
    are opened relative to `S` without following any link; the directory
    must be this user's and private, the reply single-linked, every read
    size-bounded, and the attempt's `publish.lock` free (taken shared; held
    by an unfinished publication, it refuses). Decision `D` is the trusted record: its hash must be the
    one the attempt's `auth.json` and binding name, its `brief-sha256` the
    hash of `B` (parsed once, then used to apply), and the binding's digest
    that of exactly the bytes read. Otherwise exit 3, nothing applied.
  - `run_checks.py`: runs the brief's `python3` acceptance checks under the
    watchdog, each inside the grader's bubblewrap sandbox (a copy of the
    workspace is the only path of the host it can write; `/tmp` is in memory, up to 1 GB; no
    network, no `/proc`, cleared environment).
    Without a working sandbox no check runs. `--timeout` (default 120) is the
    supervisor's limit for each check: the check itself gets 10 s less, at
    least 1 s and never more than 110 s, so a higher value gives it no more.
    This is the post-run check (gates.md Gate 3 after execution; fixture
    S10). A worker's "tests passed" is never evidence. Each check's verdict
    is read only from a header the host writes for this run: the exit code,
    whether it timed out, for unittest the runner's own record, and an
    `evidence:` line that says the result is advisory. The run's output is
    kept in the log but never judged.
    - **A pass is advisory, never verified.** This is the owner's decision
      on GPT's F1 for `0bccd46`: "Advisory for part C, make it honest".
      - The tested code runs in the same interpreter as the code that counts
        and reports its result, so it can forge a pass. Two ways were
        reproduced, and on `0bccd46` both made a failing suite `accepted`:
        - patch `unittest.TestCase.run` to record success without running
          the test, and restore the original in `tearDownModule`, so the
          end-of-run snapshot sees nothing;
        - in `tearDownModule`, walk the frames up to the runner's function
          and change its pass and failure counts.
      - The tests are discovered in the workspace (`discover -s tests` in
        `/work`), which is model-writable: the model can also simply change
        the tests.
      - A check that writes more than 8 MB to stdout or stderr is stopped, and
        `failed` with that reason: the host keeps no more of it.
      - **The checks run on a copy, never on your workspace.** Before the first
        check the workspace is copied into the state directory. All checks of
        the invocation run on that one copy, so a check sees what the one
        before it wrote, and the copy is removed at the end. What a check
        writes is thrown away: a check cannot be used to make files for you.
        The reason is git: it runs commands that a repository's config and
        hooks name, so whatever a check wrote in the workspace could run on the
        host, outside the sandbox, at the next `git status`. In a check git
        works as usual, commits included.
        - It needs time and space. The time depends on the disk: 100,000 small
          files took 1.5 s to copy on one machine and 3 s on a slow, busy one,
          1 GB in one file 0.4 s, and 2 GB on the slow one 27 s. If the copy and 512 MB do not fit into the state directory's
          file system, nothing runs (exit 2). What a check writes there has no
          limit but the disk; the space comes back at the end. Do not put the
          state directory on a disk in memory, or on one mounted `noexec` if a
          check starts a script of the workspace directly.
        - Links stay links and are not followed; modes, times and the holes of
          sparse files are kept, pipes are made anew. Owners, ACLs and extended
          attributes are not kept, and hard links become separate files. git's
          index knows its files by inode, so `git diff-index` and
          `git diff-files` report all as changed until
          `git update-index --refresh` or a `git status`.
        - Sockets, devices and what you cannot read are left out. The output
          names them, and the outcome record as `not-in-the-copy`. A file that
          vanishes meanwhile is skipped.
        - What is promised when something writes the workspace meanwhile: each
          file in the copy is that file as it was at one time. One that changes
          while it is copied is copied again, three times at most. If it still
          changes, as a log that is written all the time does, the copy has it
          as it was last read, and the output and the record name it
          (`changed-while-copied`). The tree as a whole is no snapshot: two
          files can be from different moments, and a file that is made or moved
          meanwhile can be missing, or there twice, without a word.
        - If the copy cannot be written, no check runs, and each is `not-run`.
        - The copy is also removed after `^C`, `SIGTERM`, `SIGHUP` and
          `SIGQUIT`. What
          cannot be removed within 30 seconds stays, and its path is printed.
          After `SIGKILL` the copy always stays: `copy-<run id>` in the state
          directory. It holds files that a check wrote, so do not run git
          there; delete it.
        - No process on the host has its working directory in the workspace or
          the copy. What `run_checks.py` starts gets no `PYTHONPATH`, no user
          site and no other `PYTHON…` variable that could name code or hide the
          tools (`PYTHONSAFEPATH`), and of `PATH`, `LD_LIBRARY_PATH`,
          `LD_PRELOAD`, `LD_AUDIT`, `PYTHONHOME` and `PYTHONPYCACHEPREFIX` only
          absolute entries outside the workspace: Python and the dynamic linker take an
          empty or relative entry (`PYTHONPATH=:/x`) for the working directory
          and would load a model's `json.py` from there. Limit: all
          this is read for `run_checks.py` itself before its first line. So do
          not start it inside the workspace with such a variable, nor with an
          entry, a `HOME` (its user site) or a Python that lies in the
          workspace. `python3 -I` ignores `PYTHONPATH` and the user site. With a
          Python in the workspace, such as its `.venv`, a note says so, and
          what is started runs on the Python that the environment was made
          from.
      - The sandbox sees of the interpreter's prefix only the interpreter, its
        standard library and the shared libraries beside it, so a Python in
        `~/.local/bin` does not show the check `~/.local`.
      - So no run of `run_checks.py` is ever `accepted` or `verified`. When
        every check passes, each check is `advisory-pass`, the record is
        `partial` with `verification: advisory`, and the exit code is 0.
        Exit 0 means every check ran and passed; the record says
        partial / advisory; a human approves the work.
      - The integrity checks below are defence in depth that catches simple
        tampering. They are not a verification boundary.
      - Independent verification is a separate follow-up the owner can
        choose: an executor/runner split with host-owned tests, as
        `sandbox_grade.py` does for grading.
    - **The unittest runner.**
      - `python3 -m unittest …` runs through a runner the host supplies.
        It gets a per-run nonce on stdin before any test module loads.
      - It discovers the suite exactly as `python3 -m unittest <args>`
        would, but runs it itself with a result class that lives only
        inside the runner. The standard runner options still apply: `-f`,
        `-b`, `--locals`, `-c` and the warnings setting.
      - Before discovery it snapshots the unittest machinery: every
        attribute and function code object of `unittest`'s case, suite,
        result, loader, runner and main modules and classes. Any change
        still present at the end is `tampered`, a violation (a change undone
        in time is not seen). One exception: a submodule imported the normal
        way, such as `unittest.mock`, is not a change.
      - It reports framed with the nonce on a private copy of stdout, then
        leaves with `os._exit`. So a replaced `TestProgram.runTests`, a
        patched `TestCase.run` that stays patched, an `atexit` handler or a
        printed `Ran 5 tests … OK` does not produce a pass.
    - **Verdicts.** A pass (`advisory-pass`) needs at least one test that
      actually passed:
      - zero tests, or only skips and expected failures: `no-tests`;
      - a timeout: `timed-out`, which is indeterminate, not failed;
      - a suite stopped before its end with no failure (`-c` and ^C):
        `incomplete`, indeterminate; a `-f` stop after a failure is
        `failed`;
      - a sandbox that cannot start: `not-run`;
      - unittest in any spelling but `python3 -m unittest …` (for example
        `-munittest`, `-I -m unittest`, `-m unittest.__main__`): `not-run`,
        never a plain script judged on its exit code;
      - a passing log whose `host_watchdog` run did not exit 0 (an outer
        timeout, an outcome it could not establish, an escalation):
        `watchdog-failed`. The record keeps both `watchdog-exit` and
        `log-status`;
      - a runner record that reports tampering is `tampered` even if the
        runner also hit an error.

      The child exits 0 once its log is written, so a verdict never
      counts as a failed `host_watchdog` attempt and never spends a repair.
    - **Where evidence lives.** The state directory and the outcome file
      must be outside the workspace (exit 2). Each invocation draws a run
      id: its logs are `check-N-<run id>.log` and its watchdog state
      `check-N-<run id>-watchdog.json`, and each log's header names the run
      id, which the judge requires. So runs sharing a state directory never
      read each other's evidence. The record carries `run-id`. For the
      whole invocation it holds an exclusive `flock` on the workspace
      directory itself, whatever the state directory (opened without
      following a symlink, and refused unless it is the directory the
      evidence-path checks were made on), so two invocations
      never run checks in one workspace at once: the second is refused
      (exit 2) before any check runs, rather than queued. The same locked
      descriptor goes to each check's `host_watchdog` (`--hold-fd`) and on
      to its keeper, which keeps it until the check's tree has ended. So if
      `run_checks.py` dies mid-check, the workspace stays locked until the
      check is gone. The check never gets the descriptor. The copy is made
      from the locked directory itself, through that descriptor. The child
      checks that the path it is given is the copy that was made (device
      and inode). bubblewrap mounts what is at that path later, so a folder
      replaced in between would be mounted. A guard therefore runs first
      inside the sandbox, before any workspace code: once the sandbox
      runs, `/work` no longer changes, and the guard checks its device and
      inode against the copy's. Only on a match does it write
      its start marker (the first line of stderr) and run the check;
      otherwise nothing runs and the check has no evidence (`no-log`).
    - **Quarantine.** A check counts only once `host_watchdog`'s per-run
      state shows that the kernel confirmed its process tree gone
      (`none-left` or `verified`). A missing state is not confirmation:
      it does not show that nothing was launched. A quarantine marker,
      keyed to the locked directory's identity (`<st_dev>-<st_ino>.json`),
      lives in this user's quarantine directory
      (`~/.local/state/holdshort/grok/quarantine`, private, home from the
      password database; there is no flag or variable for it, so every
      invocation sees the same markers; tests move it in process, as they
      move `openrouter.TEST_STATE_ROOT`). Without a password-database
      entry nothing runs (exit 2); `$HOME` is never used. The home is used
      exactly as the password database gives it, never resolved, so a
      home reached through a symlink (for example `/home -> /var/home`), a
      path with `..`, or one that starts with exactly `//` is refused
      (exit 2). The path is walked from `/`,
      every component opened without following symlinks.
      Above the home, each must be owned by root or this user and not
      writable by group or others unless sticky. The home and everything
      below it must be this user's and not writable by group or others,
      and the last must be private. Every marker read, write, replace
      and unlink goes through that directory's descriptor. So a
      renamed or aliased workspace keeps its quarantine. The marker exists
      from before each check until that confirmation. If the cleanup is not
      confirmed (`not-verified`, `failed`, missing, no state), the check is
      `cleanup-unverified` (never a pass), no further check runs, and the
      marker stays with the reason. A front end that dies mid-check also
      leaves it. While it exists, every invocation on that directory is
      refused (exit 2), and the refusal names the marker. To clear it, a
      human reads the marker (it records the paths of the workspace and of the
      copy, run id, check, command and watchdog state), checks that nothing from that run still
      runs, then runs
      `run_checks.py --brief B --state-dir S --clear-quarantine`. That
      command takes the workspace lock (so it is refused while any front
      end, watchdog or keeper of a run still holds it), prints the marker,
      removes it and runs nothing. It does not look for processes itself:
      the human's check is the check. The run's processes descend from its
      `run_checks.py --child` process, whose command line carries the run
      id (`pgrep -af <run id>` finds that child, not its sandboxed
      descendants; `ps -ef --forest` shows them under it, and a sandboxed
      process may outlive it). If the workspace itself is gone, the
      marker can simply be deleted. The state directory and the outcome
      file may not overlap the quarantine directory, and the quarantine
      directory may not be inside the workspace (exit 2).
    - Logs are created `O_EXCL|O_NOFOLLOW`, and the outcome file is written
      without following a symlink.
    - **The outcome record.** `--outcome-out` writes a spec-v2 §10.3
      record. It is never `accepted`:
      - `partial` with `verification: advisory` when every check passed;
      - `verification-failed` (`failed`) when any failed or was tampered
        with;
      - otherwise `partial` (`unverified`), because §10.3 has no
        "unverified".
      The `verification` field is additive. Its `notes` state the limit. It requires `--actual-spend`, the dispatch's settled
      cost, because §10.3 allows a null spend only with an estimate-only
      basis.
    - `--decision` binds the record to the dispatched decision
      (`decision-sha256`, `brief-fingerprint`, owner profile).
- **Mock is the default.** `--brief` routing walks Gates 1–5 against a task
  brief. Without `--real-openrouter`, `dispatch.py` sends one request, and only
  to `mock_xai.py` on 127.0.0.1. It refuses any base URL that is not
  `http://127.0.0.1:<port>` or `http://[::1]:<port>`. No real endpoint is a
  default anywhere.
- **FAKE fixtures.** The only tracked policy that makes a profile eligible is
  `tests/fixtures/grok-FAKE/policy-FAKE-full.json`. Its profile
  (`mock-grok-FAKE`), qualification dates, evidence, prices and allowances are
  invented for tests. They are not xAI models, qualifications, prices or
  billing. The shipped `host-policy.json` stays a template and blocks at Gate 1.
- **Known limits.** Only the `delegate` route is dispatched. Direct is
  compared at Gate 5 (below) but never dispatched: when direct in the lead
  wins, the route is blocked at Gate 5 with a reason saying so. Speculative
  and nested routes are not modelled. `route.py` reads "now" from the brief, so its
  decision is deterministic; `dispatch.py` walks Gates 1-5 again at the real
  time, in the parent and again in the sending child immediately before the
  POST, and refuses a passed deadline, an expired fingerprint or a different
  profile. A policy that lists one profile id twice blocks at Gate 1. Paths are checked lexically
  against the declared workspace (absolute, `..` and `~` paths are refused;
  symlinks are not resolved). The replay ledger is a local file, not a shared
  store: real mode's is per OS user on one machine, the mock's is per path.

## Responsibilities

1. Load `skills/holdshort/SKILL.md` and the host contract (`spec-v2.md`).
2. Provide authorized data/actions, model profiles (e.g. the OpenRouter
   slugs `x-ai/grok-4.20`, `x-ai/grok-4.7`), qualification evidence,
   acceptance checks, price bounds, and remaining allowances.
3. Supervise bounded commands via `tools/host_watchdog.py`.
4. Send real model calls only through OpenRouter: `dispatch.py
   --real-openrouter` for tasks, `calibrate66.py` for a calibration run.
   - Task dispatch sends credentials and workspace data only after Gate 1
     passes for that brief.
   - Calibration has no brief and no Gate 1. It runs only through
     `calibrate66.py`, the trusted launcher of the opt-in calibration protocol
     described above. It sends the key to OpenRouter with the protocol's
     prompts: for each model, the headroom probe first (a generated CSV), then
     the task prompts and the repeat panel. By default it also uses authenticated `GET /key` to check the
     provider-side spending limit; `--allow-no-provider-limit` skips that check
     (and that request) and relies on the local ledger instead. Prices come
     from `GET /models` and `GET /models/{id}/endpoints`, without the key.
5. Record decisions/outcomes per `spec-v2.md`.

## Files

- `route.py` — wiring skeleton. It validates the canonical skill, loads
  `host-policy.json`, and prints a fail-closed decision. It makes no model
  call. Real calls take the decided profile's provider's route (Providers,
  below): Grok goes through OpenRouter, via `dispatch.py --real-openrouter`
  (tasks) or `calibrate66.py` (calibration); Claude goes directly to
  `https://api.anthropic.com`, via `dispatch.py --real-openrouter` (tasks) or
  `hosts/claude-anthropic/calibrate66_claude.py` (calibration).
- `host-policy.json` — template. `route.py` blocks it at Gate 1, and
  `dispatch.py --real-openrouter` refuses it before any gate because it does
  not say `"FAKE": false`. Its example profiles
  (`x-ai/grok-4.20`, `x-ai/grok-4.7` via OpenRouter) have no qualification,
  prices or allowances. Do not adapt it from `hosts/claude-code/host-policy.json`
  (a different schema). The shape the Grok route reads is
  `tests/fixtures/grok-FAKE/policy-FAKE-full.json` (FAKE values):
  `authorization` (destinations, data classes, task/workspace scope),
  `isolation.capability`, `categories`, `verifiers`, `profiles` (identity
  `id`, `harness`, `provider`, `model`, `revision`, `config-revision`, plus
  `qualified-for`, `qualified-at`, `expires`, `qualified-identity`,
  `evidence` and `headroom-tested`, and `tools` / `vision` when a brief needs
  them), `prices`, `accounting`, `allowances`, `economics` and
  `fingerprint-max-age-days`, plus `"FAKE": false` for real mode (which also
  needs authorization destinations `openrouter` and `xai`). `route-via` is a
  label: no code reads it or branches on it. For real runs,
  `openrouter_run_policy.py` generates that shape outside the repository.
  `human_gate` is not a policy input: no code reads it, and HumanGate comes
  only from the task brief's `humanGate` (the generator and the FAKE fixture
  still write it). Neither key changes a route, but like every value of the
  policy as parsed both are covered by the decision hash: editing either after
  a decision makes `dispatch.py` refuse that decision. The hash is over the
  parsed policy, so reformatting the file or reordering its keys does not
  change it; separately, the sending child (mock and real) refuses a policy
  file whose sha256 differs from the one the parent authorized.
  `isolation_lower_bound` is read only by
  `route.py` without `--brief`, to print `host isolation floor`;
  `brief_route.py` ignores it and reads `isolation.capability`.
- `brief_route.py` — brief validation, Gates 1–5 per candidate profile, and
  the decision with its `decision-sha256` binding (used by `route.py --brief`
  and `dispatch.py`).
- `dispatch.py` — refuses unless a fresh decision on the current brief and
  policy is not blocked and equals the given decision, the hash is unused, and
  the base URL is loopback (or OpenRouter in real mode); then reserves the
  hash and hands a single-use authorization to a child under
  `host_watchdog.py`. The child re-verifies everything and sends one POST.
- `mock_xai.py` — loopback-only OpenAI-compatible
  `POST /v1/chat/completions` that answers a canned reply marked `"mock": true`
  and logs every request (never the Authorization value) as JSON lines.

## Local checks

- `python3 hosts/grok/route.py` — skill validation plus a fail-closed read of
  `host-policy.json`. The shipped file is a template: it has no authorization,
  capability fingerprints, prices, or remaining allowances, so the route is
  `blocked`, the result is advisory-only, and no profile is eligible. Nothing
  is dispatched. A `FirstFailingGate` reason line reports the first failing
  gate where a presence check can place it (this skeleton still does not
  apply Gates 1–5). A missing or unusable policy, or one with no
  authorization, fails Gate 1, which is first. Otherwise the first failing
  gate is reported as `not determined`: a present authorization or
  fingerprint is not shown to be valid, so Gates 1–2 are not established.
  The line still says which gate certainly fails (Gate 2 with no
  fingerprints; otherwise Gate 3, because without a task brief no
  acceptance contract or verification check is defined before start); the
  missing inputs are listed under `Host policy:`. `HumanGate` is
  always `none` in this skeleton (it has no user-request provenance).
  `Isolation` is `none` because there is no task brief; a valid
  `isolation_lower_bound` is printed separately as `host isolation floor`.
  Exit 0 means the skeleton ran and refused honestly, not that a profile is
  usable.
- `python3 hosts/grok/route.py --supervise-demo` — the same check, then a
  harmless local command (`print('ok')` in the Python running the route) under
  `tools/host_watchdog.py --cleanup-on-exit`. That is not a model call and
  does not make a profile eligible. `supervise rc=0` means the command
  completed; host_watchdog returns 0 whatever its exit cleanup could verify,
  and its own `after the command exited` line on stderr says which. A demo
  that cannot create its temporary directory, start the supervisor or clean
  up prints `supervise demo could not run or clean up: ...` and counts as a
  supervise failure (exit 1), ranked after a validation or policy failure.
- A missing, not-a-regular-file (a directory, a device), invalid, non-UTF-8,
  oversized (over 1 MiB), or too-deeply-nested
  (over 32 levels) `--policy` file is also `blocked` / advisory-only, and the
  process exits non-zero. So is one with a duplicate key, an integer over 4300
  digits (on every Python, including 3.10.0-3.10.6, which have no built-in
  limit; from 3.10.7, a lower limit set with `PYTHONINTMAXSTRDIGITS` or
  `-X int_max_str_digits` refuses shorter integers too), or a lone surrogate
  escape such as `"\ud800"`. At most 1 MiB + 1 byte is ever read from the
  file (the descriptor is read directly, with no read-ahead buffer), whatever
  its size was a moment earlier. The file is opened non-blocking, so a FIFO
  swapped in after the check cannot make the open wait; a path that is not a
  regular file when it is opened is refused, and an open or read that would
  have to wait is reported as unreadable. (A hung network or FUSE mount can
  still block inside the open.)
- Policy text that is printed (host, profile ids, notes, reasons) is shown with
  every non-printable character escaped (`\n`, `\x1b`, `\u2028`, ...) and the
  backslash itself doubled, so a policy cannot start an output line of its
  own or forge a decision field, and a literal `\n` in policy text never reads
  like an escaped newline.
- A bare boolean or number, or a blank string, counts as a missing input (an
  `"authorization": false` is no authorization: Gate 1). So does an object or
  list with no content inside it: only `null`, booleans, `NaN` or
  `Infinity`, blank strings, or empty objects and lists (`{"x": null}`,
  `[[], {}]`). Inside an object or list, a finite number or a non-blank
  string is content (`{"limit": 5}` is provided).
- Profile ids are printed in double quotes (a `"` inside one is escaped), so
  an id cannot reword the line it appears in.

- `python3 hosts/grok/route.py --policy tests/fixtures/grok-FAKE/policy-FAKE-full.json
  --brief tests/fixtures/grok-FAKE/brief-general.json --decision-out /tmp/d.json`
  — brief-aware routing. Gate 1: the brief must parse (256 KiB cap, strict
  UTF-8, no duplicate or unknown keys, not contradictory); `secrets`,
  `vault-values` and `local-only` data, or a secret-shaped value anywhere in
  the brief, are always refused; the destination, data classes, task,
  category and workspace must be covered by the policy's authorization; every
  path must stay inside the workspace; no project stop; required isolation
  within the host capability. Gate 2: the profile declares its identity
  (`id`, `harness`, `provider`, `model`, `revision`, `config-revision`) and its
  fingerprint's `qualified-identity` (`host-profile-id`, `harness`,
  `provider`, `model-id`, `revision`, `config-revision`) equals it exactly
  (gates.md Qualification item 1): change any part, `model` included, and the
  old evidence no longer counts ("fingerprint is for a different identity").
  Then: fingerprint present, not expired, no
  older than `fingerprint-max-age-days` (default 30), qualified for the
  category, tools, vision and headroom. Gate 3: every verification name of
  the category needs a contract in the policy's `verifiers`; a name without
  one blocks. A contract names the complete permitted invocation, in one of
  two forms: `{"argv": [["python3", "-m", "unittest", "discover", "-s",
  "tests", "-v"]], "expect": "exit 0"}` (the whole argv, token for token; one
  or more alternatives), or `{"argv-prefix": ["python3", "-m", "unittest"],
  "positional-pattern": "tests\\.test_[a-z0-9_]+", "expect": "exit 0"}` (the
  prefix, then only positional arguments that each fully match the pattern).
  A bare prefix is not a contract. An acceptance check satisfies a name only
  when it is exactly a permitted invocation and its `expect` equals the
  contract's. Any extra or unlisted argument fails: a test filter (`-k`,
  `-p`, `--pattern`), an injected option (`--failfast`), `--`, an
  `X=1` assignment, or any shell syntax (`;`, `&&`, `|`, `$()`, backticks,
  redirections, quotes, globs). A mention (`echo unittest`) satisfies
  nothing. This proves that the check, as written, is the contracted
  verifier invocation; it does not prove the verifier ran or passed. That is
  outcome evidence after execution (gates.md Gate 3: missing evidence is
  `unverified`). The runner (the first word of every permitted invocation, a bare command
  name) must be found on `PATH` (gates.md fixture S15c). That lookup is on the
  deciding machine, at decide time and again before the send: the same brief
  and policy can decide `delegate` on one machine and block at Gate 3 on one
  without the runner. The decision does not record the lookup, so a
  dispatchable decision is the same wherever it is made. Gate 4: known prices, strict accounting,
  bound within the strict cap and remaining cash (equality passes), a free
  call slot, deadline strictly after now. Gate 5: `allowDelegate` is not
  false, and the delegate beats direct as route.mjs requires. `economics`
  names `lead-direct-profile` (priced, never a delegate candidate) and
  `direct-max-tokens`. Direct is suitable when the brief's `allowDirect` is
  not false and the tokens are at most `direct-max-tokens`. A suitable
  direct is then walked through Gates 1-4 for the lead as kind `direct`, as
  route.mjs does: its own fingerprint, identity, qualification, tools and
  headroom, its isolation (`none` on a low-risk category unless the brief
  requires one), and its own bound (tokens x the lead's rate, no overhead)
  within the caps. route.mjs's E3 exemption for the lead covers only its
  typed-evidence policy validator, which this adapter does not have, so it
  does not apply here. A lead that fails one of these gates makes direct
  *unavailable*: the delegate may proceed, and its candidate entry records
  `direct: "direct unavailable: <lead> fails Gate N …"`. Only an available
  direct takes part in the comparison: a delegate passes only if its all-in
  bound (work plus `delegate-overhead-usd`, as Gate 4 computes it) is
  strictly below the full direct bound; otherwise it blocks at Gate 5
  ("direct … is cheaper"). Economics missing or the lead unpriced: Gate 5
  fails ("cannot compare against direct"). The
  cheapest eligible profile is chosen; otherwise `blocked` with the lowest
  failing gate as `FirstFailingGate`. A malformed brief is blocked at Gate 1
  and exits 1; it is never replaced with a generic brief. `HumanGate` is
  `none` unless the brief carries `humanGate` with `requested-by: user` and a
  source. A gate that is written in any other way (a value that is not exactly
  one of the four, another requester, a blank source) makes the brief
  malformed: it is never read as `none`. A source of the brief is a whole file of
  the workspace, unless it is a URL or begins with `note: `. A file must be
  there, inside the workspace, UTF-8 text of at most 64 KiB and without a
  secret, or `dispatch.py` refuses and names it before the decision is used; a
  glob, a folder, a line range (`src/a.py:1-40`) or plain words are no file and
  are refused too. A URL and a note (`note: the user's message of 3 May`) are
  not sent, and `dispatch.py` says so, by their number in the brief. A URL with a
  login in it is refused at Gate 1 like a secret, in a note too. The text of a
  note, a URL but for its host, and any other source with an `@` or `://` is
  never printed, since it can hold a login or a key; the decision file has it
  whole.
  A blocked route writes no decision. Beside the decision file, `--decision-out`
  keeps what it was made from, the brief and the policy, as
  `<decision file>.inputs/<decision-sha256>.json`: the decision itself holds
  only their hashes. `brief_route.decide(inputs["brief"], inputs["policy"])`
  gives the same decision again, and any other policy gives another hash. **A
  brief can describe private work.** So the folder and the files in it are for
  your user alone (0700 and 0600, whatever the umask; on Windows the folder's
  inherited access list), and the folder has its own `.gitignore` that ignores
  everything in it, so `git add -A` never stages it, also where it would stage
  the decision file.
  If a folder of that name is there already, it is used: your own is set to
  0700 and gets that `.gitignore`; another user's keeps its rights, and only
  the files in it, which are 0600, are for you alone. As root every folder counts
  as your own: another user's is set to 0700 too and stays theirs.
  Keep the folder as long as the decision matters, and delete it with the
  decision. Nothing sends it, and `dispatch.py` does not read it. If the inputs
  cannot be kept, or something else (a link, other content) stands where they
  belong, no decision is written (exit 1) and what is there is left as it is.
  That also refuses decision files that could be written before the inputs were
  kept: one whose name has 249 bytes or more, since `.inputs` makes it too
  long; one whose whole path is less than about 80 bytes below the system's
  limit; and one you may write in a folder you may not. If the inputs are kept
  and the decision then cannot be written, or the run is interrupted (Ctrl-C)
  before it is, that is an error too, and the inputs this run kept are taken
  away again; a file that cannot be taken away is named, for you to delete.
  What was there before stays, and a decision file that was written in part is
  left. After any refusal an `.inputs` folder with nothing but its `.gitignore`
  can stay, and a folder of your own that was there stays at 0700. A run ended
  by SIGTERM, a kill or a second Ctrl-C while it takes its inputs away does not
  finish that: its inputs, or a part file of them (`.*.part`), can stay, 0600
  and ignored by git. A decision that goes to a place under `/dev` or `/proc`
  (`/dev/stdout`, `/dev/fd/3`, `/dev/shm/d.json`, also through a link, and also
  when it is redirected to a file) or to a pipe is written, and its inputs are
  not kept, which the output says: they are never put under `/dev` or `/proc`.
  The same holds for a relative path from a current folder that was deleted.
  For a file, use a descriptor of its own (`--decision-out /dev/fd/3 3>
  d.json`): with `/dev/stdout > d.json` the printed output goes to the same
  file and overwrites the decision.
  A delegate decision carries
  the spec-v2 §10.1 Brief (objective, acceptance checks, sources,
  permitted-effects, non-goals, isolation, branch-hint, allowance with the
  all-in bound, the remaining calls and the deadline, `attempts: 1`,
  stop-triggers, ownership `worker`, `nested-allowed: false`,
  `max-nesting-depth: 1`) as `brief`, with `brief-fingerprint`, and prints
  it after the gate walk. It is inside the bound decision, not beside it:
  `decision-sha256` covers exactly what the worker is given, and the
  dispatcher's comparison with a fresh decision refuses an edited Brief. The
  Brief is validated before it is emitted (spec-v2 §14).
  Every brief-, policy- or reply-derived string that `route.py --brief` and
  `dispatch.py` print (gate reasons, task, category, workspace, candidate
  and profile ids, error and `REFUSED` text, child refusals, the mock's
  reply) goes through `brief_route.shown()`. That function escapes every
  non-printable character (newline, CR, NEL, U+2028/9, ESC and other
  controls), so input cannot forge an output line or drive the terminal.
  The printed Brief is ASCII JSON.
  As in `route.py`, `shown()` also doubles a backslash, so a literal `\n`
  never reads like an escaped newline. `dispatch.py` writes stdout and stderr
  with `errors="backslashreplace"`, so a console that cannot encode a
  character (cp1252) gets its escape instead of an error mid-output. Output
  is flushed before the supervised child starts. The mock payload does
  not carry the Brief yet. Without `--brief` the output is
  unchanged.
- `python3 hosts/grok/mock_xai.py --log mock.jsonl --port-file port`, then
  `python3 hosts/grok/dispatch.py --brief … --policy … --decision /tmp/d.json
  --base-url http://127.0.0.1:$(cat port) --ledger ledger.txt --state-dir st`
  — one MOCK request. Refusals print `REFUSED: …`, exit 3, and start no
  process. Replay protection holds at the child boundary, not only in the
  parent. The parent reserves the decision hash, with the decision's task
  id, in `--ledger` and then
  issues an authorization: a random nonce, the decision hash and the hashes
  of brief, policy and payload, in a fresh private directory (0700; files
  `O_EXCL`, 0600), recorded as issued in `<ledger>.auth`. The child accepts
  only `--send-child <auth.json>` (mock and real mode alike). It consumes the authorization atomically
  under a lock: single use, expiring after 10 minutes. A child started by
  hand with the decision files, a second child on the same authorization, or
  concurrent children send nothing beyond the one that consumed it. The
  child then decides again at the real time (Gates 1-5, same profile, the
  hash recorded as used), rebuilds the payload and requires it to equal the
  authorized one, and only then sends. Between that recheck and the POST
  (or the real mode's `chat()` call) there is only local work: hash
  comparisons and building the request, plus, in real mode, `chat()` taking
  the spend-ledger lock and reserving before it posts. A
  refusal there is written to `child-refusal.json`, never to the response
  file. The parent then prints `REFUSED in the sending child…` and exits 3;
  nothing is sent or reserved, and the decision hash stays used. A budget or
  ledger refusal from `chat()` in the child (another process reserved first)
  is different: nothing is sent either, but the child records
  `{"refused": …}` in its response file and exits 0, and the parent prints
  `REFUSED in child (budget): …` and exits 6. Every policy
  load (route `--brief`, dispatch parent and child) goes through
  `route.load_host_policy`; a policy whose content cannot be hashed (a lone
  surrogate) blocks at Gate 1. Integer literals over 4300 digits are refused
  on every Python. `mock_xai.py --host ::1` binds IPv6 loopback; it logs GET,
  POST, PUT, PATCH, DELETE, HEAD and OPTIONS and answers the last five 405.
  Ledger capacity: `--ledger` and `<ledger>.auth` are read in chunks and
  never past 16 MiB, and no append takes either past that. Each reservation
  is a line in `--ledger`; the reservation counts, under both ledger locks,
  the `issued`/`consumed`/`closed` lines that earlier reservations will still
  write,
  and a new dispatch is refused before anything is recorded
  (`REFUSED: OSError: ledger … is full for new dispatches`) if its own would
  not then fit. A dispatch once reserved never fails for room; one that never
  completes keeps its claim. A ledger whose last line has no newline (an
  interrupted write) is refused, never appended to. `--ledger` and
  `<ledger>.auth` are one pair: a new pair's two files begin with the same
  random generation record, written with the files and their directory
  flushed, and each directory on the way to it published in its parent
  (up to a mount point or a directory the dispatcher cannot write), so a
  directory `--state-dir` created for the ledger keeps its name. A reservation is admitted under that generation, and its
  issuance and the child's consumption require the pair to still hold it,
  under both locks. A half pair (one file moved aside) or two files of
  different generations are refused: nothing is reserved, issued or sent.
  A missing file of the pair is created only for a new pair, when the
  other is missing too or empty; beside a file that holds records it is
  refused and left missing, before the pair is read (legacy pairs too),
  once the populated file's lock confirms it: a file another dispatch
  created meanwhile, with its partner, is opened as part of the pair.
  When a ledger is full, follow "Legacy and full ledgers" below: a new pair
  does not know the old hashes, and nothing reserved or issued in the old
  pair is issued or sent from the new one. A pair holding nothing but its
  generation records is flushed again, files and directory, before its first
  reservation, so a retry after a failed flush does not skip it. An
  interrupted start of a new pair (the auth ledger written, the ledger not)
  leaves `<ledger>.auth` holding only its generation record and `--ledger`
  empty; this is refused as a half pair. If no file of the pair was moved
  aside, neither holds a record: remove both and dispatch again. If one was
  moved aside, put it back instead.
- Job identity and resolution (owner decisions 2026-12-08). Within a
  ledger pair a task id has at most one unresolved dispatch. The task id is
  reserved with the decision hash, under both ledger locks, before anything
  is issued; it is admitted again only after the earlier dispatch has a
  terminal outcome record, and with a fresh, independently authorized
  decision. Decision hashes and authorization nonces stay used for good;
  releasing a task id never releases them. The pair is permanent, and the
  outcome records stay as the history.
  - Terminal outcomes (`outcome <nonce> <decision> <task id> <class> <http
    status> <response sha256> <length> <request id> <cost>` in
    `<ledger>.auth`, appended and flushed under both locks, never removed;
    it counts only once its commit marker `committed <nonce>` follows it,
    appended after the outcome's own flush succeeded, because a line whose
    flush failed can stay visible and a later flush that succeeds proves
    nothing (Linux "fsyncgate"); an outcome without its marker leaves the
    dispatch unresolved for manual recovery):
    `closed` (the authorization closed for good before any request: by the
    child that used it and refused, or by the parent for one no child used),
    `completed` (HTTP 200, the whole body framed by exactly one
    Content-Length and no Transfer-Encoding, a valid chat completion, marked
    MOCK), `unverified` (the same, failing that local verification) and
    `length` (a valid completion cut at its token limit). Mock mode records
    no request id or cost (`-`); #187 adds provider classification, request
    ids and cost.
  - A completion has exactly one choice, whose message is the assistant's
    (role `assistant` or absent), and none of the reply, the choice or the
    message carries an `error`; anything else (no choices, two, an error at
    any level, another role) leaves the dispatch unresolved. finish_reason is a closed
    set: `stop` or absent is a completion (`completed` or `unverified`),
    `length` is `length`, and every other value (an explicit `null`,
    `error`, `content_filter`, `tool_calls`, anything unknown) leaves the
    dispatch unresolved, as does a body nested past the JSON decoder's limit,
    a bare `NaN` or `Infinity`, or an object with two members of one name.
    In mock mode a complete reply naming another model than the decision's
    is `unverified` (#187).
  - Real mode (`--real-openrouter`, #187) classifies the provider's reply
    from the child's record, the same way in the child (its exit code) and
    the parent (the outcome record):
    - `completed`: HTTP 200, the reply kept whole, no provider error, one
      choice finishing `stop` with string content, the decision's model and
      provider, settled in the spend ledger; `length` the same, finishing
      `length`.
    - `unverified`: such a complete completion from another model or
      provider.
    - `content_filtered` (the owner's decision of 2026-12-12): such a
      complete completion from the decision's model and provider whose one
      choice finishes `content_filter`. It is final: the child exits 8
      (never repaired), and the task id is refused any further dispatch,
      under both locks and before any reservation or request, whatever
      repair allowance is left; a deliberate retry needs a new task id. Its
      spend is settled as for any reply (the actual charge kept). OpenRouter
      normalises provider finishes, and `content_filter` also carries a
      model's refusal (`message.refusal`); prompt processing may be charged
      even when no content is generated, so a repair would likely pay again
      for the same filtered result. Mock mode leaves the filter unresolved.
      Records written before this decision keep their class (an earlier
      `unverified` outcome is not reinterpreted).
    - A failed settlement is local bookkeeping: the reply keeps its own class
      (`length`, `unverified`, `content_filtered` or `rejected`) with cost
      `-`, the reservation stays at its worst case, the parent reports the
      failure, and nothing is repaired: a class that would be repair-eligible
      exits 8 instead of 7 (released, never repaired).
    - `unsettled`: what would be `completed`, but its settlement failed or
      its record notes an error. Its cost is `-` (the reservation stays at
      its worst case), the child exits 8 (released, never repaired), and it
      never resets the repair count: only `completed` starts a new run (GPT
      round 26 on #187, F1: it was recorded `completed`, which did).
    - `rejected`: an explicit provider rejection, HTTP 400, 401, 402, 403,
      404, 413, 422 or 429 with its whole error body an error object
      (OpenRouter's documented refusals), read whole and consistently framed
      (a contradictory Content-Length, one beside a Transfer-Encoding, or a
      body shorter than its Content-Length leaves the task blocked, as for a
      reply). It says the request ended, not that
      nothing was spent: a 400 or 403 can end a generation that had started.
      Only 429 (rate limited, transient) is repair-eligible (the child's exit
      7); every other rejection releases the task but is terminal at the
      supervisor (exit 8), since a repair would resend the same request and
      fail the same way. A design choice for review, like `length`.
    - `closed`: the child refused before any request (the recheck at the
      real time, or the spend allowance), and closed the authorization.
    - Everything else leaves the task blocked: a 200 carrying any provider
      error, 408, every 5xx (502, 503 and 504 included), a truncated,
      malformed or dropped body, a timeout or lost connection, an
      unrecognised finish, or a record that cannot be read.
    - The child writes its record (`response.json`), flushes it with its
      directory, then writes its completion signal (`response-evidence.json`,
      the record's sha256 and the nonce and digest of the authorization it
      consumed) and flushes again, as in mock mode; the parent records an
      outcome only when that signal is there and matches the record and the
      authorization it issued, so another dispatch's genuine record placed
      in this directory is no evidence for this one. The
      child's exit follows the same completion point (#185's F4): a flush
      that fails after the signal is written does not undo it, and a torn
      signal, or a signal or record with a bare `NaN` or a member named
      twice, never reaches it, for either process.
    - When writing the outcome fails partway, the parent reads the ledger
      again under its locks and reports what it now holds, as in mock mode
      (#185's F6 and F2, `_recorded_report`): a committed outcome with the
      ledger's own job verdict for the task (a committed outcome does not by
      itself admit it: the repair allowance may be spent), an unreadable
      pair as not known, anything else as unresolved; none is reported as a
      success, and nothing is published.
    - The outcome record carries the HTTP status, the sha256 and length of
      the child's `response.json`, the reply's generation id when it is a
      short plain token, and the cost in microdollars only when complete
      usage proved it; otherwise `-`, and the spend ledger keeps its
      conservative settlement (an error is never read as a cost of zero).
      The parent records the outcome before publishing anything.
  - Design choices for review (#187, not owner decisions): only a 429
    rejection is repair-eligible; `length` is repair-eligible (#185's own
    choice). A content-filtered reply is final (the owner's decision above).
  - Everything else leaves the dispatch unresolved and its task id blocked:
    a lost connection, a timeout, a killed child, a truncated or malformed
    body, a 200 carrying an error, any other status (502 and 504 included),
    a response artifact that cannot be read, or a completion record that
    could not be written. The parent then reports
    `Supervised send failed: rc=…; the outcome is unknown …`, never that
    nothing was sent. When recording fails partway (a flush or the lock
    release), for a response or for the parent's closure of an
    authorization no child used, the parent reads the pair again under both
    locks and reports,
    from that one snapshot, what it holds and whether the job checks (an
    unresolved dispatch, the repair allowance) would refuse a fresh
    decision; a pair it cannot read again is reported as such, neither
    resolved nor unresolved. The parent keeps the identity it issued
    (nonce, decision, authorization digest) for every ledger lookup and
    write; if the hand-off's `auth.json` changed after issuance, its report
    is read-only: what the ledger holds for that identity, nothing written
    and no ledger file created (a pair moved aside stays moved aside).
  - Order: the child sends only after the reservation, issuance and its
    own consumption are durable; it writes the response and its metadata
    (`response.json`, `response-meta.json`), each flushed, then the
    directory, and only then its completion signal
    (`response-evidence.json`, both files' sha256 and the nonce and
    digest of the authorization it consumed), flushed with the directory;
    the parent requires that signal, its digests and the authorization it
    issued (another dispatch's genuine files never verify here; the
    refusal note names its authorization the same way), re-reads
    both files, checks them against each other, classifies the response as
    the child did, and appends the outcome under both locks. Files that look
    complete without the signal record nothing. The signal there and
    matching is the one completion point for both: the child's exit follows
    the same check, so a failure after it (the signal's own flush, the final
    directory flush) leaves both reporting the response, and one before it,
    or a torn signal, leaves both reporting an unknown outcome. A parent that stops after the response is saved and before
    the record is durable leaves the task blocked: recovery may reconcile it
    by hand, never by sending again.
  - Repairs: after a `closed`, `unverified` or `length` outcome one repair
    may follow (a fresh decision); the ledger counts these since the task's
    last `completed` outcome (an `unsettled` one counts like any other), so a
    new watchdog state directory never restores the allowance, and a later
    rerun after a `completed` outcome starts a new run. After a `content_filtered` outcome (real mode) the
    task id is never admitted again. The child exits 0 (completed), 7
    (unverified, length or a 429 rejection), 8 (any other rejection, a
    content-filtered or unsettled reply, or a repair-eligible reply whose
    settlement failed: released, never repaired), 6 (closed before sending) or 5
    (anything else), and the
    supervisor is invoked with `--repair-exit-code 6 --repair-exit-code 7`:
    any other exit is terminal there. The exit code alone never admits a
    repair: the dispatcher admits one only under both locks, from the
    ledger's record.
  - The supervisor's repair grant on exit 6 or 7 is conditional (owner
    decision 2026-12-08): it reports so, and the dispatcher admits a repair
    only under both ledger locks, when the earlier nonce has a valid terminal
    outcome and the allowance has room. Treating `length` like `unverified`
    (repair-eligible) is this dispatcher's design choice, open to review.
  - Recovering an unresolved dispatch: this dispatcher never reconciles one
    by itself and never sends again for it. Its refusal names the task, the
    decision and the nonce. After Ctrl-C `dispatch.py` says that no result is
    reported and exits 130 (the supervisor it stops still prints a traceback).
    The child's evidence, if it got that far, is in
    `<state-dir>/dispatch-<nonce>/` (`response.json`, `response-meta.json`,
    `child-refusal.json`); the endpoint's own records may show whether the
    request arrived. Do not edit or truncate either ledger file to release
    the task (an edit is refused, or is the restore hazard below). To do the
    work again, use a new task id; the blocked one stays blocked, with its
    reservation as the record.
  - A new policy applies only to new decisions, without a queue or an
    admission record: there is none in this repository. The one wait is
    between `route.py` and `dispatch.py`, and `dispatch.py` decides again on
    the policy it is given and refuses a decision that differs, whose hash
    covers the whole policy. A caller's own id may be logged, but never
    replaces the task-id guard, and nothing (a date, a policy hash, a model,
    a process id) scopes the guard.
  - This guarantees client-side admission and replay safety within the
    authoritative ledger, not exactly-once execution at the provider.
- What the ledger guarantees (owner decision 2026-12-08): at most one send
  attempt per decision, and at most one unresolved dispatch per task id,
  while the pair's reservation history is intact. A crash after the consumption can mean no send at all,
  and a lost response leaves the delivery unknown. Use one active ledger
  pair for all dispatchers that must share replay protection. Its
  reservation and consumption records must only grow. Backups are suitable
  for inspection. Restoring either file at its active path can make a
  previously used decision or authorization appear unused, even when the
  generation matches. If a restore is known or suspected, stop dispatch,
  wait for all sending processes to exit, and follow the fresh-pair
  procedure below. Treat an interrupted send with no response as having an
  unknown outcome.
- Legacy and full ledgers (owner decision 2026-12-08: refused, not
  migrated). A pair written before ledger generations (no `generation`
  record; a ledger of bare hashes) is refused for every dispatch, with both
  paths named, and neither file is changed; a full pair refuses new
  dispatches. For a legacy or full ledger, stop all dispatchers using the
  pair and wait for their children to exit. Move both files aside together
  and retain them. A fresh pair rejects old handoffs, but a parent can
  reserve a still-eligible old decision again. Before resuming, ensure that
  all potentially attempted decisions have expired, or exclude them and any
  queued work or inputs that can recreate them. If you cannot establish
  either condition, keep dispatch paused and preserve the reservation
  history. A decision stays eligible until the live gates block it (its
  brief's deadline, its profile's expiry or its fingerprint's maximum age,
  whichever comes first), not for a fixed time: waiting out the 10-minute
  authorization lifetime is not enough. A pair that is
  incomplete (a half pair), mixes generations or holds a record this
  dispatcher does not write is refused as damaged, not as legacy.
- Real mode's ledger pairs (GPT round 27 on #187, R27-F1). Real mode writes
  a `format real-2` record in the ledger, right after its generation record,
  when it creates a pair (or finds one holding nothing but its generation
  records), and uses no pair without it: any other pair is refused before
  anything is reserved, issued or sent. A pair written before the
  `unsettled` class may record a verified reply whose settlement failed as
  `completed` (cost `-`), which would reset its task's repair count, and no
  reader can tell that line from a settled one, so old lines are never
  reinterpreted. Real mode has run through OpenRouter, so such pairs may
  exist; the owner accepts that real mode needs a fresh pair after this
  change (2026-12-17). Mock mode neither writes nor needs the record; a mock
  pair is unchanged. Mixed-mode histories are not supported (GPT round 28
  on #187, R28-F1): a mock completion settles nothing, yet in a real pair it
  would count as a completed dispatch. So the two modes never share a pair:
  real mode refuses a pair mock mode made, mock mode refuses a pair real
  mode marked (use a separate ledger for mock dispatch, `--ledger`), and
  every writer of the pair (the reservation, the issued record, the child's
  consumption, and every outcome, closures included) checks its own mode
  against the marker under both locks before it appends, so a mismatch
  leaves both files unchanged.
  What starting fresh costs: every spend bound (STOP_AT_USD, HARD_CAP_USD,
  and every reservation still charged at its worst case) lives in the spend
  ledger, `spend.jsonl`, which is a separate file and stays: no spend limit
  loses history. The replay pair's own history is what a fresh pair
  forgets: (a) which decisions were used, so an old decision that is still
  eligible could be reserved and sent again; (b) tasks blocked by an
  unresolved dispatch (whose request may have run); (c) each task's repair
  count; (d) content-filtered tasks, final in the old pair. Before starting
  one: stop every dispatcher using the pair, move both files aside together
  and keep them as the record of its dispatches; for (a), follow the steps
  for a legacy or full ledger above (resume only when every potentially
  attempted decision has expired, or is excluded with any queued work that
  can recreate it); for (b) to (d), reconcile the old pair's blocked,
  repaired and content-filtered task ids by hand, or exclude them from
  dispatch.
- `python3 tools/test_grok_host.py` — gate attribution per fixture brief,
  Gates 2–5 by policy variants, exactly one mock request for the general task,
  and no request and no process for blocked, tampered, substituted, replayed
  or non-loopback dispatches (also in `tools/run_regression.py`).

## Notes

- Live routing remains experimental (see README current-status note). The
  regression gate exercises the brief-aware route and dispatcher against the
  loopback mock and a patched transport only. Real OpenRouter calls happen only
  when an operator runs `dispatch.py --real-openrouter` or `calibrate66.py`
  with an approved budget.
- Start with the local checks (`validate_skills`, `host_watchdog`, dry-run
  dispatch) before any real model calls.
- Keep project-specific credentials and consumer code outside this repository.
