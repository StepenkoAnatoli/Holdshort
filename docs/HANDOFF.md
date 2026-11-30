# Holdshort handoff (2026-11-29, end of session; owner decisions of 2026-11-30 added)

Start here in a new session. Main is the source of truth; this note says where things are and what is still open.

## State at a glance

| Area | State |
| --- | --- |
| Model comparison, live | Claude Opus, Sonnet and Haiku 5.5, and Gemini 3.6 Flash, run on manifest-v2 (`docs/reports/model-comparison-live-1.md`). Arena router exhibit run (`docs/reports/arena-router-exhibit-1.md`). |
| GPT and DeepSeek | **Not run. Route chosen by the owner (2026-11-30): OpenRouter.** The owner has no Arena direct credit (their $15 and expected $200 are Anthropic API credit). OpenRouter names each model's providers, lets a request pin one (`provider: {only: [...], allow_fallbacks: false, data_collection: "deny"}`), and reports `"provider"` in every response. Cheaper Inference was rejected (it hides the serving seller), and an unattributed "reseller" arm was declined (2026-11-29). |
| Held-out set | 24 private cases and a sealed key in the owner's private repo `StepenkoAnatoli/probe-sandbox` (`holdshort/heldout-v1/`, branch `ccr-34873592-q1fd0r`, draft PR #2). Pinned by `tools/comparison/manifest-heldout-v1.json`. No run yet. |
| Harness | User-Agent fix (#137); private task sets (#139); GPT-review fixes (#143): private egress approval, export redaction, aggregates only for private runs, output-limit check, response-level intervals. |
| Calibration run 4 | 4a re-run: `claude-code-calibration-4`, 12 of 12 PASS. T1: `claude-code-calibration-5..8`, 12 of 12 PASS. 4a's first run is invalid (D-1) and recorded in `freeze/4a/`. host-policy-8 is ratified (calibration-6..8 qualify haiku, sonnet and opus at high for build-tests, research-collect and docs-mechanical at T1; build-core and fix@T3 still need a second pass). Amendment A1 (2026-11-30, `41e6c50`) raises cc-opus-high's headroom to 2651000 from sr-pack-4a, as the owner approved. |

## Open items

The authoritative list is in `docs/orchestration/2026-10-19-calibration-run-4/RUN.md`, "Open items". Close each one when it is free.

1. **GPT and DeepSeek on OpenRouter** (the owner's choice, 2026-11-30). The owner creates the account, adds about $25 of credit and puts the key in the environment as `OpenRouter_API`. Then:
   - Add an `openrouter` provider the way Arena was added (#133 is the template). Endpoint pinned to `https://openrouter.ai/api/v1/responses` (or chat completions if Responses lacks a needed field). Each request carries `provider: {only: [<slug>], allow_fallbacks: false, data_collection: "deny"}` and `require_parameters: true`.
   - Pin GPT profiles to `openai`, the standard endpoint, not `openai/flex`, `/fast` or batch. Pin DeepSeek `deepseek-v4.1-flash-1017` to `deepseek`, DeepSeek's own API, never a quantized host.
   - The identity check must match both the response's `model` (OpenRouter ids are namespaced, e.g. `openai/gpt-6.1-sol`) and its `provider` field. A mismatch on either is an unscored `identity-mismatch`.
   - Prices: a sheet from `GET https://openrouter.ai/api/v1/models/<id>/endpoints` on the day (2026-11-30: luna $0.10/$0.50, 6.1-sol $2/$10, astra $10/$50, deepseek-v4.1-flash-1017 $0.15/$0.60 per Mtok).
   - Then a manifest revision with the GPT and DeepSeek profiles on `openrouter`, tests with fake openers (red first), a Fable review, and PR → CI → Codex → merge.
   - Expected cost: about $7–9 likely, $19 worst case. Run smoke, then full, with the owner's go at launch.
2. **Held-out run** (manifest-heldout-v1). This needs:
   - `HOLDSHORT_PRIVATE_TASKS_DIR` pointing at a probe-sandbox clone;
   - `private_task_sets: "approved"` in each provider's run-time authorization record (the owner's call per provider; Arena's data policy is not yet checked);
   - the Anthropic input ceiling counted from the free count endpoint (the prompt is about 63 KB).
3. **Router drift rerun: approved 2026-11-30**, for mid-December 2026. `manifest-router-1.json`, about $1 of Arena router credit, smoke first, a new run id and fresh authorization records; restore `arena.json` afterwards.
4. **Gemini 4**, only if the owner enables Google billing.
5. **Fable re-calibration on claude-fable-5-2: approved 2026-11-30, to plan.** Re-bind the held cc-fable-* profiles by a calibration run on 5-2, on the Claude subscription through the workflow tool, like run 4. It needs a run plan (categories and cells mirroring the evidence the 5-1 profiles had), a `claude-fable-5-2` price row, and the owner's usage reading at launch. Until then the hold stands: do not dispatch cc-fable-max, cc-fable-high or cc-fable-medium; lead-direct cc-fable-xhigh's Brief tuple and price also name 5-1.

Closed on 2026-11-30:

- **F5 decided:** a reply whose echoed reasoning effort differs from the request stays scored and flagged, as today. No code change.
- **cc-opus-high headroom raise:** applied as amendment A1 to host-policy-8 (`41e6c50`): 1492000 -> 2651000 from sr-pack-4a. Requests of 1.49M–2.65M tokens, blocked before, now go to cc-opus-high: build-ui at every tier, fix@T1 and T2, and review, build-tests, research-collect, docs-mechanical and pin-tests at T1 (the last four were missing from the earlier list). `rate` prints no proposal. The $31–56 bounds are list-price estimates; on the subscription such a unit is about 4% of the weekly limit.

## Rules learned (also in memory)

- **Owner preferences.**
  - Minimal interventions. Use Fable for hard decisions.
  - Merge when CI and Codex are clean. Codex reviews on "ready for review", or on an `@codex review` comment.
  - Ping the owner only for spend approval, a usage reading or a credential.
  - Record open items and close them when free.
- **Live runs.**
  - The owner's explicit approval is required.
  - Run-time records go in a scratch worktree and are never committed.
  - Smoke first. Count tokens before setting ceilings.
- **Calibration launches.**
  - A usage reading under 30 minutes old is required. The owner's plan has no five-hour window, so it is recorded as 0.
  - One sealed install per cell.
  - npm 11 blocks install scripts: run `node node_modules/electron/install.js` before sealing.
  - Node 24 is at `/opt/node24/bin`.
- **Commits.**
  - Author Claude <noreply@anthropic.com>.
  - The pre-commit hook runs the full gate. Run commits under `env -i PATH="$PATH" HOME="$HOME"`, and stage before committing: `commit -a` fails the hook's isolation.
- **Pushing.**
  - Push with `git push origin HEAD:<branch>`.
  - CI also runs `node --test hosts/claude-code/route.test.mjs`, which the local gate does not. Run it when the trace or the policy changes.
- **Pinned tests.** New evidence folders change tests that pin the real folders: `test_check_calibration_evidence.py`, `test_qualification_table.py`, and `route.test.mjs`'s committed-trace lines.
- **Never** send the held-out cases or key to any model or chat that is not an approved contestant, and never to a free tier that trains on inputs.

## Where things are

- Work directory for calibration: `/home/user/run4-work`. It is session-local and is lost when the container is reclaimed; everything reportable is committed.
- Private raw responses: `~/.holdshort-private/`, also session-local.
- Keys in the environment: `Antropic_API` (sic), `GEMINI_API_KEY`, `Arena_AI_API` (router-only credit), `OmniRoute_API` (Cheaper Inference, $15, unused). Map them per command; never print them.
