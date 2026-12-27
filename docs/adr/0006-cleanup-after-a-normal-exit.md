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
   - **POSIX:** the supervisor sends the keeper `reap <grace>`, and the keeper runs its timeout cleanup on the
     command's tree, as *Process group ids* below amends ADR-0004's: on Linux SIGTERM to every live descendant, each
     through its own pidfd, the grace period, SIGKILL, the repeated `/proc` sweep and the kernel's "no child left"
     check; on macOS SIGTERM, then SIGKILL, to the command's group, only while the keeper has not reaped the command.
   - **Windows:** the Job Object is terminated and checked empty, as on a timeout. Kill-on-close is not cleared, so
     closing the handle also ends anything still in the job.
4. **The result says what was found and what could be verified** (`Result.exit_cleanup`; the watchdog prints one line,
   `host_watchdog: after the command exited — ...`):

   | value | Linux | macOS | Windows |
   |---|---|---|---|
   | `none-left`: nothing was left, verified | the keeper, a subreaper, has no child and the scan finds no descendant | never: the check cannot see a descendant that left the group | the job has no active process |
   | `verified`: something was left, it was killed, and the tree is verified empty | yes, with the count found | never | yes, with the count found |
   | `not-verified` | only without a subreaper | always: the group is checked, and killed if anything in it was left; a descendant that left it cannot be seen | never |
   | `failed`: the cleanup failed or its outcome is not known, so processes may still run (a process seen after SIGKILL, a keeper that did not report, a command the keeper had to reap before it could signal its group, a Job Object that cannot be queried) | as on a timeout | as on a timeout | as on a timeout; the job is closed with kill-on-close still set |

   A successful cleanup is never reported because the command exited. On macOS even "nothing was left" is reported
   as not verified, with what was checked.
5. **The outcome does not change.** The exit code and the recorded attempt are the command's: `success` or `failed`,
   as without the flag. A failed cleanup is reported beside the outcome, as ADR-0005's Windows note is, never instead
   of it.

## Process group ids (GPT's reviews of #175)

GPT's review of the first version found that the cleanup could signal another task's processes. Once the command has
exited and been reaped, its pid, which is also its process group id, is free. If the only process left is a
descendant that called `setsid`, the group is empty and its id may be given to an unrelated process group. The first
version still sent SIGTERM to that id. The same could happen on a timeout after the command had exited, when a
supervisor died after it, and in the supervisor's fallback kills. GPT's second and third reviews found the same fault
in the first two fixes, each a check followed by a signal that the check does not make safe:
- a start time counts clock ticks, so a reused pid can show the same one;
- a group seen to have a member may be another group that took the id;
- a process seen running can exit and be reaped before the signal lands;
- "the keeper has not reported the exit" proves nothing, since the keeper reaps the command before it reports, and a
  pidfd the supervisor opens by pid after the report may name a process that took the pid.

**The rule now.** A pid or a process group id is signalled only while something holds it to the process it named: a
pidfd, or that process not yet reaped by its parent (an unreaped process keeps its pid, and a group id is its leader's
pid). A check never stands in for that. Where nothing holds the id, nothing is signalled, and the result says what may
still run. Each path is one of three kinds, and its result names which:
- **verified:** the tree is ended and the kernel confirms that nothing is left (Linux with a subreaper; Windows, which
  has no process group ids);
- **best effort:** every signal is safe, but what it reached cannot be confirmed whole: `not-verified`, or a `failed` or
  `outcome unknown` reason that names what may still run;
- **unavailable:** no signal can be sent safely, so none is: `failed` or `outcome unknown`, saying that nothing was
  signalled and why.

