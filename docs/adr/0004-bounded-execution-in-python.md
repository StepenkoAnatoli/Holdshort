# ADR-0004 — Command execution is bounded and contained in Python; the reliability-first direction is the owner's to adopt

- **Date:** 2026-12-01
- **Status:** accepted for the executor (owner, 2026-12-01: "Do as you suggested earlier", the recommendation to adopt
  decision 1 to 3 and to decline the mission change for now). Decision 4 stands: Holdshort is not repositioned. The
  supervisor-interrupted gap is closed by [ADR-0005](0005-supervisor-death-and-one-supervisor-per-task.md)
- **Area:** `tools/host_execution.py`, `tools/host_watchdog.py`, the generic and Cursor hosts that supervise commands
  through the watchdog

## Context

On 2026-12-01 the owner shared a proposal, "Holdshort: Reliability-First Architecture and M1 Plan". It asks Holdshort
to become a reliability and control system for AI coding agents. Python would stay the control plane, and a new Rust
executable, `holdshort-runner`, would own process creation, process-tree containment, hard deadlines, bounded output
and cleanup verification. M1, its first milestone, is that runner, and the proposal asks for a documentation-only
decision first.

The review of the proposal tested its premise before deciding anything. Pull request #159 added the proposal's kind of
adversarial tests (`tools/test_watchdog_containment.py`) and ran them on Linux, macOS and Windows CI against main's
watchdog. They failed on every platform:

| defect on main (`9f69e21`) | Linux | macOS | Windows |
|---|---|---|---|
| a timeout killed only the direct child; grandchildren kept running, recorded as "session killed" | yes | yes | the watchdog did not return within 26 s of a 6 s deadline |
| captured output was unbounded (256 MiB of output) | 786 MiB peak | 918 MiB | 530 MiB |
| a command that could not be launched crashed with exit 1, the code for "one repair granted" | yes | yes | (not tested) |
| a descendant that calls `setsid` escapes a process-group kill | yes | yes | (no `setsid`) |

The same pull request fixed them in Python, in `tools/host_execution.py`, and the same tests passed on all three
platforms on the final head (`b6a68c1`): Linux 10 of 10, macOS 9 of 9 and Windows 7 of 7 applicable cases (the others
skipped by platform: W4f is Linux only, W4w Windows only, and W3, W4 and W9 POSIX only).

## Decision

1. **Execution stays in Python.** `tools/host_execution.py` runs one already-authorized command. No Rust runner is
   added: every M1 acceptance case below that a platform allows is met in Python on that platform's CI. The proposal's
   own rule for budget authority, "do not port to Rust for architectural symmetry; only on evidence", applies to the
   executor too. A Rust (or other compiled) runner is reconsidered only when a test shows a contract case Python cannot
   meet.
2. **The proposal's execution principles are adopted.**
   - The authority boundary holds. `host_watchdog.py` decides whether a command runs and under which limits, and owns
     the repair allowance, no-progress detection, counters, escalation and task state. `host_execution.py` only runs
     and contains the command.
   - Fail closed:
     - a command that cannot be launched or contained is not run (exit 3, no attempt recorded);
     - there is no fallback to an uncontained run;
     - a cleanup that is not verified is never reported as verified.
   - The command's outcome and the cleanup are separate facts. The timeout reason states the cleanup:
     `process tree killed, cleanup verified`, `process group killed, cleanup not verified (...)`, or
     `cleanup FAILED (...)`.
   - Captured output is bounded while the command runs: the last 1 MiB of each stream is kept.
