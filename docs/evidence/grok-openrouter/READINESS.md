# Readiness runbook: paid Grok / OpenRouter runs

Prepared 2026-12-06 on branch `test/holdshort-readiness`. First written against `44599894` (#188 at protocol v8); **updated for
`b4ac1f2`** (#188 with F3, protocol **v9**, the per-user spend and replay ledgers of BT4 now also enforced for the calibration, and the owner's review 8: a provider key-limit check via `GET /key`, run-policy hashing of the real files), merged into this branch.
The stack may still move (F3 round 2, the candidate-interaction marker).
**Before any paid step, re-read this runbook against the head actually being run**: the commands below and the v9 notes in section 1 are for `b4ac1f2` (#188) plus `de8987a` (#187, F1), which are not merged together yet,
and the protocol pin must be read from that head's `hosts/grok/calibrate66.py` (`PROTOCOL_66_SHA256`), never copied from a document.
**No paid call has been made by this session.** Everything here was rehearsed offline on #188's `b4ac1f2` ([`readiness/rehearsal-188-b4ac1f2-2026-12-06.txt`](readiness/rehearsal-188-b4ac1f2-2026-12-06.txt)) and on #187's `de8987a`, which carries F1 but has no grader, so its sandbox steps are skipped ([`readiness/rehearsal-187-de8987a-2026-12-06.txt`](readiness/rehearsal-187-de8987a-2026-12-06.txt)).
A paid step runs only after the owner's explicit go for that step and its budget, each time.

Reading order: [what a real run needs](#1-what-a-real-run-needs) → [the three paid steps](#2-the-paid-steps) →
[evidence rules](#3-evidence-rules) → [what the rehearsal found](#4-what-the-rehearsal-found).

## 1. What a real run needs

| thing | detail |
|---|---|
| code | this branch (= #188's head `b4ac1f2` plus `docs/` only). Run from a checkout of it, or of whatever newer head the owner approves. |
| sandbox | `apt-get install -y bubblewrap`. `run_checks.py` and the calibration grader run **only** inside bubblewrap; without it they refuse. Checked here: `sandbox_status() == (True, '')`. |
| key | `OPENROUTER_API_KEY` in the environment of the process. Read in Python only; never printed, logged, or put in argv or a URL. Request logs say `Bearer [REDACTED]`. |
| network | `hosts/grok/openrouter.py` bypasses any HTTP proxy and never follows a redirect. Checked here: a direct, key-less `GET /models` answered (464 models, 0.2 s). |
| spend and replay ledgers | **One pair per user (BT4, fixed in the merged head).** Real mode uses only `<home>/.local/state/holdshort/grok/spend.jsonl` (with `.head`, `.lock`) and `decisions-used.txt` there; `<home>` is the password-database home, not `$HOME`. `dispatch.py --real-openrouter` and `openrouter_run_policy.py` take `--spend-ledger` / `--ledger` only as optional and refuse any other path or a symlink. The directory is created 0700 and the files 0600 by whichever step touches it first: the calibration (`--ledger` is optional now and any other path or a symlink is refused before the provider check, prices or any request), `reserve()`/`settle()` themselves (so `chat()` and every writer), dispatch and the policy generator. The $4.50 stop-at therefore counts every step on that machine. A new machine or OS user is a new ledger, and deleting the ledger together with its `.head` resets it; the key's own limit stays the external backstop. |
| key limit | **Review 8 (merged): a paid calibration starts only if `GET /key` reports a finite, positive key `limit` and `limit_remaining`**, otherwise it refuses (`GET /key does not report a usable spending limit on the OpenRouter key`) unless started with `--allow-no-provider-limit`, which relies on the local ledger alone and should not be used. The tool only reads what OpenRouter reports; **the owner sets the credit limit on the key in the OpenRouter account first** (see section 0). The result is recorded in `run.json` as `provider-limit-check`. |
| private folder | `/workspace/holdshort-private/calibration` by default (`--private-dir`). Needed by (c) only. See the rule in 2c. |
| live prices | Free, key-less `GET /api/v1/models` and `/models/<id>/endpoints`. **Since #187's GPT review F1 (`de8987a`) the bound price is the dearest of the listed price, every xAI endpoint's price, and every conditional tier (a price override above a prompt-token threshold or at certain times), whatever the tier's condition**; an override the code cannot read refuses. The dearest tier today is the `xai/priority` endpoint's override above 200K prompt tokens. Real requests here are far below 200K tokens and go to the standard endpoint, so what OpenRouter bills is unchanged; only the reservations and the ledger's booking rise. |

Prices fetched 2026-12-06T04:05:17Z through the F1 `openrouter.live_prices()` (USD per million tokens, input / output; the table is what a head **with** F1 computes, and the final head will have it, so every worst case below uses it. A head without F1, such as #188's `b4ac1f2` today, computes half of these bounds):

| model | listed | **bound used for every worst case** |
|---|---|---|
| `x-ai/grok-4.20` | 1.25 / 2.50 | **5.00 / 10.00** (was 2.50 / 5.00 before F1) |
| `x-ai/grok-4.7` | 2.00 / 6.00 | **8.00 / 24.00** (was 4.00 / 12.00 before F1) |

Every worst case below is `(prompt upper bound × input + max_tokens × output) × 1.25` at the bound price. The prompt upper bound is
one token per UTF-8 byte + 32 per message + 2048 framing. Ceilings no policy can raise: **stop-at $4.50**, **hard cap $5.00**.
A reservation is written before each call and settled after it. The ledger books `max(usage.cost, tokens × bound price)`, which
is about 1.9× what OpenRouter billed under the old bound (run 2: ledger $0.4855 against $0.2603 billed) and **about 3.7× under the F1 bound**, because the bound price is now four times the standard listed price. So the stop-at is conservative and the
real bill is lower than the booked figure.

**Protocol v9 and F3 (what changed for the calibration).** `PROTOCOL-66.json` is now version 9. F3's outcome rule: if the trusted runner produces no final record **after a test class or test has started** (it was stalled on candidate data, for example a set of 300000 ints that all hash to 0), the attempt is a **model-failure**, or a **security-failure** if the candidate had already broken the protocol (an authenticated progress record says so). A runner failure **before any test began** stays `invalid-run`. This matters for cost: such an attempt is now a counted miss, not an `invalid-run` that voids the whole model. The expected cost does not change.
The pin is `calibrate66.PROTOCOL_66_SHA256`: read it from the head being run, with `grep PROTOCOL_66_SHA256 hosts/grok/calibrate66.py` (on `b4ac1f2`: `2b192b77…1ad3a`; v9 has been re-pinned in place three times as the pinned files changed, so `1d243189…` from `70c6ba3` and `f104b6ea…` from `5219f8d` are obsolete). `calibrate66.py` refuses to start if the protocol file or any execution-path file differs from the pin, so a stale runbook cannot start a run on the wrong bytes.

**Budget (the owner's guidance, verbatim: "Try to keep up to 5$ but it's ok if we up over to 10").**
- Total paid spend across both accounts **aims for $5.00 or less; $10.00 is the absolute maximum.** Going past $5.00 is the owner's call each time, never a default.
- **Each account keeps its own ledger cap; the owner chose separate caps, not a joint cap.** OpenRouter: $5.00 hard, $4.50 stop-at (`HARD_CAP_USD`, `STOP_AT_USD` in `openrouter.py`). Anthropic: $5.00 hard, $4.50 stop-at. The two caps do not add up to the target: $4.50 + $4.50 would pass $5.00, so the per-step budgets below matter more than the caps.
- **Before each paid step, show next to that step's worst case:** the total spent so far across both ledgers, and the key usage reading (`key_usage.py`, numbers only). Then ask for the owner's go.
- Every paid step still needs the owner's explicit go for that step and its budget.

Spent so far, as reported by the coordinating session (nothing here was spent by this session):

| account | spent | basis |
|---|---|---|
| Anthropic | $0.000275 (275 µ$) | three smoke calls (Haiku, Sonnet, Opus 5.5) |
| OpenRouter, this ledger | $0.000483 | the step (a) smoke call, settled in the ledger (tokens x bound price) |
| OpenRouter, account total | **$0.3962036 read before step (a)**, plus about $0.0001 billed by that call | the key's own usage; **use this as the account total**, because runs 1 and 2 (about $0.396 billed) predate the per-user ledger and are not in it. The after-reading was not supplied. |

Against the $5.00 target that leaves about $4.60 across both accounts. The planned steps' worst cases (F1 bound, section 2) are (b) $0.160 reserved and (c) a $4.00 booked ceiling. **What OpenRouter can bill is far lower than what is booked**: (b) about $0.02, and (c) at most about $1.3 even if every one of its 79 calls used its full `max_tokens` at the standard tier, or about $2.6 if every call were billed at the priority tier. Either way the plan fits under the $5.00 target with the spend so far, and the booked ceiling is an accounting limit, not an expected bill. Update the table from the key usage and the ledgers before each step rather than trusting this snapshot.

Order matters: **(a) → (c) → (b)**. (b) needs the policy that `openrouter_run_policy.py` writes from (c)'s `results.json`, and that generator gives
the category only to a model labelled `smoke-qualified`. Without (c) there is no honest policy for (b).

## 2. The paid steps

Set once (adjust paths; `RUN` and the workspace must be outside the repository):

```bash
export RUN=/workspace/holdshort-grok-runs/openrouter-run-3     # new folder; keep spend.jsonl across steps
export PRIVATE=/workspace/holdshort-private/calibration        # owner's machine only
export R=docs/evidence/grok-openrouter/readiness
mkdir -p $RUN
# v9 / BT4: the per-user ledgers (computed only; the first step that touches them creates the directory 0700)
export LEDGER="$(python3 -c 'import importlib.util as u;s=u.spec_from_file_location("o","hosts/grok/openrouter.py");m=u.module_from_spec(s);s.loader.exec_module(m);print(m.spend_ledger_path())')"
export LOG="$(dirname "$LEDGER")/requests.jsonl"
```

**First use of the state directory.** It is created 0700 by whichever step touches it first: the calibration, `reserve()`/`settle()` (so any `chat()` call), a ledger reader (since #187's `d891abe`, in #188's `b4ac1f2`), dispatch, the policy generator, and `smoke_one_call.py`. Rehearsed from fresh roots, transcript step [4d]: every one of those orders gives 0700 and is accepted, and on a #188 head a request for another ledger path is refused without creating anything. (At `70c6ba3` and `5219f8d` a reader first still gave 0755; if you are ever on such a head, `chmod 700 "$(dirname "$LEDGER")"`.)

### 0. Free checks before any paid step (no key needed)

```bash
env -u OPENROUTER_API_KEY python3 tools/validate_calibration_tasks.py --private-dir $PRIVATE --repeat 3   # owner's machine
env -u OPENROUTER_API_KEY python3 hosts/grok/openrouter_calibrate.py --validate-only --private-dir $PRIVATE
```
Every reference must pass and every overlay must fail under **protocol v9**. #188 says this has **not** been run on the v7/v8 grader, and v9 changed the grader again (`sandbox_grade.py`), so it has not been run on this one either. Do not start (c) until it is green. Cost: $0.

**Set the key's credit limit first (the owner, in the OpenRouter account).** The calibration refuses to start without a finite, positive `limit` and `limit_remaining` on the key. Choose a limit above the key's current usage by at least the budget of the step about to run plus a margin, because a limit that is reached ends the run early: for (c), usage now plus about $3 (the key limit counts what OpenRouter bills, not what the ledger books: the real bill is expected near $1 and cannot pass about $1.3 at the standard tier or $2.6 at the priority tier). The key in runs 1 and 2 reported a limit of $25, so it already satisfies the check, but a tighter limit is a real external ceiling, which the local ledger is not (deleting it with its `.head` resets it). After the owner's go, `python3 $R/key_usage.py --out $RUN/key-before.json` shows `limit-usd` and `limit-remaining-usd` (free; numbers only) so the owner can see what the check will see.
Also free, to see the protocol-pin verdict without starting a run: `python3 -c "import importlib.util as u;s=u.spec_from_file_location('c','hosts/grok/calibrate66.py');m=u.module_from_spec(s);s.loader.exec_module(m);m.verify();print('pin ok')"` (no key, no network; checked here on `b4ac1f2`).

### (a) One-call transport smoke test

| | |
|---|---|
| go needed | yes: "go for step (a), budget ≤ $0.10" |
| command, dry run (free: only the key-less price GET) | `python3 $R/smoke_one_call.py --model x-ai/grok-4.20 --out $RUN/smoke` (the script uses the per-user ledger and request log by default) |
| command, the paid call | same line plus `--go` |
| worst case | **$0.025744** (grok-4.20, F1 bound $5.00/$10.00: prompt bound 2119, `max_tokens` 1000, × 1.25; $0.0129 before F1). For grok-4.7: $0.0512. The script refuses above its own cap of $0.10 on top of the ledger's current spend. |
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

Against this runbook's plan the run came in far under: worst case $0.0085 against the $0.0129 planned before F1 (a smaller `max_tokens`), billed about $0.0001. Reasoning was 0 tokens, so the "few hundred reasoning tokens" assumed in the expected-cost row was too high for a trivial prompt.

A `SMOKE FAIL` with status 200 and an empty reply usually means reasoning used all 1000 tokens. Raise `--max-tokens` (worst case at 2000: $0.0386 with the F1 bound) only with a new go.

### (c) 66-task calibration (grok-4.20 only)

| | |
|---|---|
| go needed | yes: "go for step (c)" with the budget the owner picks (**recommended `--budget-usd 4.00`**, see the next rows; the ledger stop-at never lets a run pass $4.50 whatever is passed) |
| **where** | **The owner's machine**, where the private folder lives. The hidden tests must never be sent to a model or chat that is not an approved contestant, Claude sessions included. A Claude session therefore never attaches that folder, never reads `$RUN/calibration/results.json`, `replies/` or `requests.jsonl` (grader `detail` strings can quote hidden assertions), and never gets the folder pasted into it. The grader sends the model only the public prompt. |
| command | `python3 hosts/grok/calibrate66.py --models x-ai/grok-4.20 --private-dir $PRIVATE --out $RUN/calibration --request-log "$LOG" --budget-usd 4.00` (no `--ledger`: it defaults to the per-user ledger) |
| why one model | (b) needs only one `smoke-qualified` profile, and the router picks the cheaper one. Adding `x-ai/grok-4.7` roughly doubles the bill and shares the same budget, so a second model would starve. |
| calls | 1 headroom probe (`max_tokens` 2000) + 66 first attempts + 12 repeats, each `max_tokens` 6000, `temperature` 0, `reasoning.effort` low |
| worst case | **Booked ≤ the `--budget-usd` you pass (recommended $4.00), never above $4.50 on the whole ledger.** What OpenRouter can bill is lower: the booking uses the F1 bound price ($5.00/$10.00), the bill uses the real tier. If all 79 calls used their full `max_tokens` (78 × 6000 + 2000 output tokens) the bill would be about **$1.3** at the standard tier ($1.25/$2.50) and about **$2.6** at the priority tier ($2.50/$5.00); neither is expected. A call is reserved at its own worst case first: the probe **$0.3163**, a typical attempt about **$0.1031** (prompt bound 4500, 6000 tokens, $5.00/$10.00 × 1.25; $0.158 and $0.052 before F1). The run stops with `STOP:` when `spent + next worst case` would pass the budget; the result is then `incomplete`, labelled `not-qualified`, and the money already billed is spent. |
| expected | **billed about $0.35 to $1.00** (point guess $0.60), unchanged by F1; **booked about $1.3 to $3.7** with the F1 bound (it was $0.65 to $1.90 before; the booking is about 3.7× the bill). Basis: run 2 booked an average of $0.0074 per small grok-4.20 task call and $0.0593 for the probe at the old bound (billed about 0.54 of that); the 66 tasks are bigger (multi-file, regression), so 1.5 to 3× the old per-call figure is assumed. Treat as ±2×. **Why $4.00 and not $2.50:** at the top of the expected booking, $2.50 would stop the run before all 79 calls are made (the last attempts need about $0.10 of headroom each), which leaves it incomplete and `not-qualified` for a reason that has nothing to do with the model. $4.00 keeps the whole run inside the booking and still under the $4.50 ledger stop-at; the real bill stays near $1. |
| pin and limit checks | `calibrate66.py` verifies `PROTOCOL-66.json` against its pinned sha256 and every execution-path file before any request, then the per-user ledger, then the key limit (above). Rehearsed: it fails closed at the task store, before any ledger or price fetch, when the private folder is missing. |
| key usage | `python3 $R/key_usage.py --out $RUN/key-before-c.json` before; `key-after-c.json` after (numbers only). |
| evidence to save | `python3 $R/summarize_calibration.py $RUN/calibration/results.json > calibration-summary.json` (labels, counts, task ids with outcome class, cost, hashes; **no** `detail`, replies or prompts). Share only that file, plus `protocol.json` and `run.json` sha256 values, the stdout log lines and the ledger. Keep `results.json`, `replies/`, `requests.jsonl` private; record their sha256. |
| F3 | Under v9 a runner stall on candidate data after a test began is scored a model-failure (or security-failure), not `invalid-run`. Read `invalid-attempts` in the summary: any remaining `invalid-run` means a provider, sandbox or runner failure before a test began, and the run is not a model result. |
| next | The label for grok-4.20 decides everything. `not-qualified` or `invalid-run`: (b) cannot get a profile (the route blocks at Gate 2, no dispatch, no cost). Report the summary and stop. |

### (b) One real dispatch of the txn-report task

| | |
|---|---|
| go needed | yes: "go for step (b), budget $0.16" (grok-4.20) |
| where | Where the ledger and `results.json` are: the owner's machine (recommended). The generator reads `results.json`, which carries grader `detail` text, so a Claude session must not receive it. To dispatch from a Claude session instead, the owner generates `policy.json` locally and, **on the Claude session's machine, the per-user ledger there is a different ledger**: copying `spend.jsonl` and `.head` into that user's state directory (0700, files 0600) keeps the $4.50 stop-at counting earlier spend, otherwise only that machine's spend counts. None of these files holds hidden material or a key. The policy's price snapshot must be under 24 h old at dispatch, and `workspaces` must match the brief's workspace string exactly. |
| 1. policy (free: key-less price GET; hashes the real files, review 8) | `python3 hosts/grok/openrouter_run_policy.py --calibration $RUN/calibration --workspace $RUN/txn-workspace --tasks txn-report --actor "<owner>" --granted "<the owner's grant, verbatim>" --provenance "<where it was given>" --lead-model <model id> --lead-input-per-mtok <USD> --lead-output-per-mtok <USD> --direct-max-tokens <N> --out $RUN/policy.json`. **The four `--lead-*` / `--direct-max-tokens` values are required since #185's GPT round 2 and are the owner's to choose**: the lead is the model that would do the work directly, which Gate 5 compares every delegation against; it may not be a calibrated model; with no capability fingerprint of its own it fails Gates 1-4, so direct is recorded as unavailable and the task delegates. The rehearsal used `claude-sonnet-5-5`, $2.00/$10.00, 20000 only as placeholders. |
| 2. brief (free) | `python3 $R/make_txn_brief.py --workspace $RUN/txn-workspace --out $RUN/brief.json`. Write it **after** (c) finished: its `now` must follow the profile's `qualified-at`. Its `now` and `deadline` must be live, because `dispatch.py` judges the real clock. |
| 3. route (free) | `python3 hosts/grok/route.py --policy $RUN/policy.json --brief $RUN/brief.json --decision-out $RUN/decision.json`. Expect `Route: delegate`, `Profile: openrouter-x-ai-grok-4.20`, `Reservations: $0.160000` (F1 bound; $0.080000 on a head without F1). |
| 4. paid call | `OPENROUTER_API_KEY=… python3 hosts/grok/dispatch.py --real-openrouter --base-url https://openrouter.ai/api/v1 --brief $RUN/brief.json --policy $RUN/policy.json --decision $RUN/decision.json --state-dir $RUN/state` (no `--ledger`, `--spend-ledger` or `--request-log`: real mode uses the per-user files; a different path is refused) |
| 5. apply (free) | `python3 hosts/grok/apply_files.py --brief $RUN/brief.json --reply $RUN/state/response-content.txt` |
| 6. checks (free) | `python3 hosts/grok/run_checks.py --brief $RUN/brief.json --state-dir $RUN/state-checks` (both checks inside bubblewrap) |
| worst case | **$0.160000** reservation for grok-4.20 with the F1 bound (`estimatedTokens` 16000 × $10.00/MTok; $0.080000 before F1); the dispatcher fits `max_tokens` (about 10950, a worst case of $0.159994). If only grok-4.7 were qualified: $0.384. |
| expected | **about $0.013 to $0.020 billed** (run 1: $0.0126 on `usage.cost`; run 2: $0.0203 on the key's own usage), booked up to about $0.082 with the F1 bound (788 prompt + 7787 completion tokens × $5/$10). |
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
- **Claude smoke calls are done** (by the Claude-host chat, reported by the coordinating session; the evidence is on that chat's machine and PR #192 at `ceb5d2e`): Haiku, Sonnet and Opus 5.5 each replied `OK`, **$0.000275 in total**, no cache use, and the returned model ids matched the requested ones exactly. This session did not repeat them.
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
5. **The README in PR #189 is behind the code.** It cites protocol version 7 (`c1c990fa…`). The code was at version 8 (launcher pin `d8ceb9e8…`) when this runbook was first written and is at **version 9** on `b4ac1f2` (launcher pin `2b192b77…`; `1d243189…` at `70c6ba3`, `f104b6ea…` at `5219f8d`, re-pinned in place each time), and may move again. Quote the pinned value from `calibrate66.py` of the head being run, in any new evidence.
6. **The reconstructed brief reproduces run 1's decision bounds exactly under the old bound** ($0.080000 for grok-4.20, $0.192000 for grok-4.7; $0.160000 and $0.384000 under F1), which supports the reconstruction. The original brief's objective text and CSV were not in the evidence (they stayed on the operator's machine). The objective is written to fit the two recorded acceptance checks. **The CSV is now the original shape**, `id,date,description,category,amount`, rebuilt from the unit-test sample in run 2's own reply: on it run 2's code passes both checks in bubblewrap and reproduces run 2's recorded report byte for byte (`run-2-recheck-2026-12-06/`). An earlier 3-column reconstruction inferred from the totals made run 2's code fail with `KeyError: 'date'`. The brief's hash still differs from run 1's (its `now`, `deadline` and objective text differ).
7. **The ledger books about 1.9× the bill under the old bound and about 3.7× under F1.** The stop-at therefore bites much earlier than the real spend; a calibration budget of $4.00 booked is roughly $1.1 billed.
8. **BT4 and the calibration: found at `70c6ba3`, fixed in `5219f8d`.** At `70c6ba3` the calibration accepted any `--ledger` and its lock created the state directory 0755, which dispatch and the policy generator then refused. At `5219f8d` the calibration defaults to, and accepts only, the per-user ledger, and `reserve()`/`settle()` refuse any other path before anything is created. Re-checked from fresh state roots (transcript step [4d]): 0700 and accepted for the calibration's order and for `chat()` first. **The reader-first residual** (a ledger reader on a fresh root created the directory 0755) **is fixed in #187's `d891abe`**, which #188's `b4ac1f2` contains; the rehearsal now shows reader-first as 0700.
9. **Since the first draft, three more gates changed on the brief and the policy, each found by the rehearsal blocking.** (i) Gate 3 now needs the verifier contract's exact `expect` text, `"exit 0"`: the original run wrote `exit 0; tests cover dedupe and per-category totals`, which now blocks (`make_txn_brief.py` writes `exit 0`). (ii) The generator needs the operator's lead profile (`--lead-model` and the rest), above. (iii) F1 doubled the bound prices.
10. **The two heads do not merge cleanly today.** #188's `b4ac1f2` does not contain #187's F1 `de8987a`; a throwaway merge of one into the other conflicts in `hosts/grok/openrouter.py` and `tools/test_grok_review_fixes.py`. The chats that own them resolve it; this runbook's numbers assume the merged head has F1.
11. **Files must be 0600, and errors are redacted (#187 F4, F2).** An existing ledger, head, lock, replay, auth or request-log file that group or others can read or write is refused (`chmod 600` it, or remove it if it is not the real ledger). Check the state directory before a step: `stat -c '%a %n' "$(dirname "$LEDGER")"/*` should show `600` for every file and `700` for the directory. HTTP error text that echoes the key or a bearer token is redacted before it reaches the ledger, the log or the response file; `apply_files.py` now writes each file to a temporary file and renames it, so a hard link to a file outside the workspace is replaced, never written through.
12. **Review 8 in the rehearsal.** The policy generator now hashes the real execution-path files independently and runs `openrouter.py` from the bytes it checked; the rehearsal's synthetic calibration carries the real pins, and the generator accepted them. Do not edit anything under `hosts/grok/` between the calibration and the policy generator: the pins would no longer match and it refuses. The key-limit check runs on `GET /key` and so was not rehearsed (it needs the key); `provider_limit_problem` refuses an error, no limit, or a non-number.
13. **Not rehearsed offline, by design:** the private-folder validator and the 66-task calibration (no private material here), a real provider reply, and `GET /key`.

Files in [`readiness/`](readiness/): `rehearse_offline.py` (the rehearsal, v9: per-user ledger redirected to a temp root in-process), `make_txn_brief.py`, `smoke_one_call.py`, `key_usage.py`, `summarize_calibration.py`, `rehearsal-188-b4ac1f2-2026-12-06.txt` and `rehearsal-187-de8987a-2026-12-06.txt` (its transcripts).