The paths:
- **Linux, the keeper a subreaper (verified).** No process group id is signalled. Every live descendant of the keeper is
  signalled through a pidfd, and its identity is shown from the keeper down, not read from the scan (`_signal_shown`).
  A process is signalled when a pidfd opened for its pid still names an unreaped process after its `/proc` entry, read
  again, named as its parent the keeper, or a descendant already shown whose pidfd also still names an unreaped process
  after that read. Each pid read in between therefore named the process its pidfd holds. Start times are not used.
  Signal 0 through the pidfd shows it. An `EPERM` alone does not: a seccomp filter answers it for a reaped process too.
  Then the kernel's record of the pidfd decides (`Pid:` in `/proc/self/fdinfo/<pidfd>`, -1 once reaped, read where
  `NSpid:` is there too, Linux 5.5). Where that cannot be read, only the keeper's own children are signalled, by
  pid, as without pidfds (next path), and a deeper process once it has become one. Any other is not, nor is anything
  below it, and a failed cleanup's detail names it (follow-up of 2026-12-27; `EPERM` counted as unreaped before). A
  process whose entry no longer fits is left for the next sweep, which reaches it as the keeper's child once its parent
  ends. The sweep repeats until the kernel says the keeper has no child, also when the supervisor dies (within 5 s
  there), and an empty scan does not end it: the scan is not atomic (GPT's third review). This replaces ADR-0004's
  "SIGTERM to the group" on Linux, for timeouts, this cleanup and the supervisor's death alike. A descendant outside the
  group now gets SIGTERM before SIGKILL too.

  This path needs `/proc` to number processes as the keeper's own pid namespace does (`_proc_is_ours`). A keeper
  started in a new pid namespace without a `/proc` of its own reads its parent namespace's. There, pid K's child X
  may be a different process from this namespace's X, so a parent link read from it proves nothing (GPT's fourth
  review). `/proc/self/status`'s `NSpid` lists this process's pid in each namespace from `/proc`'s down to its own.
  One entry, equal to `getpid()`, means the same namespace. Anything else, or no `NSpid`, counts as another's. Then
  no scan is read, the keeper does not become a subreaper, and it takes the path for macOS, or Linux when the keeper
  cannot become a subreaper (below). Its detail names the reason: another namespace's `/proc`, no `NSpid`, or a
  `/proc/self/status` that cannot be read.
