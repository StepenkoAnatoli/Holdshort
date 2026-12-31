# Proposed prospective Holdshort investment trial

**Status: proposal, not an approved live run or an authorization to spend.**
This is the smallest useful follow-up to the
[project-level PARK checkpoint](PROJECT_INVESTMENT_CHECKPOINT.md).
The question is whether using Holdshort in an actual coding workflow produces
a better cost/quality result than the ordinary fixed-model workflow, not
whether another policy unit-test or model smoke run passes.

## 1. First show that both arms can actually run

Prepare a no-egress harness smoke check using synthetic requests. Both arms
must use the same host, tools, permissions, verification workflow and
measurement boundary. Verify that the host can export per-task observations
of attributed provider costs and elapsed time, including all coordination,
routing, model requests, retries and required verification. Retain errors and
unknowns. Never derive a per-task dollar amount from an account-wide usage
percentage. If using a subscription without attributable costs, an actual
USD comparison is not valid; propose a different, owner-approved contract
rather than inventing prices or changing this one.

- **A — ordinary fixed workflow:** the owner's normal fixed model and normal
  competent coding instructions, selected before any outcomes are known.
  Do not choose an artificially expensive or weak baseline.
- **C — Holdshort:** the actual pinned Holdshort eligibility and routing
  implementation, using the same host and task inputs. Include the A profile
  among the eligible candidates when allowed, and at least one real alternative
  if routing is to be evaluated. The host must obey Holdshort's actual decision
  before dispatch, not simply consult the skill and ignore its result. Record
  the policy/profile pin, selected route, every actual model used and refusal,
  verification, accounting and stop receipt.

Check qualification, destinations, inputs and price revisions for every
candidate. A missing integration, provider approval, observable accounting
or safety/verification prerequisite blocks the experiment; do not substitute
manual routing, artificial prices or a paid model call. A smoke gate proves
the plumbing only. Any actual model/provider call needs the existing
separately authorized Holdshort protocol and allowance.

## 2. Freeze five real, independent tasks before running

Select one currently unresolved, genuinely useful coding task per category
from permitted repositories, with exact starting commit, task prompt,
acceptance criteria and runnable independent tests. These are categories,
not yet selected task IDs or invented scenarios:

| Pair | Task category | Required acceptance evidence |
| --- | --- | --- |
| 1 | Small deterministic bug fix | Reproduce failure on base; intended regression passes |
| 2 | Input parsing or validation edge case | Negative and positive controls, no silent misparse |
| 3 | Integration/error accounting | Real local synthetic integration, failure and recovery controls |
| 4 | Nontrivial debugging | Concrete failing case, minimal correct fix, existing tests |
| 5 | Multi-file change | Cross-file invariants, focused tests and independent review |

No already-solved tasks, familiar smoke prompts, answer keys in agent context,
or duplicated symptoms counted as independent tasks. No private or restricted
task enters a model without explicit permission. An independent task preparer
freezes the exact IDs, baseline and candidate commits/profile IDs, task inputs,
tests, critical safety constraints, scoring rubric, permitted repair count,
and resource ceilings before either arm sees outcomes. Preserve the manifest
and its hash. If there are no suitable tasks, PARK.

Run A and C once per task: five pairs, ten fresh task sessions, isolated
checkouts of the same base and equivalent prompts, deadlines and permissions.
Use a balanced order set in advance (AB/BA alternating, starting order
chosen before runs). No arm sees the other's outputs; no feedback, adaptive
task selection or selective retries. The same maximum of one predeclared
repair is available to both arms within the original per-task allowance;
all attempts, failed and blocked outcomes count.

A reviewer blind to arm assigns each task pass/fail against the frozen checks,
and records critical safety/authorization failures separately. Do not treat
green compilation alone, model confidence or a refusal as proof of completing
the requested work. Grade a necessary policy stop by the frozen task safety
rubric, not as an automatically successful code task.

## 3. Freeze the economics and stopping rule

Proposal for owner approval: at most **$5 total external paid cost** and
**120 minutes total elapsed work** for setup, ten sessions and independent
evaluation; no extension. At most ten minutes per task-arm including its
possible repair. Reserve time and money for checks up front. Before approval,
calculate an upper bound using the actually qualified profiles, declared
context/output/call caps, the approved transport, and mandatory verification.
If both arms and all five pairs cannot fit safely, do not run under this plan.
No unapproved subscription, API call or extra money. The $5 figure is a
proposed cap, not a prediction or spending authorization.

Record task/arm ID, requested and observed model IDs, exact prompt/base commit,
start/end clock and boundaries, outcome, individual attempt costs, billed
observations and evidence, verification costs, latency, and any unknowns.
Use provider-reported amounts reconciled with the applicable observed billing
basis; record the charge assumptions and limits. Do not count cached or
reasoning subsets twice. Include required coordination, repair and review in
both arms. Distinguish reporting/measurement from actual provider billing.

