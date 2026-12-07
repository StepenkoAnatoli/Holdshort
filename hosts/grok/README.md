# Grok / xAI host adapter (template)

Skeleton for integrating Holdshort into a Grok / xAI coding-agent host
(e.g. Grok in the xAI app, a local Grok Code agent, or a custom host that
calls the xAI API).

This is a starting point only. The policy and tools live in `skills/` and
`tools/`; this adapter shows where to wire model calls, billing, and
supervision. It never calls the xAI API directly. Live calls happen only in the
opt-in OpenRouter real mode described below.

## Status (honest)

- **Real mode (opt-in, OpenRouter only).** `dispatch.py --real-openrouter` sends one
  chat completion to `https://openrouter.ai/api/v1` (no other real host is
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
  instead of blocking. A transport failure of any type settles the call at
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
  `openrouter.py` `STOP_AT_USD` ($4.50) under `HARD_CAP_USD` ($5.00). The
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
    than 200 is never a success, but its readable usage still counts; only a short string `id`, `model` and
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
    - A settlement above 2**53 - 1 microdollars (about $9.0e9, far above the
      hard cap) is recorded at that ceiling, so every amount the ledger holds
      fits a float and a JSON number; once one is recorded, no later
      reservation passes.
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
      (exit 5).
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
    the workspace is replaced, never written through. The workspace path is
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
    `public-smoke` tasks (labels `smoke-qualified` / `not-qualified` /
    `invalid-run`; never a kit qualification). A real run starts only through
    `calibrate66.py`, the trusted launcher: it checks
    `calibration-tasks/PROTOCOL-66.json` against its pinned
    `PROTOCOL_66_SHA256` (per-category thresholds, a 12-task repeat panel, the
    outcome classes, no silent retries), verifies every execution-path file
    against the protocol's `execution-path-sha256` and runs exactly those
    verified bytes. Raw replies are saved under the run's
    `--out` directory so they can be re-graded later.
  - `sandbox_grade.py`: two sandboxed processes. Candidate code runs only in
    an executor (bubblewrap: no network, no `/proc`, read-only system, a
    seccomp filter that kills network / process-creation / tracing syscalls,
    rlimits, process-tree kill) that holds no test, expected value, key or
    verdict. A separate trusted runner receives the hidden tests over stdin,
    never imports candidate code, and evaluates every assertion on
    observations returned over a size-limited, schema-checked JSON channel.
    The grade comes from one HMAC-authenticated final record (a dict of
    per-test outcomes) written by the runner, never from an exit code. No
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
    watchdog, each inside the grader's bubblewrap sandbox (the workspace is
    the only writable path; no network, no `/proc`, cleared environment).
    Without a working sandbox no check runs.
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
2. Provide authorized data/actions, model profiles (e.g. `grok-3`, `grok-4`),
   qualification evidence, acceptance checks, price bounds, and remaining
   allowances.
3. Supervise bounded commands via `tools/host_watchdog.py`.
4. Use an approved dispatch path (or `tools/dispatch_adapter.py` style) for
   xAI API calls. Never send credentials or private data until Gate 1 passes.
5. Record decisions/outcomes per `spec-v2.md`.

## Files

- `route.py` — wiring skeleton. It validates the canonical skill, loads
  `host-policy.json`, and prints a fail-closed decision. Replace the
  model-call section with the xAI API / Grok agent integration.
- `host-policy.json` — example policy fragment (copy and adapt from
  `hosts/claude-code/host-policy.json`).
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
  is dispatched. A `FirstFailingGate` reason line reports the first missing
  host input in gate order, as a presence check only (this skeleton still
  does not apply Gates 1–5). A missing or unusable policy, or one with no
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
  harmless local command (`python3 -c "print('ok')"`) under
  `tools/host_watchdog.py --cleanup-on-exit`. That is not a model call and
  does not make a profile eligible.
- A missing, invalid, non-UTF-8, oversized (over 1 MiB), or too-deeply-nested
  (over 32 levels) `--policy` file is also `blocked` / advisory-only, and the
  process exits non-zero. So is one with a duplicate key, an integer over 4300
  digits (on every Python, including 3.10.0-3.10.6, which have no built-in
  limit), or a lone surrogate escape such as `"\ud800"`. At most 1 MiB + 1
  byte is ever read, whatever the file's size was a moment earlier.
- Policy text that is printed (host, profile ids, notes, reasons) is shown with
  every non-printable character escaped (`\n`, `\x1b`, `\u2028`, ...) and the
  backslash itself doubled, so a policy cannot start an output line of its
  own or forge a decision field, and a literal `\n` in policy text never reads
  like an escaped newline.
- A bare boolean or number, or a blank string, counts as a missing input (an
  `"authorization": false` is no authorization: Gate 1).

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
  source. A blocked route writes no decision. A delegate decision carries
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
  parent. The parent reserves the decision hash in `--ledger` and then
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
- `python3 tools/test_grok_host.py` — gate attribution per fixture brief,
  Gates 2–5 by policy variants, exactly one mock request for the general task,
  and no request and no process for blocked, tampered, substituted, replayed
  or non-loopback dispatches (also in `tools/run_regression.py`).

## Notes

- Live routing remains experimental (see README current-status note). The
  regression gate exercises the brief-aware route and dispatcher against the
  loopback mock and a patched transport only. Real OpenRouter calls happen only
  when an operator runs `--real-openrouter` with an approved budget.
- Start with the local checks (`validate_skills`, `host_watchdog`, dry-run
  dispatch) before any real model calls.
- Keep project-specific credentials and consumer code outside this repository.