- **Linux without pidfds (still verified by the kernel's answer).** Only the keeper's own children are signalled, by
  pid: a child's pid is not given away before the keeper reaps it, and the keeper reaps in one thread. A deeper
  descendant is reached once its parent's end makes it the keeper's child, which the repeated sweep sees (GPT's second
  review).
- **macOS, or Linux when the keeper cannot become a subreaper (best effort, or unavailable).** The command's group is
  signalled only while the keeper has not reaped the command. Until then the command's pid, the group id, cannot be
  given to another process, whether the command runs or is a zombie. So the keeper learns the command's exit without
  reaping it (`_ExitWatch`), and reaps it only after its cleanup: a timeout's, this one's, or the supervisor's death.
  - **Linux:** `waitid` with `WNOWAIT`.
  - **macOS**, whose Python has no `waitid`: a kqueue `EVFILT_PROC` watch with `NOTE_EXIT | NOTE_EXITSTATUS`,
    registered while the command is the keeper's unreaped child.

  The keeper holds the command from its start: it sets its own `SIGCHLD` handler before starting it, which also
  clears `SA_NOCLDWAIT`, so the kernel does not reap it at its exit, and nothing in the keeper reaps it but its own
  code. The command is a `_Child`, which records that before it exists (below).

  A member check (`killpg(id, 0)` on macOS, `/proc` on Linux) only decides whether a signal is still needed; it never
  allows one. If the keeper had to reap the command first, no group id is signalled, and the cleanup is `failed`,
  saying why. That happens when no exit watch could be set up, or when one began as the command was already exiting,
  which XNU refuses with `ESRCH`. A descendant that left the group cannot be seen, so the best this path reports is
  `not-verified`. A signal the kernel refuses (`EPERM`) is reported, not swallowed (GPT's fifth review). On Linux,
  `EPERM` means that a member the keeper may not signal is there: the cleanup is `failed`, and the detail names the
  refusal. XNU answers `EPERM` when it finds no member it may signal, which a group with only zombies left gives too,
  and its membership probe answers the same. So on macOS a refusal ends as `not-verified`, saying that no member the
  keeper can signal is left (the fresh-context review of the fifth round's fixes: this said `failed` on both).

  On Linux, `/proc` may be another pid namespace's. Then whether a member is left cannot be checked: `kill(2)` counts
  the command's own zombie as one. So the group gets SIGTERM, the grace period, then SIGKILL, while the command is
  still unreaped. The result is `not-verified`, saying that nothing was checked. If the kernel refuses either signal
  (`EPERM`), or the command is no longer held when SIGKILL is due, the result is `failed`, saying which; `ESRCH`
  reports that no process was left in the group. On either path, a hold lost after SIGTERM says that SIGTERM was sent
  and SIGKILL was not; it said "nothing was signalled" before the fresh-context review of the fifth round's fixes.
- **The supervisor** (`_signal_command_group`, its fallback when the keeper cannot clean up: abort, a keeper that does
  not report its cleanup, a keeper that ends while the command runs). It signals the command's group only through the
  command's pidfd. The keeper opens that pidfd while the command is its unreaped child, and sends it with the pid
  report over the report socket (`SCM_RIGHTS`). The supervisor never opens a pidfd by pid: by the time it reads the
  report, the command may be reaped and its pid taken.
  - **Linux 6.9 or later (best effort).** `PIDFD_SIGNAL_PROCESS_GROUP` signals the pidfd's own process group. It
    reaches the group's members, also after the command was reaped, and never a group that took the id; a descendant
    that left the group is not reached. The reason says that SIGKILL was sent, and that no check was made that every
    member died (GPT's fourth review: it had said the group "was killed").
  - **An older Linux** refuses the flag (`EINVAL`), and no group id is signalled. A check that the command still runs
    followed by `killpg` would leave a moment in which it exits, is reaped and has its id taken (GPT's third review).
    SIGKILL goes to the command alone, through its pidfd (best effort). The reason says that the other members of its
    group, and a descendant that left it, may still run. Once the command is reaped, nothing is sent (unavailable).
  - **A refusal** (`EPERM`) is reported as such (`denied`), and any other failure as one (`error`); the reason says
    what may still run. Before GPT's fifth review an `EPERM` read as "no pidfd".
  - **macOS** has no pidfd, so nothing is sent (unavailable). A keeper killed while the command runs therefore leaves
    the command running, and the task's `outcome unknown` reason says so (C8). GPT's third review accepted this trade.
  - **The keeper's own group** (`_kill_keeper_group`). The supervisor waits for the keeper without reaping it:
    `waitid` with `WNOWAIT` on Linux, the same kqueue watch on macOS. So a keeper that left a command in its own
    group (F6) can still have that group killed. macOS CI found the first fix's gap (it failed F6 there). That fix
    signalled the group after a member check, which GPT's third review showed proves nothing.

    GPT's fourth review showed that Popen's `returncode` does not prove the keeper unreaped either. With `SIGCHLD`
    set to `SIG_IGN`, the kernel reaps every child at its exit, and Popen never learns it. Another waiter can take
    one too. GPT's fifth review showed that a check at the time of the signal cannot prove it either. A keeper reaped
    while `SIGCHLD` was ignored leaves nothing behind once the disposition is restored, and on macOS nothing then tells
    the supervisor (GPT's scenario). A pidfd the supervisor opened by pid after starting the keeper could name another
    child of its own that took a reaped keeper's pid. The group is now signalled one of these ways, in this order:
    1. **Through the keeper's own pidfd** (Linux 6.9 or later, with `PIDFD_SIGNAL_PROCESS_GROUP`). The keeper opens it
       for itself and sends it before anything else: its first report, `{"keeper": pid, "fds": 1}`. The supervisor
       never opens a pidfd by pid. This reaches the keeper's group whatever has reaped the keeper since.
    2. **By the id**, only while the supervisor has held the keeper unreaped since it started (`_owns_unreaped`):
       - the keeper is a `_Child`, held only if the kernel was not reaping this process's children at their exit
         just before it started. A keeper started while `SIGCHLD` was ignored, or `SA_NOCLDWAIT` set, is never
         held, whatever the disposition is later;
       - `returncode` is unset;
       - the kernel does not reap this process's children at their exit now (`_children_auto_reaped`);
       - where the keeper sent its pidfd, that pidfd still names an unreaped process: its pid is still its own,
         whatever happened before;
       - `waitid` (`WNOWAIT`) still finds the child (`_waitid_finds`): Python's on Linux; on macOS, whose Python
         has none, libc's through ctypes, on the ABIs below. A reaped child stays unlisted, so this catches a reap
         at any time before the check. Where no `waitid` can be called, the keeper is not taken as held.

       A failed check ends the hold for good: `held` turns false, and an `ECHILD` is also recorded in the exit watch
       (`lost`).

       `_children_auto_reaped` reads the kernel's own disposition with `sigaction(2)`: `SIG_IGN`, or `SA_NOCLDWAIT`.
       `signal.getsignal` alone would miss both a `SIG_IGN` that native code set after Python started and
       `SA_NOCLDWAIT` (the fresh-context review of the fourth round's fixes; R12b). The call is declared through
       ctypes (argument types, return type and the struct), and is made only on the ABIs whose layout is verified:
       Linux on x86_64 and aarch64 (glibc and musl), and macOS on x86_64 and arm64, with 64-bit pointers. The struct
       and `SA_NOCLDWAIT` differ elsewhere (MIPS, SPARC, Alpha: GPT's fifth review). On any other ABI, or where the
       call fails, the answer is yes, so nothing is signalled by number.
    3. **Otherwise, the keeper alone** through its pidfd (Linux before 6.9), or nothing.

    `keeper_kill` says which way was taken: `pidfd-group`, `group`, `empty`, `keeper`, `denied` (the kernel refused,
    `EPERM`) or `nothing`. Each `outcome unknown` reason quotes it: before the keeper said whether the command
    started, while the command ran, and after an unexpected error. Before the fresh-context review of the fifth
    round's fixes only the first did.

    These checks catch a breach that reaped the keeper at any time before the last of them: a reaped child stays
    unlisted to `waitid`, whether a disposition since restored or another waiter reaped it. Two things are not seen:
    a reap between the last check and the signal, and, without a pidfd (macOS), a later child of the supervisor that
    took a reaped keeper's pid, which `waitid` lists in its place. The contract of `host_execution.run` (in its
    docstring) covers those. From the call until it returns, the
    caller's process holds the children it starts without a break, as `subprocess` itself requires. No code in it
    reaps a child it did not start (`os.wait()`, `waitpid(-1)`, `waitid(P_ALL)`), and none sets `SIGCHLD` to `SIG_IGN`
    or `SA_NOCLDWAIT`. GPT's fifth review accepted the sole-reaper contract only if extended to that disposition; the
    start-of-run check is what enforces it where a check can.

    macOS's Python has no `waitid`, so libc's is called through ctypes, with Darwin's `P_PID` (1) and `WEXITED |
    WNOHANG | WNOWAIT` (`0x4 | 0x1 | 0x20`, `sys/wait.h`; `id_t` is 32 bits). XNU's `waitid` answers `ECHILD` when no
    child of the caller has the pid (`bsd/kern/kern_exit.c`, `waitid_nocancel`). This text used to say that Darwin's
    `waitid` would show only the moment of the check, and so was not used. That was wrong (the fresh-context review
    of the fifth round's fixes): `ECHILD` persists after a reap, so it catches a reap mid-run as Linux's does. The
    same call is made on Linux where Python's is missing, with Linux's `WNOWAIT` (`0x01000000`), which is how the
    tests run it there.

    The keeper itself is a process of its own, and its hold on the command is not a contract. It installs its own
    `SIGCHLD` handler before it starts the command (a handler, with `SA_NOCLDWAIT` cleared), runs no other code
    that reaps, and is single-threaded. So an ignored `SIGCHLD` the supervisor inherited does not reach it, and the
    command starts with `SIGCHLD` at its default.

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
- **R3:** a keeper silent after the command's exit leads to no group signal from the supervisor, and the detail says so.
  On `ff1ebfa` the supervisor sent SIGKILL to that id.

After GPT's second review (their scenarios run against `d301f9d`'s supervisor code):
- **R5:** the keeper reaped the command and ended without reporting it. The supervisor signals no group by its id and
  says so. On `d301f9d` the fallback probed the reaped command's id.
- **R7 (Linux, in a pid namespace of the test's own):** the reaped command's id is given to a new, unrelated group
  leader before the fallback runs. That group survives, though a numeric probe of the id finds it. On `d301f9d` the
  fallback probed the id, found that group and killed it (`killpg [[2, 0], [2, 9]]`). Since GPT's third review the
  check that a namespace can be made is its own step: only that skips the test, and a failure of the case itself
  fails it.
- **R8 (Linux, pidfd_open made to fail):** a descendant that is not the keeper's child is not signalled by pid; the
  keeper's child is; a timeout's cleanup still ends a setsid descendant, verified.

After GPT's third review, written red first: run against `da8ec95`'s code (the head GPT reviewed, plus a test-name
fix), each failed as noted:
- **R2 (Linux):** the scan lists an unrelated process as a descendant's child, then as the keeper's, with a row whose
  start time matches. It is not signalled either time. On `da8ec95` it was signalled both times (the start-time check
  passed).
- **R4 (no subreaper):** the keeper had to reap the command. Neither a timeout's cleanup nor this one probes or signals
  its group id, though a probe would answer as another group's would, and both say nothing was signalled. On `da8ec95`
  the member check found that group and signalled it ("still has live members after SIGKILL").
- **R4b (no subreaper):** the command exited and the keeper learned it without reaping it; the cleanup kills the member
  left in its group by the group id, which is still the command's. It errored on `da8ec95`, which has no exit watch.
- **R6 (Linux):** the fallback never signals a group id. On this kernel (6.9 or later) it kills the command's group
  through the pidfd, also a member left after the command was reaped. With the process-group flag refused as an older
  kernel refuses it, it kills the command alone, its group's member is left running, and the reason names it. On
  `da8ec95` that path called `killpg` (`[[pid, 9]]`).
- **R9 (POSIX, end to end through `host_execution.run`):** the command kills its keeper. The kill goes through the
  command's pidfd, which the keeper sent: the group on 6.9 or later, the command alone before. On macOS nothing is
  sent, and the command and its grandchild still run. On `da8ec95` the supervisor opened a pidfd by pid. Its check of
  the supervisor's own `pidfd_open` changed in later rounds (below); it now fails any call but for the supervisor
  itself.
- **R10 (Linux):** the supervisor dies, and the first scan misses a child the kernel still reports. The sweep goes on
  until the kernel says the keeper has no child, and the child dies. On `da8ec95` it stopped after one empty scan and
  the child lived.
- **R11 (POSIX):** the exit watch reads an exit status (7) and a signal (−9) without reaping: the processes' own waits
  still return them. A watch begun after the exit says so, and also reaps nothing. It errored on `da8ec95`, which has
  no exit watch.
- **C8 and F11 on macOS:** the supervisor sends nothing to the command's group and says so, and the command and its
  grandchild are checked to be still running when the watchdog returns.
- **C8 and F11 on Linux** follow what the kernel's pidfd kill reaches (`pidfd_kill_reach`, probed on a group leader):
  - from 6.9, the command and its grandchild die;
  - on an older kernel, the command dies, and the grandchild in its group is checked to be still running and named
    in the reason.

  CI's older-toolchain job runs on Ubuntu 22.04, a kernel before 6.9, and failed F11 at `152f933`, whose F11 expected
  the group killed on every Linux. Under a simulated older kernel, `970e9b4`'s F11 and C8 fail the same way, and the
  current ones pass.

After GPT's fourth review, run against `dc4eeeb`'s code (the head GPT reviewed):
- **R12 (POSIX; Linux on this kernel and a simulated older one):** something other than the keeper's Popen reaps the
  keeper, and no `killpg` reaches the keeper's group id. The tests record `killpg` and send nothing, as when another
  group has taken the id. There are two subtests:
  - the supervisor ignores `SIGCHLD`, and the command kills its keeper, end to end through `host_execution.run`
    (GPT's repro);
  - on Linux only, the keeper is reaped by a `waitpid` behind its Popen's back, then the supervisor's abort runs.
    `_owns_unreaped` answers no, the watch records the loss, and the kill reports `empty` or `nothing`.

  On `dc4eeeb` all four subtests signalled the reaped keeper's id (`killpg [[pid, 9]]`).
- **R12b (POSIX; Linux on both kernel paths):** the keeper still runs, and the kernel is set to reap this process's
  children at their exit. There are three ways:
  - `SIG_IGN` set from Python;
  - `SIG_IGN` set natively, which `signal.getsignal` does not show;
  - on Linux, `SA_NOCLDWAIT`. The test checks the flag is in force by seeing a child reaped at its exit.

  The keeper is not taken as held, and no `killpg` reaches its group id. Without a pidfd the kill reports `nothing`;
  through the keeper's pidfd, the keeper's group from 6.9 and the keeper alone before. It was added after the
  fresh-context review of `767abc6`: with `signal.getsignal` as the only check, as at `767abc6`, the native subtests
  fail. Removing the `SIG_IGN` check at `767abc6` had failed no test.
- **R13 (Linux, in pid namespaces of the test's own):**
  - `_proc_is_ours` is true on the host and in a namespace with its own `/proc`, and false in one that sees its
    parent's.
  - In GPT's scenario, a host helper K has a child X. Inside a namespace that sees the host's `/proc`, the keeper's
    stand-in is given pid K, and an unrelated process is given pid X. The stand-in's descendant sweep leaves X
    alive. On `dc4eeeb` it became a subreaper and killed X.
  - A timeout's cleanup there ends the command's group and reports `not-verified`, saying nothing could be checked.
    On `dc4eeeb` it was `failed` ("the keeper still has children after SIGKILL; the scan sees 0 live"), and the
    command and its grandchild were left running.

  Both namespace capabilities are probed first, and only their absence skips: a pid namespace, and choosing the next
  pid in one.

  R7 and R13 run in CI on two jobs:
  - gate-older-toolchain (Ubuntu 22.04, a kernel before 6.9);
  - the Linux watchdog-containment job (Ubuntu 24.04).

  Ubuntu 24.04 restricts unprivileged user namespaces through AppArmor. The job lifts that on its runner
  (`kernel.apparmor_restrict_unprivileged_userns=0`). It also sets `HOLDSHORT_REQUIRE_PIDNS=1`, which turns their
  skips into failures. The regression-gate job on 24.04 still skips them. The fresh-context review found the skip in
  the logs.
- **R7:** the second skip is gone. The test probes, first, that the next pid can be chosen in its namespace. After
  that, a case that does not give the old id again fails.
- **R4b:** the command exits only once the test releases it, after the watch is registered. Before, the test relied
  on timing, and macOS CI failed it twice: XNU refused the registration of a command already exiting, and the status
  was unknown. GPT asked for the explicit order, not a looser assertion.
- **R9:** the supervisor then opened a pidfd for its own child, the keeper, and the test let that call through.
  After GPT's fifth review it opens none (below).
- **C8, F11 and R9** expect "SIGKILL was sent to the command's process group" and "that every member died was not
  checked".
- **The capability probes** (`pidfd_kill_reach`; `group_flag` in `GroupIdReuse`) take only `EINVAL` for an older
  kernel. Any other error is raised. On `dc4eeeb`, a simulated `EPERM` made `pidfd_kill_reach` answer "command", and
  a test would have checked the wrong thing.

After GPT's fifth review, run against `01384eb`'s code (the head GPT reviewed):
- **R9:** the supervisor opens no pidfd by pid, except for itself (`_pidfds`' probe); every other call is made to
  fail. On Linux the keeper's group is killed through the pidfd the keeper sent for itself. On `01384eb` it opened the
  keeper's by pid.
- **R12b:** each way of making the kernel reap at exit is checked to work: a child is reaped at its exit, and on
  macOS too for `SA_NOCLDWAIT`. Then:
  - a child that still runs, checked while that lasts, is not taken as held after the reset; one started after the
    reset is (GPT: the old check could pass with nothing held);
  - with the machine made to read `mips`, the kernel is taken to reap at exit.

  On `01384eb` the child checked during the auto-reap was taken as held again, for every way.
- **R14 (POSIX):** GPT's required regression. The keeper starts while the kernel reaps children at exit, by each way
  of R12b; it exits and is reaped; the disposition is restored; then the supervisor kills its group. No `killpg`
  reaches the keeper's id, and the kill reports `nothing`. It runs with this process's `waitid`, and, on Linux, also
  without it, as on macOS. On `01384eb` the run without `waitid` signalled the reaped keeper's id
  (`killpg [[pid, 9]]`): GPT's macOS scenario.
- **R15 (Linux, in a pid namespace of the test's own, probed as R7):** GPT's second required regression.
  1. The keeper starts with `SIGCHLD` ignored and sends its own pidfd.
  2. The kernel reaps it at its exit.
  3. Another child of the supervisor is given its pid.
  4. Then the supervisor kills the keeper's group.

  That child is never signalled, on this kernel and with the process-group flag refused as before 6.9. On `01384eb`
  it was killed both ways: through the pidfd `_child_pidfd` opened by pid, and before 6.9 by the id
  (`killpg [[3, 9]]`).
- **R16 (POSIX):** every group signal says what it did:
  - an injected `EPERM` is `denied` and an `ESRCH` is `empty`;
  - a plain `Popen`, not held from its start, is `not-held` and nothing is sent;
  - without a subreaper, the keeper's cleanup is `failed` on `EPERM`, with and without a membership check; it
    reports `ESRCH` where no member can be checked; and it is `failed` when the hold is lost between SIGTERM and
    SIGKILL;
  - the keeper's group and, on Linux, both pidfd signals report `EPERM` as `denied`.

  It errored on `01384eb`, which had none of these outcomes.
- **R7 and R13** no longer skip in a decorator when `unshare` is missing. That goes through the same check as a
  missing namespace, which `HOLDSHORT_REQUIRE_PIDNS=1` turns into a failure.
- **F10 and F11** follow the new protocol: F11's stand-in keeper says how many descriptors its line carries, and
  F10's injected read error comes after the keeper's first line and the command's pid, as before.

After a fresh-context review of the fifth round's fixes, run against `3f2101d`'s code:
- **R14** adds the keeper held from its start, reaped by the kernel mid-run (each way of R12b), the disposition then
  restored. With Python's `waitid` and without it (libc's, as on macOS), it is not taken as held, no `killpg`
  reaches its id and the kill reports `nothing`; a child still running beside it is taken as held, so the check is
  not vacuous. On `3f2101d` the run without Python's `waitid` signalled the reaped keeper's id for every way
  (`killpg [[pid, 9]]`).
- **R12** checks a keeper reaped by another waiter on macOS too; `3f2101d` skipped that subtest there. **R12b** checks
  that libc's `waitid` is loaded on a verified ABI and not with the machine made to read `mips`.
- **R9 and F10:** the `outcome unknown` reason names what was done to the keeper's group, when the keeper ended while
  the command ran and after an unexpected error. Both failed on `3f2101d`.
- **R16:** on macOS a refusal is followed by a refused probe, as on XNU, and ends `not-verified`, saying that no
  member the keeper can signal is left; on Linux it stays `failed`. A hold lost after SIGTERM, with and without a
  membership check, says "SIGTERM was sent ..., then SIGKILL was not sent", not "nothing was signalled". On `3f2101d`
  the macOS case passed only because the fake let the probe through while refusing the signal, which XNU does not
  do, and the lost-hold detail said "nothing was signalled".

The kernel behaviour these rest on was read in the sources:
- **Linux v6.9:** `kernel/signal.c`, `pidfd_send_signal`: with `PIDFD_SIGNAL_PROCESS_GROUP`, `kill_pgrp_info` on the
  pidfd's own `struct pid`, and `-ESRCH` when no task is attached. `include/uapi/linux/pidfd.h` gives the flag's value
  (`1UL << 2`), and the man page `pidfd_send_signal(2)` dates the flag to Linux 6.9. R6 and R7 check this on the
  kernel the tests run on.
- **XNU** (`apple-oss-distributions/xnu`, main):
  - `bsd/kern/kern_exit.c`: an exiting process is made unfindable to `proc_find`, the references `proc_find` gave out
    are drained, and only then is `NOTE_EXIT` posted. A zombie leaves its process group only when it is reaped
    (`reap_child_locked`).
  - `bsd/kern/kern_event.c`, `filt_procattach`: a watch on a process `proc_find` cannot find fails with `ESRCH`, and
    `NOTE_EXITSTATUS` is allowed only to the parent. So a watch that is registered sees the exit, and one that is not
    means the command was already exiting: the keeper then reaps it and signals no group.
  - `bsd/kern/kern_sig.c`, `killpg1`: zombies are skipped, and a group with no member it may signal gives `EPERM`
    (`ESRCH` outside POSIX mode). `_group_has_members` therefore counts `EPERM` as no member; it only decides whether a
    signal is still needed.

Two guard removals on Linux, each run and then restored byte for byte, fail these tests:
- reporting "nothing left" without killing fails C9 and C10;
- skipping the empty-tree check fails C11, which then reads "verified".

`tools/test_host_watchdog.py` checks that the flag reaches the executor only when given, that the line is printed, and
that the exit code stays the command's when the cleanup failed.

After the contract-probe pilot of 2026-12-03, written red first against `2028db8` (T1 to T4 in
`tools/test_watchdog_crash.py`, Linux on x86_64 and aarch64). In these cases a process's main thread has ended while
another of its threads runs, as after `pthread_exit` in `main`. `/proc/<pid>/stat` then shows `Z`, and every scan
skipped the process as a zombie. On `2028db8` such a process survived each of these, in the command's group and after
`setsid`:
- a timeout;
- `--cleanup-on-exit`;
- a killed watchdog.

On this kernel (6.18), `waitid` showed no exit for it, it could not be reaped, and a SIGKILL through its pidfd ended
it. So its pid stays its own while it runs, and signalling it is as safe as signalling any unreaped process.
`_proc_stat` now gives a process shown as `Z` the state of a thread of it that has not ended, read from
`/proc/<pid>/task`. Every check that skips a zombie then counts it as live. A real zombie, with no such thread, is
still `Z` (T4). The tests' own `alive()` reads the threads the same way, so a gone check cannot pass on such a
process.

After the break-test skill's seven-head benchmark of 2026-12-03, written red first against `b3d108e` (B1 and B2 in
`tools/test_watchdog_crash.py`, Linux), where all eight subtests failed. The benchmark's probes found both defects on
old heads of #175, and the code was unchanged on `b3d108e`:
- **B1.** `_pidfds()` tried only `pidfd_open`. Under a sandbox that allows `pidfd_open` and refuses
  `pidfd_send_signal` (a real seccomp filter, ENOSYS or EPERM, and the same refusal injected), the keeper took pidfds
  as usable. Every signal of a timeout and of `--cleanup-on-exit` then failed, the command and a `setsid` descendant
  ran on, and the cleanup was `failed`. `_pidfds()` now also sends signal 0 through this process's own pidfd. A refusal
  there makes the keeper signal its own children by pid, as without pidfds (R8), and both cleanups end `verified`. The
  probe detects a refusal of the whole call. A selective policy may pass it while refusing other signals, targets or
  flags: it shows that the tested call is available, not a general authority to signal. A signal refused later is not
  retried by pid, and the result still comes from the cleanup's checks of what is left, so a descendant that ended by
  itself is then reported as killed.
- **B3.** The break test of this change at `273bba3` found that the new probe made a `pidfd_send_signal` call on every
  sweep. A policy that traps that call (SIGSYS) instead of failing it then ended the keeper where nothing was left to
  signal; `b3d108e` verified there. `_signal_descendants` now makes no pidfd call when its scan finds no live
  descendant, so such a sweep is verified again. That is the whole guarantee. Under a trapping policy, a sweep whose
  scan finds a live descendant can still end the keeper: at the probe, if the descendant ends before it, or if the
  policy traps only signal 0; or at the signal itself, as before this change. Written red first against `273bba3` (the
  case ended by SIGSYS, -31). B1's case now runs in a pid namespace of its own, so no id of its processes reaches the
  tests' tearDown, which SIGKILLs the ids it collected and could reach a process that took a freed id (this break
  test's H3; older cases keep that pattern).
- **B2.** Once the command was reaped, its pid stayed excluded from `_reap_children`. In a pid namespace of the test's
  own, a child of the keeper that took that pid was never reaped: the keeper's own child that ended, or a descendant's
  child that the keeper adopted and the cleanup then ended. The kernel kept answering that a child was left, and the
  cleanup reported `failed` for a tree that was gone. The pid is now left alone only while the command's Popen has not
  collected its status (`_left_to_popen`), so both cleanups end `verified` (`none-left` when nothing ran).

## Consequences

- A host can make a task leave nothing running, and learn whether that was verified. On macOS it cannot be.
- A run with the flag takes the cleanup's time after a normal exit: one call to the keeper when nothing is left,
  otherwise up to the grace periods above.
- No path signals an id that nothing holds, so the cleanup claims less where nothing can hold one:
  - a keeper killed while the command runs leaves the command running on macOS (no pidfd). On Linux before 6.9 it
    leaves the other members of the command's group running: the command alone is killed. Each says so in its
    `outcome unknown` reason;
  - on macOS, or Linux without a subreaper, a command the keeper had to reap before its cleanup has nothing signalled,
    and the cleanup is `failed`. That is a command whose exit watch could not be set up, or began as it was exiting.
  - a keeper started in a pid namespace whose `/proc` is another namespace's cannot verify its cleanup. It signals
    the command's group by its held id, and reports `not-verified`.
  - a supervisor whose children the kernel reaps at their exit (`SIGCHLD` ignored, or `SA_NOCLDWAIT`), when the
    keeper starts or at any check after, signals the keeper's group only through the keeper's own pidfd: Linux 6.9
    or later. Elsewhere it signals the keeper alone, or nothing, and the `outcome unknown` reason says which. The
    same holds on an ABI whose `struct sigaction` layout is not verified (other than Linux x86_64 or aarch64, and
    macOS x86_64 or arm64).
  - a breach of `run`'s contract that reaps the keeper between the last check and the signal is not seen, nor, on
    macOS (no pidfd), a later child of the caller's process that then took the reaped keeper's pid.
- **Still open, from ADR-0005:**
  - on macOS a descendant that left the process group survives, now also with the flag;
  - a killed keeper's command on macOS, and the rest of its group on Linux before 6.9 (the first case above);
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
