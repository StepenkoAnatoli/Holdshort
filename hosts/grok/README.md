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
- **Known limits.** Only the `delegate` route is modelled (no direct,
  speculative or nested routes). `route.py` reads "now" from the brief, so its
  decision is deterministic; `dispatch.py` walks Gates 1-5 again at the real
  time and refuses a passed deadline, an expired fingerprint or a different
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
  the base URL is loopback; then one POST under `host_watchdog.py`.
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

- Live routing remains experimental (see README current-status note). This
  adapter does not implement it; the brief-aware route and dispatcher are
  exercised against the loopback mock only.
- Start with the local checks (`validate_skills`, `host_watchdog`, dry-run
  dispatch) before any real model calls.
- Keep project-specific credentials and consumer code outside this repository.
