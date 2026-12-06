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
  fallbacks). It needs a policy with `"FAKE": false` exactly (missing, null,
  true or a string is refused) whose authorization names destinations
  `openrouter` and `xai`, and `OPENROUTER_API_KEY` in the environment (read in
  Python only, never printed or logged; request logs say `Bearer [REDACTED]`).
  The watchdog `--timeout` defaults to, and
  must be at least, 330 s (`chat()` waits up to 300 s for a reply). Redirects are
  never followed (the key stays on openrouter.ai). Every mock-mode check still applies. In
  addition, `max_tokens` is set so the worst case fits the decision's
  reservation, and the call is refused when that worst case plus the user's
  spend ledger (below) would pass `allowances.stop-at-usd`. That limit can never exceed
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
  directory is created 0700 and refused when it is a symlink, not owned by the
  user, or open to group or others; the files are 0600 and never opened
  through a symlink.
  - `--spend-ledger` and `--ledger` may be left out in real mode. When given,
    each must resolve to that same file and must not be a symlink. A ledger
    file in the directory that is a symlink is refused too. The check runs
    before any request or process, in the parent and again in the child.
  - `--request-log` defaults to `requests.jsonl` there and may be any path (it
    carries no guarantee). The mock keeps a caller-chosen `--ledger` (required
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
    - Worst cases assume prices 25% above the bound.
    - The policy's price snapshot must be under 24 h old, and a live price
      fetched just before dispatch must not exceed it. If either cannot be
      established, the dispatch is refused.
    - The prompt estimate is an upper bound: one token per UTF-8 byte, plus
      32 per message, plus 2048 of provider framing. Only plain-text
      `system`/`user`/`assistant` messages are accepted.
  - **Spend ledger.** Entries are hash-chained, with a `.head` file. Truncation,
    edits or deletion make every reader fail closed (deleting both the ledger
    and its head is not detectable: a fresh ledger starts; this is a same-user
    tampering limit, out of reach of candidate code, which runs only in the
    sandboxed executor). Each reservation is checked and appended in one
    transaction under `fcntl.flock`; with no flock, real mode refuses. An
    unsettled reservation left by an earlier process counts at its worst case;
    two processes cannot jointly reserve past the stop-at; a settlement above
    its reservation is recorded at the larger amount (tests `SpendGuard` A-E).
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
    - Missing, invalid or contradictory usage, any HTTP or transport error,
      or a reply whose model or provider is not exactly the requested one,
      settles at the worst case.
    - Otherwise the cost is the larger of `usage.cost` and tokens × price,
      with reasoning tokens beyond `completion_tokens` added.
    - A wrong-identity HTTP 200 is not a successful dispatch; its content goes
      to `response-content.UNVERIFIED.txt`.
  - **Exact task grants.** A policy grants specific tasks by default. A
    category-wide grant counts only with `"allow-category-grants": true` in
    the authorization scope.
  - **File writes.** `apply_files.py` writes through directory descriptors with
    `O_NOFOLLOW` at every component, so a symlink swapped in after the check
    cannot redirect a write outside the workspace.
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
    repo. It holds live prices (the dearest xAI endpoint as the bound, with a
    fetched-at stamp), profiles that get the category only when that
    calibration says `smoke-qualified` (`qualification-level` records it),
    authorization text supplied by the operator, and the remaining budget as
    the allowance.
  - `apply_files.py`: writes returned files only inside permitted effects.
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
- **Known limits.** Only the `delegate` route is modelled (no direct,
  speculative or nested routes). `route.py` reads "now" from the brief, so its
  decision is deterministic; `dispatch.py` walks Gates 1-5 again at the real
  time and refuses a passed deadline, an expired fingerprint or a different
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
  the base URL is loopback (or OpenRouter in real mode); then hands a
  single-use authorization to a child under `host_watchdog.py`. The child
  re-verifies everything and sends one POST.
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
  does not apply Gates 1–5). Missing or unusable policy, or missing
  authorization, is Gate 1; missing fingerprints after authorization is
  Gate 2; missing prices or allowances after those is Gate 4. `HumanGate` is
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
  `--policy` file is also `blocked` / advisory-only, and the process exits
  non-zero.

- `python3 hosts/grok/route.py --policy tests/fixtures/grok-FAKE/policy-FAKE-full.json
  --brief tests/fixtures/grok-FAKE/brief-general.json --decision-out /tmp/d.json`
  — brief-aware routing. Gate 1: the brief must parse (256 KiB cap, strict
  UTF-8, no duplicate or unknown keys, not contradictory); `secrets`,
  `vault-values` and `local-only` data, or a secret-shaped value anywhere in
  the brief, are always refused; the destination, data classes, task,
  category and workspace must be covered by the policy's authorization; every
  path must stay inside the workspace; no project stop; required isolation
  within the host capability. Gate 2: fingerprint present, not expired, no
  older than `fingerprint-max-age-days` (default 30), qualified for the
  category, tools, vision and headroom. Gate 3: the category's verification
  must be in the acceptance checks. Gate 4: known prices, strict accounting,
  bound within the strict cap and remaining cash (equality passes), a free
  call slot, deadline strictly after now. Gate 5: delegation allowed. The
  cheapest eligible profile is chosen; otherwise `blocked` with the lowest
  failing gate as `FirstFailingGate`. A malformed brief is blocked at Gate 1
  and exits 1; it is never replaced with a generic brief. `HumanGate` is
  `none` unless the brief carries `humanGate` with `requested-by: user` and a
  source. A blocked route writes no decision. Without `--brief` the output is
  unchanged.
- `python3 hosts/grok/mock_xai.py --log mock.jsonl --port-file port`, then
  `python3 hosts/grok/dispatch.py --brief … --policy … --decision /tmp/d.json
  --base-url http://127.0.0.1:$(cat port) --ledger ledger.txt --state-dir st`
  — one MOCK request. Refusals print `REFUSED: …`, exit 3, and start no
  process.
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
