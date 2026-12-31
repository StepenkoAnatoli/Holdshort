# Project investment checkpoint

This is the shared handoff pointer for the project's [agent instructions](../AGENTS.md).
It records decisions about additional major development investment, not
Holdshort's task-level routing policy. Existing maintenance and already-approved
bounded work remain unaffected.

## Latest assessment — 2026-12-31

**Native TrialFuse v2 action: PARK (final).** This is a retrospective evidence
assessment, not a conclusion that the project failed. It recommends no new
substantial development cycle on the available evidence. Owner acceptance
of this recommendation is separate from publishing this note; no new major
cycle or provider expenditure is approved here.

- Scope: one additional two-hour routing/product-development cycle.
- Holdshort assessed at `ec45ca17ba6de264c10a354e35989389680ee316`;
  TrialFuse at `f56580264226ca24b69e49d3d17609eefa69367a` (not the older npm
  package). Frozen contract SHA-256:
  `24d062baa08fbb75bf34b1ab6bc3814930e9a57a5839a1e6b0c7887d12e20369`.
- Required proof: at least five independent matched real coding-task pairs
  with normal default-model workflow versus actual Holdshort routing, at
  least 20% lower observed all-in cost including verification and repairs,
  elapsed time at most 1.5×, and no material quality or critical safety
  regression.
- Observed eligible paired exposure: **0 of the required 5**. Cost savings
  and comparative elapsed time could not be established. No finding of
  controlled material harm. The CLI records an invalid/insufficient trial,
  not an efficacy failure. Audit expenditure: 110 seconds (2 minutes logged),
  $0; no provider calls.
- Evidence reviewed: the [public smoke routing report](evidence/claude-anthropic/2026-12-29-v2/routing-report.md)
  is reproducible and proposes a low-cost model for similar tasks; it
  explicitly says the public tasks do not separate the models and qualifies
  no model or policy change. The [Phase 4 evidence](PHASE4_LIVE_START_PACKET.md)
  and archived/model-level checks provide component evidence, not an
  observed end-to-end A/B comparison of workflows. 77 targeted offline
  tests passed during the audit. Those tests do not establish product
  efficacy or independently verify actual provider bills.

The owner has the original local receipt, frozen criteria and evidence bundle.
This is its shareable summary, not a substitute for the native receipt or a
newly generated contract. Raw logs and private state are not tracked here.

## Next decision

Continue normal maintenance, security fixes and completion of approved work.
Do not treat a successful smoke run, green regression gate or a proposed model
as sufficient proof for another large product-development round.

If the owner wants to reopen the investment, obtain explicit approval for a
new bounded contract first. The [proposed five-pair trial plan](PROJECT_INVESTMENT_TRIAL_PLAN.md)
defines the host readiness check, task selection, measurement, proposed cap,
and stopping rule; it is not an active or approved live experiment. The smallest informative experiment is a single
prospective paired workflow review: five representative unseen real coding
tasks, normal workflow versus Holdshort, fresh comparable starts, common
independent acceptance checks, every failed/blocked task retained, actual
all-in cost and elapsed time measured. Freeze the rubric and budget before
running; mark unknown costs or noncomparable inputs invalid instead of
guessing. Do not repeat easy smoke comparisons or authorize live calls
solely from this checkpoint.

For an approved active contract, record its identity, owner/designated writer,
scope, source/pin and location or shareable receipt pointer here. Do not
copy private evidence or credentials into the repository, or independently
create another contract in a separate clone. Keep the prior assessment and
its reason when a new one supersedes it.
