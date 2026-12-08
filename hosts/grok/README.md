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
  - `apply_files.py`: writes returned files only inside permitted effects.
  - `run_checks.py`: runs the brief's `python3` acceptance checks under the
    watchdog, each inside the grader's bubblewrap sandbox (the workspace is
    the only writable path; no network, no `/proc`, cleared environment).
    Without a working sandbox no check runs.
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
      check is gone. The check never gets the descriptor. The checks run in
      the locked directory itself (`fchdir` on that descriptor). The child
      checks that its working directory is that directory (device and
      inode), and bubblewrap binds `/proc/self/cwd`, its own working
      directory inherited from the child. bubblewrap reads that link as a
      path when it starts and mounts the path later, so a workspace
      replaced in between would be mounted. A guard therefore runs first
      inside the sandbox, before any workspace code: once the sandbox
      runs, `/work` no longer changes, and the guard checks its device and
      inode against the locked directory's. Only on a match does it write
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
      human reads the marker (it records the workspace path, run id, check,
      command and watchdog state), checks that nothing from that run still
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
  does not apply Gates 1–5). Missing or unusable policy, or missing
  authorization, is Gate 1; missing fingerprints after authorization is
  Gate 2; with both present the first failing gate is Gate 3, because
  without a task brief no acceptance contract or verification check is
  defined before start (missing prices or allowances are still listed as
  missing inputs, but Gate 4 is never reached). `HumanGate` is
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
  limit), or a lone surrogate escape such as `"\ud800"`.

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
  Brief is validated before it is emitted (spec-v2 §14). The mock payload does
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
  nothing is sent or reserved, and the decision hash stays used. Every policy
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
