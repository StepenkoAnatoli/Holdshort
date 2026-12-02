# ADR-0006 — Ending what a command leaves running after a normal exit is opt-in, and its result says what was verified

- **Date:** 2026-12-02
- **Status:** accepted. This is decision C of 2026-12-02, which the owner put to the lead and GPT to decide together.
  GPT advised option C3 ("opt-in cleanup, default off", with platform-specific cleanup reporting), and the lead agreed.
  The owner's follow-up questions, on B, D and E, left C as decided. It takes effect when its pull request merges with
  `tools/test_watchdog_crash.py` passing on Linux, macOS and Windows CI.
- **Area:** `tools/host_execution.py`, `tools/host_keeper.py`, `tools/host_watchdog.py`

## Context

ADR-0005 left one case open on purpose. C5 says that a command which exits normally still leaves a detached
background child running: "killing them changes behaviour hosts rely on, and needs its own decision". Development
servers, build watchers and local databases are started this way on purpose. But some tasks should leave nothing
running when their command ends, such as a bounded check whose result is already in. Without an option, such a task
can only kill its leftovers itself, and nothing reports whether it did.

## Decision

1. **Off by default.** Nothing changes for a host that does not ask, and C5 holds as before.
2. **Asked per run.** `host_execution.run(..., cleanup_on_exit=True)`, and `--cleanup-on-exit` on `host_watchdog`.
   The flag sits beside `--timeout`, so a host passes it on every invocation of the task, repairs included. It is not
   stored in the state, so the frozen state format (ADR-0001) does not change.
3. **The same cleanup as a timeout, run after a normal exit.** It starts when the command has exited and both output
   pipes have closed. (A descendant that still holds a pipe at the deadline makes the run a timeout, as before.)
   - **POSIX:** the supervisor sends the keeper `reap <grace>`, and the keeper runs ADR-0004's cleanup on the command's
     tree: SIGTERM to the group, the grace period, SIGKILL, and on Linux the `/proc` sweep and the kernel's "no child
     left" check.
   - **Windows:** the Job Object is terminated and checked empty, as on a timeout. Kill-on-close is not cleared, so
     closing the handle also ends anything still in the job.
4. **The result says what was found and what could be verified** (`Result.exit_cleanup`; the watchdog prints one line,
   `host_watchdog: after the command exited — ...`):

   | value | Linux | macOS | Windows |
   |---|---|---|---|
   | `none-left`: nothing was left, verified | the keeper, a subreaper, has no child and the scan finds no descendant | never: the check cannot see a descendant that left the group | the job has no active process |
   | `verified`: something was left, it was killed, and the tree is verified empty | yes, with the count found | never | yes, with the count found |
   | `not-verified` | only without a subreaper | always: the group is checked, and killed if anything in it was left; a descendant that left it cannot be seen | never |
   | `failed`: the cleanup failed or its outcome is not known, so processes may still run (a process seen after SIGKILL, a keeper that did not report, a Job Object that cannot be queried) | as on a timeout | as on a timeout | as on a timeout; the job is closed with kill-on-close still set |

   A successful cleanup is never reported because the command exited. On macOS even "nothing was left" is reported
   as not verified, with what was checked.
5. **The outcome does not change.** The exit code and the recorded attempt are the command's: `success` or `failed`,
   as without the flag. A failed cleanup is reported beside the outcome, as ADR-0005's Windows note is, never instead
   of it.

## Process group ids (GPT review of #175)

GPT's review of the first version found that the cleanup could signal another task's processes. Once the command has
exited and been reaped, its pid, which is also its process group id, is free. If the only process left is a
descendant that called `setsid`, the group is empty and its id may be given to an unrelated process group. The first
version still sent SIGTERM to that id. The same could happen on a timeout after the command had exited, when a
supervisor died after it, and in the supervisor's fallback kills. All of these are fixed:
- **Linux (the keeper a subreaper):** no process group id is signalled. Every live descendant of the keeper is
  signalled by its own identity: a pidfd, opened before a check that the process still has the start time the
  `/proc` scan read (`_signal_process`). A pid that another process took in the meantime is left alone. This replaces
  ADR-0004's "SIGTERM to the group" on Linux, for timeouts, this cleanup and the supervisor's death alike, and a
  descendant outside the group now gets SIGTERM before SIGKILL too.
