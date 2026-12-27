[![Holdshort preview: model-routing policy, five eligibility checks, and clear host responsibilities](docs/assets/holdshort-preview.svg)](#how-it-works)

# Holdshort

[![Regression tests](https://github.com/StepenkoAnatoli/Holdshort/actions/workflows/regression-gate.yml/badge.svg?branch=main)](https://github.com/StepenkoAnatoli/Holdshort/actions/workflows/regression-gate.yml)
[![License scope: see LICENSE](https://img.shields.io/badge/license%20scope-see%20LICENSE-blue)](LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/StepenkoAnatoli/Holdshort)](https://github.com/StepenkoAnatoli/Holdshort/commits/main/)
[![GitHub stars](https://img.shields.io/github/stars/StepenkoAnatoli/Holdshort?style=flat)](https://github.com/StepenkoAnatoli/Holdshort/stargazers)
[![Good first issues](https://img.shields.io/github/issues/StepenkoAnatoli/Holdshort/good%20first%20issue?label=good%20first%20issues)](https://github.com/StepenkoAnatoli/Holdshort/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)

**Clear model choices for coding tasks, with verification and limits built in.**

Holdshort helps a coding agent decide which model is suitable for a task, when to
delegate work, and when to stop. It checks whether a model can do the job safely and
within the available budget before comparing eligible options.

This repository provides the routing policy, local host tools, and validation
fixtures. The application that runs the agent—the **host**—connects those decisions
to actual model calls, permissions, billing, and project state.

[Getting started](#getting-started) · [How it works](#how-it-works) ·
[Local example](#try-the-local-supervisor) · [Current limits](#current-status-and-limits) ·
[Documentation](#documentation)

> **Current status:** the v3.0 routing policy and local tools are available.
> Live-provider routing remains experimental, with known accounting and recovery
> gaps. Start with the local checks below; they do not call a model provider.

## Why use Holdshort?

Different coding tasks need different capabilities. A small edit, a difficult
debugging session, and a change involving private data should not be routed using
difficulty or price alone.

Holdshort makes those decisions explicit:

- **Check eligibility first.** Permissions, tools, verification, and budget must
  pass before price or convenience can influence the choice.
- **Keep ownership clear.** Delegated work receives a defined task and acceptance
  checks, preferably in its own Git worktree and branch.
- **Limit recovery.** A task gets at most one repair under its original allowance
  (R01/R02/R03). Repeated failures and exhausted limits produce a recorded stop.
- **Make decisions inspectable.** Record the route, reasons, verification evidence,
  and accounting gaps rather than treating a model's confidence as proof.

## How it works

![Holdshort checks permissions, capabilities, verification, budget, and economics in that order. A failed check blocks the candidate.](docs/assets/routing-overview.svg)

Holdshort applies five checks, in order, to each candidate **model profile**.
A profile identifies a model together with the tools, settings, and qualification
evidence needed to use it.

| Check | Beginner explanation |
| --- | --- |
| 1. Permissions and privacy | Is this model allowed to receive the data and perform the requested action? |
| 2. Capabilities | Does the profile have the required tools, tested abilities, and enough context capacity? |
| 3. Verification | Are the acceptance checks defined and available before work begins? |
| 4. Affordability | Does the conservative cost of work **and verification** fit the remaining money, calls, and time? |
| 5. Economics | Among eligible options, which route is justified after coordination and review costs are included? |

Missing required evidence blocks a candidate. A cheaper model cannot bypass a
failed check. When no candidate is eligible, the result is `blocked`.

The policy returns one of five routes:

| Route | Meaning |
| --- | --- |
| `direct` | Recommend handling the task with an eligible current profile. |
| `delegate` | Recommend assigning one bounded task to an eligible isolated worker. |
| `speculative` | Recommend bounded parallel exploration when the host has explicitly enabled it and the policy conditions pass. |
| `recommend-escalation` | Recommend another eligible profile when direct work is unsuitable. |
| `blocked` | Stop because a required condition is missing or has failed. |

The [canonical skill](skills/holdshort/SKILL.md) defines the decision procedure.
The [host contract](skills/holdshort/references/spec-v2.md) defines the objects
and responsibilities an integration must implement.

## Autonomous by default

The v3.0 policy runs authorized tasks without routine human checkpoints.
**Human-in-the-loop (HITL) involvement is opt-in:** a human gate is enabled only
when the user explicitly requests it for the task or project.

The default is `HumanGate: none`. The local supervisor stops automatically when a
deadline expires, a limit is exhausted, progress stalls, or a forbidden effect is
reported. It writes a redacted `blocked` evidence package with no approval menu.
Terminal stops remain in the task's state file across restarts.

For an explicitly requested human checkpoint, the host passes `--human-requested`.
That enables a `needs-human` package. A requested pre-dispatch stop also uses
`--gate-raised`. The host must retain the user's request and its source across
invocations. Human involvement does not waive eligibility or budget checks.

See the [autonomous host policy](skills/holdshort/references/host-hil-policy.md)
for the lifecycle and optional human gates.

## Getting started

### 1. Prepare your environment

You need Git, Python 3.10 or later, and Bash. GitHub CI runs the gate on **Python 3.12**, and on 3.10, the oldest
supported toolchain.
On Windows, use Git for Windows with Git Bash available on `PATH`.
Node is optional: without it the gate skips the tests that need Node (such as the workflow-template tests and the
Node-dependent subject-pack tests a `MOONALIZA_CLONE` enables). CI has Node; there a missing Node fails the template tests.
CI runs the gate's Node tests on the runner image's own Node (22.23.5 in the images of 2026-11-22) and the Claude Code
adapter tests on Node 24. No older Node has been tried, so no minimum is established. A calibration launch that builds a
MoonAliza subject needs Node 24, the subject's `.node-version`.
Clone with full history. A shallow clone (`--depth`) fails the calibration evidence check until it fetches
the frozen runs' revisions, and the failure says what to fetch.
The commands below assume `python` selects the intended interpreter; on systems
where it is named `python3`, substitute that command.

### 2. Clone the repository and run the policy checks

```bash
git clone https://github.com/StepenkoAnatoli/Holdshort.git
cd Holdshort
python tools/validate_skills.py --strict
python tests/holdshort_decisions.py
```

These validate the skill packaging and deterministic routing fixtures. A passing
fixture suite verifies the documented cases; it does not qualify a live model or
demonstrate real-provider savings.

### 3. Enable contributor checks

In a fresh clone, install the repository's commit hook and run the complete gate:

```bash
python tools/install_hooks.py
python tools/run_regression.py
```

The installer sets this clone's `core.hooksPath` to `.githooks`. Each subsequent
`git commit` runs the gate against the content being committed and refuses on failure.
A merge git completes on its own (`git merge` or `git pull` without a conflict) runs it too,
through the `pre-merge-commit` hook; a refusal leaves that merge in progress, uncommitted.
After a Ctrl-C there, undo the merge with `git reset --merge` and merge again: git has not
recorded it as a merge yet, and a `git commit` would lose its second parent.
Checks run several at a time, one per CPU and at most 8; `--jobs 1`, or
`HOLDSHORT_GATE_JOBS=1` for a commit, runs them one by one.
Git runs neither hook for a cherry-pick, revert or rebase step that applies cleanly, or
for the step `git rebase --continue` resumes, so those are gated by CI only.
The exceptions are an interactive rebase's `reword` step that
applies cleanly and, with `--rebase-merges`, a `merge` step without `-C`: git runs the hook
for them, as an amend of the commit the step has already made. A `squash` or `fixup -c`
step writes a new message too, but runs no hook.
A refusal stops the rebase, but `git rebase --continue` then keeps that commit as it is,
with its old message, ungated. A step that stopped for a conflict is committed by
`git rebase --continue` ungated too, with the step's own message (for a `reword`, the
new one, which git asks for then).
In a sparse checkout that leaves out `.githooks`, or a worktree on a commit older than it,
git finds no hook and commits without the gate. Linked worktrees share this setting: run
the installer once, in any of them, a bare clone's included.
The hook runs the gate in a temporary worktree checked out from that content, so
untracked files, unstaged changes and a merge, cherry-pick, revert or rebase in
progress are left as they are. Content staged while the gate runs refuses the
commit; commit again to gate it. The gate's Python sees the standard library only, no
installed package, so that a module missing from the commit is not found elsewhere
(Debian and Ubuntu need the `python3-venv` package for it if `import venv` fails).
The gate includes local credential and application-store checks; an untriaged
finding can stop a commit. Keep credentials out of tracked files.
Keep the clone on a file system of the machine's own (a container's overlay works too): on a
network share, or one shared into a container or VM over 9p or FUSE, the hook refuses commits
where it cannot tell which file a name means, and says so.

For the extended onboarding proof in a **clean checkout**, run:

```bash
bash tools/setup_machine.sh

On Windows (PowerShell), the equivalent onboarding is:

```
powershell -ExecutionPolicy Bypass -File tools/setup_machine.ps1
```

The PowerShell script covers clone, hook wiring, gate baseline, secrets scan, and the A2 dry-run warm-up. The full proof sequence (scratch commit / fake-key refusal) is easiest under Git Bash.
```

That script exercises temporary commit/refusal proofs and local preflight checks.
It changes the clone's Git configuration, including its local author identity for
the proof. Use a fresh clone for this path and set your intended Git author
identity before contributing. The checks do not authorize live spending.

## Try the local supervisor

This example runs a harmless Python command under the supervisor. It needs no API
key and makes no model call. Use a new task ID and state path for a new task:

```bash
python tools/host_watchdog.py --task-id readme-demo --state .local/readme-demo/state.json --timeout 10 -- python -c "print('Holdshort local example completed')"
```

The supervisor records the attempt in `.local/readme-demo/state.json`. If the
command succeeds, it exits with code `0`.

To see an autonomous stop, run this deliberately failing command with no repair
allowance. Use a separate task and state path:

```bash
python tools/host_watchdog.py --task-id readme-blocked-demo --state .local/readme-blocked-demo/state.json --timeout 10 --allowance 0 -- python -c "import sys; sys.exit(1)"
```

The supervisor exits with code `2` and writes
`.local/readme-blocked-demo/state.blocked.<16 hex>.json` beside the state file
(the hex identifies the state file, so two states never share a report; before
this change the name was `state.blocked.json`). Names ending
`.blocked.<16 hex>.json` or `.needs-human.<16 hex>.json` are reserved for
reports: a state named so (in any letter case) is refused with exit `3` before
anything is created, because another task's report could replace it. A state
directory whose file names are limited to fewer than 34 bytes cannot hold a
default report (`.needs-human.<16 hex>.json`) and is refused the same way,
before the command runs, unless `--escalation-out` names the report.

`--escalation-out` must name a new file or a regular one, which is replaced. A
link, a device or a pipe (`/dev/null`, `/dev/stdout`, a shell's `>(...)`), a
directory, the state or lock of any task, this task's `--brief` or `--decision`
file, or a folder that cannot be written or made is refused with exit `3` before
the command runs. Names that end in `.lock` are reserved for the supervisors'
locks (`<state>.lock`, which stays after a run): neither a report nor a state
may have one, and a file with such a lock beside it counts as a task's state.
Neither may lie in a folder that would first have to be made under such a name, or
that has such a lock beside it: next to a `uv.lock`, a new folder `uv/` is refused.
Make the folder first to avoid that: one that already exists is accepted, whatever
its name. An existing report that this user cannot read is refused too, and so is
one that cannot be checked (no memory left, an I/O error). Also refused is a `..`
after a folder that does not exist yet, and, on every system, a name that differs
from one of the task's own files or from `.lock` only in case or Unicode form, or
from `.lock` by dots or spaces at its end. A named pipe (FIFO) at that path is
replaced like a file. If the report still cannot be written once the task has
stopped, the supervisor says so on stderr and exits with `2` all the same; the
state file holds the reason. A message that cannot be written (a closed pipe, a
full disk) never changes an exit code, and an error that the supervisor does not
expect gives `3` when nothing was launched and `2` once the command may have
run. `1` only ever means that one repair is granted, for
`tools/host_watchdog.py` and the installed `holdshort-watchdog` alike. A stopped
task that is called again with a refused `--escalation-out` gives `3`, not `2`:
the option is checked first. `--brief` and `--decision` must name regular files
too: one that cannot be read as JSON (a pipe such as `<(...)`) is named on
stderr, and the package holds only its path. One that cannot even be looked up (in
a folder this user may not enter) is refused with `3` when the `--escalation-out`
file exists already or has the same file name: it may then be the same file. A
supervisor killed while it saves can leave a `.hs-<hex>.tmp` file beside the state,
which can be deleted once no supervisor runs there.

The package has `status: "blocked"`, `human_requested: false`, and `actions: []`.
It records the stop without requesting human approval. Human involvement requires
an explicit request through `--human-requested`.

A host whose command can tell a failure that justifies a repair from one
that may have acted opts in with `--repair-exit-code N` (1 to 255, once per
code): then only those exits make a failed attempt repairable, and every
other failure (another exit code, a signal, a crash) is terminal, because the
command may have acted. Without the option, any failed attempt may be
repaired once, as before. The Grok dispatcher opts in with 6 and 7
(`hosts/grok/README.md`, Job identity and resolution); its own ledger, not
the exit code, decides whether a repair is admitted.

Keep the state files as the record of each task. The supervisor refuses further
execution from a terminal state. For new work, choose a new task ID and a new
state path; do not reset or discard the old counters.

On a timeout the supervisor terminates the command's whole process tree
(`tools/host_execution.py`), and the terminal reason states only the cleanup it
could verify:

| Platform | How the tree is contained | Reason on timeout |
|---|---|---|
| Linux | own process group; a keeper process between the supervisor and the command is a child subreaper, so a descendant that calls `setsid` is still found | `process tree killed, cleanup verified` |
| Windows | a Job Object, assigned before the command runs | `process tree killed, cleanup verified` |
| macOS | own process group; a descendant that leaves it cannot be seen | `process group killed, cleanup not verified (...)` |

A tree that survives is reported as `cleanup FAILED (...)`. Captured output is
bounded: the last 1 MiB of each stream is kept. A command that cannot be
launched (missing, not executable, or not containable) exits `3` and records no
attempt. Descendants left running by a command that exits normally are not
killed, unless the host passes `--cleanup-on-exit` (pass it on every invocation
of the task). Then whatever the command left running is ended as on a timeout,
and the watchdog prints `after the command exited — ...`:
- Linux and Windows: `nothing was left running, verified`, or `processes left
  running were killed, cleanup verified`;
- macOS: `cleanup not verified (...)`;
- any platform: `cleanup FAILED (...)`.

The exit code stays the command's. See
[ADR-0006](docs/adr/0006-cleanup-after-a-normal-exit.md).
`tools/test_watchdog_containment.py` proves each row on Linux, macOS and
Windows CI.

`--hold-fd N` (POSIX) keeps an inherited descriptor open in the watchdog and
in the command's keeper until the keeper exits, which is after the command's
tree has ended; the command never inherits it. A caller that passes a
descriptor holding a `flock` keeps its lock for as long as the command's tree
lives, even if the caller dies first (the Grok host's `run_checks.py` locks
its workspace this way). On Windows the descriptor stays with the watchdog.
A closed descriptor, or one below 3 (stdin, stdout or stderr), fails closed
(exit `3`) before any state is written. Each attempt in the state file records the cleanup the watchdog
found: `exit_cleanup` after an exit, `cleanup` after a timeout.

If the supervisor itself dies (killed, Ctrl-C, a lost session), the command
tree dies with it: on POSIX a keeper process between the supervisor and the
command kills it (on macOS, a descendant that left the process group survives),
and on Windows the Job Object kills it when the supervisor's handle closes. The
next invocation for that task then stops with `supervisor interrupted: ...`
(exit `2`) instead of running it again, because the attempt's outcome is
unknown. One supervisor runs a task at a time: a second invocation on the same
state file exits `3` while the first holds `<state>.lock`. See
[ADR-0005](docs/adr/0005-supervisor-death-and-one-supervisor-per-task.md);
`tools/test_watchdog_crash.py` tests it on the same three platforms in CI. If
the supervisor cannot tell whether the command started or how it ended (its
keeper process ended early), the task stops with `outcome unknown: ...`
(exit `2`), never as "nothing ran". If the keeper was killed while the command
ran, the command is left running on macOS, and the rest of its process group on
Linux before 6.9 (the command alone is killed there). The reason says so; from
6.9 it says SIGKILL was sent to the group, not that every member died. A
process or group id is signalled only while a pidfd or an unreaped process
holds it, never one that may now be another task's
([ADR-0006](docs/adr/0006-cleanup-after-a-normal-exit.md)).

Known limits on Windows (owner decision, 2026-12-08; a follow-up fixes both).
The supervisor writes its state and its escalation report to a new file and
renames it over the old one. On POSIX the new file is owner-only (`0600`) and
never more open than the file it replaces. On Windows it takes the directory's
inherited access-control list, so a report that had a narrower one can become as
readable as the directory. The lock on `<state>.lock` refuses a symbolic link or
reparse point. On POSIX the open itself never follows one (`O_NOFOLLOW`); on
Windows the check is made before the open, so a link created between the two is
still followed. The Grok mock host (`hosts/grok/dispatch.py`) is not exposed to
either on Windows: its ledger lock needs `fcntl.flock` (`_flocked`), so it
refuses before the supervisor runs.

| Exit code | Meaning |
| --- | --- |
| `0` | The supervised command succeeded. The host still owns the task's full acceptance checks. |
| `1` | One corrective attempt is granted within the original allowance. The host decides and performs the repair. |
| `2` | Terminal stop: `blocked` by default, or `needs-human` when explicitly requested. |
| `3` | Invalid configuration, unreadable state, a command that cannot be launched, or another supervisor already running this task; execution is refused. |

This tool supervises one command per invocation. A host integration must supply
current budget counters and enforce model dispatch and reservations. The
supervisor ends the command's process tree on a timeout and on its own death,
within the platform limits above (on macOS, a descendant that leaves the process
group survives; descendants left by a command that exits normally are not
killed without `--cleanup-on-exit`). The example is a local supervision
demonstration.

The skill's host policy (`skills/holdshort/references/host-hil-policy.md`)
still says that descendant cleanup remains a host responsibility. That sentence
is kept as written, because every model comparison sends the file verbatim and
the gate checks each comparison manifest against it. It is conservative rather
than false: a host meets the responsibility by running this supervisor within
the limits this section and ADR-0004 to ADR-0006 state.

## Use Holdshort in a coding-agent host

The repository contains three skills:

| Skill | Purpose |
| --- | --- |
| [holdshort](skills/holdshort/SKILL.md) | Make the routing recommendation for a task or dispatch decision. |
| [holdshort-review](skills/holdshort-review/SKILL.md) | Review a result against its acceptance contract and provenance. |
| [holdshort-eval-prep](skills/holdshort-eval-prep/SKILL.md) | Prepare an evaluation protocol before separately authorized model trials. |

To integrate them, configure your host to read the canonical skill and provide its
required inputs: authorized data and actions, exact model profiles, fresh
qualification evidence, acceptance checks, price bounds, and remaining allowances.
The host then executes eligible decisions and records outcomes.

Cloning this repository does not install the skills into an agent or switch its
running model. Provider setup and dispatch adapters belong to the host integration.
The [worktree guide](skills/holdshort/references/host-worktree-flow.md) explains
isolated delegation; the [lifecycle example](skills/holdshort/references/example-lifecycle.md)
shows how the pieces fit together.

## Current status and limits

The project has a validated policy, deterministic fixtures, local lifecycle
tools, and a completed local pilot report. Live-provider comparisons and consumer
adoption require their own evidence. The current **policy version is v3.0**;
older release tags describe the snapshots published at those tags.

The live dispatcher now uses a persistent pilot authority to reserve work and
mandatory verification before sending. Task and pilot totals survive restarts,
and concurrent instances share the same allowance. Failed sends retain their
attempts and unknown-usage reservations; complete receipts settle known cost.
Verification cash and model-call slots remain protected until the host completes
the required checks. See [dispatch accounting and recovery](docs/DISPATCH_ACCOUNTING.md).

The default HTTP adapter refuses redirects and applies a finite, positive timeout
to both token counting and model requests. Reporting and evaluation tools reject
malformed evidence; missing usage from a physical send remains unknown. The
[gap audit follow-ups](docs/GAP_AUDIT_FOLLOWUPS_2026-10-15.md) explain the fixes,
regression checks, and remaining limits.

The [16 October readiness review](docs/PILOT_READINESS_REVIEW_2026-10-16.md)
records the subsequent recovery and reporting fixes, frozen evaluation inputs,
architecture review, and remaining live-provider prerequisites.

The real adapter now refuses unqualified billing configurations before network
access. A current host-reviewed record must bind the exact model, request mode,
rates, enforceable token ceilings, and captured evidence. The checked-in record
is unqualified. The supported bound covers modeled request tokens; it does not
guarantee the final provider bill. See the [qualification and recovery guide](docs/DISPATCH_ACCOUNTING.md).

Older ledgers without a reservation authority require reconciliation. These
changes have synthetic process and crash coverage, not live-provider qualification.
Corrupt persisted task state now blocks dispatch and preserves the original file.
Recovery still needs an authoritative reconciliation process. Shared-resource
plans can be required when creating and launching a worker; these checks track
declared ports within one registry and do not reserve operating-system resources.
Simultaneous spawns and cleanups on one machine run one after the other.
See the [integration notes](docs/REMAINING_BRANCH_INTEGRATION.md) for the optional
worker checks and the exact scope of these fixes.

The [October 13 review](docs/HOLDSHORT_USAGE_REVIEW_2026-10-13.md) preserves the
original findings. Process-tree cleanup, host qualification, final billing
accuracy and integration evidence still limit live-provider operation.

Observed GPT usage is stored in a [metadata snapshot](docs/evidence/2026-10-13/usage-snapshot.json).
It is cumulative session telemetry, not a final bill or proof of savings. Cached
input is included in input totals; reasoning output is included in output totals.
Unknown dollar cost remains unknown.

The [usage telemetry guide](docs/USAGE_TELEMETRY.md) shows how to export these
metadata fields, try a synthetic example, and interpret missing counters.

The evaluation sheet has room for **80 observations, 20 per arm**. A new
[prospective pool](docs/PHASE3_PREREGISTRATION.md) supplies ten distinct fixtures,
each with a checked baseline and reference fix, two repeats, unique execution
IDs, and a frozen tuning/holdout allocation. Run
`python tools/eval_pool.py self-check` to check the local task contracts.
These checks establish reproducible tasks; live model qualification and measured
performance remain pending. Historical pilot records are preserved.

A [three-model policy pilot](docs/MODEL_POLICY_PILOT_2026-10-14.md) records
Luna, GPT-6.1 Sol and Astra on twelve identical synthetic decisions. All matched
the expected decision fields; the report also records a reservation-binding ambiguity,
coverage gaps and unavailable per-model telemetry. This small run does not
establish a production model ranking.

A [repeated 24-case stress comparison](docs/MODEL_POLICY_STRESS_2026-10-14.md)
adds two runs per model, explicit reservation arithmetic, proposal checks, and
code traces. It records calculation errors, schema fixes, and remaining runtime
gaps with replayable evidence. Usage and billed cost remain unknown.

A [frozen comparison harness](docs/MODEL_COMPARISON_RUNBOOK.md) prepares the
follow-up: 19 new cases with a sealed answer key, five fresh-context repeats per
model in two declared orders, separate scores for route, gate order, HumanGate,
arithmetic and required objects, and one usage record per call. It runs GPT,
Claude, Gemini and a local model through gated transports. It has run only with
mock transports; every authorization record is unqualified until the owner
approves a live run.

## Documentation

| Start here when you want to… | Read |
| --- | --- |
| Understand the exact routing rules | [Canonical skill](skills/holdshort/SKILL.md) and [eligibility gates](skills/holdshort/references/gates.md) |
| Build a host integration | [Host contract and schemas](skills/holdshort/references/spec-v2.md) |
| Reserve dispatch budget and recover uncertain usage | [Dispatch accounting and recovery](docs/DISPATCH_ACCOUNTING.md) |
| Understand autonomous stops and optional HITL | [Host policy](skills/holdshort/references/host-hil-policy.md) |
| Inspect observed use, bugs, and GPT usage | [Engineering review](docs/HOLDSHORT_USAGE_REVIEW_2026-10-13.md) |
| Review the gap audit fixes and unresolved limits | [Audit follow-ups](docs/GAP_AUDIT_FOLLOWUPS_2026-10-15.md) |
| Check the current pilot inputs, recovery fixes, and architecture review | [Pilot readiness review](docs/PILOT_READINESS_REVIEW_2026-10-16.md) |
| Export and interpret token counters | [Usage telemetry guide](docs/USAGE_TELEMETRY.md) |
| Calibrate a new model or effort before it enters a host policy | [Calibration kit](tools/calibration/README.md) |
| Compare models on the frozen unseen task set, and go live | [Model comparison runbook](docs/MODEL_COMPARISON_RUNBOOK.md) |
| Attribute usage and latency to each model call | [Usage attribution](docs/USAGE_ATTRIBUTION.md) |
| Check reservation arithmetic in model answers | [Reservation comparison fixtures](docs/RESERVATION_COMPARISON_FIXTURES.md) |
| Review the local pilot and its limits | [Pilot report](docs/PHASE4_PILOT_REPORT.md) |
| Trace milestones and historical releases | [Project completion record](docs/PROJECT_COMPLETION.md) |
| Handle credential rotation and custody checks | [Credential runbook](docs/CREDENTIAL_ROTATION_RUNBOOK.md) |
| Read the original roadmap and source survey | [Development plan](docs/DEVELOPMENT_PLAN.md) and [routing survey](docs/ROUTER_SURVEY.md) |

## Contributing

New contributors are welcome. Start with the [contribution guide](CONTRIBUTING.md)
and browse [good first issues](https://github.com/StepenkoAnatoli/Holdshort/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)
for small, clearly scoped tasks. The guide explains setup, labels, commit messages,
bug reports, and pull requests.

Interested in comparing models? Pick a [LLM testing issue](https://github.com/StepenkoAnatoli/Holdshort/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22llm%20evaluation%22)
for GPT repeats, Claude, Gemini preparation, local models, or usage capture.
[Join the discussion](https://github.com/StepenkoAnatoli/Holdshort/discussions/62)
or read the [community guide](docs/COMMUNITY.md) to share results and help others get started.

Work on a feature branch, define acceptance checks before implementation, and run
the local gate before pushing. Open a pull request against `main`; GitHub runs the
regression gate and watcher proof. Merge only after the required checks pass
against the current base. Keep project-specific consumer code and credential
inventories in their own repositories.

See [LICENSE](LICENSE) for the license grant and its stated scope. LICENSE decides: the
`license:` field of `skills/holdshort/SKILL.md` is out of date and stays only until the
next manifest version, because the frozen comparison manifests pin that file.

## Support the project

*If you find this project helpful, please consider giving it a ⭐!*

You can also help by reporting reproducible bugs, improving the documentation,
or contributing a focused fix. Thank you for helping make Holdshort clearer
and more reliable.
