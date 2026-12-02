# ADR-0007 — Resource limits for a supervised command are opt-in, each says its scope, and none is claimed without evidence

- **Date:** 2026-12-02
- **Status:** accepted for the first pass. This is decision E of 2026-12-02, decided by the owner, GPT and the lead.
  The lead proposed opt-in limits. GPT corrected the semantics (below). GPT's answer to the owner's brainstorm prompt
  then settled the first pass: "Agree with changes: retain the proposed first pass, refuse macOS RLIMIT_AS, rename Windows memory
  accounting to committed charge, clarify CPU semantics, and defer Linux task-wide limits to cgroup v2". It takes
  effect when its pull request merges with `tools/test_watchdog_containment.py` passing on Linux, macOS and Windows CI.
- **Area:** `tools/host_execution.py`, `tools/host_keeper.py`, `tools/host_watchdog.py`

## Context

ADR-0005's "Still open" lists no process, memory, CPU or file-descriptor limits for a supervised command. The lead's
first proposal mapped one cross-platform option per resource onto POSIX `setrlimit` and Windows Job Object limits.
GPT's review found that these are not the same measurements:
- `RLIMIT_NPROC` counts every process of the user, not the command's tree;
- `RLIMIT_AS` and `RLIMIT_DATA` bound each process's address space or data segment, not the tree's memory;
- `RLIMIT_CPU` is per process and counts user and system time, while Windows has both per-process and per-job limits,
  for user time only;
- not every limit kills: `EMFILE` and `ENOMEM` are errors the command sees and the supervisor does not.

## Decision

1. **Off by default.** No limit applies unless the host asks: `host_watchdog --limit NAME=VALUE` (repeatable), or
   `host_execution.run(..., limits={...})`.
2. **Each name says its scope.** `process_*` binds each process of the tree separately, and a child inherits its own
   copy. `task_*` binds the whole tree together. The first pass offers:

   | name | platforms | mechanism | bounds |
   |---|---|---|---|
   | `process_cpu_seconds` | Linux, macOS | `RLIMIT_CPU` | CPU time (user and system) of each process; SIGXCPU at the limit, and SIGKILL one second later to a process that ignores it |
   | `process_open_files` | Linux, macOS | `RLIMIT_NOFILE` | open file descriptors of each process |
   | `process_address_space_bytes` | Linux | `RLIMIT_AS` | virtual address space of each process; Node or a JVM may reserve far more than it uses |
   | `process_user_cpu_seconds` | Windows | Job Object `PerProcessUserTimeLimit` | user-mode CPU time of each process |
   | `task_user_cpu_seconds` | Windows | Job Object `PerJobUserTimeLimit` | user-mode CPU time of the whole tree |
   | `task_processes` | Windows | Job Object `ActiveProcessLimit` | processes alive at once in the whole tree |
   | `task_commit_charge_bytes` | Windows | Job Object `JobMemoryLimit` | committed memory of the whole tree (not resident memory) |

3. **A limit this platform cannot enforce is refused before anything starts.** The watchdog exits 3 and writes no
   state, and nothing is replaced by something weaker. The same applies to a value that is not a positive integer, and
   to a POSIX value above the current hard limit (an unprivileged process cannot raise it). The cases:
   - `RLIMIT_AS` on macOS is refused: the constant exists, but the kernel does not apply it as Linux does, and setting it
     has been reported to fail with `EINVAL`;
   - there is no open-files limit on Windows;
   - there is no task-wide limit on Linux or macOS in this pass.
4. **The supervisor is never limited.**
   - **POSIX:** the keeper sets the limits in the command's own process, after fork and before exec (`preexec_fn`;
     the keeper has no thread). Each limit is read back, and a limit that does not read back as set stops the launch:
     nothing runs (`LaunchError`).
   - **Windows:** the limits go on the command's Job Object. The job's whole limit record is written in every call,
     so clearing kill-on-close after a normal exit keeps the limits, and the task's CPU time limit keeps the time
     already used (`JOB_OBJECT_LIMIT_PRESERVE_JOB_TIME`).