3. **The execution contract, version 1**, is what `host_execution.run` does, as its docstring and the README table
   ("Try the local supervisor") state:
   - **Request:** an argument list (never a shell string) and a timeout. An equal elapsed time expires.
   - **Result:** the exit status; the decoded tail of each stream (the encoding subprocess's text mode uses, or UTF-8
     where that is ASCII, as under the C locale with Python's UTF-8 mode off; errors replaced, universal newlines);
     elapsed time; whether it timed out; and on timeout the cleanup state and its
     detail.
   - **Containment and cleanup by platform:**
     - Linux: a new session for the command, and a keeper process (ADR-0005) between the supervisor and the command
       as the child subreaper, so a descendant that left the group is still found. The keeper runs the cleanup, and it
       is verified only when the kernel reports the keeper has no child left (`waitid` with `WNOWAIT`): as a
       subreaper, no child means no descendant. An empty `/proc` scan is not taken for proof. (Before ADR-0005 the
       supervisor was the subreaper, and a supervisor with a child of its own reported "not verified".)
     - Windows: a Job Object, assigned while the command is suspended. Breakaway is refused. Cleanup is verified. A
       command that cannot be assigned or resumed is terminated unrun within a bounded wait.
     - macOS: the process group only. Cleanup is not verified.
   - **No wait without a limit.** A run returns at most five grace periods past its deadline on POSIX (six since
     ADR-0005: one for a keeper that reports late, four for its cleanup and report, one for the end of the run) and four on
     Windows, whatever a descendant holds open.
4. **Repositioning Holdshort is not decided here.** Today Holdshort is "a routing policy: advisory and stateless"
   (README). Becoming "a reliability and control system for AI coding agents" changes what the project is, and that
   is the owner's decision. This ADR records the executor only. The executor serves the generic and Cursor hosts. The
   Claude Code host, which runs the calibration and model-comparison work, dispatches through the Workflow tool and
   does not use it.

## The proposal's M1 acceptance list, against the evidence

| acceptance case | evidence | result |
|---|---|---|
| normal command | `test_host_watchdog.py` H2 | pass on all three platforms |
| nonzero exit | H3, H4 | pass on all three |
| hanging command | H1; W1 | pass on all three |
| child spawns child | W1 | pass on all three |
| a grandchild ignores graceful termination | W3 | pass on Linux and macOS; Windows has no graceful signal (the job is terminated) |
| massive stdout | W6 (256 MiB, peak below 128 MiB) | pass on all three |
| massive stderr | W6e (256 MiB on stderr, a failed attempt; peak below 128 MiB, the tail kept) | pass (added after #161) |
| invalid command: not executable | W9 (`PermissionError`, exit 3, no attempt recorded; it exited 1 before #159) | pass on Linux and macOS; Windows not tested |
| invalid command: missing executable | `FileNotFoundError` exit 3, a handler that predates #159 (`host_watchdog.py` at `9f69e21`) and is kept; `test_a_missing_executable_fails_closed_with_exit_3` | pass (added after #161) |
| invalid JSON | not applicable: the watchdog takes command-line arguments, not a JSON request | — |
| invalid timeout or limit | the watchdog's configuration checks (exit 3, nothing launched): `test_host_watchdog.py` tests the cash and call limits and `--timeout` of 0, a negative, NaN, an infinity, a non-number and an empty value. A usage error (a non-number, an unknown option, a missing `--timeout`) exited 2, argparse's code and this tool's "terminal stop"; it is exit 3 since the test-gap PR | pass |
| the supervisor is interrupted | was not met: a watchdog killed with SIGKILL (or SIGTERM, which has no handler) left the tree running. [ADR-0005](0005-supervisor-death-and-one-supervisor-per-task.md): `test_watchdog_crash.py` C1 to C4 | closed by ADR-0005 |
| concurrent executions | W8 | pass on all three |
| secret-shaped output | W7 (the tail is redacted in the state and the package) | pass on all three |
| a descendant leaves the containment (not in the proposal's list) | W4 (`setsid`): Linux killed and verified, macOS reported not verified (and the process does survive there); W4f (Linux): an escaped descendant that keeps forking during cleanup leaves nothing when verified; W4w (Windows breakaway): refused and killed | pass |
| a failure inside the runner (not in the proposal's list) | `test_host_execution_failures.py`, failures injected: F1 a live descendant the `/proc` scan misses is never "verified"; F5 a supervisor with another child reports "not verified" and leaves that child's status alone; F2-F4 a Windows setup failure terminates the command unrun within a bounded wait | pass (F1, F2 and F5 failed on the first version, GPT review of #159). Since ADR-0005 the keeper runs the check, so F5 expects a verified cleanup |

## Consequences

- The repository gains no new toolchain, build step or binary to ship. The executor is about 400 lines of standard
  library Python, docstrings included, and the stdlib gate covers it. The Python 3.10 CI job runs it on the oldest supported Python.
- The guarantees differ by platform, and the result says which one held. macOS's is the weakest: a descendant that
  left the process group cannot be seen there.
- **Open, in the proposal's later milestones (M3, recovery and crash consistency):**
  - the supervisor-interrupted gap (closed since by ADR-0005);
  - a command that exits normally can still leave descendants running (not killed, as before);
  - process count, memory, CPU and file descriptors are not bounded.
- **Frozen policy text.** `skills/holdshort/references/host-hil-policy.md` still assigns descendant cleanup to the
  host. It is a frozen policy source of the model-comparison manifests, and the gate refuses edits to it. The README
  states the new guarantees, and the skill text under-claims until the next policy revision.

## Alternatives considered

- **The proposal's Rust runner (M1 as written).** Rejected for now. Python meets every case CI can test, and Rust
  would add a toolchain, CI changes, a binary per platform and a second language for every review, for no guarantee
  Python could not give.
- **Process groups alone, on every platform.** Rejected. Pull request #159 shows a `setsid` descendant surviving them.
  On Linux the subreaper finds it; without the subreaper the same case survives and is reported "not verified".
- **An empty `/proc` scan as proof of cleanup** (the first version of #159). Rejected after GPT's review: the scan is
  not atomic, and F1 showed it reporting "verified" while a descendant it missed was alive.
- **cgroup v2 on Linux.** Not needed for the tested cases. The subreaper verifies cleanup without needing a delegated
  cgroup, which containers and CI runners often do not grant.
