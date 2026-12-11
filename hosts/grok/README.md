# Grok / xAI host adapter (template)

Skeleton for integrating Holdshort into a Grok / xAI coding-agent host
(e.g. Grok in the xAI app, a local Grok Code agent, or a custom host that
calls the xAI API).

This is a starting point only. The policy and tools live in `skills/` and
`tools/`; this adapter shows where to wire model calls, billing, and
supervision. It does not call the xAI API and does not perform live routing.

## Status (honest)

- **Mock-backed only.** `--brief` routing walks Gates 1–5 against a task brief,
  and `dispatch.py` sends one request, but only to `mock_xai.py` on
  127.0.0.1. No real xAI, Grok or OpenRouter endpoint is called, configured or
  defaulted anywhere; the dispatcher refuses any base URL that is not
  `http://127.0.0.1:<port>` or `http://[::1]:<port>`.
- **FAKE fixtures.** The only policy that makes a profile eligible is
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
  store.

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
  the base URL is loopback; then reserves the hash, issues a single-use
  authorization, and one POST runs in a child under `host_watchdog.py`.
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
  parent. The parent reserves the decision hash, with the decision's task
  id, in `--ledger` and then
  issues an authorization: a random nonce, the decision hash and the hashes
  of brief, policy and payload, in a fresh private directory (0700; files
  `O_EXCL`, 0600), recorded as issued in `<ledger>.auth`. The child accepts
  only `--send-child <auth.json>`. It consumes the authorization atomically
  under a lock: single use, expiring after 10 minutes. A child started by
  hand with the decision files, a second child on the same authorization, or
  concurrent children send nothing beyond the one that consumed it. The
  child then decides again at the real time (Gates 1-5, same profile, the
  hash recorded as used), rebuilds the payload and requires it to equal the
  authorized one, and only then sends. Between that recheck and the POST
  there is only local work (hash comparisons and building the request). A
  refusal there is written to `child-refusal.json`, never to the response
  file. The parent then prints `REFUSED in the sending child…` and exits 3;
  nothing is sent, and the decision hash stays used. Every policy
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
    last `completed` outcome, so a new watchdog state directory never
    restores the allowance, and a later rerun after a `completed` outcome
    starts a new run. The child exits 0 (completed), 7 (unverified or
    length), 6 (closed before sending) or 5 (anything else), and the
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
    decision and the nonce. The child's evidence, if it got that far, is in
    `<state-dir>/dispatch-<nonce>/` (`response.json`, `response-meta.json`,
    `child-refusal.json`); the endpoint's own records may show whether the
    request arrived. Do not edit or truncate either ledger file to release
    the task (an edit is refused, or is the restore hazard below). To do the
    work again, use a new task id; the blocked one stays blocked, with its
    reservation as the record.
  - A durable dispatch id, assigned when a job is admitted, comes later
    with a real admission record (the learning-loop follow-up binds the
    policy at queue admission). A caller's own id may be logged, but never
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
- `python3 tools/test_grok_host.py` — gate attribution per fixture brief,
  Gates 2–5 by policy variants, exactly one mock request for the general task,
  and no request and no process for blocked, tampered, substituted, replayed
  or non-loopback dispatches (also in `tools/run_regression.py`).

## Notes

- Live routing remains experimental (see README current-status note). This
  adapter does not implement it; the brief-aware route and dispatcher are
  exercised against the loopback mock only.
- Start with the local checks (`validate_skills`, `host_watchdog`, dry-run
  dispatch) before any real model calls.
- Keep project-specific credentials and consumer code outside this repository.