5. **"Exceeded" only on evidence.** `Result.limits` has one record per limit: name, value, mechanism, what it bounds,
   `exceeded` and `evidence`. `exceeded` is `True` only when the platform gives evidence of it, and otherwise `None`,
   never `False`:
   - the command was ended by SIGXCPU (`process_cpu_seconds`);
   - or the Job Object posted that limit's message through a completion port associated with the job before any
     process joined it: `JOB_OBJECT_MSG_END_OF_JOB_TIME`, `_END_OF_PROCESS_TIME`, `_ACTIVE_PROCESS_LIMIT`,
     `_JOB_MEMORY_LIMIT`.

   The evidence text says why when it is `None`: an `EMFILE` or `ENOMEM` the supervisor cannot see, a child's SIGXCPU,
   or a SIGKILL that the CPU hard limit also sends. The watchdog prints `host_watchdog: limits — ...` beside the
   outcome.
6. **The outcome does not change.** A command a limit ended is a failed attempt, under the same repair policy as any
   other failure. The wall-clock timeout is separate and still applies: whichever comes first ends the run.

## Evidence

`tools/test_watchdog_containment.py`, class `Limits`, in the gate and in the `watchdog-containment` CI job on the three
platforms:
- **L1 (POSIX):** a busy command is ended by SIGXCPU and reported exceeded; it is a failed attempt.
- **L2 (POSIX):**
  - the command gets `EMFILE` at 32 open files;
  - a child it starts has the same limit, and the keeper does not (read from `/proc` on Linux);
  - the limit is not claimed exceeded.
- **L3 (Linux):** a 1 GiB allocation fails under a 512 MiB address-space limit.
- **L4:** limits this platform cannot enforce, and malformed ones, exit 3 with no state written.
- **Windows:**
  - L5: the third process is refused under `task_processes=2`;
  - L6 and L8: a busy command is ended under each CPU limit;
  - L7: a 1 GiB allocation fails under a 256 MiB commit charge;
  - L5 to L8 are each reported exceeded on the job's message;
  - L9: kill-on-close cleared with the other limits still set, read back from the job.

A guard removal on Linux, run and then restored byte for byte, fails L1, L2 and L3: the keeper never sets the limits.

## Consequences

- A host can bound a command's CPU time and open files (POSIX) and its address space (Linux), or the whole tree's
  processes, commit charge and user CPU time (Windows), and learn which limit ended it when the platform says.
- The keeper's `preexec_fn` runs in the child between fork and exec. The keeper has no thread, which keeps that safe.
- **Not in this pass, each refused today:**
  - Linux task-wide limits through cgroup v2 (`pids.max`, `memory.max`, CPU accounting), refused where no writable,
    delegated cgroup exists. `pids.max` counts threads as well as processes, and its name will say so;
  - macOS task-wide limits, until a tested mechanism exists;
  - thread counts, aggregate disk use, file size (`RLIMIT_FSIZE`) and core dumps (`RLIMIT_CORE`). Disabling core
    dumps by default is a candidate of its own, since a dump can hold credentials.
- **No defaults.** Which limits to apply, and their values, are the owner's and each host's to choose, on workload
  measurements.

## Alternatives considered

- **One cross-platform `memory_bytes`, `cpu_seconds` and `processes`** (the lead's first proposal). Rejected:
  `RLIMIT_NPROC` is per user, `RLIMIT_AS` is per process and address space, and the Windows CPU limits count user time
  only. One name would claim one guarantee where the platforms give several.
- **A Linux process count enforced by polling the subreaper's descendants.** Rejected for this pass: a burst of forks
  between two polls overshoots any ceiling. If it is built later, its name will say it is observed, not enforced.
- **An exec wrapper in place of `preexec_fn`.** Not needed: the keeper has no thread, and a wrapper would be one more
  Python start whose locale coercion the command would inherit (ADR-0005's `LC_CTYPE` case).
