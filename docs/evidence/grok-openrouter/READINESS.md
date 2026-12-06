# Readiness runbook: paid Grok / OpenRouter runs

Prepared 2026-12-06 on branch `test/holdshort-readiness`, from commit `44599894ed2b443c5779fdaf6f0c6007587495df`
(head of #188: brief-aware routing #185, real dispatch and spend ledger #187, sandboxed grader and calibration #188).
**No paid call has been made.** Everything here was rehearsed offline ([`readiness/rehearsal-2026-12-06.txt`](readiness/rehearsal-2026-12-06.txt)).
A paid step runs only after the owner's explicit go for that step and its budget, each time.

Reading order: [what a real run needs](#1-what-a-real-run-needs) → [the three paid steps](#2-the-paid-steps) →
[evidence rules](#3-evidence-rules) → [what the rehearsal found](#4-what-the-rehearsal-found).

## 1. What a real run needs

| thing | detail |
|---|---|
| code | this branch (= #188's head plus `docs/` only). Run from a checkout of it. |
| sandbox | `apt-get install -y bubblewrap`. `run_checks.py` and the calibration grader run **only** inside bubblewrap; without it they refuse. Checked here: `sandbox_status() == (True, '')`. |
| key | `OPENROUTER_API_KEY` in the environment of the process. Read in Python only; never printed, logged, or put in argv or a URL. Request logs say `Bearer [REDACTED]`. |
| network | `hosts/grok/openrouter.py` bypasses any HTTP proxy and never follows a redirect. Checked here: a direct, key-less `GET /models` answered (464 models, 0.2 s). |
| spend ledger | One hash-chained file for every step, kept outside the repository. The $4.50 stop-at counts what *this file* holds, per file (open item BT4 of #187). Using a new file for each step forgets earlier spend; the key's own usage (`GET /key`) is the backstop. |
| private folder | `/workspace/holdshort-private/calibration` by default (`--private-dir`). Needed by (c) only. See the rule in 2c. |
| live prices | Free, key-less `GET /api/v1/models` and `/models/<id>/endpoints`. The bound price is the **dearest** xAI endpoint (the `xai/priority` tier), not the listed price. |

Prices fetched 2026-12-06T00:38:42Z through `openrouter.live_prices()` (USD per million tokens, input / output):

| model | listed | **bound used for every worst case** |
|---|---|---|
| `x-ai/grok-4.20` | 1.25 / 2.50 | **2.50 / 5.00** |
| `x-ai/grok-4.7` | 2.00 / 6.00 | **4.00 / 12.00** |

Every worst case below is `(prompt upper bound × input + max_tokens × output) × 1.25` at the bound price. The prompt upper bound is
one token per UTF-8 byte + 32 per message + 2048 framing. Ceilings no policy can raise: **stop-at $4.50**, **hard cap $5.00**.
A reservation is written before each call and settled after it. The ledger books `max(usage.cost, tokens × bound price)`, which
is about 1.9× what OpenRouter bills (run 2: ledger $0.4855 against $0.2603 billed). So the stop-at is conservative and the
real bill is lower than the booked figure.

Order matters: **(a) → (c) → (b)**. (b) needs the policy that `openrouter_run_policy.py` writes from (c)'s `results.json`, and that generator gives
the category only to a model labelled `smoke-qualified`. Without (c) there is no honest policy for (b).

## 2. The paid steps

Set once (adjust paths; `RUN` and the workspace must be outside the repository):

```bash
export RUN=/workspace/holdshort-grok-runs/openrouter-run-3     # new folder; keep spend.jsonl across steps
export PRIVATE=/workspace/holdshort-private/calibration        # owner's machine only
export R=docs/evidence/grok-openrouter/readiness
export LEDGER=$RUN/spend.jsonl LOG=$RUN/requests.jsonl
mkdir -p $RUN
```

### 0. Free checks before any paid step (no key needed)

```bash
env -u OPENROUTER_API_KEY python3 tools/validate_calibration_tasks.py --private-dir $PRIVATE --repeat 3   # owner's machine
env -u OPENROUTER_API_KEY python3 hosts/grok/openrouter_calibrate.py --validate-only --private-dir $PRIVATE
```
Every reference must pass and every overlay must fail under protocol v8. #188 says this has **not** been run on the v7/v8 grader.
Do not start (c) until it is green. Cost: $0.

### (a) One-call transport smoke test

| | |
|---|---|
| go needed | yes: "go for step (a), budget ≤ $0.10" |
| command, dry run (free: only the key-less price GET) | `python3 $R/smoke_one_call.py --model x-ai/grok-4.20 --ledger $LEDGER --request-log $LOG --out $RUN/smoke` |
| command, the paid call | same line plus `--go` |
| worst case | **$0.012872** (grok-4.20: prompt bound 2119, `max_tokens` 1000, $2.50/$5.00 × 1.25). For grok-4.7: $0.025595. The script refuses above its own cap of $0.10 on top of the ledger's current spend. |
| expected | **about $0.001 billed** (one trivial prompt, a few hundred reasoning tokens at `low` effort); booked in the ledger at about twice that |
| stop rules | status ≠ 200, a reply whose model or provider is not exactly `x-ai/grok-4.20` / `xAI`, or no `OK` in the reply prints `SMOKE FAIL` and exits 5. No retry without a new go. |
| key usage | the script reads `GET /key` before and after and writes numbers only into `smoke-result.json`. |
| evidence to save | `$RUN/smoke/smoke-result.json`, the ledger entries of this call, `requests.jsonl` (redacted). |

**Result of step (a): DONE by the coordinating session on 2026-12-06 under the owner's "go for paid runs"; not to be repeated.** Reported by that session (numbers only; this session made no paid call and did not run `smoke_one_call.py`, so the run was not through that script):

| item | value |
|---|---|
| code | `hosts/grok/openrouter.py` at `bbbc62b`, stop-at $0.10 |
| call | one chat completion, `x-ai/grok-4.20`: HTTP 200, identity ok (model `x-ai/grok-4.20`, provider `xAI`), reply `OK` |
| tokens | 191 prompt + 1 completion, reasoning 0 |
| worst case reserved | $0.008485 |
| ledger settled | $0.000483 (tokens x bound price; `usage.cost` reported $0.00010685, lower) |
| key usage (USD) | $0.3962036 before; read again 1 minute after, which is too soon (OpenRouter's usage figure lags). The after figure was not supplied. |

Against this runbook's plan the run came in far under: worst case $0.0085 against the $0.0129 planned (a smaller `max_tokens`), billed about $0.0001. Reasoning was 0 tokens, so the "few hundred reasoning tokens" assumed in the expected-cost row was too high for a trivial prompt.

A `SMOKE FAIL` with status 200 and an empty reply usually means reasoning used all 1000 tokens. Raise `--max-tokens` (worst case at 2000: $0.0191) only with a new go.

### (c) 66-task calibration (grok-4.20 only)

| | |
|---|---|
| go needed | yes: "go for step (c), budget $2.50" |
| **where** | **The owner's machine**, where the private folder lives. The hidden tests must never be sent to a model or chat that is not an approved contestant, Claude sessions included. A Claude session therefore never attaches that folder, never reads `$RUN/calibration/results.json`, `replies/` or `requests.jsonl` (grader `detail` strings can quote hidden assertions), and never gets the folder pasted into it. The grader sends the model only the public prompt. |
| command | `python3 hosts/grok/calibrate66.py --models x-ai/grok-4.20 --private-dir $PRIVATE --out $RUN/calibration --ledger $LEDGER --request-log $LOG --budget-usd 2.50` |
| why one model | (b) needs only one `smoke-qualified` profile, and the router picks the cheaper one. Adding `x-ai/grok-4.7` roughly doubles the bill and shares the same $2.50 budget, so a second model would starve. |
| calls | 1 headroom probe (`max_tokens` 2000) + 66 first attempts + 12 repeats, each `max_tokens` 6000, `temperature` 0, `reasoning.effort` low |
| worst case | **≤ the `--budget-usd` you pass, $2.50 booked, and so ≤ $2.50 billed**, and never above $4.50 on the whole ledger. A call is reserved at its own worst case first: the probe $0.158, a typical attempt about $0.052 (prompt bound 4500, 6000 tokens, $2.50/$5.00 × 1.25). The run stops with `STOP:` when `spent + next worst case` would pass the budget; the result is then `incomplete`, labelled `not-qualified`, and the money is spent. |
| expected | **billed about $0.35 to $1.00** (point guess $0.60); **booked about $0.65 to $1.90**. Basis: run 2 booked an average of $0.0074 per small grok-4.20 task call and $0.0593 for the probe (billed about 0.54 of that); the 66 tasks are bigger (multi-file, regression), so 1.5 to 3× the old per-call figure is assumed. Treat as ±2×. |
| pin check | `calibrate66.py` verifies `PROTOCOL-66.json` against its pinned sha256 and every execution-path file before any request. Rehearsed: it fails closed at the task store, before any ledger or price fetch, when the private folder is missing. |
| key usage | `python3 $R/key_usage.py --out $RUN/key-before-c.json` before; `key-after-c.json` after (numbers only). |
| evidence to save | `python3 $R/summarize_calibration.py $RUN/calibration/results.json > calibration-summary.json` (labels, counts, task ids with outcome class, cost, hashes; **no** `detail`, replies or prompts). Share only that file, plus `protocol.json` and `run.json` sha256 values, the stdout log lines and the ledger. Keep `results.json`, `replies/`, `requests.jsonl` private; record their sha256. |
| next | The label for grok-4.20 decides everything. `not-qualified` or `invalid-run`: (b) cannot get a profile (the route blocks at Gate 2, no dispatch, no cost). Report the summary and stop. |

### (b) One real dispatch of the txn-report task

| | |
|---|---|
| go needed | yes: "go for step (b), budget $0.08" (grok-4.20) |
| where | Where the ledger and `results.json` are: the owner's machine (recommended). The generator reads `results.json`, which carries grader `detail` text, so a Claude session must not receive it. To dispatch from a Claude session instead, the owner generates `policy.json` locally and copies only that file plus the ledger and its head file (`spend.jsonl`, `spend.jsonl.head`), so the $4.50 stop-at keeps counting earlier spend. None of these holds hidden material or a key. The policy's price snapshot must be under 24 h old at dispatch, and `workspaces` must match the brief's workspace string exactly. |
| 1. policy (free: key-less price GET) | `python3 hosts/grok/openrouter_run_policy.py --calibration $RUN/calibration --spend-ledger $LEDGER --workspace $RUN/txn-workspace --tasks txn-report --actor "<owner>" --granted "<the owner's grant, verbatim>" --provenance "<where it was given>" --out $RUN/policy.json` |
| 2. brief (free) | `python3 $R/make_txn_brief.py --workspace $RUN/txn-workspace --out $RUN/brief.json`. Write it **after** (c) finished: its `now` must follow the profile's `qualified-at`. Its `now` and `deadline` must be live, because `dispatch.py` judges the real clock. |
| 3. route (free) | `python3 hosts/grok/route.py --policy $RUN/policy.json --brief $RUN/brief.json --decision-out $RUN/decision.json`. Expect `Route: delegate`, `Profile: openrouter-x-ai-grok-4.20`, `Reservations: $0.080000`. |
| 4. paid call | `OPENROUTER_API_KEY=… python3 hosts/grok/dispatch.py --real-openrouter --base-url https://openrouter.ai/api/v1 --brief $RUN/brief.json --policy $RUN/policy.json --decision $RUN/decision.json --ledger $RUN/used-decisions.txt --state-dir $RUN/state --spend-ledger $LEDGER --request-log $LOG` |
| 5. apply (free) | `python3 hosts/grok/apply_files.py --brief $RUN/brief.json --reply $RUN/state/response-content.txt` |
| 6. checks (free) | `python3 hosts/grok/run_checks.py --brief $RUN/brief.json --state-dir $RUN/state-checks` (both checks inside bubblewrap) |
| worst case | **$0.080000** reservation for grok-4.20 (`estimatedTokens` 16000 × $5.00/MTok); the dispatcher fits `max_tokens` to 10934, giving $0.079997. If only grok-4.7 were qualified: $0.192 (and `max_tokens` fits to a lower value). |
| expected | **about $0.013 to $0.020 billed** (run 1: $0.0126 on `usage.cost`; run 2: $0.0203 on the key's own usage), booked up to about $0.041. |
| key usage | `key_usage.py` before and after, as above. |
| evidence to save | `decision.json`, route output, dispatch output, the ledger entries, `response-content.txt`, `apply_files` and `run_checks` output, the two key snapshots, sha256 of brief, policy, decision and response. The `workspace` may be shared; the policy may be shared (it holds counts and hashes, not hidden material). |
| refusals worth keeping | a replay of the same decision (rc 3), a call with no key (rc 3), both rehearsed. |

### Claude (provider update, from the owner via the coordinating session)

The owner's words, as relayed: "Claude can be tru antropic api, we have there 15$ / The rest do on openroute". So:

- A Claude run (for example a Claude-as-host test that calls a model) goes straight to `api.anthropic.com`, with about $15 available there. Grok and every other model stay on OpenRouter. The Claude-host chat reworks its own transport; nothing in this runbook sends to Anthropic.
- The key is the environment variable `Antropic_API` (spelled so). Read it only inside the code that sends; never print it, write it to a file, or pass it to model-written code.
- The cold-cache rule still holds (`CLAUDE.md`): no `cache_control`, no `system` prompt, and a nonzero cache usage in a reply is refused, until the owner ratifies a cache-accounting amendment.
- Every paid Claude step needs the owner's explicit go, like the OpenRouter ones. Before it, send the planned calls with their worst-case cost to the coordinating session and stop.
- Part 2's consistency test in `docs/evidence/holdshort-on-claude/` made **no** Claude API call: it is a Claude session reading the skill text, which costs nothing here.
- This session did not use `Antropic_API`.

## 3. Evidence rules

- Never save the key, an `Authorization` header or the key's label. `key_usage.py` and `smoke_one_call.py` keep only `limit`, `limit remaining` and `usage` numbers. Never paste a raw `GET /key` body.
- Before committing evidence: `grep -rEn "sk-or-|Bearer [A-Za-z0-9]|api[_-]?key" <folder> | grep -v REDACTED` must print nothing, and `requests.jsonl` shows `Bearer [REDACTED]` only.
- After each paid step report, numbers only: the step's settled cost, the ledger total, the key's usage before and after, and the difference.
- Keep a step's raw artefacts private when they hold hidden-test material: (c)'s `results.json`, `replies/`, `requests.jsonl`, and the private folder itself.

## 4. What the rehearsal found

The rehearsal ran: `openrouter_run_policy.build()` → `route.py --brief` → `smoke_one_call.py --go` → `dispatch.py --real-openrouter`
(parent and child, patched transport, patched live check) → replay and no-key refusals → `apply_files.py` → `run_checks.py` in bubblewrap.
Verdict: **PASS**, with these things learned (the first three were my own brief's errors, each caught by a gate):

1. **A delegate needs `"requiredIsolation": "directory"`** in the brief. Without it the route blocks at Gate 1 (`isolation worktree+branch required; host provides at most directory`), because the generated policy's capability is `directory`.
2. **`requiredTools` must be empty.** The generated profiles are text-only (`tools: []`); `["bash","edit"]` blocks at Gate 2.
3. **The brief's `now` must be later than the calibration's `finished-at`.** That timestamp becomes the profile's `qualified-at`; an earlier `now` blocks at Gate 2 as a stale fingerprint. Write the brief after (c).
4. **(b) depends on (c)** (see section 1). There is no supported way to a real policy without a measured `smoke-qualified` result.
5. **The README in PR #189 is behind the code.** It cites protocol version 7 (`c1c990fa…`); this head carries version 8 and the launcher pins `d8ceb9e8…` (#188's "v8 openrouter.py pin updated in place"). Quote the pinned value from `calibrate66.py` in any new evidence.
6. **The reconstructed brief reproduces run 1's decision bounds exactly** ($0.080000 for grok-4.20, $0.192000 for grok-4.7), which supports the reconstruction. The original brief's objective text and CSV were not in the evidence (they stayed on the operator's machine); `make_txn_brief.py` writes both to fit the two recorded acceptance checks, so its brief hash differs from run 1's.
7. **The ledger books about 1.9× the bill.** The stop-at therefore bites earlier than the real spend; a calibration budget of $2.50 booked is roughly $1.3 billed.
8. **Not rehearsed offline, by design:** the private-folder validator and the 66-task calibration (no private material here), a real provider reply, and `GET /key`.

Files in [`readiness/`](readiness/): `rehearse_offline.py` (the rehearsal), `make_txn_brief.py`, `smoke_one_call.py`, `key_usage.py`, `summarize_calibration.py`, `rehearsal-2026-12-06.txt` (its transcript).
