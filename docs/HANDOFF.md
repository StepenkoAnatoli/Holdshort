# Holdshort handoff (2026-11-29, end of session; owner decisions of 2026-11-30 added; state at a glance as of 2026-12-02, after #167)

Start here in a new session. Main is the source of truth; this note says where things are and what is still open.

## State at a glance

| Area | State |
| --- | --- |
| Main | `cb0edb6` when this table was last brought up to date (#167). Merged on 2026-12-01: #162 (watchdog test gaps), #163 (calibration-11 and -12 packet; kit Item 3.6), #164 (ADR-0005, the watchdog crash fix). Merged on 2026-12-02: #165 (this table; the owner's merge rules), #166 (the host's files are LF on every checkout), #168 (a shallow clone's evidence failure says what to fetch; Node-dependent tests skip locally without Node, and a missing Node fails the workflow-template tests on CI), #167 (calibration-12's results). |
| Model comparison, live | Claude Opus, Sonnet and Haiku 5.5, and Gemini 3.6 Flash, run on manifest-v2 (`docs/reports/model-comparison-live-1.md`). Arena router exhibit run (`docs/reports/arena-router-exhibit-1.md`). |
| GPT and DeepSeek | **Not run. Route chosen by the owner (2026-11-30): OpenRouter.** The owner has no Arena direct credit (their $15 and expected $200 are Anthropic API credit). OpenRouter names each model's providers, lets a request pin one (`provider: {only: [...], allow_fallbacks: false, data_collection: "deny"}`), and reports `"provider"` in every response. Cheaper Inference was rejected (it hides the serving seller), and an unattributed "reseller" arm was declined (2026-11-29). |
| Held-out set | 24 private cases and a sealed key in the owner's private repo `StepenkoAnatoli/probe-sandbox` (`holdshort/heldout-v1/`, branch `ccr-34873592-q1fd0r`, draft PR #2). Pinned by `tools/comparison/manifest-heldout-v1.json`. No run yet. |
| Harness | User-Agent fix (#137); private task sets (#139); GPT-review fixes (#143): private egress approval, export redaction, aggregates only for private runs, output-limit check, response-level intervals. |
| Host execution | Executor in Python (ADR-0004; #159, #161). #162: stderr alone, an invalid `--timeout` and a missing executable are tested; a usage error exits 3, not 2. #164 (ADR-0005): a killed watchdog's command tree is killed, by the POSIX keeper (`tools/host_keeper.py`: on Linux every descendant, a `setsid` escape included; on macOS the process group only, so a descendant that left it survives) or by the Windows Job Object's kill-on-close; one supervisor per task (`<state>.lock`); an `in_flight` marker stops an interrupted task (exit 2) and it is not run again. What is still open is in item 6. |
| Fable re-bind | host-policy-9 (2026-12-01): Fable profiles on claude-fable-5-2; medium and high qualified for `fix` and `pin-tests`; review blocked for all four; max still held. |
| Gate 1 and Gate 3 conformance | host-policy-10 (a draft for the owner to ratify in the GPT review round): Gate 3 matches verification by `verification-contracts` (argv prefix, what may follow it and exact expect; review names by the reviewer), not by text; `review`, `research-collect`, `docs-mechanical` and `pin-tests` block until the owner gives their names contracts. Gate 1 denies a credential-shaped value in the request, read as the decision file writes it (a key with its value on one line, the branch hint, the task id with its sequence number), and no error message quotes one. A credential-shaped command-line word, Outcome, usage reading or policy is refused, every line `route.mjs` prints is redacted, and every file it writes is checked line by line before anything is written. A failed ledger append or file write leaves no decision or Outcome file without its line, and no file part-written; an append that could not be undone says what the ledger may then hold and keeps the decision or Outcome file (it is removed only when the ledger reads back as it was), and an undo acts only on the file the run appended to, never on one another process put at its path; an append is called done only while the path still leads to the file it was written to. A ledger or `usage.jsonl` is appended to only while the file opened is the regular file the run read and holds exactly what it read. A ledger, `usage.jsonl`, lock or trace path that stands and cannot be read, a link that leads nowhere included, is refused or named, never read as absent, and only a regular file is read, through a descriptor opened without blocking (a FIFO or socket at the path, put there at any time, is not read). One run at a time holds a trace (`route.lock`, git-ignored, no credential-shaped line); a run killed between a file and its ledger line leaves both for the lead to remove. The next Fable ratification is host-policy-11. |
| Fable review runs | calibration-11 (shared pack) and -12 (wire pack): review only, the four Fable profiles, judged under G-3 (#160). Packet merged as #163 (`docs/orchestration/2026-12-01-fable-review-runs/`). **calibration-12 ran on 2026-12-02** (#167, `wf_1681bcc5-74d`, `docs/evidence/2026-12-02/claude-code-calibration-12/`): review 3 of 4 PASS (fable-medium, fable-high, fable-max; fable-xhigh FAIL on two false blocking findings); 4.19M tokens, eight clusters where six were assumed; its after reading is amendment A-1 (2026-12-02T14:06Z: weekly 0.80; Fable not given). **calibration-11 is not frozen**: its upper estimate was rechecked against calibration-12's eight clusters and raised to 2.80M (five clusters; PLAN.md section 3's amendment, with LAUNCH.md, its packet's `upper_mtok` and the uppers `ReviewRunsLaunchPacket` pins), so it is admitted at seven_day 0.758 or less (weekly was 0.71 before calibration-12, whose 4.19M tokens imply about +0.063 on seven_day at the policy's 0.015 per Mtok; its after reading, amendment A-1, has weekly 0.80 and no weekly Fable value). Any later change to the estimate repeats those four updates before the freeze. Upper estimates 2.80M (calibration-11, amended 2026-12-02 from 2.12M) and 3.98M tokens. Gate 4 admits seven_day at most 0.758 and 0.740 (a pair from one reading is moot: calibration-12 ran alone); no launch at weekly Fable 0.65 or above (0.55 for the pair). Before any agent starts, the launch step checks the owner's recorded reading and go (kit Item 3.6), from the protocol's `launch_authorization` (a supplementary run's own, given at or after the recorded freeze time, in `host.supplementary`). This is a summary, not the list: among other refusals, a message without a line that is only `go`, recorded percents that differ from the message's by more than the 0.0005 utilization tolerance, a reading over 30 minutes old at the launch, Gate 4 headroom below the launch's upper estimate, and weekly Fable at the limits above. The complete rules are `tools/calibration/run.template.js` (the Item 3.6 block), summarised in the kit README's "The run protocol", item 6. It checks what the lead records and cannot tell who wrote the message. host-policy-10 follows both runs. |
| Break test (2026-12-01, the owner's rule) | Run on #165's head before its merge; the rule: after GPT's fixes, before any merge. F1: a `core.autocrlf=true` checkout failed 16 route tests (fixed, #166). F2: a shallow clone fails the calibration evidence check (still fails, now names the fetch; #168). F3: without Node the kit test errored (Node-dependent tests skip locally without Node; a missing Node fails the workflow-template tests on CI; #168). F4 (fixed, #172): `pyproject.toml` now declares Python >=3.10, the oldest Python CI runs the gate on, and the `DeclaredPython` test keeps the two equal. The docs say the gate's Node tests run on the CI runner image's own Node and the adapter tests on Node 24, that no minimum Node version is established, and that a calibration launch needs Node 24 (the subject's `.node-version`). |
| Calibration run 4 | 4a re-run: `claude-code-calibration-4`, 12 of 12 PASS. T1: `claude-code-calibration-5..8`, 12 of 12 PASS. 4a's first run is invalid (D-1) and recorded in `freeze/4a/`. host-policy-8 is ratified (calibration-6..8 qualify haiku, sonnet and opus at high for build-tests, research-collect and docs-mechanical at T1; build-core and fix@T3 still need a second pass). Amendment A1 (2026-11-30, `41e6c50`) raises cc-opus-high's headroom to 2651000 from sr-pack-4a, as the owner approved. |

## Open items

The authoritative list is in `docs/orchestration/2026-10-19-calibration-run-4/RUN.md`, "Open items". Close each one when it is free.

1. **GPT and DeepSeek on OpenRouter** (the owner's choice, 2026-11-30). **Built offline, PR #149**:
   - provider `openrouter`, pinned to each model's maker (GPT on `openai`'s standard endpoint, DeepSeek on `deepseek`);
   - identity checked on model and serving provider, plus tier and cache replay;
   - `tools/openrouter_prices.py` and `prices-openrouter.json`, and `manifest-v4.json`: 40 cells, worst case $18.87, `max_usd` 19.

   DeepSeek's own endpoint lists $0.30/$1.20, not $0.15/$0.60. Waiting on the owner: OpenRouter credit (about $25) and the key `OpenRouter_API`, mapped per command to `OPENROUTER_API_KEY` (runbook section 2). Then qualify `authorizations/openrouter.json` at run time, re-read the prices (runbook, "manifest-v4"), and run smoke then full, with the owner's go at launch.
2. **Held-out run** (manifest-heldout-v1). This needs:
   - `HOLDSHORT_PRIVATE_TASKS_DIR` pointing at a probe-sandbox clone;
   - `private_task_sets: "approved"` in each provider's run-time authorization record (the owner's call per provider). Checked 2026-11-30 (`docs/reports/heldout-egress-data-terms.md`): Anthropic's terms then barred training on API inputs. Arena's terms then (section 6.3) took a perpetual license to inputs and let model operators use them, so **do not approve Arena**. Terms change: read them again on the day. As frozen, the manifest can run its three Claude profiles only. GPT or DeepSeek on the held-out set would need a manifest revision on the OpenRouter route, approved under decision A below;
   - the Anthropic input ceiling counted from the free count endpoint (the prompt is about 63 KB).

   **Deferred** (decision A, 2026-12-02, the owner with GPT):
   - The token count already sends the prompt to Anthropic, so each provider is approved before it: on its retention
     and training terms, and for OpenRouter on the actual endpoint's ZDR eligibility.
   - Arena is not approved, and the Gemini free tier is excluded.
   - Arms run in different weeks are recorded as such, never presented as one contemporaneous comparison.
   - The run keeps the frozen policy text (decision D), unless the owner declares a new series.
3. **Router drift rerun: approved 2026-11-30**, for mid-December 2026. `manifest-router-1.json`, about $1 of Arena router credit, smoke first, a new run id and fresh authorization records; restore `arena.json` afterwards. The owner's condition (2026-12-02): only on the Arena key's router-only promotional credit (it paid the exhibit and the probe); it measures Arena's router, so it cannot move to OpenRouter. If the smoke shows the credit gone, it is dropped.
4. **Gemini 4: through OpenRouter.** The owner cancelled Google billing (2026-12-02). Once the OpenRouter credit is in, it needs its own manifest cells and price rows.
5. **Fable re-calibration on claude-fable-5-2: both runs done and merged (#156, b513ad3); host-policy-9 built** (`docs/orchestration/2026-11-30-fable-recalibration/PLAN.md`). Frozen at 29df240 from the owner's reading (weekly 0.47, Fable 0.25), launched 21:09Z on the owner's go. Results in `docs/evidence/2026-11-30/claude-code-calibration-9/` and `-10/`; every candidate cell ran claude-fable-5-2.
   - calibration-9 (shared pack, `wf_30365637-1f4`): 10 of 10 PASS.
   - calibration-10 (`moonaliza-t1-u1-wire`, `wf_11625f49-fa0`): pin 3 of 3 and fix 3 of 3 PASS; review 0 of 4. Every review found U1-R8 and U1-R11 with causes and failed on adjudicated false blocking findings. The lenses voted two of the pack README's disclosed real defects not real (C-1 0/3, C-2 1/3); with them counted real, fable-medium's review would PASS, and the others still FAIL on C-4 and C-5. Reported beside the grade; the grade stays the preregistered rule's.
   - After reading (amendment A-1 in both protocols, 2026-12-01T00:58Z): weekly 0.56, Fable 0.38 (from 0.47 and 0.25); about 0.039 weekly Fable per Mtok of Fable tokens.

   **host-policy-9 built** (2026-12-01; adapter README, 'Fable re-bind on claude-fable-5-2 (host-policy-9)'): the four
   Fable profiles name claude-fable-5-2; medium and high hold `fix` and `pin-tests` with the hold lifted; no Fable profile
   holds `review` (calibration-10 FAIL); max is re-bound with `[]` and still held; xhigh keeps seven `@T3` lines (no
   `review@T3`); headroom lowered to the 5-2 cells; price row $8/$40. A review of at most 15k tokens no longer goes
   direct: declared T1 it goes to cc-sonnet-low, otherwise it is blocked. Do not dispatch cc-fable-max.

   **The judging Definition change** (HP9-DECISIONS.md "The judging change") is built as G-3 in
   `tools/calibration/classification.md`: a run with a review case declares the pack's caller input in its protocol
   (`classification.caller_input`, copied from `tools/calibration/caller-input.md`), and the reviewers, the grader and
   the lenses get the same text; prong 3's promises hold for every admissible input. It is a precondition of
   any later Fable review run (two later passes on two tasks), and later review grades are not like-for-like with
   calibration-1..10. Merged as #160. The lead kept the wire declaration at the declared types (a fetcher resolving
   `undefined` or `null` is outside them); it is frozen with calibration-12 (PLAN decision 1).

   **The Fable review runs under G-3** (`docs/orchestration/2026-12-01-fable-review-runs/`, PLAN.md and LAUNCH.md, packets
   checked by `ReviewRunsLaunchPacket`): review only, the four Fable profiles. **calibration-12** (the wire pack) ran on
   2026-12-02 from the owner's reading (weekly 0.71, Fable 0.38; the pair was refused at 0.71) and go: review 3 of 4 PASS
   (#167). Its after reading is amendment A-1 (weekly 0.80 at 2026-12-02T14:06Z; Fable not given). **Next: calibration-11** (the shared pack, up to 2.80M
   tokens, amended 2026-12-02), from a new reading at seven_day 0.758 or less and the owner's go; then host-policy-11
   (PLAN section 2 calls it host-policy-10; the Gate 3 contracts took that number, and the frozen packets keep theirs).
6. **Reliability-first proposal (the owner's, 2026-12-01): executor adopted, mission change declined for now**
   (ADR-0004, accepted for the executor on 2026-12-01: "Do as you suggested earlier"). Tested first. `host_watchdog` killed only the direct child on a timeout ("session killed"), hung on Windows,
   held all output in memory, and exited 1 ("repair granted") on a launch error. Fixed in Python
   (`tools/host_execution.py`, #159), proved on Linux, macOS and Windows CI. No Rust runner: Python met every case CI
   can test. Stderr alone, an invalid `--timeout` and a missing executable are tested since the test-gap PR, which
   also makes a usage error exit 3 (invalid configuration), not argparse's 2 (this tool's terminal stop). A killed
   watchdog left its tree running and its task free to run again: closed by ADR-0005 within its platform limits (a
   POSIX keeper process, the Windows Job Object's kill-on-close limit, a `<state>.lock` per task, and `in_flight` in the
   state; proved by `tools/test_watchdog_crash.py`).

   Decided on 2026-12-02:
   - **D:** the frozen policy sentence in `skills/holdshort/references/host-hil-policy.md`, which assigns descendant
     cleanup to the host, stays as written (README and ADR-0006 say why).
   - **C:** a normal exit still leaves descendants running unless the host passes `--cleanup-on-exit` (opt-in,
     ADR-0006, #175).
   - **E:** resource limits follow as ADR-0007 (branch `claude/resource-limits`).

   Still open: on macOS a descendant that left the process group survives a timeout, a watchdog's death and
   `--cleanup-on-exit`. If the keeper itself is killed, a descendant that left the command's group may run on; so
   does the command itself on macOS, and the rest of its group on Linux before 6.9. The task stops as
   `outcome unknown`, and its reason says so. ADR-0006's rule since #175: a pid or group id is signalled only while a
   pidfd or an unreaped process holds it, and otherwise nothing is signalled. "Unreaped" is not taken from Popen's
   `returncode`. A hold must run without a break from before the child starts (GPT's fifth review). It also needs a
   kernel that does not reap children at exit, both when the child starts and at each check. On Linux it also needs
   `waitid` with `WNOWAIT`, or the keeper's own pidfd, which the keeper sends first. macOS's Python has no `waitid`,
   so libc's is called there through ctypes. A reaped keeper stays unlisted, so a reap at any time before the check is
   seen. Not seen: a reap between the last check and the signal, and on macOS a later child that took the keeper's
   pid. `host_execution.run`'s contract forbids reaping others' children, and an auto-reaping disposition, during a
   run. A `/proc` of another pid namespace is never scanned (GPT's fourth
   review). Also open: no process, memory, CPU or
   file-descriptor limits; on Windows the state file's directory cannot be flushed, and NTFS's journal is relied on
   for the rename (ADR-0005, "Still open").
7. **Second passes for build-core and fix@T3** (host-policy-8 withholds build-core, one pass, rule 2, R4-6, and every `fix@T3`, one pass at T3, rule 5.3). The owner's go is given (2026-12-02: "if enough then go"), but that day's reading (weekly 0.80) leaves Gate 4 no seven_day headroom: after the reset of 2026-12-05T18:00Z and calibration-11. Its run plan is `docs/orchestration/2026-12-02-second-passes/PLAN.md` (#173):
   - calibration-13 and -14 (`build-core` at T3, 3 profiles each) on X2-2 and U2-R8. The rubric's persistence clause
     makes both T3, so calibration-5's T1 pass pairs with neither (the owner's decision, after GPT's review);
   - calibration-15 (`fix@T3`, 11 profiles) on BRK-1.

   Three new packs (`briefs/packs-builder.md`) and a launch packet come first.

Closed on 2026-11-30:

- **F5 decided:** a reply whose echoed reasoning effort differs from the request stays scored and flagged, as today. No code change.
- **cc-opus-high headroom raise:** applied as amendment A1 to host-policy-8 (`41e6c50`): 1492000 -> 2651000 from sr-pack-4a. Requests of 1.49M–2.65M tokens, blocked before, now go to cc-opus-high: build-ui at every tier, fix@T1 and T2, and review, build-tests, research-collect, docs-mechanical and pin-tests at T1 (the last four were missing from the earlier list). `rate` prints no proposal. The $31–56 bounds are list-price estimates; on the subscription such a unit is about 4% of the weekly limit.

## Rules learned (also in memory)

- **Owner preferences.**
  - Minimal interventions. Use Fable for hard decisions.
  - Merge when CI is green and GPT's verdict on the PR's exact head is "Merge" (the owner's rule since 2026-12-01:
    before any merge, give the owner a GPT review prompt pinned to the head; a new head needs a new prompt). After
    GPT's fixes, if any, and before the merge, run the break-test skill on that head (the owner's rule, 2026-12-01).
    Codex also reviews on "ready for review", or on an `@codex review` comment; its review limit was reached on
    2026-12-02, and GPT stays the merge gate (the owner).
  - Ping the owner only for a required owner approval or action (including spend, funding, billing, live runs,
    private task-set or private-data access), a usage reading, a credential, or a GPT review prompt before a merge.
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
  - The pre-commit hook runs the full gate. Run commits under `env -i PATH="$PATH" HOME="$HOME"`. The gate runs in a temporary worktree checked out from the index being committed, so `commit -a`, `commit -- <paths>`, untracked files and a merge in progress are fine (until 2026-12-09 the hook stashed the tree, refused `commit -a`, and deleted MERGE_HEAD). Do not stage anything while the gate runs: a changed index refuses the commit.
- **Pushing.**
  - Push with `git push origin HEAD:<branch>`.
  - CI also runs `node --test hosts/claude-code/route.test.mjs`, which the local gate does not. Run it when the trace or the policy changes.
- **Pinned tests.** New evidence folders change tests that pin the real folders: `test_check_calibration_evidence.py`, `test_qualification_table.py`, and `route.test.mjs`'s committed-trace lines. When a planned review run becomes frozen evidence, `test_calibration_kit.py`'s `ReviewRunsLaunchPacket` also changes: add its tag to `FROZEN`, so its packet is checked at its frozen revision.
- **Never** send the held-out cases or key to any model or chat that is not an approved contestant, and never to a free tier that trains on inputs.

## Where things are

- Work directory for calibration: `/home/user/run-work` (calibration-11's shared pack and checkouts, which need no install; calibration-12's wire pack, checkouts and sealed `node_modules` copies; `run4-work` before). It is session-local and is lost when the container is reclaimed; everything reportable is committed. A new session rebuilds it with LAUNCH.md's setup steps.
- A fresh cloud clone is shallow (`--depth 1`): fetch history before the first commit, or the pre-commit gate's evidence check fails (it says what to fetch; #168).
- Private raw responses: `~/.holdshort-private/`, also session-local.
- Keys in the environment: `Antropic_API` (sic), `GEMINI_API_KEY`, `Arena_AI_API` (router-only credit), `OmniRoute_API` (Cheaper Inference, $15, unused). Map them per command; never print them.