- **macOS, or Linux without a subreaper:** the group is signalled only right after a check that it still has a
  member, since a group id is not reused while it has one. A group already seen empty is never signalled. The moment
  between the check and the signal stays open: macOS has no handle on a process group.
- **The supervisor:**
  - it signals the command's group only while the keeper has not reported the command's exit;
  - it signals the keeper's own group only while the keeper is unreaped. On Linux it waits for the keeper with
    `waitid`'s `WNOWAIT` first, so a keeper that left a command in its own group (F6) still has that group killed,
    safely. Python on macOS has no `waitid`, so there the keeper is reaped first, and its group is signalled only
    right after a check that it still has a member, with the same open moment as above. macOS CI found this: the first
    fix failed F6 there.

## Bounds

The cleanup runs before the deadline, so a run that ends normally with the flag returns at most five grace periods
after its deadline: four for the keeper's SIGTERM, SIGKILL, sweep and report, and one for the keeper and the readers
to finish. That is within ADR-0005's six. Its time is not counted in the attempt's `elapsed`.

## Evidence

`tools/test_watchdog_crash.py`, in the gate and in the `watchdog-containment` CI job on Linux, macOS and Windows:

- **C9:** a background child left in the command's group is dead within 10 s. The watchdog says "verified" on Linux
  and Windows, and "not verified" on macOS.
- **C10 (POSIX):** a background child that left the group (setsid). Linux kills it, verified. macOS reports not
  verified, and the test checks that it claims nothing more.
- **C11:** a command that leaves nothing reports "nothing was left running, verified" on Linux and Windows, and not
  verified on macOS. The exit code is the command's, 0 and 1.
- **C5:** unchanged. Without the flag, a test also checks that no cleanup line is printed.

`GroupIdReuse` in the same file (POSIX), after GPT's review, written red first against `ff1ebfa`:
- **R1 (Linux):** with the leader reaped and only a setsid descendant left, neither this cleanup nor a timeout's
  signals a process group id, and the descendant is killed, verified. On `ff1ebfa` both sent SIGTERM to the reaped
  leader's id.
- **R2 (Linux):** a process whose start time differs from the scan's is not signalled.
- **R3:** a keeper silent after the command's exit leads to no group signal from the supervisor, and the detail says so.
  On `ff1ebfa` the supervisor sent SIGKILL to that id.
- **R4 (no subreaper):** a group seen empty is only probed, never signalled.

Two guard removals on Linux, each run and then restored byte for byte, fail these tests:
- reporting "nothing left" without killing fails C9 and C10;
- skipping the empty-tree check fails C11, which then reads "verified".

`tools/test_host_watchdog.py` checks that the flag reaches the executor only when given, that the line is printed, and
that the exit code stays the command's when the cleanup failed.

## Consequences

- A host can make a task leave nothing running, and learn whether that was verified. On macOS it cannot be.
- A run with the flag takes the cleanup's time after a normal exit: one call to the keeper when nothing is left,
  otherwise up to the grace periods above.
- **Still open, from ADR-0005:**
  - on macOS a descendant that left the process group survives, now also with the flag, and the moment between a
    group's member check and its signal is not covered;
  - process count, memory, CPU and file-descriptor limits (decision E, a later ADR).
- **The frozen policy sentence.** `skills/holdshort/references/host-hil-policy.md` still says that descendant
  process-tree cleanup remains a host responsibility. It stays as written (decision D, 2026-12-02): every model
  comparison sends that file verbatim, the router rerun and manifest-v4 must send the text their earlier runs sent,
  and the gate checks every manifest against it. The sentence is conservative rather than false: a host meets the
  responsibility by running the watchdog within the limits ADR-0004, ADR-0005 and this ADR state. It is corrected
  when a new comparison series starts, in a new versioned source.

## Alternatives considered

- **Kill everything after every normal exit (option C2).** Rejected: it breaks hosts that start background
  services on purpose, silently.
- **Keep C5 as the only behaviour (option C1).** Rejected: a task that must leave nothing has no supported way to do it, and
  no report.
- **Store the flag in the state.** Not done: it would change the frozen format for a setting that `--timeout`, its
  neighbour, does not store either.