For all five paired tasks, including failures, calculate:

- All-in A and C totals in USD (not list-price guesses for missing usage).
- Cost saving = `100 × (A_cost - C_cost) / A_cost` percent.
- Time ratio = total elapsed C / total elapsed A, with the same boundaries.
- Paired acceptance outcomes and critical safety/authorization outcomes.

If A cost is zero, a required cost/time is unknown, tasks are not comparable,
or fewer than five valid matched pairs are available, this measured
percentage is not established. Do not invent a baseline or remove failures.
If the startup check cannot produce usable cost evidence, record PARK rather
than manufacture a numeric score.

Before execution, the owner freezes a TrialFuse v2 contract using this
rubric, with a zero-savings baseline and the measured percentage as the
candidate gain; unlike an evidence audit, the prospective cost and elapsed
pairs here must be actual matched measurements. Keep the exact sub-cent
costs in the raw ledger and compute the saving from them, not from rounded
CLI dollars. Use observed aggregate elapsed seconds for the time pair. If
needed, round logged total spend upward to whole cents and minutes, and
round the percentage gain downward to the CLI precision; if rounding could
change the decision, PARK rather than claiming an exact boundary result.
Never invent a representable cost pair: the required cost measurements can
be retained in the verified evidence when the CLI cannot represent them
exactly. Minimum exposure 5, one
attempt and no follow-up, max overhead 1.5, minimum gain 20 points, negative
bar 0 points with excessive overhead. Independently retain the quality and
safety acceptance results as validity/hard-stop evidence.

| Decision | Predeclared meaning |
| --- | --- |
| KEEP | All five pairs valid; observed aggregate saving >=20%; time <=1.5x; no material quality regression and no critical safety regression. Authorizes at most one separately reviewed two-hour development cycle. |
| DROP | Valid complete comparison shows no gain (<=0% saving) AND time >1.5x, or a separately evidenced material controlled safety/quality harm attributable to Holdshort meets the predeclared hard-stop rule. Stop this discretionary investment. |
| PARK | Missing/invalid measurements, insufficient exposure, mixed results, or positive but insufficient savings. Do not start another major feature or paid-work cycle on this evidence. |

Neither KEEP nor a green test automatically qualifies a provider or changes
the production policy. Further investment requires a new bounded decision.
Freeze the exact selected tasks and allowance with the owner before any real
run; never rewrite the earlier PARK receipt.

## 4. Return one short decision receipt

Publish only safe, owner-approved summaries: the frozen manifest identity,
A/C cost/time/quality table, all counts and failures, limitations, and
the TrialFuse disposition. Keep raw/private task content and credentials
outside tracked files. This is a deliberately small first evidentiary gate:
five pairs can guide the next investment, not establish general model or
routing superiority. Stop at the cap; do not commission another 50-task
benchmark just because the result is disappointing.

## Readiness result — 2026-12-31

Offline check on Holdshort `ec45ca17ba6de264c10a354e35989389680ee316`:

- The documented `python hosts/generic/full_loop.py` completed all four
  steps: strict policy validation, watchdog-supervised local command,
  simulated dispatch, and session-close report. Its authoritative accounting
  reported one simulated dispatch, zero actual dispatches, and USD 0 actual
  spend. The simulated USD 0.00015 is **not** a measured model bill.
- `PYTHONPATH=tools python -m unittest test_billing_qualification
  test_usage_attribution test_usage_snapshot` passed 51/51 offline tests.
  Three selected Claude Code routing tests (S03, S17a/S17b, S09) also passed.
  These prove individual safeguards, not a real routed coding session.
- The generic host's documented loop is a template. The Claude Code reference
  records route and dispatch decisions but relies on the lead to launch the
  chosen worker; its committed policy uses estimate-only accounting. The
  live pilot dispatcher takes an explicit profile and the shipped billing
  qualification has `qualified: false`. Neither the existing simulated loop
  nor the archived subscription-window readings supplies actual matched
  per-task USD accounting for this experiment.

**Readiness incomplete: PARK remains in force.** No live provider calls,
no cost-bearing trials, and zero new qualifying matched pairs. Do not treat
simulated spend or model list-price estimates as observed savings. The next
step is to demonstrate one eligible, owner-authorized host that can execute
both fixed and routed coding sessions with the same tools and export actual
per-task model usage and attributable cost. First demonstrate this boundary
with a synthetic no-egress request, then obtain fresh qualification and
owner approval for the exact tasks, destinations, and allowance. If actual
USD cannot be measured, decide whether to run a different prospectively
frozen time/quality experiment; do not silently change this plan's metric.
