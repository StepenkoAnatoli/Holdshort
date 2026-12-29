#!/usr/bin/env python3
"""host_watchdog when the supervisor itself dies, or two supervisors meet on one task (ADR-0005).

Each case drives the watchdog CLI as a host does and checks what is left running and what the next invocation does.
C1 to C5 were written red first against 5e38295 (main at b571add with #162's usage-error fix), where a killed watchdog
left its whole command tree running and wrote nothing, so the next invocation launched the task again:

  C1. the watchdog is killed hard (SIGKILL; TerminateProcess on Windows) mid-run: the command and its grandchild are
      dead within 10 s
  C2. Linux: the same when the grandchild has left the process group (setsid)
  C3. after such a crash, the next invocation for the task does not launch: exit 2, a terminal "supervisor interrupted"
      reason and a blocked package, because the interrupted attempt's outcome is unknown
  C4. while one supervisor runs a task, a second invocation on its state refuses with exit 3, launches nothing, and
      leaves the first to finish and record its attempt
  C5. a command that exits normally still leaves a detached background child running, as before (no new killing)

Added after the review of the first ADR-0005 version, each failing on that version:

  C6. the keeper between the supervisor and the command is invisible: the command's exit status, its death by a
      signal (SIGKILL too, which that version reported as 137), and its stdout and stderr come back as the command
      produced them; and on POSIX the command still leads its own process group, so a command that ignores SIGINT or
      SIGHUP and sends it to its own group goes on and exits 0 (that version's keeper, in the command's group, died of
      it or killed the tree)
  C7. the watchdog is killed after the command exited while a descendant still holds the output pipes (the run is not
      over until they close): the descendant is dead within 10 s (that version's keeper had already exited)

Added after the second review:

  C1b. POSIX: the same as C1 when the watchdog gets SIGTERM (a host's own timeout, a cancelled job) or SIGINT (Ctrl-C),
       and the task then stops as interrupted
  C6 also checks the environment: with PYTHONCOERCECLOCALE=0 under the C locale, the command sees LC_CTYPE as it would
     if started directly (the keeper's own start set it to C.UTF-8)
  C8. POSIX: the keeper is killed while the command runs: the watchdog stops the task as "outcome unknown" (exit 2). On
      Linux 6.9 or later the command and its grandchild are dead within 10 s, and the reason says SIGKILL was sent to
      the group, not checked to have killed every member; on an older kernel the command is, and its grandchild, in
      its group, still runs and the reason says so; where the kill is refused, the reason says that (each asked of
      the kernel by PIDFD_EVIDENCE in a process started as the watchdog is; see R6, R9 and R12); on macOS nothing is
      signalled, see below

Added with --cleanup-on-exit (ADR-0006, decision C of 2026-12-02; C5 above is the default and does not change):

  C9.  a command that exits normally leaving a background child in its group: with the flag the child is dead within
       10 s and the watchdog says so, verified on Linux and Windows; on macOS the group is killed and the cleanup is
       reported not verified
  C10. POSIX: the background child left the group (setsid) first. Linux finds it through the subreaper and kills it,
       verified; macOS cannot see it, and must say "not verified", never "verified" or "nothing was left"
  C11. a command that leaves nothing: "nothing was left running, verified" on Linux and Windows, "not verified" on
       macOS; and the exit code is the command's outcome either way

Added after GPT's review of #175 (a process group id may be reused once its leader is reaped and its group is empty;
written red first against ff1ebfa, where R1 and R3 failed):

  R1. Linux: once the command is reaped and only a setsid descendant is left, the keeper's cleanup (after a normal exit
      and on a timeout) signals no process group id; the descendant is killed by its own identity, verified
  R2. Linux: a process the scan lists in the keeper's tree is signalled only when it is shown to be there (rewritten
      after GPT's third review, below)
  R3. POSIX: when the keeper does not report its cleanup after the command's exit was reported, the supervisor
      signals no process group (the id may be another group's), and says so
  R4. POSIX, no subreaper (macOS; Linux forced): no group id is signalled after the command is reaped (rewritten
      after GPT's third review, below)

Added after GPT's second review of #175 (the keeper reaps the command before it reports the exit, so a keeper that dies
in between leaves the supervisor no proof that the group id is still the command's). Their scenarios run against
d301f9d's supervisor code: its fallback probed the reaped command's group id (R5), and in a pid namespace killed the
unrelated group that had taken that id (R7: killpg [[2, 0], [2, 9]], the other group dead):

  R5. POSIX: the keeper reaped the command and ended without reporting it: the supervisor's fallback signals no process
      group by its id, and says nothing was signalled (on Linux 6.9 or later, the command's group had no member left;
      on an older kernel, the command had exited; on macOS, nothing can be shown to be the command's); the setsid
      descendant, which is in no group of the command's, is not touched
  R6. Linux: the fallback kills through the command's pidfd and never signals a group id: on 6.9 or later the command's
      group, also a member left after the command was reaped; on an older kernel (simulated: the process-group flag
      refused with EINVAL) the command alone, its group's member left running and named in the reason
  R7. Linux, in a pid namespace of the test's own: the reaped command's id is taken by a new, unrelated group leader
      before the fallback runs; the fallback leaves that group alive, though a numeric probe of the id finds it.
      Skipped only where a pid namespace cannot be made, or the next pid cannot be chosen in one (both probed first,
      after GPT's fourth review); once both are shown, a case that does not give the old id again fails
  R8. Linux without pidfds (pidfd_open made to fail): only the keeper's own children are signalled by pid, a deeper
      descendant is not; a timeout's cleanup still ends a setsid descendant, through the repeated sweep, verified
  C8 on macOS: a killed keeper's command is not signalled (no pidfd there shows the group id is still the command's):
     the command and its grandchild still run when the watchdog returns, the task still stops as "outcome unknown",
     and the reason says nothing was signalled

Added after GPT's third review of #175 (a start time counts clock ticks, so a reused pid can show the same one; the
supervisor opened its pidfd by pid; before Linux 6.9 a check then a signal to the group id left a moment for reuse; a
group seen to have a member may be another group that took the id; one empty scan ended the death sweep). Run against
da8ec95's code, R2, R4, R6 (older kernel), R9 and R10 failed as noted, and R4b and R11 errored (the exit watch is new):

  R2. Linux: the scan lists an unrelated process (with its own row, a start time included where a row had one) as a
      descendant's child, then as the keeper's: it is not signalled either time; identity comes from the parent its
      /proc entry names while pidfds show both unreaped. On da8ec95 it was signalled both times
  R4. POSIX, no subreaper: the keeper had to reap the command; neither cleanup probes or signals its group id, though a
      probe would answer as another group's would, and both say nothing was signalled. On da8ec95 the member check
      "found" the group and signalled it
  R4b. POSIX, no subreaper: the command exited and the keeper learned it without reaping it (_ExitWatch, kqueue on
      macOS); the cleanup kills the member left in its group, by the group id, which is still the command's. The
      command exits only once the test releases it, after the watch is registered (GPT's fourth review: macOS CI had
      registered it as the command exited, and XNU refused it)
  R9. POSIX, end to end: the command kills its keeper; the supervisor never opens a pidfd by pid for another process
      than itself or its own child, the keeper (any other is made to fail), and kills through the keeper's: the group
      on 6.9 or later, the command alone before; on macOS nothing, and both still run. On da8ec95 it opened one by pid
  R10. Linux: the supervisor's death, with the first scan missing a child the kernel still reports: the sweep goes on
      until the kernel says the keeper has no child, and the child dies. On da8ec95 it stopped at the empty scan
  R11. POSIX: the exit watch reads an exit status (7) and a signal (-9) without reaping (the children's own waits
      still return them); a watch begun after the exit says so, and still reaps nothing

Added after GPT's fourth review of #175 (Popen's returncode does not show that the keeper is unreaped; a /proc of
another pid namespace makes its parent links prove nothing). Run against dc4eeeb's code, R12 failed in all four
subtests (killpg [[keeper, 9]]), and R13's scenarios killed the unrelated process and left the timeout's command tree
running (R13 itself stops there at the missing _proc_is_ours):

  R12b. POSIX: while the keeper still runs, the kernel is set to reap this process's children at exit (SIGCHLD set to
      SIG_IGN from Python, or natively, which signal.getsignal does not show; on Linux also SA_NOCLDWAIT, checked to
      be in force): the keeper is not taken as held, and no killpg reaches its group id (the fresh-context review)
  R12. POSIX: something other than its Popen reaps the keeper, and the supervisor sends nothing to the keeper's group
      id (killpg recorded, never sent): with SIGCHLD ignored, end to end (GPT's repro); and on Linux, a waitpid behind
      Popen's back before the supervisor's abort (_owns_unreaped then answers no, and the watch records the loss).
      On Linux both on this kernel and with the process-group flag refused as before 6.9
  R13. Linux, in pid namespaces of the test's own: /proc is taken for this process's own on the host and in a namespace
      that mounts its own, and not in one that sees its parent's. There, with a host process K whose child is X, the
      keeper's stand-in given pid K and an unrelated process pid X, the descendant sweep leaves X alive; and a
      timeout's cleanup ends the command's group, not verified, saying that nothing could be checked. Skipped only
      where a pid namespace cannot be made, or the next pid cannot be chosen in one (both probed first); with
      HOLDSHORT_REQUIRE_PIDNS=1 (CI's Linux watchdog job), R7 and R13 fail there instead

Added after GPT's fifth review of #175 (a check at the time of the signal cannot show that the keeper was held without
a break; a pidfd the supervisor opens by pid may name whatever took a reaped keeper's pid; a refused signal was
swallowed). Run against 01384eb's code: R9 failed (it opened the keeper's pidfd by pid), R12b failed for every way
(the child seen while the kernel reaped at exit was taken as held again), R14 signalled the reaped keeper's group id
without waitid (killpg [[keeper, 9]]: GPT's macOS scenario), R15 killed the child that took the keeper's pid on both
kernels (through the pidfd it opened, and before 6.9 by the id), and R16 errored (the outcomes are new):

  R9 now: the supervisor opens no pidfd by pid but for itself; on Linux the keeper's group is killed through the pidfd
      the keeper sent for itself in its first report
  R12b now: each way is shown to make the kernel reap a child at its exit (SA_NOCLDWAIT on macOS too); a child that
      still runs, checked while that lasts, is not taken as held after the reset, and a child started after the reset
      is; on an ABI whose struct sigaction is not verified (a machine made to read "mips") the kernel is taken to reap
      at exit, so nothing is signalled by id
  R14. POSIX: the keeper starts while the kernel reaps children at exit (each way of R12b), exits and is reaped, and
      the disposition is restored before the supervisor kills its group: nothing is signalled by its id, also without
      waitid (as on macOS, whose Python has none)
  R15. Linux, in a pid namespace of the test's own (probed as R7): the keeper starts with SIGCHLD ignored, sends its own
      pidfd, is reaped at its exit, and another child of the supervisor takes its pid before its group is killed: that
      child is never signalled, on this kernel and with the process-group flag refused as before 6.9
  R16. POSIX: each group signal says what it did: EPERM is "denied" and ESRCH "empty", a plain Popen (not held from its
      start) is "not-held" and nothing is sent; the keeper's cleanup without a subreaper fails on EPERM, with or
      without a membership check, reports ESRCH where no member can be checked, and fails when the hold is lost
      between SIGTERM and SIGKILL; the keeper's group and, on Linux, both pidfd signals report EPERM as "denied"

Added after a fresh-context review of the fifth round's fixes (a reaped child stays unlisted to waitid, so macOS's
libc waitid catches what its Python cannot; two outcome-unknown reasons did not name what was done to the keeper's
group; EPERM is a failure only on Linux; a hold lost after SIGTERM said that nothing was signalled). Run against
3f2101d's code: R14's mid-run keeper was signalled by its id without Python's waitid (killpg [[keeper, 9]] for every
way), R9 and F10 found no word on the keeper's group, R16's lost hold said "nothing was signalled", and R12b errored
(the libc waitid is new):

  R14 now also: a keeper held from its start, reaped by the kernel mid-run, the disposition then restored: not taken as
      held, with Python's waitid and with libc's (as on macOS), while a child still running beside it is
  R12 now runs "reaped behind Popen's back" on macOS too; R12b checks that libc's waitid loads only on a verified ABI
  R9 now: the outcome-unknown reason names what was done to the keeper's group (F10 too, after an unexpected error)
  R16 now: on macOS a refusal is followed by a refused probe, as on XNU, and ends not-verified (no member the keeper can
      signal is left); on Linux it fails. A hold lost after SIGTERM, with and without a membership check, says that
      SIGTERM was sent and SIGKILL was not

Added after the contract-probe pilot of 2026-12-03 (a process whose main thread has ended while another of its threads
runs, as after pthread_exit in main, shows Z in /proc/<pid>/stat, so every scan took it for a zombie and skipped it).
Written red first against 2028db8, where each case left it running (T4: the scan reported it Z):

  T1. Linux: a timeout ends such a process, in the command's group and after setsid
  T2. Linux: --cleanup-on-exit ends such a background process, in the group and after setsid, verified
  T3. Linux: a killed watchdog leaves no such process running, in the group and after setsid
  T4. Linux: the scan counts such a process as live, and a real zombie is still skipped

Added after the break-test skill's seven-head benchmark of 2026-12-03 (two defects its probes reproduced outside the
benchmark's key, unchanged on main). Written red first against b3d108e, where every B1 subtest and B2's four reuse
subtests failed (B2's two status subtests pass there, as said below):

  B1. Linux, in a pid namespace of the test's own: a sandbox that refuses every pidfd_send_signal (ENOSYS or EPERM)
      and allows pidfd_open, injected and through a real seccomp filter (x86_64, aarch64): pidfds are not taken as
      usable, and a timeout and
      --cleanup-on-exit end the tree through the keeper's children, by pid, verified. On b3d108e every signal failed
      and the tree ran on. The case first shows that both calls work, then that the refusal is in force (pidfd_open
      works, pidfd_send_signal fails with the errno), and that _pidfds() itself reached the refused call (recorded,
      and passed on to the kernel under the real filter). Where pidfds are not usable, or no filter can be installed,
      it skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1 (CI's Linux watchdog job)
  B2. Linux, in a pid namespace of the test's own (probed as R7): once the command is reaped, a child of the keeper that
      took its pid (its own child, ended; or a descendant's, adopted and ended by the cleanup) is reaped, and the
      cleanup is verified. On b3d108e the pid stayed excluded from reaping, and the cleanup reported FAILED. Also: the
      keeper's own reaper (host_keeper._reap, and _kill_all) keeps the command's status (42) when a child that took its
      pid ends with another (7); that guard predates this change, and the case passes on b3d108e too

Added after the break test of #179 at 273bba3 (its contract probe H6: the probe B1 added made a pidfd_send_signal call
on every sweep, so a policy that traps that call, SIGSYS, now ended the keeper where nothing was left to signal, which
b3d108e verified). Written red first against 273bba3, where the case process ended by SIGSYS (-31):

  B3. Linux, a real seccomp filter that traps pidfd_send_signal (x86_64, aarch64): a timeout's cleanup with nothing
      left is verified and makes no pidfd call, and --cleanup-on-exit reports none-left. B1's case now runs as pid 1 of
      a pid namespace of its own: it sends no signal by pid, what is left ends with the namespace, and no id of its
      processes reaches tearDown, which would SIGKILL an id that may be free by then (the break test's H3)
  B4. Linux: the pid namespace B1 and B2 run their cases in ends when its launcher is killed (as case()'s timeout kills
      it): with --kill-child, the namespace's pid 1 and a descendant it started both end (GPT's fifth review of #179).
      Its reads and waits are bounded, and its cleanup is an ExitStack: every pidfd is closed, and the launcher killed,
      waited for and its pipe closed, even when an earlier cleanup step raises (GPT's seventh review)

After the break test of #179 at 24488a6 (each written red first against it; test code only):
  - B1 and B3 reach their own checks of whether pidfds are usable: the cases' common setup no longer asks for the group
    flag in their cases (group_flag() needs working pidfds and fails the case otherwise), so under a sandbox that
    refuses pidfd_send_signal for the whole run B1 skips instead of failing (contract probe H4). group_flag() also
    ends its sleep leader when pidfd_open itself fails, where it left it running for 30 s
  - B1's case also unblocks SIGTERM, as it already set its disposition to the default: a launcher that blocks it (the
    mask is inherited across fork and exec) made the timeout's command end only by the SIGKILL after the grace
    period, and B1 failed (-9, not -15) for its launcher's sake (contract probe H5)
  - B3 first shows that pidfd_open works and otherwise skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1, as B1 does:
    without pidfds (Python without the calls, or pidfd_open refused with ENOSYS, as on a kernel before 5.3) its check
    of the filter could not pass, and it failed

After the break test of #179 at 3666d19 (its contract probe H1 on that delta; test code only):
  - B3's positive control asks only that both pidfd calls exist and pidfd_open works, not that signal 0 succeeds
    (and a Python without pidfd_send_signal skips, GPT's tenth review): under an outer policy that
    refuses pidfd_send_signal (ERRNO), B3's own trapping filter still takes precedence, so B3 can run there, and it now
    does; with the stricter control it skipped, and missed the regression it exists to catch (273bba3's probe on every
    sweep, reinjected: -31 without the outer policy, a skip with it). Under a policy that traps the call for the whole
    run, B3 no longer makes the call itself before its filter, and runs too

After the break test of #179 at c9d5db0 (its contract probes on that delta; test code only):
  - B3's positive control runs in a child, so a policy that traps or kills on pidfd_open ends the child and B3 skips;
    the case process died by SIGSYS there, before and after the earlier changes (H2)
  - a trapping filter that cannot be shown in force (its probe child does not end by SIGSYS) is an unmet prerequisite,
    like the others: skip, or fail with HOLDSHORT_REQUIRE_SECCOMP=1. With a refusal made before seccomp (a shim that
    makes pidfd_send_signal raise EPERM) B3 failed where 3666d19 skipped (H1)

After GPT's twelfth review of #179 (test code only):
  - B3's control and its skip messages say what each shows: the control, that this Python exposes pidfd_send_signal
    (not called) and that pidfd_open works; the filter's check, whether the call reaches seccomp. A check that fails
    names its probe child's marker and exit status

After GPT's thirteenth review of #179 (test code only):
  - when B3's probe child runs past its timeout, the case reports that timeout, after a bounded wait for the child:
    a kill that raises ProcessLookupError (the child ended) is ignored; any other refused kill is shown as the
    timeout's cause, and the wait for the child is bounded either way, where a185322 waited without limit after a
    refused kill (c9d5db0 raised the refused kill's error at once)

After the break test of #179 at 5753185 (its contract probes on that delta; test code only):
  - B3's probe child writes its stderr to a pipe of the case's, not to the case's own stderr: one that outlived a
    refused kill held case()'s pipe, so case() waited for its own 120 s timeout and reported only that, and the
    probe's timeout and the refused kill were never shown (H1; c9d5db0 and a185322 ended the same way). The probe's
    stderr is also in the skip's diagnosis
  - B3's control child is run as the probe is (run_bounded): its wait is bounded, also after a refused kill, where
    subprocess.run's own cleanup waited without limit; and a control that does not end within 30 s (pidfd_open
    held) means pidfds are not usable here, an unmet prerequisite (skip, or fail with HOLDSHORT_REQUIRE_SECCOMP=1),
    where B3 failed with the control's TimeoutExpired (H3)
  - a probe that printed its marker and exited 0 under the installed filter (the call went through and succeeded:
    the filter does not trap) fails B3 whatever HOLDSHORT_REQUIRE_SECCOMP says, as B1's check of its refusal does;
    since c9d5db0 it skipped outside CI's watchdog job (H4: the filter's TRAP action made ALLOW). A probe that did
    not print its marker, or ended otherwise, still skips (a refusal or handling before seccomp)

After the break test of #179 at c6aead8 (its contract probes on that delta; test code only):
  - B3's case sets SIGCHLD to its default before it starts a child, and records whether it was ignored: inherited
    as ignored, the kernel reaped the probe itself and Popen reported 0, so a probe ended by SIGSYS read as one whose
    call went through the filter, and B3 failed blaming its own filter (H1; 5753185 skipped there)
  - B3's children write their output to temporary files, and run_bounded waits for the child's own exit: a
    descendant that kept the probe's pipes open made a probe ended by SIGSYS run into its timeout, and B3 failed
    although the trap worked (H6; 5753185 failed the same way)
  - a probe that does not end within 30 s (its call held before seccomp could trap it) is an unmet prerequisite, as
    the comments say a refusal or handling before seccomp is and as the control's stall already was: skip, or fail
    with HOLDSHORT_REQUIRE_SECCOMP=1, the timeout and a refused kill named in the reason. Since GPT's thirteenth
    review the case raised the probe's TimeoutExpired, and B3 failed outside CI (H3)
  - a probe ended by SIGSYS before its marker, after a control that showed pidfd_open working, fails B3 whatever
    HOLDSHORT_REQUIRE_SECCOMP says: the filter traps another call (its syscall number made pidfd_open's, 434, B3
    skipped, H5). The comment names the two limits that stay: something before seccomp that emulates success fails
    B3 (H2, as GPT's fifteenth review accepted), and under an outer errno policy a filter that does not trap skips
    outside CI's watchdog job (H4)

After GPT's sixteenth review of #179 (test code only):
  - each of B3's children leads a session and group of its own, and what it leaves in that group is killed when it
    ends, by SIGSYS, normally or at its timeout; its exit is seen without reaping it (waitid with WNOWAIT), so the
    group's id cannot name another group when the signal is sent, and the child is reaped after it. A descendant
    that left the group is not reached (only a PID namespace or a cgroup bounds that). Each output is read as its
    last 64 KiB

After GPT's seventeenth review of #179 (test code only):
  - a child of B3's whose exit is first seen at or after its deadline has timed out: the exit counts as in time only
    if the clock, read after the waitid that saw it, is still before the deadline. The poll that saw it could come
    after the deadline, and a probe that ran 31 s passed B3 (its call held 31 s, the case's poll delayed past it);
    it is now a stalled probe, an unmet prerequisite
  - a refused kill of the control's or the probe's group is an unmet prerequisite (skip, or fail with
    HOLDSHORT_REQUIRE_SECCOMP=1), reported in the case's result, not only as a note in the child's stderr: with the
    kill refused, B3 passed and a sleeper the control or the probe left in its group ran on. A probe's result is still
    checked for the filter's own defects first
  - each child, and what it starts, writes at most 1 MiB to any file (RLIMIT_FSIZE: a write beyond it fails with
    EFBIG, or SIGXFSZ ends a writer that does not ignore it; Python ignores it): a probe that wrote 50 MiB to its
    output filled the case's temporary file with all of it

After GPT's eighteenth review of #179 (test code only):
  - the 1 MiB file limit is B3's case's own, soft and hard, set at its start: lowered only as the soft limit around
    each child's start, a child could raise it to the hard limit (unlimited) and write past it, and a probe that did
    wrote 50 MiB to its output. The limit bounds each file, not how many there are nor the disk they use in all

After the break test of #179 at e7eff8b (its contract probes on that delta; test code only):
  - B3's children's groups are shown empty from /proc after their kill, before the child is reaped, not assumed empty
    from the kill's result: kill(2) on a group succeeds when it reaches any member, the child's own zombie included.
    A setuid-root sleeper the control left (run as uid 1000) ran on and B3 passed (H1), and so did a sleeper when an
    outer policy answered kill(2) with ESRCH (H2). A group that still holds a live process 10 s after the kill is an
    unmet prerequisite, as a refused kill is
  - the group kill is sent only when /proc shows a live process in the group: with nothing left, B3's case makes no
    kill(2) call, as before the group kill was added. Under a policy that traps kill(2), the case died by SIGSYS at
    its first group kill and B3 failed (-31 != 0) where c6aead8 passed (H3)
  - B3's probe marker is a line of its own anywhere in the probe's output, not the whole output: with a startup hook
    that prints a line in every Python child, a filter that does not trap (its TRAP made ALLOW) skipped B3 instead of
    failing it, and the real filter skipped it too (H6; since 5753185). The output is kept for the diagnosis
  - a probe that stalls is no longer put down to a call held "before seccomp" only: after its marker, an outer seccomp
    notifier never answered holds pidfd_send_signal only when B3's filter does not trap it (TRAP outranks
    USER_NOTIF), and with the filter's TRAP made ALLOW B3 skipped there, outside CI's watchdog job (H4). The two cannot
    be told apart from a tracer's hold, so the stall stays an unmet prerequisite; the message and the test's comment
    name the limit, next to the errno policy's

After GPT's twentieth review of #179 (test code only):
  - an empty /proc listing shows an empty group only where /proc can show every process of this case's PID
    namespace: /proc/self names this process, the proc mount on /proc has no hidepid option, and every
    /proc/<pid>/stat listed can be read; otherwise the group cannot be shown empty, an unmet prerequisite. With
    hidepid=invisible (the root process not listed) and hidepid=noaccess (its stat refused, read as gone), a
    setuid-root sleeper the control left, as uid 1000, ran on and B3 passed. run_bounded's docstring also gives the
    file limit's condition: a child with CAP_SYS_RESOURCE can raise it (not shown here)
  - B3's probe marker is the line "opened" with a token made by the case for that run, passed in the probe's argv: a
    startup hook that printed a plain "opened" in every Python child stood for the marker, and with a filter that
    traps pidfd_open (the 434 mutant) B3 passed, where it fails without the hook

After GPT's twenty-first review of #179 (test code only):
  - B3's /proc checks fail closed: a refused read of /proc/self, of /proc/self/mountinfo or of the /proc listing (or
    a line that cannot be parsed) means the group cannot be shown empty, an unmet prerequisite. Each of the three
    refusals raised in the case process, which ended, and B3 failed with "1 != 0" whatever
    HOLDSHORT_REQUIRE_SECCOMP said

After the break test of #179 at 3667ff0 (its contract probes on that delta; test code only):
  - B3's group kill is sent every time again, whatever /proc shows (the break test of e7eff8b's F15 reverted). Sent
    only when /proc showed a live member, it missed a member whose main thread had ended alone (its stat reads Z while
    another thread runs: B3 passed with it running, H1; a control doing so at its timeout ran on unkilled) and a
    member that forked between the listing and the read (B3 passed with a fork-hopper running, H2), and the
    docstrings said no kill was sent where a blind /proc sent one (H3). Under a policy that traps kill(2), B3 fails
    again (-31): a failure there, never a pass
  - a process of the group whose main thread has ended alone counts as live while any of its threads is (read from
    /proc/<pid>/task), as production's own scan does: as uid 1000, a setuid-root process the control left, whose
    main thread had ended, was neither reached by the kill nor seen by the check, and B3 passed with it running (H1)
  - B3's probe marker ("opened" and the run's token) is found anywhere in the probe's output, and an output cut to
    its last 64 KiB without it is unclear (skip), not "no marker": with a hook that wrote "[hook] " on the marker's
    line, or 70 KiB after it, the real filter failed B3 as one that "traps another call" (H4)
  - /proc counts as this PID namespace's only when /proc/self/status's NSpid is getpid() alone, as production reads
    it, not when /proc/self names getpid(): in an ancestor namespace's /proc where the case's pid was the same number
    by chance, its control's group id was not, a sleeper the control left was neither seen nor (before F18) killed,
    and B3 went on to a production result that this /proc could not give (H5)
  - /proc/self/mountinfo is read as bytes, and only its /proc lines are decoded: a mount point that is not UTF-8
    anywhere in the namespace made the table unreadable as text, /proc read as blind, and B3 skipped (failed with
    HOLDSHORT_REQUIRE_SECCOMP=1) though /proc showed everything (H6)
  - the hidepid check reads the proc mount that /proc resolves to (its device number in mountinfo), not the last
    /proc line: with a plain proc instance mounted beneath a hidepid=invisible one (move_mount, MOVE_MOUNT_BENEATH),
    the last line was the plain one, a setuid-root sleeper the control left (as uid 1000) was hidden, and B3 passed
    (H7)

After GPT's twenty-third review of #179 (test code only):
  - a process of the group whose main thread has ended is live while /proc/<pid>/status's Threads count, read once,
    is above 1, not while a listing of /proc/<pid>/task read thread by thread shows a live one: a thread that started
    a successor and ended between the listing and the reads made a setuid-root process the control left (as uid
    1000) read as gone, and B3 passed with the successor running. A record that cannot be parsed, an IndexError
    included, makes the process unreadable, as a refused read does: a thread record with nothing after its name
    raised out of the case, and B3 failed with "1 != 0"
  - a comment states the assumption behind reading hidepid from the first mountinfo line with /proc's device number:
    lines that share it are bind mounts of one proc instance, and share its options

After GPT's twenty-fourth review of #179 (test code only):
  - an empty /proc scan of a child's group counts only when this PID namespace gave out no pid while it ran
    (/proc/sys/kernel/ns_last_pid the same before and after); otherwise the scan is read again, for at most 10 s, and
    then the group cannot be shown empty. A scan is not one snapshot: as uid 1000, a setuid-root fork-hopper the
    group kill could not reach forked past the listing and ended, and a root member reaped a zombie of the group and
    forked a child onto its pid between the zombie's stat and status reads, and ended; B3 passed both times with the
    new process running

After GPT's twenty-fifth review of #179 (test code only):
  - B3's case sets PR_SET_NO_NEW_PRIVS before its first child, so no child or descendant gains a privilege the case
    lacks (a setuid or file-capability program keeps its caller's credentials): as uid 1000, a setuid-root member the
    group kill could not reach forked a child, wrote ns_last_pid back to what the scan had read and ended, and B3
    passed with the child running. A member that outlives the kill and keeps the counter unchanged now needs
    privileges the case holds itself. The case reads the flag back and B3 checks it (a case without it fails B3)
  - the docstring says the 10 s bound the retries of the scan, not one scan: at most 10 s and one scan

After the break test of #179 at 71dbfc5 (its contract probes on that delta; test code only):
  - B3's scan after a child's group kill reads the child's whole session, not only its group: a descendant that
    left the group with setpgid was out of the kill's reach and came back into the group after the scan had read it
    (setpgid takes no pid), and B3 passed with it in the group (H1). One that left the session (setsid) is the limit
    left, stated in run_bounded's docstring
  - a process seen live in the session after the kill counts while it lives, wherever it goes: under an outer policy
    that answered the case's kill(2) with ESRCH, a member seen by the scans then left (setsid), and B3 passed (H2)
  - B3's case is non-dumpable (PR_SET_DUMPABLE 0), read back and checked by B3, so a child cannot trace it without
    CAP_SYS_PTRACE: as uid 1000 with no Yama policy, a member traced the case, skipped its kill(2), left the session
    while the case was stopped, and B3 passed (H8)
  - a process's state, thread count and session come from one read of /proc/<pid>/status: read from stat and then
    status, they were of two tasks when the last other thread of a process whose main thread had ended exec'd
    between the reads, and the process read as gone while it ran the new program (H4)
  - whether the probe's output was cut is read from its size, not its text: a startup hook that printed the CUT line
    first made a filter that traps pidfd_open skip B3 instead of failing it (H5); a cut output without the marker
    has its own skip reason, not one that blames something before seccomp (H3); the reason given when the last scan
    was not settled says what that scan saw (H6)

After GPT's twenty-seventh review of #179 (test code only):
  - what a scan of a child's session saw is kept when a read of ns_last_pid fails: a failed second read discarded the
    live process the scan had found, and once the failures stopped it had left, and B3 passed
  - a status record whose thread count is below 1 (and which does not read X) is unreadable, not a process gone: a
    record rewritten to "Z" and "-1" took a live process for gone, and B3 passed
  - tail() reads at most its limit, and an output that grew while it was read counts as cut: a file that grew between
    the size and the read gave more than the limit, marked not cut
  - the comment on B3's privilege boundary names the capabilities a run that trusts its children holds, rather than
    uid 0

After GPT's twenty-eighth review of #179 (test code only):
  - the first read error any scan of a child's session met (a record or the listing refused, or ns_last_pid
    unreadable) is kept to the end, so the session cannot be shown empty: after a scan whose counter read failed, or
    which could not read a process's record, the process it could not see left the session before the next scan, and
    B3 passed. A counter that moved is not an error: the scan is read again, and finds a process started during it
    that is still in the session; one that has left the session by then is the stated setsid limit

After the break test of #179 at 1cd1d18 (its contract probes on that delta; test code only):
  - B3's case imports every module it uses before its first child, and none after (a finder first on sys.meta_path
    refuses any): the control wrote platform.py next to the case's script, the case imported it later, and the
    child's code ran in the case and hid a process the probe left; B3 passed (H1)
  - B3's runner is non-dumpable from before the case starts, as the case is: a child of the case traced the runner
    and rewrote the case's result on the runner's read; B3 passed (H2)
  - a /proc/<pid>/status record that reads X, or counts no thread, is read again: an exec by a thread other than the
    main one makes a read of the old main thread give X, or Z with no thread, while the process runs on; B3 passed 5
    times in 20 with such a process in the session (H6, H7)
  - tail() reads by position (fstat, pread), never through the offset the child's stdout shares: a write after its
    seek overwrote the marker without growing the file, and the real filter failed B3 (H3); the cut-output skip says
    the output may only have grown while read (H4)

After GPT's thirtieth review of #179 (test code only):
  - B3 reads back that its runner is non-dumpable (PR_GET_DUMPABLE) before the case starts, not only that the setter
    returned 0: an outer policy that answered the runner's call with 0 and did not make it left the runner dumpable
    while the case reported itself non-dumpable, a child traced the runner, and B3 passed
  - the cut-output reason names every way an output counts as cut: it exceeded 64 KiB, changed while read, or was read
    short
  - the comment on the import guard states its boundary: it covers imports only, and the files the loaded code is
    mapped from stay trusted (a run whose Python install its children can write trusts them with it); the comment on
    re-reading a record of a task being released says why "Z" with one thread cannot come from that race

After GPT's thirty-first review of #179 (test code only):
  - B3's runner and case are seen non-dumpable outside prctl too, from the owner of their /proc/<pid>/stat (root's
    while a process is not dumpable), read with statx into a buffer filled beforehand: an outer policy that answered
    both PR_SET_DUMPABLE and PR_GET_DUMPABLE with a made-up 0 left the runner, or the case, dumpable while the
    readback said otherwise, a child traced it, and B3 passed. A getter that fails has a reason of its own

After GPT's thirty-second review of #179 (test code only):
  - the runner's and the case's /proc owner is required to be root at any uid, never exempted by geteuid(): a policy
    that answered geteuid() with a made-up 0, as well as both prctl calls, made a uid-1000 runner skip the owner
    check, a child traced it, and B3 passed. As root the owner is root either way, so the check holds and says nothing

After the break test of #179 at 4c109ee (its contract probes on that delta; test code only):
  - B3's scan requires its child's own record in the /proc listing (the child is not reaped until the scans are done):
    an outer policy that answered getdents64 with 0 emptied the listing without an error, and B3 passed with a process
    left in the control's session (H2)
  - the /proc owner is read through /proc/self, not getpid(): with getpid answered 1, as well as both prctl calls, the
    runner read pid 1's entries, a child traced it, and B3 passed (H3)
  - the cleanup's `true` commands get none of case()'s pipes: a `true` planted first on PATH handed case()'s stdout to
    a process outside the session, which wrote a passing result line, and B3 passed with its filter made not to trap
    (H4)
  - comments state three more limits: a tracer attached before B3 makes the runner non-dumpable is the host's ptrace
    policy's (H6); a run whose uid can have a root service start processes trusts its children (H5); in a user
    namespace that does not map root, B3 skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1 (H1)

After the break test of #179 at 3537c73 (its contract probes on that delta; test code only):
  - B3's scan takes a record as gone only when its entry is (the open fails); a read that fails once the entry is
    open is read again and, if it keeps failing, is unreadable: a stateless filter that answered the second read of a
    status N bytes long with ESRCH hid a process left in the control's session, and B3 passed (H3)
  - comments state two more trusts: every process of the run's uid that runs while B3 starts (it can open the case's
    pipes through /proc, which Yama's ptrace_scope 1 does not limit; H1, with GPT's round-34 note on PR_SET_PTRACER),
    and any route to root outside no_new_privs that a child can drive (a command server of its uid with sudo; H4)

After GPT's review of eac3c3f and its thirty-fifth review of #179 (test code only):
  - B3's case requires each readback before its first child: no_new_privs read back as 1, dumpable read back as 0,
    and its /proc owner root. With the dumpable setter answered 0 and the getter answering 1, the case started its
    children, one traced it and rewrote its result, and B3 passed
  - only a failed open takes a record as gone: a close that failed with ENOENT after the read reached the same
    handler, and B3 passed with a process left in the control's session
  - the comment on the runner and the case states the kernel's own access check and Yama's PR_SET_PTRACER exception

After the break test of #179 at 8462ad0 (its contract probes on that delta; test code only):
  - a read of a /proc file that returns nothing (None: EAGAIN) is an error, handled as the other read errors are:
    an outer filter that answered reads of 8192 bytes so ended the case, and B3 failed with "1 != 0" (H3)
  - a failed open of a status record shows the process gone only once a fresh listing no longer holds its pid: the
    first lookup of a live process's status can race an exec by a thread other than its main one (72 of 197,145
    fresh lookups failed so), and a first open answered so made B3 pass with that process running (H4)
  - the skip says what the first unreadable record gave, not "refused" where its read failed once open (H2)
  - a case without no_new_privs, or still dumpable, is unusable since GPT's review of eac3c3f (B3 skips, or fails
    with HOLDSHORT_REQUIRE_SECCOMP=1), where the notes above say it failed B3; the runner's asserts say so (H1)

After GPT's thirty-seventh review of #179 (test code only):
  - each /proc file is read with os.read to a read of 0 bytes (its end), at most 64 MiB: the file's own read of
    everything returned what it had when a later read answered EAGAIN, so a record cut short read as a whole one
  - a record's retries, and the listings they make, stop at the scans' 10 s deadline (it is then unreadable): a slow
    listing and a record whose open kept failing held one scan until case()'s 120 s timeout

After the break test of #179 at 652c581 (its contract probes on that delta; test code only):
  - B3's case requires itself a subreaper before the cleanup it checks, the subreaper's, and B3 skips without one:
    an outer policy that refused PR_SET_CHILD_SUBREAPER, or answered host_execution's 8192-byte reads of /proc with
    EAGAIN or EIO, made the cleanup take the path that needs no scan and report "failed", and B3 failed (H1, H3)
  - read_all's bound is 64 MiB read, not 1,024 reads: /proc gives a page or so per read, and 1,100 mounts on long
    paths (2.3 MB of mountinfo) stopped it with "no end of file within 64 MiB" (H2; GPT's thirty-eighth review)
  - read_all and live_members have focused tests of their own: to a read of 0 bytes, with a bound in bytes; no
    retry past the scans' deadline (GPT's thirty-eighth review)

After the break test of #179 at 29e724b (its contract probes on that delta; test code only):
  - B3's case also requires the kernel's answer that it has no child (waitid with P_ALL) before the cleanup it
    checks, which shows an empty tree only on that answer: an outer policy that refused waitid with P_ALL ended the
    case with _has_children's PermissionError, and B3 failed "1 != 0"; one that answered it with 0 made the cleanup
    report "failed" (H2). Without a subreaper, the skip includes host_execution's reason (H4)
  - the focused tests also check read_all's bound (64 MiB read whole, one byte more EFBIG) and a first open that
    fails past the deadline (no second listing): a bound in reads, none or a larger one, and that branch deleted or
    made to take the record as gone, all passed them (H1, H3; GPT's thirty-ninth review)
  - the docstring of run_bounded counts a subreaper made before the child among what bounds the setsid limit (H5)

After GPT's fortieth reviews of #179 and the break test of #179 at 360fb6d (test code only):
  - the deadline test runs on a clock of its own, moved by its listings: with real sleeps, a test process stopped
    for a second during its first listing failed it (14 of 50 runs stopped so; GPT's P3)
  - the case asks waitid with P_ALL first in a child of its own, given 5 s: a policy that ended its caller on that
    call (SIGSYS) ended the case (GPT's review for the owner), and a made-up EINTR, which CPython retries, held it
    until case()'s timeout (H3). It then reaps a child of its own that has ended before it requires "no child": a
    startup hook's ended child made B3 skip where the cleanup would have reaped it and verified (H4)
  - a refused waitid with P_PID leaves a child's exit unseen, reported as its group's state is: it ended the case,
    and B3 failed "1 != 0" (H1)
  - the read test requires EFBIG before the end of file: a bound applied only at the end of file passed it (H2)
  - run_bounded's docstring states the made-up EINTR limit, and its subreaper wording and the notes above are made
    exact (GPT's review for the owner)

After GPT's forty-first review of #179 (test code only):
  - the read test holds the pipe's write end itself and watches each read for an end of file: 64 MiB and then the
    end of file are read whole, and one byte more is EFBIG with no end of file read. A bound a byte too large passed
    the test, and the feeder's thread's life did not show that EFBIG came before the end of file (F1, F2)
  - the asking child (ask_in_child) holds none of case()'s pipes, a refused kill of it is reported, and the wait after
    SIGKILL is bounded: with waitid answering EINTR and the kill refused, the case ended and the child held case()'s
    pipes until its 120 s timeout (F3)
  - no_child_left reads the answer after its 100th reap: exactly 100 ended children made B3 skip (F4)

After GPT's forty-second review of #179 (test code only):
  - the asking child ends with status 3, before it asks, when it cannot close a standard descriptor (any error but
    EBADF), and the case reports that: with close(1) refused as well, the child kept case()'s stdout and held
    case() to its 120 s timeout (R42-1)
  - the preflight's test bounds each outcome from below too, and checks a child that answers within the limit is not
    killed: deadlines taken as already past passed it (R42-2)
  - the read test's feeder writes through a descriptor of its own, which it alone closes, and the test requires both
    of its threads to end: a feeder still writing past the test's wait wrote through the end the test had released
    (R42-3)

After GPT's forty-third review of #179 (test code only):
  - the asking child asks only once stdout and stderr, case()'s pipes, are closed and shown closed (fstat answers
    EBADF), and ends with status 3 otherwise, whatever the close answered: a made-up EBADF, or a close answered as
    made, left the descriptor open, and under a policy that also refused the kill, held case() to its 120 s timeout
    (finding 1)
  - a focused test runs the asking child's own branch, with its closes, fstat, waitid and exit the test's own: the
    fake fork returned the parent's answer only, so the child's side was untested (finding 2)
  - a stdin the asking child cannot close does not stop it: stdin is not one of case()'s pipes, and a usable
    preflight skipped (finding 3)

After GPT's forty-fourth review and the break test of #179 at e9c2101 (test code only):
  - a refused fork of the asking child (EPERM, or ENOMEM as under strict overcommit), or a refused wait for it, is
    reported: either ended the case, and B3 failed "1 != 0" where it had passed before the asker (H1)
  - the asking child's 5 s are the case's own polling time, so a stop of the case is not counted, and a status reaped
    after SIGKILL that shows a normal end counts as one: stopped for 6 s as the child started, B3 skipped (H3)
  - run_bounded's docstring states that a policy that traps waitid matched by its number alone, or the fork of the
    asking child, ends the case as one on kill(2) does: it said only kill(2) (H1, H2)
  - a child not seen to end is said to be so: it was "ended with None" (H4)
  - the child test refuses fstat with EPERM too, and a signal that ends the asking child is said to come during the
    preflight, not from waitid, which it may not have reached (GPT's forty-fourth review, points 4 and 5)

After GPT's forty-fifth review of #179 (test code only):
  - a wait for the asking child that answers ECHILD sends no signal: the child is no longer the case's, and its pid
    may name another process; it was sent SIGKILL as after a refused wait (P2)
  - ended_by's limit is stated as a heuristic, not a bound in wall time, and the preflight test covers late polls: each
    poll 0.3 s late made the nominal 5 s about 16 s (P3)

After the break test of #179 at e1f3223 (test code only):
  - only exit 0 counts as the asking child's ask, and the preflight test covers a signal before the kill takes
    effect: an exit with 1 (an at-fork hook's) passed the preflight, and the case's own waitid with P_ALL, trapped,
    then ended it; B3 failed -31 where it should skip (H1)
  - a child that does not end in time is said not to have ended, not that its waitid did not return: held at fstat,
    it never reached that call (H2)
  - a fork of the asking child answered with a made-up 0, which starts no child, is reported: the case ran the
    child's branch itself, closed case()'s pipes and ended with no result, and B3 failed with an error, or -31 with
    waitid with P_ALL trapped too (H3)
  - the asking child closes both of case()'s pipes before any call that can hold it, and a wait for it that answers
    ECHILD says it may run on if that answer was made up: held at fstat(1) with stderr still open, and with its wait
    answered ECHILD, it was not killed and held case() to its 120 s timeout, an error where B3 should skip (H4)
  - the preflight test covers ECHILD from the wait after SIGKILL: one kill, and the lost exit status reported (GPT's
    forty-sixth review, a minor)

After GPT's forty-seventh review of #179 (test code only):
  - the asking child's exit 0 counts only with its acknowledgement, a byte it writes on a pipe of the case's own once
    waitid has returned or raised an OSError, which the case reads once, after reaping it, and never waits on: an
    at-fork hook that ended the child with 0 before it asked was taken as an ask, and the case's own waitid with P_ALL,
    trapped, then ended it; B3 failed -31 where it should skip (P2). A hook that writes the byte itself is a stated
    limit (-31, never a pass)

After GPT's forty-eighth review of #179 (test code only):
  - the acknowledgement is a byte in a page the asking child shares with the case (an anonymous shared mapping made
    before the fork), set by the child once waitid has answered and read by the case from memory only once it has
    reaped the child with 0, so that check makes no call: the pipe's read, which CPython retries on EINTR, held the
    case to case()'s 120 s timeout under a made-up EINTR, an error where B3 should skip (P2). The parent's fixture no
    longer has a pipe whose blocking mode it did not check (P3); it requires the read to follow a reap of a clean exit

After the owner's decision of 2026-12-09 on B3's scope, after a brainstorm with GPT (test code only):
  - B3's preflight has two kinds of answer: an identified unavailable prerequisite (a refusal with an errno from a
    named call, or the asking child ended by SIGSYS) skips B3, or fails it with HOLDSHORT_REQUIRE_SECCOMP=1; an
    inconclusive one (no acknowledgement, the budget spent, an unexpected exit, signal or answer) fails B3, saying
    what was seen. A missing acknowledgement skipped B3 since GPT's forty-seventh review, and so did a crash of the
    asking child before its closes (status 3)
  - B3 decides in one place (b3_decision): an observed trap-control failure, then an observed cleanup failure, fail
    B3 whatever came after; a stall or an inconclusive preflight fails it next; only then does an unavailable
    prerequisite skip it. The case prints what it has seen after its trap probe and after the timeout's cleanup, and
    B3 decides on that last report when case()'s 120 s timeout ends the case
  - B3's runner is a subreaper while its case runs, and kills and reaps what the case left running once case()
    returns (b3_sweep): the asking child, held by made-up answers after its wait answered ECHILD, ran on after B3
    returned. What it sweeps does not decide B3, and is named in a failure or a skip: failing B3 for it failed 20
    runs that pass, where B3's own children left processes, running (the setsid limit) or ended and not reaped
  - B3's docstring states the boundary in GPT's wording

After GPT's forty-ninth review of #179 (test code only):
  - B3's case runs under a reaper of its own (B3_REAPER), which the runner starts with -I: it makes itself a subreaper
    and starts the case as its only child, so each of its children is the case or one of the case's descendants. It
    signals them only once /proc is shown to be its own PID view, bounds the case (120 s, then SIGKILL to its own
    direct child) and its teardown (10 s, checked before each kill), and reports what it reaped, what was still its
    child at that deadline and the kills refused, apart. The runner's sweep took any new child of the runner's for
    B3's, in whatever /proc it read: a child the runner started after its snapshot was killed (F1); took a teardown
    not done for one done (F2); and set and cleared the runner's own subreaper setting, whatever it had been: set
    before B3, it was cleared after (F3)
  - an unresolved teardown (a child pending at the reaper's deadline, a refused kill, a reaper that failed, reported
    nothing or did not end, or case()'s pipes still held once it ended) fails B3, after any failure before it; a
    refused PR_SET_CHILD_SUBREAPER, or another PID view, skips B3 or fails it with HOLDSHORT_REQUIRE_SECCOMP=1, in B3
    and in the reaper's own test alike
  - B3's reaper is not dumpable, and is seen so outside prctl (its /proc entries root's), before it starts the case,
    as the runner and the case are: dumpable after its exec, it was traced by a process the case's children left,
    where the runner had refused that, and through /proc it holds case()'s pipes (the verification of 69c9e8c, b9h2)
  - B3's reaper sends a first record before it starts the case, and starts it only once that is sent: one that never
    sent it (it failed to start, or its write was refused) never started the case, and fails B3 as inconclusive, not
    as a teardown left undone; and its kill says why each pid it signals is its own child's (the coordinator, on the
    reaper's design)
  - B3's reaper shows that none of its children is left only by waitpid's ECHILD: at its deadline, a child /proc does
    not name (hidden from its listing, or its stat refused) leaves the teardown unresolved, with nothing pending
    named, and an entry it cannot read is reported and never signalled. The runner takes a report without that proof
    for an unresolved teardown (GPT's fiftieth review, F1: an empty census at the deadline was a clean teardown)
  - after its outer deadline, B3's runner waits for its reaper's SIGKILL 10 s at most: a refused kill, or a reaper
    not seen to end, leaves the teardown unresolved; the report pipe is read without waiting for its writer, and the
    runner closes every descriptor it opened; the reaper's report is cut to fit a pipe's smallest buffer and written
    without waiting (GPT's fiftieth review, F2: the wait after the kill had no bound, and a refused kill left the
    timeout's branch)
  - B3's reaper sets SIGCHLD to its default before it starts the case, and reports whether it was ignored: started by
    a runner that ignored SIGCHLD, its children were released at their exit, its teardown's SIGKILL reached a process
    that took one's pid, and the case's status read 0 (the break test of 1a06ad7, H1)
  - B3's reaper reads /proc/<pid>/stat as bytes, and its census never ends its teardown: a name (comm) that was not
    UTF-8, of any process in its PID view, raised out of the census, and what the case left ran on; an entry it cannot
    read or parse is reported, and a /proc it cannot list or a census that fails names nothing until the deadline
    (the break test of 1a06ad7, H2). Its own view's /proc/self/status, which shows its own name, is read as bytes too
    (that finding's class audit)
  - B3's reaper takes ECHILD for none left only once a census after it names no child of its own: with a made-up
    ECHILD on its wait (a policy on wait4 with pid -1), B3 passed while a process the case left ran on; now the reaper
    ends what /proc names, and the teardown is unresolved if /proc still names a child, or cannot be read, at its
    deadline (the break test of 1a06ad7, H3)
  - the reaper's own tests observe its teardown by name: they replaced os.kill, which teardown never called (its kill
    is bound at its definition), and failed by self.fail inside main, whose catch-all records it; a teardown run on an
    unavailable path, or before the first record, passed them (the break test of 1a06ad7, H4)
  - B3's reaper ends its case and runs its teardown on every way out once it has started the case, SIGINT and
    SIGTERM included, and ignores both during the teardown: a SIGINT to the reaper, or to its group as Ctrl-C sends
    it, ended it with no teardown, and what the case left ran on (the break test of 1a06ad7, H5)
  - a refused kill, poll or wait of the case never skips the reaper's teardown, nor replaces the error that ended its
    wait (each step is reported in cleanup_errors, and the teardown unresolved); a refused wait in the teardown is
    no proof that none is left, and the teardown still ends what /proc names to its deadline (GPT's fifty-second
    review, F1)
  - the reaper's real-signal test runs through the runner's bounded b3_reap, its stand-in signalling its parent, the
    reaper: its own readline, wait and close had no bound; and b3_reap closes each descriptor on its own (GPT's
    fifty-second review, F2)
  - the reaper's real-signal rows give it SIGINT and SIGTERM at their default and unblocked, whatever this runner's
    launcher left, with a control under a launcher that ignores and blocks both; and the SIGCHLD test's stand-in
    makes SIGSYS deliverable before it ends by it (GPT's fifty-second review, F3: a launcher that ignored SIGINT made
    the SIGINT row fail with nothing wrong)
  - the reaper's real own_view check compares its answer under a name that is not UTF-8 with its answer before the
    rename, and counts only a rename shown done, as the census's real test now does for its sleeper (GPT's
    fifty-second review, F4: it expected None on any Linux, and an unperformed rename passed it)

After GPT's fifty-fifth review of #179 (test code only):
  - every probe a test runs before its cases answers by one protocol (probe_answer): its whole stdout is one line,
    "NAME ok", or "NAME unavailable: <why>" for an identified refusal; under a namespace prefix, unshare's own refusal
    (it ends with 1, prints nothing on stdout, and its whole stderr is one line naming the step and an errno's text)
    is one too. Anything else fails the test, never skips it. So for the subreaper probe (B1, B2), the namespace
    probe (R7, R13, R15, B1, B2, B4) and the next-pid probe (R7, R13, R15, B2): any answer but "ok", a startup line
    before it included, skipped B1 and B2, and any end but 0 skipped the others
  - B3's control child answers on a line with its own token, as the trapping filter's probe marks its own: only its
    "unavailable" with a reason, an end by SIGSYS before it answers, or its group not shown empty, skip B3. Its stall,
    or any other end or answer, makes the preflight inconclusive, which fails B3; any end but 0, and its stall,
    skipped it. So does the probe's stall, its output cut before its marker, and any end of it but the two B3
    knows, each of which skipped B3. B3's case takes a refused subreaper as identified only with production's reason
    or the call's errno
  - the reaper's own_view raises on an NSpid line it does not know, and on a read that fails other than by a refusal,
    so the reaper fails, and B3 with it; each was a reason, and B3 skipped
  - the two rename tests take their answer only as their whole output in one line, and skip only on a refusal with an
    errno, or a rename /proc does not show; any other answer fails them

After GPT's fifty-sixth review of #179 (test code only):
  - the probes run with every message in the C locale (c_locale_env: LC_ALL=C, and LANGUAGE removed), and unshare's
    refusal is matched with the C locale's errno texts, asked of a child of this Python run with -I -S under the same
    environment (c_errno_texts): under an inherited locale whose messages are translated, unshare's refusal was not
    recognized, and an ordinary sandbox denial failed the test. What the probes and B3's children answer is matched by
    fixed prefixes, tokens and numbers alone; the reasons they carry are shown, never matched

After GPT's fifty-seventh review of #179 (test code only):
  - no assertion compares text formed in this runner with text formed in a C-locale child: the probe test took this
    runner's strerror(EPERM) for one of the C child's texts, which a runner whose own messages are translated fails.
    EPERM's C spelling is now asked of a second -I -S child under c_locale_env, and the test runs with this runner's
    strerror answering in German

After GPT's fifty-eighth review of #179 (test code only):
  - the check that EACCES's C text is among c_errno_texts is back: that change had dropped it, so C texts without
    "Permission denied" passed. The second C child now answers both EPERM's and EACCES's C spellings, and the test
    checks each against glibc's, musl's and macOS's text and finds each among c_errno_texts

After GPT's fifty-ninth review of #179 (test code only):
  - B3's control child checks each API it needs as an attribute before it uses it: a Python without os.pidfd_open
    ended it with 1, which is no answer, and B3 failed where 6dbc5f5 skipped. Either pidfd call missing is now its
    answer "unavailable: <module>.<name> is not available in this Python": B3 skips, or fails with
    HOLDSHORT_REQUIRE_SECCOMP=1. Its source is B3_CONTROL, which the case gets as it is, and a test runs it with each
    API removed and B3 to its verdict; an error it does not expect still fails B3
  - the probe test looks up the two C literals among c_errno_texts, each as a term of its own

After GPT's sixtieth review of #179 (test code only):
  - the control's test no longer assumes both pidfd APIs: its rows removed them from a child of this Python, which
    failed where this Python lacks either, the case the test is for. Its child first gives an API it lacks a stand-in
    that raises if the control reaches it, then applies the row; and each row is also run with either API deleted, or
    both, at the child's start, so the four cases run wherever the test does. A control that reaches a stand-in is
    no answer
  - the class check, the whole file run by Pythons that lack either call or both: the case program called
    group_flag() wherever os.pidfd_open exists, and it signals through pidfd_send_signal unchecked, so with only that
    one missing every case failed at its start, B2's among them. group_flag() now runs only where both exist, and a
    test runs the case program with either call, or both, deleted at its start

After GPT's sixty-first review of #179 (test code only):
  - the group flag is asked only in the cases whose tests read it (R6's alive and member-after-reap, R9's
    keeper-killed): every case asked it, and a sandbox that refuses pidfd_send_signal failed B2's six cases at their
    start, though none reads the flag. There, pidfds are first shown to open and signal (signal 0 to a pidfd of the
    case's own); a call this Python lacks, or one refused with an errno, by that check or by the flag's group signal,
    is reported (pidfds_unusable), and R6 and R9 skip, or fail with HOLDSHORT_REQUIRE_SECCOMP=1. A test runs B2, R6 and
    R9 with pidfd_send_signal refused (EPERM, ENOSYS) in each case's process: B2 passes, R6 and R9 skip or fail so
  - the older kernel's stand-in (OLD_KERNEL) wraps pidfd_send_signal only where this Python has it: it read it
    unchecked, and R6's and R9's older-kernel cases failed at their start on a Python without it

After GPT's sixty-second review of #179 (test code only):
  - the refused-signal test runs B2, R6 and R9 each as a subtest of its own, so B2's own unmet prerequisites skip only
    B2's (they skipped the whole test, R6's and R9's checks with it); the reason R6 and R9 must give is the case
    program's own pidfd_refusal() run in this runner with the same stand-in, so a pidfd_open refused here comes first
    (it was taken from hasattr alone); and each run's outcomes are counted kind by kind (driven_outcome), every one
    checked for that reason: one failure and one skip passed for two failures. The other tests that drive a test here
    (the census tests' outcome(), the control's test) count the same way
  - the coordinator's audit of assertions that accept more than one outcome: B3's verdict test checked that a reason
    starts with its first text in every row but the skips (a skip row's first text was not its start: now it is),
    and the preflight child's test pins the kind of each answer, the three that ended clean included

After GPT's sixty-third review of #179 (test code only): nothing a test expects is taken from the code it tests
  - the refused-signal test accepts B2's skip only from B2's own prerequisite handler (no_pid_namespace, recorded as B2
    calls it), with that handler's reason, and never with HOLDSHORT_REQUIRE_PIDNS=1: any skip before B2's first case
    passed, one B2 gave itself included
  - each test it drives is compared row by row (DrivenRows: every subtest's outcome and the test's own, successes
    included) with a list written there, and each case it asked with the older kernel's stand-in flag it was asked
    with: an extra passing subtest, and R6 run as (False, False), passed
  - which call the cases must find refused, and with which errno, is what the runner sees itself and the errno the
    stand-in is given; the stand-in records each call it answers; the cases report the call and the errno as data
    (pidfds_refused). The expectation was the case program's own pidfd_refusal(), so changing what it reports changed
    what was expected with it
  - the class audit of expected values taken from the code under test: the case program's group-flag check sends the
    kernel's value (include/uapi/linux/pidfd.h), not production's constant, and that constant is pinned to it (a
    value the kernel refuses read as an older kernel on both sides: C8, R6, R9, R12, R12b and R16 passed); R9 names
    the keeper's outcome in words written here, not any text of production's table (two texts swapped passed); the
    census tests and the control's test take their driven test's one row (DrivenRows) too

After a hand-run GPT review of #179 at eac3c3f, triaged on 7d8e689 (test code only):
  - B1 requires its probe's one call to be signal 0 through its own pidfd, refused with the errno (P3): only the errno
    was checked, and a probe sending another signal, which the refusal stops too, passed

After GPT's sixty-fourth review of #179 (test code only): what a test expects is asked where its outcome is made
  - the refused-signal test takes what each case must meet from that case's own process: its prelude (STAND_IN) asks a
    pidfd_open of itself there, in its PID namespace too, before the case program, and records every pidfd_open the case
    makes. One pidfd_open in this runner decided it: with pidfd_open refused in the cases alone (a stand-in, or a real
    seccomp filter), or in the runner alone, the test failed, though B2 passed
  - the class audit: C8, R12, R12b and R16 chose their branch by pidfd_kill_reach() asked in this runner. They asked
    a probe (REACH_PROBE, no production code; PIDFD_EVIDENCE since the sixty-fifth review) in their case's own
    process, or, for C8, in a process started as its watchdog is. With pidfd_open refused in the cases alone, R12,
    R12b and R16 failed; refused in the runner alone, R12 passed by the branch that checks less, with production's
    kill of the command made to send nothing; R16 also requires its pidfd results exactly where the case's own probe
    shows pidfds usable
  - every liveness check reads this runner's pids in /proc: the file required that /proc to show this runner's own
    PID namespace (setUpModule; per test since the sixty-fifth review), and skipped, or failed with
    HOLDSHORT_REQUIRE_PIDNS=1, where it does not; in a runner without a /proc of its own, a running process read as
    gone, and only R13 noticed

After GPT's sixty-fifth review of #179 (test code only): each probe makes the call its branch decides
  - R12's branch was chosen by signal 0 through the case's own pidfd, which a policy can let through while it refuses
    the kill production makes (SIGKILL, with the group flag, through another process's pidfd). With signal 0 refused
    and that kill allowed, R12 skipped, and passed production's kill made to send nothing. PIDFD_EVIDENCE now asks
    each call apart, in the case's own process: a pidfd of another process, opened as the keeper opens its own and
    the command's (pidfd_open alone), and SIGKILL to a group leader of its own through one, with the flag and
    without. kill_expected() and keeper_kill_expected() model production's branches on those answers (the keeper's
    for a reaped keeper too), and R12, R12b, R16 and C8 each take theirs
  - REACH_PROBE raised where the group flag met an error other than EINVAL, and the case ended: with the flag refused
    (EPERM), R16, R12b, R12 and C8 failed. The evidence records every answer and raises none; production's answer to
    a refusal is what the tests expect: "denied" from the keeper's kill, and, where the command's kill is refused,
    production's report of it, checked before the identified skip
  - the fresh reader's audit of this fix: the cases' stand-in for the keeper's pidfd (own_pidfd), R16's case and
    R12b's and R16's expectations asked production's own check (_pidfds(): its own pidfd, then signal 0), which the
    keeper never asks before it sends its pidfd. With signal 0 refused, or every pidfd_send_signal, R12b and R16
    checked the branch without a pidfd and passed, while production takes the one with it. They now follow the open
    alone, and production's own check decides nothing here
  - the old-kernel rows: R6's and R9's cases asked the group flag through the real call (group_flag()), which a policy
    refusing the flag answered for the stand-in too; their kill_path() makes production's kill itself (a pidfd of
    another process, SIGKILL with the flag, without it only after EINVAL) and reports a refusal by its call and errno
  - the whole file skipped where this runner's /proc is not its own PID view, the pin of production's group flag
    among the tests (production's constant made 1 << 3 passed so). The guard (own_pid_view()) is asked by each read of
    a pid in /proc (alive(), gone_within(), C8's pgrep, T4's /proc/<pid>/stat, B4), the case program's own alive()
    included, which asks it in the case's process and reports it to its test (GroupIdReuse.case()); the pin is a
    class of its own (Constants) that runs everywhere
  - B1 asks for the pidfd APIs in its case's process (the case reports "unusable"), not in this runner; need_probe
    reruns a probe it found refused once as case() runs the cases: the same code, arguments and prefix, without -I,
    with OLD_KERNEL=0 (which only the case program reads; the probes make no pidfd call), its messages in the C locale
    still. Its answer is read by the same protocol: "ok" fails (the refusal was the probe's own), an identified refusal
    keeps the skip, and anything else fails

After GPT's sixty-sixth review of #179 (test code only): a probe signals what production signals
  - kill_path(), the evidence (PIDFD_EVIDENCE) and STAND_IN's "other" probe opened and signalled a sleep, while the
    cases' commands and the keeper, and so production's targets, are Python. With pidfd_send_signal refused to sleep
    alone (a stand-in for a policy keyed on the target's program), R6 and R9 skipped while production's kill could be
    made, even with that kill made to send nothing, and R12 failed. Their targets, and the stand-ins that production
    kills where the evidence decides the outcome (R12's and R12b's keeper, R16's command), are now SLEEPER: this
    Python, leading its own session, started as the cases' commands are
  - the fresh reader of the whole e85a7f7..cf6ac7d change (the review was made without the diff):
    - C11, R1, R2, R8, R10, R13 and R16 rest on production's own reading of /proc, which refuses a view that is not
      its own, as it should; in such a runner they failed with no cause named (they skipped under setUpModule). They
      now ask own_pid_view() first
    - R16 asks the evidence's open alone: it sent SIGKILL through pidfds it never used, which a trapping policy would
      end its case on
    - a case that read a foreign /proc and then ended badly skipped without its ending; the skip now says it
    - need_probe's rerun reads its answer by the probes' protocol (an answer it does not know kept the skip)
    - B4 asked signal 0 through this process's own pidfd for its prerequisite; it now asks the calls it makes: a pidfd
      of a Python child, then signal 0 through it

After GPT's sixty-seventh review of #179 (test code only): the tests read production's own pidfd calls
  - a stand-in probed before production ran could still be told from production's target (its exact argv, its parent,
    how its pidfd was had): with pidfd_send_signal refused to the stand-in's argv alone, R6 and R9 skipped while
    production's kill could be made, also with that kill made to send nothing. kill_path(), PIDFD_EVIDENCE and
    STAND_IN's probes are gone. The cases whose tests read a kill (RECORDED_CASES) record every pidfd_open and
    pidfd_send_signal made in their process (PIDFD_RECORD: each call passed through as it is, with its pidfd, the pid
    that pidfd names, its signal, flags and result), and keep the calls each of production's two kills made. Production
    now always makes its kill on its own target, and the test takes what it expects from the answers to those calls
    (command_kill_expected(), keeper_kill_expected(), written here, which check the calls too): a kill made is checked
    by its effect, a refused one by production's report of it and then an identified skip (a failure with
    HOLDSHORT_REQUIRE_SECCOMP=1). C8 runs the watchdog under the same record (then in a wrapper: see below)
  - the evidence made calls production does not make: both the flagged and the unflagged send, and a real flagged one
    in the older kernel's rows, whose stand-in answers the flag before the call is made. A policy trapping either
    unused call ended the case. No pidfd call is made for these tests now but production's own, and the cases' opens
    of the processes production is given (as the keeper opens them)
  - where no pidfd of the command reached production (the keeper could not open one), the case opens one of the command
    itself afterwards, as the keeper opens it: refused, nothing was to be sent (R12, C8), or R9 skips; opened, the test
    fails
  - B4 asked its prerequisites of an ordinary child of this runner; it now asks them of the namespace's own processes,
    once their teardown is armed: the pidfd of its pid 1 (and of its descendant), and signal 0 through pid 1's pidfd,
    against which production's _unreaped() is checked. A refusal of either skips only once the namespace is shown
    ended with its launcher

After GPT's sixty-eighth review of #179 (test code only):
  - the open of the command afterwards, in another process, could not show what the keeper had opened: where a policy
    let the keeper open the command's pidfd and refused the later open, a production that lost the keeper's pidfd
    passed C8 and R12 and skipped R9. Those opens are gone. C8, R9 and R12's end-to-end case run production's own keeper
    under the record (then by production's KEEPER pointed at a file that records, as they are made, whether
    its Python has the calls and every pidfd call the keeper makes, then runs the real keeper as `python
    host_keeper.py` runs it). Production must have been given the command's pidfd exactly where the keeper opened it,
    and the keeper's own exactly where the keeper opened that (keeper_opened()); a refusal of the keeper's own open of
    the command is then the identified reason R9 skips on
  - R6's two cases shared one subtest, so a refusal in the first ended it before the second ran, though a policy may
    refuse the kill of a live command and not that of a reaped one's group. Each is a subtest of its own now
  - an empty record of the case's open of the process production is given was taken for a Python without pidfd_open,
    so a case that made no open removed R12's, R12b's and R16's pidfd checks unseen. Each case reports whether its
    Python has the calls, asked before anything is recorded (PIDFD_API), and keeper_pidfd() requires exactly one open
    where it has pidfd_open, none where it has not
  - the class check on Python 3.15 (supported here: requires-python is 3.10 or later): its subprocess module opens
    pidfds itself, of its own process at import and of the child Popen.wait() waits for with a timeout, to poll it.
    The records and R9's watch of the supervisor's opens took those for production's or the keeper's: on 3.15 R9 failed
    (as on main), and so did the refused-signal test's B2, R6 and R9 rows, C8 and R12. The records (PIDFD_RECORD,
    STAND_IN) and R9's watch now pass an open made by the subprocess module itself through, unrecorded
    (made_by_subprocess). And B3's case, which refuses every import once its children may run, now imports first what
    3.15's ctypes imports when a Structure is made (ctypes._layout)
  - a fresh reader of the part of the round-67 fix that GPT's copy of round 68 did not reach: the refused-signal
    test's wrapper of case() kept only a skip or a failure, so a case() that timed out still ended in a KeyError,
    which hid the timeout; it keeps any end now, and fails with the driven test's rows. B4's teardown dropped a
    refused SIGKILL after a refusal of its own calls; a skip comes only once every held pidfd is shown ended (no kill
    is asked then), so it now raises it, chained to whatever ended the test

After GPT's sixty-ninth review of #179 (test code only):
  - production's keeper was recorded by starting it as a file of the test's, which then ran host_keeper.py: its command
    line was not production's, and a policy keyed on the script could refuse the recorded keeper's opens while letting
    production's own through, so C8 and R12 took their "unavailable" branch and R9 skipped. The keeper, and C8's
    watchdog (started as `python -c <wrapper> ... host_watchdog.py` before), now run as production starts them, with
    this runner's own interpreter, whose startup hook (a .pth of this run's) records them (RECORD_HOOK, recording_hook;
    a test-made virtual environment until GPT's seventy-first review, F2).
    Each record starts with its process's command line, from /proc, which the tests require to be production's, with
    the real host_keeper.py (keeper_opened)
  - C8, R9 and R12's end-to-end case killed the keeper once the command ran, and the keeper could be killed before it
    reported the command's pid, which leaves production on another path than the one they check. The keeper is now
    killed only once the supervisor has taken that report (ACK_REPORT: a mark written right after production's
    take_fd() that follows it, whether or not a pidfd came), within 10 s (R9, R12) or 30 s (C8), or the test fails
  - B4's refusal path took an unreadable or malformed /proc/<pid>/stat for an ended process, and skipped while the
    namespace ran. B4 keeps the identity its scan read before the open (the start time); only an entry shown gone, a
    zombie, or another start time counts as ended, and any other observation fails the test with it. B4b drives B4
    so, in isolation. Its class: this runner's alive() and gone_within() (test_watchdog_containment's alive() before)
    and the case program's alive() took any error reading /proc/<pid>/stat for an end too; only an entry shown gone
    is one now, and any other error fails the test (test_alive_takes_no_unreadable_proc_entry_for_an_end)
  - R9's supervisor opens no pidfd (it is given the keeper's), yet it shared R6's gate: a supervisor without
    pidfd_open ended R9 before production ran. Its case now needs pidfd_send_signal alone, and R9 runs each kernel's
    row without the supervisor's pidfd_open too (R9_NO_OPEN)

After #179, Python 3.15's lazy imports (the owner's follow-up of 2026-12-20; test code only):
  - with PYTHON_LAZY_IMPORTS=all, an import a child program makes at its top level is deferred to the first use of the
    name it binds, and the 3.15 standard library defers some of its own imports with no setting at all. B3's case,
    which refuses every import once its children may run, refused tempfile, imported at its start and first used only
    then, and failed closed. CleanupFixes' B3 took the subprocess module's own import-time pidfd check, made inside the
    sweep it recorded because subprocess was imported only there, for the sweep's. The case program (REUSE) and the
    cleanup probe (CLEANUP_PROBE) now turn lazy imports off first, before any import of their own, and resolve what
    the interpreter's startup left deferred (settle_imports). Resolving their own deferred imports later, before B3's
    guard, was not enough: on 3.15.0b4 a deferred `import a.b`, resolved, binds a and leaves a.b to its first use, and
    the guard refused ctypes._layout. What they start inherits the setting unchanged
"""
from __future__ import annotations

import errno
import functools
import inspect
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "host_watchdog.py"
sys.path.insert(0, str(ROOT / "tools"))
from test_watchdog_containment import LINUX, TREE, WINDOWS, kill_quietly, alive as _alive  # noqa: E402


@functools.lru_cache(maxsize=1)
def own_pid_view_problem() -> str | None:
    """Why this runner's /proc may not show its own PID namespace (on Linux), or None: /proc/self/status's NSpid must
    be this pid alone. In another namespace's /proc, a pid this runner read names another process, or none, and a
    process that runs can read as gone. Where status cannot be read or has no NSpid (Linux before 4.1), whose view it
    is cannot be shown, as B3's own_view() holds: /proc/self naming this pid can be a coincidence of two namespaces'
    numbers (the fresh reader's audit of the round-65 fix; B3's proc_blind records it)."""
    if not LINUX:
        return None
    try:
        status = Path("/proc/self/status").read_text(errors="replace")
    except OSError as e:
        return f"this runner's /proc cannot show whose PID view it is ({e!r})"
    nspid = [line.split()[1:] for line in status.splitlines() if line.startswith("NSpid:")]
    if not nspid:
        return "this runner's /proc shows no NSpid, so whose PID view it is cannot be shown"
    if nspid[0] == [str(os.getpid())]:
        return None
    return f"this runner's /proc is not its own PID view (it shows {' '.join(nspid[0])} for pid {os.getpid()})"


def own_pid_view(why: str | None = None) -> None:
    """Every read of this runner's pids in /proc (alive(), gone_within(), pgrep, a /proc/<pid> file) asks first: where
    the view is not this runner's own, the test that reads skips, or fails with HOLDSHORT_REQUIRE_PIDNS=1. So does
    each test whose expected outcome rests on production's own reading of /proc (C11, R1, R2, R8, R10, R13, R16:
    production then refuses its foreign view, as it should, and those tests failed without a cause; the fresh reader of
    cf6ac7d). Only those tests: the rest run whatever the view (GPT's sixty-fifth review: a skip of the whole module
    also skipped tests that read no pid, the pin of production's group flag among them). A case program's own reads
    (REUSE's alive()) are asked in the case's process, which reports WHY (GroupIdReuse.case())."""
    why = why or own_pid_view_problem()
    if why:
        if os.environ.get("HOLDSHORT_REQUIRE_PIDNS") == "1":
            raise AssertionError(f"HOLDSHORT_REQUIRE_PIDNS=1, but {why}")
        raise unittest.SkipTest(f"this test reads pids in /proc: {why}")


def subreaper_needed() -> None:
    """On Linux, a test whose expected cleanup rests on production's keeper being a child subreaper asks this first:
    where a sandbox refuses that (PR_SET_CHILD_SUBREAPER), production reports the cleanup it cannot verify, as it
    should, and the test skips with the reason, or fails with HOLDSHORT_REQUIRE_SECCOMP=1, as B1 does."""
    def cannot(why: str) -> None:
        if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
            raise AssertionError(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
        raise unittest.SkipTest(why)
    if LINUX:
        if not SUBREAPER:  # asked once: a refusal lasts for this process, and each probe starts up to two Pythons
            GroupIdReuse().need_subreaper((), SUBREAPER.append)
            SUBREAPER.append(None)
        if SUBREAPER[0]:
            cannot(SUBREAPER[0])


SUBREAPER: list[str | None] = []  # subreaper_needed's answer once asked: why not, or None


def fd_links_problem() -> str | None:
    """Why this runner's /proc cannot show the file a descriptor names (/proc/self/fd), or None where it can: what
    hide_from_proc reads a descriptor's file, and walks a name, by. Both hidden rows ask it; the "hidden" row asks
    only this, not own_pid_view(), since it reads no pid (the break test of 5768d51, H3: with another PID namespace's
    /proc it skipped, and it works there), and the outside row asks it too (the break test of 722941b, H7)."""
    try:
        fd = os.open("/", getattr(os, "O_PATH", os.O_RDONLY))
    except OSError as e:
        return f"/ cannot be opened to read its descriptor's file ({e!r})"
    try:
        seen = os.readlink(f"/proc/self/fd/{fd}")
    except OSError as e:
        return f"/proc/self/fd cannot show a descriptor's file ({e!r})"
    finally:
        os.close(fd)
    return None if seen == "/" else f"/proc/self/fd shows {seen!r} for a descriptor of /"


STAT_STATES = "RSDZTtWXxKPI"  # proc(5): every state a kernel has shown in /proc/<pid>/stat


def parse_stat(text: str, pid: int | None = None) -> tuple[str, int, int]:
    """One /proc/<pid>/stat record (or a task's), read strictly, as (state, parent, start time) (GPT's seventieth
    review, F5: each reader took the field it needed from a record it did not check, so a record cut right after a
    zombie's state read as an end, a start time that is not a number as another process, and a record cut short as a
    running one): a positive pid (PID, if given), " (", the name up to the last ")", exactly one space, then at least
    the 50 fields Linux has given since 3.5, the first one state letter proc(5) lists and every other an integer, the
    parent and the start time not negative (GPT's seventy-first review, F6: a negative start time, or a record without
    the space after the name, was accepted). Anything else raises ValueError: a damaged record is never read as an
    end, nor as another process. A record well formed but false cannot be told from a true one here."""
    head, close, rest = text.rpartition(")")
    opened = head.find(" (")
    number = head[:opened] if opened > 0 else ""
    if (not close or not (number.isascii() and number.isdigit()) or int(number) <= 0
            or (pid is not None and int(number) != pid) or rest[:1] != " " or rest[1:2].isspace()):
        raise ValueError(f"not a /proc/<pid>/stat record: {text!r}")
    fields = rest.split()
    if len(fields) < 50 or len(fields[0]) != 1 or fields[0] not in STAT_STATES:
        raise ValueError(f"not a /proc/<pid>/stat record: {text!r}")
    for field in fields[1:]:
        digits = field[1:] if field[:1] == "-" else field
        if not (digits.isascii() and digits.isdigit()):
            raise ValueError(f"not a /proc/<pid>/stat record: {text!r}")
    if int(fields[1]) < 0 or int(fields[19]) < 0:
        raise ValueError(f"not a /proc/<pid>/stat record: {text!r}")
    return fields[0], int(fields[1]), int(fields[19])


def stat_malformations(text: str) -> dict[str, str]:
    """The tests' structured stand-ins for a damaged /proc/<pid>/stat, each made from the real record TEXT, and each
    one parse_stat() refuses (GPT's seventieth review, F5), beside the garbage string and the refused read."""
    head, _, rest = text.rpartition(")")
    fields = rest.split()
    number, name = head.split(" (", 1)

    def changed(index: int, value: str) -> str:
        return f"{head}) {' '.join([*fields[:index], value, *fields[index + 1:]])}\n"
    return {"truncated after Z": f"{head}) Z",
            "truncated state": f"{head}) ",
            "unknown state": changed(0, "?"),
            "nonnumeric start time": changed(19, "x"),
            "nonnumeric field": changed(11, "x"),  # utime: neither the parent nor the start time
            "too few fields": f"{head}) {' '.join(fields[:30])}\n",  # the start time there: only the count refuses it
            "another pid": f"{int(number) + 1} ({name}) {' '.join(fields)}\n",
            # GPT's seventy-first review, F6: well formed but for a negative start time or parent, or the space after
            # the name
            "negative start time": changed(19, "-" + fields[19]),
            "negative parent": changed(1, "-" + fields[1]),
            "no space after the name": f"{head}){' '.join(fields)}\n"}


# the same source for the case program and B3's reaper: these definitions' own text (one parser, not a copy of it)
STAT_PARSER = (f"STAT_STATES = {STAT_STATES!r}\n" + inspect.getsource(parse_stat) + inspect.getsource(stat_malformations))


def pid_key(key) -> bool:
    """Whether KEY names a process: a positive pid, as a number (not a bool) or as the ASCII digits JSON sends it as.
    B3's census keys its unreadable map by pid; any other key is a census not taken ("census", "/proc") or malformed,
    never a clean report's (b3_unclean), and B3's reaper keeps every such key whatever it cuts (capped: GPT's
    seventy-eighth review, F5). The reaper's own source holds this function's (PID_KEY)."""
    if isinstance(key, bool):
        return False
    if isinstance(key, int):
        return key > 0
    return isinstance(key, str) and key.isascii() and key.isdigit() and int(key) > 0


PID_KEY = inspect.getsource(pid_key)


def alive(pid: int) -> bool:
    """True while the process exists and is not a zombie (a process whose main thread ended while another thread runs
    is alive). On Linux, read from /proc: only an entry shown gone (ENOENT; ESRCH, for one that ends while it is read)
    is "not alive". Any other error, and a stat that does not parse, fails the test that asked: it is never read as an
    end (the class check of GPT's sixty-ninth review, F3: test_watchdog_containment's alive(), which this file used,
    took every error for one, so a test that a process ended could pass while it ran). Elsewhere, that file's alive()
    (os.kill(pid, 0), then ps)."""
    own_pid_view()
    if not LINUX:
        return _alive(pid)

    def read(path: str) -> str | None:
        try:
            return Path(path).read_text()
        except (FileNotFoundError, ProcessLookupError):
            return None
        except OSError as e:
            raise AssertionError(f"whether process {pid} runs cannot be established: {path}: {e!r}") from e

    def state(text: str, path: str, number: int) -> str:  # parse_stat(): a damaged record is never read as an end
        try:
            return parse_stat(text, number)[0]
        except ValueError as e:
            raise AssertionError(f"whether process {pid} runs cannot be established: {path} does not parse: "
                                 f"{text!r}") from e

    stat = read(f"/proc/{pid}/stat")
    if stat is None:
        return False
    if state(stat, f"/proc/{pid}/stat", pid) != "Z":
        return True
    # Z is the main thread's state: a process whose main thread ended while another thread runs is still alive
    try:
        tasks = os.listdir(f"/proc/{pid}/task")
    except (FileNotFoundError, ProcessLookupError):
        return False
    except OSError as e:
        raise AssertionError(f"whether process {pid} runs cannot be established: /proc/{pid}/task: {e!r}") from e
    for tid in tasks:
        task = read(f"/proc/{pid}/task/{tid}/stat")
        if task is not None and state(task, f"/proc/{pid}/task/{tid}/stat", int(tid)) not in "ZX":
            return True
    return False


def gone_within(pid: int, seconds: float) -> bool:
    """Whether the process is shown ended (alive(), above) within SECONDS."""
    deadline = time.monotonic() + seconds
    while alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def wait_for(path: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return path.exists()


class Crash(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="wd-crash-"))
        (self.dir / "tree.py").write_text(TREE, encoding="utf-8")
        self.state = self.dir / "state.json"
        self.pids: list[int] = []
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=30)
        for pid in self.pids:
            kill_quietly(pid)
        shutil.rmtree(self.dir, ignore_errors=True)

    def start(self, task: str, timeout: float, cmd: list[str], name: str = "first",
              record: tuple[Path, Path] | None = None, ack: Path | None = None) -> subprocess.Popen:
        """The watchdog, started as `python host_watchdog.py` with this runner's own interpreter. With RECORD or ACK, its
        environment has the recording hook's variable (recording_hook: GPT's seventy-first review, F2), which writes
        each of production's kills through a pidfd to RECORD's first file, and every pidfd call the watchdog's keeper
        makes to its second (the watchdog and its keeper each started as production starts them: GPT's sixty-ninth
        review, F1), and marks ACK once the watchdog has taken the keeper's report of the command (ACK_REPORT; its
        F2)."""
        out = open(self.dir / f"{name}.out", "wb")
        self.addCleanup(out.close)
        env = None
        if record or ack:
            hook = record_env(self)
            plan: dict = {os.path.realpath(TOOL): {}}
            if record:
                for f in record:
                    f.write_text("")
                plan[os.path.realpath(TOOL)]["kills"], plan[REAL_KEEPER] = str(record[0]), {"calls": str(record[1])}
            if ack:
                ack.unlink(missing_ok=True)
                plan[os.path.realpath(TOOL)]["ack"] = str(ack)
            env = dict(os.environ, HOLDSHORT_RECORD=json.dumps(plan), **hook)
        p = subprocess.Popen([sys.executable, str(TOOL), "--task-id", task, "--state", str(self.state), "--timeout", str(timeout),
                              "--escalation-out", str(self.dir / f"{name}.esc.json"), "--", *cmd], stdout=out,
                             stderr=subprocess.STDOUT, env=env)
        self.procs.append(p)
        return p

    def run_once(self, task: str, cmd: list[str], name: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), "--task-id", task, "--state", str(self.state), "--timeout", "30",
                               "--escalation-out", str(self.dir / f"{name}.esc.json"), "--", *cmd],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)

    def tree(self, mode: str) -> list[str]:
        return [sys.executable, str(self.dir / "tree.py"), str(self.dir), mode]

    def pids_of_tree(self) -> tuple[int, int]:
        self.assertTrue(wait_for(self.dir / "grandchild.pid", 30), "the tree never started")
        child, grand = int((self.dir / "child.pid").read_text()), int((self.dir / "grandchild.pid").read_text())
        self.pids += [child, grand]
        return child, grand

    def kill_hard(self, p: subprocess.Popen) -> None:
        if WINDOWS:
            p.kill()  # TerminateProcess: no handler runs
        else:
            os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=30)

    def crash(self, mode: str) -> tuple[int, int]:
        p = self.start("crash", 120, self.tree(mode))
        child, grand = self.pids_of_tree()
        self.kill_hard(p)
        return child, grand

    def test_c1_a_killed_watchdog_leaves_no_command_running(self):
        child, grand = self.crash("plain")
        self.assertTrue(gone_within(child, 10), f"the command {child} survived its supervisor")
        self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} survived its supervisor")

    def signal_watchdog(self, sig: int) -> None:
        p = self.start("crash", 120, self.tree("plain"))
        child, grand = self.pids_of_tree()
        os.kill(p.pid, sig)
        p.wait(timeout=30)
        self.assertTrue(gone_within(child, 10), f"the command {child} survived its supervisor's {sig!r}")
        self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} survived its supervisor's {sig!r}")
        r = self.run_once("crash", [sys.executable, "-c", "print('again')"], "second")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("supervisor interrupted", json.loads(self.state.read_text(encoding="utf-8"))["terminal_reason"])

    @unittest.skipIf(WINDOWS, "POSIX signals")
    def test_c1b_sigterm_to_the_watchdog_leaves_no_command_running(self):
        self.signal_watchdog(signal.SIGTERM)

    @unittest.skipIf(WINDOWS, "POSIX signals")
    def test_c1b_sigint_to_the_watchdog_leaves_no_command_running(self):
        self.signal_watchdog(signal.SIGINT)

    @unittest.skipUnless(LINUX, "a descendant outside the process group is found only through the Linux subreaper")
    def test_c2_linux_a_killed_watchdog_leaves_no_escaped_descendant(self):
        subreaper_needed()
        _, grand = self.crash("setsid")
        self.assertTrue(gone_within(grand, 10), f"the setsid grandchild {grand} survived its supervisor")

    def test_c3_after_a_crash_the_task_is_stopped_not_launched_again(self):
        self.crash("plain")
        marker = self.dir / "ran-again"
        r = self.run_once("crash", [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"], "second")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(marker.exists(), "the task was launched again after an interrupted attempt")
        pkg = json.loads((self.dir / "second.esc.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["status"], "blocked")
        self.assertIn("supervisor interrupted", pkg["reason"])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn("supervisor interrupted", state["terminal_reason"])
        self.assertNotIn("in_flight", state)
        # and it stays stopped: a third invocation refuses too, from the terminal reason
        again = self.run_once("crash", [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"], "third")
        self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
        self.assertFalse(marker.exists())

    def test_c4_a_second_supervisor_on_a_running_task_refuses(self):
        done, go, running = self.dir / "first-done", self.dir / "go", self.dir / "first-running"
        # the first command says it is running, then waits until the test says go, after the second invocation returned
        # (no race with Windows' lock retry window); it gives up after 60 s so that a failing test still ends
        first = self.start("shared", 120, [sys.executable, "-c",
                                           f"import os, time\nopen({str(running)!r}, 'w').write('yes')\n"
                                           f"for _ in range(1200):\n    if os.path.exists({str(go)!r}): break\n"
                                           f"    time.sleep(0.05)\nopen({str(done)!r}, 'w').write('ok')"])
        # the second supervisor starts only once the first one's command is running (GPT review of #164: the state
        # file appears before the launch, so waiting for it could test a supervisor that had not launched yet)
        self.assertTrue(wait_for(running, 30), "the first supervisor's command never started")
        marker = self.dir / "second-ran"
        r = self.run_once("shared", [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"], "second")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("another supervisor", r.stderr)
        self.assertFalse(marker.exists(), "the second supervisor launched the task")
        go.write_text("go")
        self.assertEqual(first.wait(timeout=120), 0)
        self.assertTrue(done.exists())
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual([h["outcome"] for h in state["history"]], ["success"])
        self.assertNotIn("in_flight", state)
        self.assertNotIn("terminal_reason", state)

    def test_c5_a_normal_exit_still_leaves_a_detached_child_running(self):
        p = self.start("detach", 60, self.tree("detach"))
        self.assertEqual(p.wait(timeout=60), 0, (self.dir / "first.out").read_text(encoding="utf-8", errors="replace"))
        _, grand = self.pids_of_tree()
        time.sleep(1)
        self.assertTrue(alive(grand), "a normal exit killed a detached background child (a behaviour change)")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual([h["outcome"] for h in state["history"]], ["success"])
        self.assertNotIn("in_flight", state)

    def run_flagged(self, task: str, cmd: list[str], name: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(TOOL), "--task-id", task, "--state", str(self.state), "--timeout", "60",
                               "--cleanup-on-exit", "--escalation-out", str(self.dir / f"{name}.esc.json"), "--", *cmd],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)

    def after_exit_line(self, r: subprocess.CompletedProcess) -> str:
        lines = [x for x in r.stderr.splitlines() if "after the command exited" in x]
        self.assertEqual(len(lines), 1, r.stdout + r.stderr)
        return lines[0]

    def test_c9_cleanup_on_exit_ends_a_background_child_left_in_the_group(self):
        subreaper_needed()
        r = self.run_flagged("reap", self.tree("detach"), "first")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, grand = self.pids_of_tree()
        self.assertTrue(gone_within(grand, 10), f"--cleanup-on-exit left the background child {grand} running")
        line = self.after_exit_line(r)
        if sys.platform == "darwin":
            self.assertIn("cleanup not verified (members of the command's process group were left and killed", line)
        else:
            self.assertIn("processes left running were killed, cleanup verified", line)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual([h["outcome"] for h in state["history"]], ["success"])
        self.assertNotIn("in_flight", state)

    @unittest.skipIf(WINDOWS, "setsid is POSIX")
    def test_c10_cleanup_on_exit_and_a_background_child_that_left_the_group(self):
        subreaper_needed()
        r = self.run_flagged("reap", self.tree("detach-setsid"), "first")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _, grand = self.pids_of_tree()
        line = self.after_exit_line(r)
        if LINUX:
            self.assertTrue(gone_within(grand, 10), f"the setsid background child {grand} survived --cleanup-on-exit")
            self.assertIn("processes left running were killed, cleanup verified", line)
        else:  # macOS cannot see it: the report must not claim it
            self.assertIn("cleanup not verified (no member of the command's process group that the keeper can signal was left", line)
            self.assertNotIn("verified,", line.replace("not verified", ""))

    def test_c11_cleanup_on_exit_when_nothing_is_left(self):
        own_pid_view()  # what production does here rests on its own /proc being its PID view (_proc_is_ours)
        subreaper_needed()
        for code, rc, name in (("print('done')", 0, "ok"), ("import sys; sys.exit(1)", 1, "failed")):
            with self.subTest(name):
                self.state.unlink(missing_ok=True)
                r = self.run_flagged(f"reap-{name}", [sys.executable, "-c", code], name)
                self.assertEqual(r.returncode, rc, r.stdout + r.stderr)  # the command's outcome, as without the flag
                line = self.after_exit_line(r)
                if sys.platform == "darwin":
                    self.assertIn("cleanup not verified (no member of the command's process group that the keeper can signal was left", line)
                else:
                    self.assertIn("nothing was left running, verified", line)

    def test_c5_has_no_cleanup_line_without_the_flag(self):
        r = self.run_once("plain", [sys.executable, "-c", "print('done')"], "plain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("after the command exited", r.stderr)

    def run_direct(self, code: str) -> dict:
        """host_execution.run on `python -c code`, in a child process (the run makes its caller a subreaper)."""
        probe = ("import json, sys; sys.path.insert(0, sys.argv[1]); import host_execution as he; "
                 "r = he.run([sys.executable, '-c', sys.argv[2]], 30); "
                 "print(json.dumps({'rc': r.returncode, 'out': r.stdout, 'err': r.stderr, 'timed_out': r.timed_out}))")
        done = subprocess.run([sys.executable, "-c", probe, str(ROOT / "tools"), code], capture_output=True, text=True,
                              timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_c6_the_keeper_is_invisible_in_the_result(self):
        r = self.run_direct("import sys; print('to out'); print('to err', file=sys.stderr); sys.exit(7)")
        self.assertEqual((r["rc"], r["out"], r["err"], r["timed_out"]), (7, "to out\n", "to err\n", False))
        if WINDOWS:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            r = self.run_direct(f"import os; os.kill(os.getpid(), {int(sig)})")
            self.assertEqual((r["rc"], r["out"], r["err"]), (-sig, "", ""), sig.name)
        r = self.run_direct("import os; print(os.getpgrp() == os.getpid(), os.getsid(0) == os.getpid())")
        self.assertEqual(r["out"], "True True\n", "the command no longer leads its own session and process group")
        for sig in (signal.SIGINT, signal.SIGHUP):
            r = self.run_direct(f"import os, signal, time; signal.signal({int(sig)}, signal.SIG_IGN); "
                                f"os.killpg(os.getpgrp(), {int(sig)}); time.sleep(0.5); print('survived')")
            self.assertEqual((r["rc"], r["out"], r["timed_out"]), (0, "survived\n", False), sig.name)

    def test_c6_the_command_sees_the_supervisors_environment(self):
        env = {"PATH": os.environ.get("PATH", ""), "LANG": "C", "PYTHONCOERCECLOCALE": "0"}
        if WINDOWS:
            env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
        show = "import os; print(sorted((k, v) for k, v in os.environ.items() if k.startswith(('LC_', 'LANG', 'PYTHON'))))"
        probe = ("import json, subprocess, sys; sys.path.insert(0, sys.argv[1]); import host_execution as he; "
                 "cmd = [sys.executable, '-c', sys.argv[2]]; "
                 "print(json.dumps([he.run(cmd, 30).stdout, subprocess.run(cmd, capture_output=True, text=True).stdout]))")
        done = subprocess.run([sys.executable, "-c", probe, str(ROOT / "tools"), show], capture_output=True, text=True,
                              timeout=120, env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        through_keeper, direct = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(through_keeper, direct)

    def test_c7_a_watchdog_killed_while_a_descendant_holds_the_pipes_leaves_it_dead(self):
        p = self.start("drain", 120, self.tree("orphan"))
        child, grand = self.pids_of_tree()
        self.assertTrue(gone_within(child, 30), "the command never exited")
        time.sleep(0.5)  # the run is now waiting for the pipes the grandchild holds
        self.assertTrue(alive(grand))
        self.kill_hard(p)
        self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} holding the pipes survived its supervisor")

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_c8_a_killed_keeper_stops_the_task_as_outcome_unknown_and_kills_the_command_on_linux(self):
        record = self.dir / "kills.jsonl"  # production's kills through a pidfd, as the watchdog made them (Linux)
        keeper_log = self.dir / "keeper-calls.jsonl"  # and every pidfd call its keeper made, as it made it
        taken = self.dir / "report-taken"  # the watchdog has taken the keeper's report of the command
        p = self.start("keeper", 120, self.tree("plain"), record=(record, keeper_log) if LINUX else None, ack=taken)
        child, grand = self.pids_of_tree()
        # the keeper is killed only once the watchdog has taken its report of the command (GPT's sixty-ninth review, F2:
        # it was killed once the command ran, and could be killed before it reported, which leaves production on
        # another path than the one this test checks), within 30 s, or the test fails
        self.assertTrue(wait_for(taken, 30), "the watchdog did not take the keeper's report of the command within 30 s")
        own_pid_view()  # pgrep reads this runner's pids in /proc
        keepers = subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()
        self.assertEqual(len(keepers), 1, f"the watchdog should have one child, its keeper: {keepers}")
        os.kill(int(keepers[0]), signal.SIGKILL)
        self.assertEqual(p.wait(timeout=60), 2, (self.dir / "first.out").read_text(encoding="utf-8", errors="replace"))
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn("outcome unknown", state["terminal_reason"])
        self.assertNotIn("in_flight", state)
        if not LINUX:  # macOS: no pidfd shows that the group id is still the command's, so nothing is sent
            self.assertIn("nothing was signalled", state["terminal_reason"])
            self.assertTrue(alive(child) and alive(grand), "on macOS the supervisor signalled the command's group")
            return
        # what the supervisor's kill of the command through the keeper's pidfd was answered, as the watchdog made it
        # (the recording hook): what production must report, and do, comes from those answers (GPT's
        # sixty-seventh review: they were asked of a stand-in in another process, with calls production does not make).
        # The record starts with the watchdog's own command line and pid: production's, as this test started it (GPT's
        # sixty-ninth review, F1: it was started as a wrapper of the test's)
        kills = [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
        self.assertTrue(kills and dict(kills[0], argv=as_here(kills[0].get("argv"))) == {"argv": list(map(str, p.args)), "pid": p.pid,
                                                "sitecustomize": startup_sitecustomize(p.args[0], "watchdog")},
                        f"the watchdog was not started as production's command, or its record does not say so: "
                        f"{kills[:1]} {p.args}")
        kills = kills[1:]
        command = [k for k in kills if k["kill"] == "_signal_command_group"]
        self.assertEqual(len(command), 1, f"production's kill of the command was not made once: {kills}")
        # what the keeper itself opened, from its own record (GPT's sixty-eighth review, F1: a later open of the command,
        # in another process, stood for it): production was given the command's pidfd exactly where the keeper opened
        # one, and the keeper's own exactly where the keeper opened its own
        keeper_record = [json.loads(line) for line in keeper_log.read_text().splitlines()] if keeper_log.exists() else []
        own, opened = keeper_opened(keeper_record, child, int(keepers[0]), p.args[0], self.tree("plain"))
        self.assertEqual(command[0]["fd"] is not None, opened == "ok",
                         f"the keeper's open of the command was answered {answered(opened)}, and production was given "
                         f"{command[0]['fd']}: {kills} {keeper_record}")
        self.assertTrue(all((k["fd"] is not None) == (own == "ok") for k in kills if k["kill"] == "_kill_keeper_group"),
                        f"the keeper's open of its own pidfd was answered {answered(own)}: {kills} {keeper_record}")
        reach, why = command_kill_expected(command[0], pid=child)
        self.assertIn(reach, ("sent", "command", "denied", "error", "unavailable"), kills)  # the command still ran
        if reach in REFUSED_KILL_WORDS:  # refused: production says so; then an identified unmet prerequisite, a skip,
            # or a failure with HOLDSHORT_REQUIRE_SECCOMP=1
            self.assertIn(REFUSED_KILL_WORDS[reach], state["terminal_reason"])
            if why is None:  # an errno that is no identified refusal (PIDFD_REFUSALS): never a prerequisite (F5)
                self.fail(f"production's kill of the command failed with no identified refusal: {command[0]}")
            if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
                self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
            self.skipTest(why)
        if reach == "unavailable":  # no pidfd of the command reached production, as the keeper's own open of it was
            # refused, or its Python has no pidfd_open (above): nothing is sent, and the reason says so
            self.assertIn("nothing was signalled", state["terminal_reason"])
            self.assertTrue(alive(child), "nothing was signalled, yet the command is gone")
            if LINUX:  # on Linux an unmet prerequisite, once the checks above have run: the kill this test is named
                # for was not made, so it skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1, as pidfds_unusable says
                # (the break test of 77f09aa, H2: it passed here, in strict mode too); elsewhere (macOS: no pidfd)
                # this is the platform's own outcome, and passes
                why = ("the keeper's Python has no pidfd_open" if opened == "missing" else
                       f"the keeper's pidfd_open of the command was refused here: {answered(opened)}")
                if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
                    self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
                self.skipTest(why)
            return
        self.assertTrue(gone_within(child, 10), f"the command {child} survived its keeper")
        if reach == "sent":  # Linux 6.9 or later: the command's group, through its pidfd
            self.assertIn("SIGKILL was sent to the command's process group", state["terminal_reason"])
            self.assertIn("that every member died was not checked", state["terminal_reason"])
            self.assertTrue(gone_within(grand, 10), f"the grandchild {grand} survived its keeper")
        else:  # an older kernel: the command alone, never its group id; the grandchild in its group is left, and named
            self.assertIn("SIGKILL was sent to the command itself", state["terminal_reason"])
            time.sleep(0.5)
            self.assertTrue(alive(grand), "before Linux 6.9 the supervisor reached the command's group")


    # T1 to T4: a process whose main thread ended while another of its threads runs (see the module docstring)
    def thread_exit_ok(self) -> None:
        if not LINUX or os.uname().machine not in ("x86_64", "aarch64"):
            self.skipTest("the main thread is ended alone through the Linux exit system call (x86_64, aarch64)")
        own_pid_view()  # the tree's thread-exit modes wait for their own /proc/<pid>/stat to show Z

    def fresh_tree_files(self) -> None:
        self.state.unlink(missing_ok=True)
        for name in ("child.pid", "grandchild.pid"):
            (self.dir / name).unlink(missing_ok=True)

    def test_t1_a_timeout_ends_a_process_whose_main_thread_ended(self):
        self.thread_exit_ok()
        for mode in ("plain-thread-exit", "setsid-thread-exit"):
            with self.subTest(mode):
                if mode.startswith("setsid"):  # outside the command's group: only a subreaper finds it
                    subreaper_needed()
                self.fresh_tree_files()
                r = subprocess.run([sys.executable, str(TOOL), "--task-id", f"t1-{mode}", "--state", str(self.state),
                                    "--timeout", "3", "--escalation-out", str(self.dir / f"t1-{mode}.esc.json"), "--",
                                    *self.tree(mode)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                child, grand = self.pids_of_tree()
                self.assertTrue(gone_within(grand, 10), f"the timeout left {grand}, whose main thread had ended, running")
                self.assertTrue(gone_within(child, 10), f"the timeout left the command {child} running")
                self.assertNotIn("cleanup FAILED", r.stdout + r.stderr)

    def test_t2_cleanup_on_exit_ends_a_process_whose_main_thread_ended(self):
        self.thread_exit_ok()
        subreaper_needed()
        for mode in ("detach-thread-exit", "detach-setsid-thread-exit"):
            with self.subTest(mode):
                self.fresh_tree_files()
                r = self.run_flagged(f"t2-{mode}", self.tree(mode), mode)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                _, grand = self.pids_of_tree()
                self.assertTrue(gone_within(grand, 10), f"--cleanup-on-exit left {grand}, whose main thread had ended")
                self.assertIn("processes left running were killed, cleanup verified", self.after_exit_line(r))

    def test_t3_a_killed_watchdog_ends_a_process_whose_main_thread_ended(self):
        self.thread_exit_ok()
        for mode in ("plain-thread-exit", "setsid-thread-exit"):
            with self.subTest(mode):
                if mode.startswith("setsid"):  # outside the command's group: only a subreaper finds it
                    subreaper_needed()
                self.fresh_tree_files()
                child, grand = self.crash(mode)
                self.assertTrue(gone_within(grand, 10), f"{grand}, whose main thread had ended, survived its supervisor")
                self.assertTrue(gone_within(child, 10), f"the command {child} survived its supervisor")

    def test_t4_the_scan_counts_a_process_whose_main_thread_ended_and_still_skips_a_zombie(self):
        self.thread_exit_ok()
        import host_execution as he
        p = subprocess.Popen(self.tree("plain-thread-exit"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        _, grand = self.pids_of_tree()
        own_pid_view()  # its /proc/<pid> files are this runner's pids'
        stat = Path(f"/proc/{grand}/stat").read_text()
        self.assertEqual(parse_stat(stat, grand)[0], "Z")  # what /proc/<pid>/stat shows of it
        self.assertTrue(alive(grand))
        self.assertNotEqual(he._proc_stat(grand)[0], "Z")
        self.assertIn(grand, he._descendants(he._proc_table(), p.pid, set()))
        z = subprocess.Popen([sys.executable, "-c", "pass"])  # a real zombie until it is waited for
        self.procs.append(z)
        deadline = time.monotonic() + 10
        while (he._proc_stat(z.pid) or ("?",))[0] != "Z" and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(he._proc_stat(z.pid)[0], "Z", "a real zombie is still a zombie")
        self.assertFalse(alive(z.pid))
        z.wait()

# Python 3.15's lazy imports (PEP 810), in the child programs here whose checks rest on when their imports are made.
# With PYTHON_LAZY_IMPORTS=all (or -X lazy_imports=all), an import a program makes at its top level is deferred to the
# first use of the name it binds, and the 3.15 standard library defers some of its own imports with no setting at all
# (`lazy import`, in site, collections and dataclasses among others). A deferred module is imported, and its top-level
# code run, wherever that first use comes: inside a window a test records, or after B3's case has started refusing
# every import. So with the setting, B3's case refused tempfile, imported at its start and first used once its children
# could run, and failed closed; and CleanupFixes' B3 took the subprocess module's own import-time pidfd check of its
# process (_can_use_pidfd_open), made inside the sweep it recorded, for the sweep's (the follow-up of #179,
# 2026-12-20). The case program (REUSE) and the cleanup probe (CLEANUP_PROBE) call settle_imports() first, before any
# import of their own. Called later, it could not complete their imports: on 3.15.0b4 a deferred `import a.b`, resolved,
# binds a and leaves a.b to its first use, so B3's `import ctypes._layout` was still refused by its guard.
SETTLE_IMPORTS = r'''
def settle_imports():
    """From here on every import this process makes is made where it is written: lazy imports are turned off for the
    rest of this process (mode "normal", and a filter that makes an explicit `lazy import` eager too). Then each lazy
    binding left in a module that sys.modules holds is resolved (getattr on its module, which replaces the binding
    there) until none is left. Called before a program's own imports, that leaves only what the interpreter's startup
    deferred. Two limits: a binding in a namespace sys.modules does not hold (the globals of a wrapper that runs the
    program with runpy) stays deferred, and a deferred `import a.b`, resolved, binds a and leaves a.b unimported. Only
    this process changes: what it starts inherits the environment, and the setting with it, unchanged. Before Python
    3.15 there is nothing to do. A binding whose import fails raises here, as its import would have where it is
    written."""
    import sys, types
    lazy = getattr(types, "LazyImportType", None)
    if lazy is None:
        return
    sys.set_lazy_imports("normal")
    sys.set_lazy_imports_filter(lambda importer, name, fromlist=None: False)
    for _ in range(100):
        pending = [(module, name) for module in list(sys.modules.values())
                   for namespace in (getattr(module, "__dict__", None),) if isinstance(namespace, dict)
                   for name, value in list(namespace.items()) if isinstance(value, lazy)]
        if not pending:
            return
        for module, name in pending:
            getattr(module, name)
    raise ImportError(f"lazy imports still left after 100 rounds: {[(m.__name__, n) for m, n in pending[:5]]}")
'''

PROC_STAT_OWNER = r'''
def proc_stat_owner():
    """The uid that owns this process's /proc/self/stat, and why it is not known (or None). Linux makes the entries
    under /proc/<pid> root's while the process is not dumpable (the directory itself keeps the process's uid): an
    observation of dumpability that does not go through prctl, whose answer an outer policy can make up (0 without
    making the call: SECCOMP_RET_ERRNO with 0) for the getter as well as the setter (GPT's thirty-first review). It is
    read with statx into a buffer filled with 0xFF first, so a statx answered so leaves the buffer as it was and reads
    as no answer, never as root. The owner is required to be root whatever the process's uid: as root (or the root of
    a user namespace) the entries are root's either way, so the check then holds and says nothing, and such a run
    trusts its children; nothing is taken from geteuid(), which a policy can answer with a made-up 0 as well, and
    which then exempted a uid-1000 runner from the check (GPT's thirty-second review). The entry is named through
    /proc/self, which the kernel resolves to the caller, not by getpid(), whose answer a policy can make up too:
    answered with 1, the runner read pid 1's entries (root's) while it stayed dumpable, a child traced it, and B3
    passed (the break test of 4c109ee, H3). In a user namespace that does not map root (bubblewrap, a Nix build
    sandbox, unshare --user --map-current-user), a non-dumpable process's entries read as the overflow uid (65534),
    not root, so B3 skips there, or fails with HOLDSHORT_REQUIRE_SECCOMP=1, though the runner and the case are not
    dumpable (the break test of 4c109ee, H1). That fails closed, and CI's runs, in the initial user namespace, read
    root; telling the overflow uid from a dumpable process's own uid is not attempted."""
    import ctypes, platform, struct
    nr = {"x86_64": 332, "aarch64": 291}.get(platform.machine())  # statx
    if nr is None:
        return None, f"no statx number known for {platform.machine()}"
    libc = ctypes.CDLL(None, use_errno=True)
    buf = ctypes.create_string_buffer(b"\xff" * 256, 256)  # struct statx: stx_mask at 0, stx_uid at 20
    path = b"/proc/self/stat"
    if libc.syscall(ctypes.c_long(nr), ctypes.c_int(-100), ctypes.c_char_p(path), ctypes.c_int(0),
                    ctypes.c_uint(0x8), buf) != 0:  # AT_FDCWD, no flags, STATX_UID
        return None, f"statx of {path.decode()} failed: {os.strerror(ctypes.get_errno())}"
    mask, uid = struct.unpack_from("=I", buf.raw, 0)[0], struct.unpack_from("=I", buf.raw, 20)[0]
    if mask == 0xFFFFFFFF or not mask & 0x8:  # STATX_UID not filled in: the call did not answer
        return None, f"statx of {path.decode()} returned without filling in its owner"
    return uid, None
'''
exec(PROC_STAT_OWNER)  # the runner's copy; the case's program gets the same source (below)

# Every pidfd call a process makes, recorded as it is made (GPT's sixty-seventh review: what a test expects of a kill
# was asked first, of a stand-in that a policy could tell from production's own target, with calls production does
# not make, and a refusal ended the case before production ran). Installed in a process before production runs there,
# it passes each call through unchanged, and keeps how the call ended; production then makes its own calls on its own
# target, and the tests read what they expect from those calls (command_kill_expected, keeper_kill_expected)
PIDFD_RECORD = r'''
def made_by_subprocess(frame):
    """Whether a pidfd call made from FRAME, past this program's own frames (its __main__: the test's wrappers and its
    case code), was made by the subprocess module itself. From Python 3.15 its import-time check opens a pidfd of this
    process, and Popen.wait() with a timeout opens one of the child it waits for, to poll it; it signals nothing
    through either. Those calls are the standard library's, neither production's nor the test's: the record passes
    them through and does not keep them (the class check of GPT's sixty-eighth review, on Python 3.15: they were
    taken for production's)."""
    while frame is not None and frame.f_globals.get("__name__") == "__main__":
        frame = frame.f_back
    return frame is not None and frame.f_globals.get("__name__") == "subprocess"
def record_pidfd_calls(log=None):
    """From here on, every os.pidfd_open and signal.pidfd_send_signal this process makes is made exactly as asked, and
    returns or raises exactly as the call did; each is also recorded, in order, in the list returned:
    {"call": "pidfd_open", "pid", "self" (the pid is this process's own), "result": "ok" or the errno, "fd" once
    opened}; {"call": "pidfd_send_signal", "fd", "target" (the pid the pidfd names in /proc/self/fdinfo before the
    call: -1 once that process is reaped, None where it cannot be read), "signal", "flags", "result": "ok" or the
    errno}. A call this Python lacks is not added, and one that raises anything but OSError is not recorded, nor is an
    open the subprocess module makes itself (made_by_subprocess). With LOG, each record is also written there as it
    is made, a JSON line, for a process that may be killed (the keeper)."""
    import json, os, signal, sys
    calls = []
    def keep(entry):
        calls.append(entry)
        if log is not None:
            with open(log, "a") as out:
                out.write(json.dumps(entry) + "\n")
    def target(fd):
        try:
            with open(f"/proc/self/fdinfo/{fd}") as info:
                for line in info:
                    if line.startswith("Pid:"):
                        return int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return None
    if hasattr(os, "pidfd_open"):
        def pidfd_open(pid, *args, _open=os.pidfd_open, **kwargs):
            if made_by_subprocess(sys._getframe(1)):
                return _open(pid, *args, **kwargs)
            entry = {"call": "pidfd_open", "pid": pid, "self": pid == os.getpid()}
            try:
                fd = _open(pid, *args, **kwargs)
            except OSError as e:
                keep(dict(entry, result=e.errno))
                raise
            keep(dict(entry, result="ok", fd=fd))
            return fd
        os.pidfd_open = pidfd_open
    if hasattr(signal, "pidfd_send_signal"):
        def pidfd_send_signal(fd, sig, *args, _send=signal.pidfd_send_signal, **kwargs):
            entry = {"call": "pidfd_send_signal", "fd": fd, "target": target(fd), "signal": int(sig),
                     "flags": args[1] if len(args) > 1 else kwargs.get("flags", 0)}
            try:
                done = _send(fd, sig, *args, **kwargs)
            except OSError as e:
                keep(dict(entry, result=e.errno))
                raise
            keep(dict(entry, result="ok"))
            return done
        signal.pidfd_send_signal = pidfd_send_signal
    return calls
'''
# The startup hook that records production's keeper (C8, R9, R12's end-to-end case) and C8's watchdog, each started as
# production starts it (GPT's sixty-ninth review, F1: the keeper was started as a file of the test's, which then ran
# host_keeper.py, so its command line was not production's), with this runner's own interpreter (GPT's seventy-first
# review, F2: recording_hook(), below). Only in a process whose script (its argv[0], as a real path) is named in
# HOLDSHORT_RECORD (a JSON map the test sets; -E keeps it, its name not being PYTHON*) does it do anything, and only once
# Python's whole startup is done: its .pth line (RECORD_PTH), read while site reads that directory, imports nothing (os
# and sys, which it names, are site's own, loaded already) and only adds an audit hook; at the first cpython.run_file
# event, which Python raises once site has read every site directory's .pth files and imported sitecustomize, and
# usercustomize where site enables it, just before the script runs, that hook, where HOLDSHORT_RECORD is set, reads this
# file and runs it (RECORD_BOOT), and only then is anything else imported (GPT's seventy-second review, F2: the hook ran
# sitecustomize itself from its .pth, before any later site directory had been read, and a later startup hook could
# replace its wrappers; its seventy-third, F1: this file, json and signal with it, was still run from the .pth, so a
# later .pth or sitecustomize found modules loaded that an unrecorded startup had not). So site reads the same
# directories, runs the same .pth lines and imports the same sitecustomize (and usercustomize), in the same order,
# with the same modules loaded at each later .pth and at the sitecustomize (what the startup test checks); the one
# difference is the audit hook the .pth line adds, whose registration (sys.addaudithook raises an audit event of its
# own) an audit hook added by an earlier .pth can see (GPT's seventy-fourth review, a note). It takes that script's
# entry out of the variable, so
# nothing this process starts inherits it, and records into the entry's files, each a JSON line at a time:
# - "calls": first {"api", "argv", "pid", "sitecustomize"} (whether this Python has the two pidfd calls; this process's
#   command line, from /proc/self/cmdline; its pid; the sitecustomize its Python ran, as a real path, or None), then
#   every pidfd call this process makes, each as it is made (PIDFD_RECORD: each call passed through unchanged);
# - "kills": first {"argv", "pid", "sitecustomize"}, then, for each of production's kills through a pidfd (host_execution's
#   _signal_command_group and _kill_keeper_group, wrapped; host_execution imported here from the script's directory,
#   which the script then imports again, so the same module), the pidfd it was given, every pidfd call made during it,
#   and what it returned;
# - "ack": the mark that the supervisor has taken the keeper's report of the command (ACK_REPORT, below).
# Nothing else is changed: the script then runs as its command line says.
# The supervisor's receipt of the keeper's report of the command (GPT's sixty-ninth review, F2: the command, or the
# test, killed the keeper as soon as the command ran, and the keeper could be killed before it reported the command's
# pid, which leaves production on another path than the one the test checks). Production's report reader
# (host_execution._Reports) is wrapped, each call passed through unchanged; right after the take_fd() that follows a
# report with the command's pid, ACK is written, once (a rename: it is there whole or not at all). Whether a pidfd came
# with the report is not looked at, so a production that drops one is still caught.
ACK_REPORT = r"""
def acknowledge_report(he, ack):
    import os
    real_next, real_take, last = he._Reports.next, he._Reports.take_fd, {}
    def next_report(self, until):
        report = real_next(self, until)
        last[id(self)] = report
        return report
    def take_fd(self):
        fd = real_take(self)
        report = last.pop(id(self), None)  # the report this fd follows, consumed here
        if isinstance(report, dict) and type(report.get("pid")) is int and not os.path.exists(ack):
            try:  # a mark that cannot be written changes nothing production's reader does (GPT's seventieth
                with open(ack + ".part", "w") as out:  # review's notes): it is missing then, and the command's own
                    out.write(str(report["pid"]))  # record, that it saw none, fails the test (KEEPER_KILLER)
                os.rename(ack + ".part", ack)
            except OSError:
                pass
        return fd
    he._Reports.next, he._Reports.take_fd = next_report, take_fd
"""
RECORD_HOOK = PIDFD_RECORD + ACK_REPORT + r"""
import json, os, signal, sys
def own_argv():
    try:
        with open("/proc/self/cmdline", "rb") as f:
            return [a.decode(errors="surrogateescape") for a in f.read().split(b"\0")[:-1]]
    except OSError:
        return list(getattr(sys, "orig_argv", []))
def note(path, entry):
    with open(path, "a") as out:
        out.write(json.dumps(entry) + "\n")
def start(script):
    plan = json.loads(os.environ.get("HOLDSHORT_RECORD") or "{}")
    # by its bytes: a runner in the C locale without UTF-8 mode names a non-ASCII path with escaped bytes, and the keeper
    # (-E, so in UTF-8 mode there) by its characters
    named = [path for path in plan if os.fsencode(path) == os.fsencode(os.path.realpath(script))]
    entry = plan.pop(named[0]) if named else None
    if entry is None:
        return
    if plan:
        os.environ["HOLDSHORT_RECORD"] = json.dumps(plan)
    else:
        del os.environ["HOLDSHORT_RECORD"]
    custom = sys.modules.get("sitecustomize")  # what site imported, as it does unrecorded
    who = {"argv": own_argv(), "pid": os.getpid(),
           "sitecustomize": os.path.realpath(custom.__file__) if getattr(custom, "__file__", None) else None}
    if "calls" in entry:
        note(entry["calls"], dict(who, api={"pidfd_open": hasattr(os, "pidfd_open"),
                                            "pidfd_send_signal": hasattr(signal, "pidfd_send_signal")}))
        record_pidfd_calls(entry["calls"])
    if "kills" in entry or "ack" in entry:
        sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0])))
        try:
            import host_execution as he
        finally:
            del sys.path[0]
    if "ack" in entry:
        acknowledge_report(he, entry["ack"])
    if "kills" in entry:
        note(entry["kills"], who)
        calls = record_pidfd_calls()
        for name in ("_signal_command_group", "_kill_keeper_group"):
            def kill(*args, _name=name, _real=getattr(he, name)):
                fd = args[0].pidfd if _name == "_signal_command_group" else args[2]
                before = len(calls)
                outcome = _real(*args)
                note(entry["kills"], {"kill": _name, "fd": fd, "calls": calls[before:], "outcome": outcome})
                return outcome
            setattr(he, name, kill)
start(SCRIPT)  # the script Python runs, given by the .pth line's audit hook (install_recording_hook)
"""
# the cases (REUSE) whose keeper is recorded: case() gives them the recording hook's variable (Linux)
KEEPER_RECORDED_CASES = ("keeper-killed", "keeper-autoreaped")
# In such a case, production's keeper records its pidfd calls into LOG (emptied here: a case's own record), through the
# hook of the Python this case runs under, which production starts its keeper with (sys.executable)
RECORD_KEEPER = r"""
def record_keeper(he, log):
    open(log, "w").close()
    plan = json.loads(os.environ.get("HOLDSHORT_RECORD") or "{}")
    plan[os.path.realpath(he.KEEPER)] = {"calls": log}
    os.environ["HOLDSHORT_RECORD"] = json.dumps(plan)
"""
REAL_KEEPER = os.path.realpath(ROOT / "tools" / "host_keeper.py")  # the keeper production starts, as a real path
# and as production names it on the keeper's command line (host_execution.KEEPER, from the tools directory this runner
# gives the case program and the watchdog: ROOT is resolved)
PRODUCTION_KEEPER = str(ROOT / "tools" / "host_keeper.py")


# The launch roles whose startup is checked, and the flags each process is started with: production's keeper
# (`python -E -s host_keeper.py ...`), and C8's watchdog (`python host_watchdog.py ...`, as this test starts it). What a
# process must report having loaded at its start (its sitecustomize) is what this runner's own interpreter loads when
# started so (GPT's seventieth review, supplement: a sitecustomize this runner took from its user site or PYTHONPATH is
# not one a -E -s keeper loads)
VENV_ENV = dict(os.environ, PYTHONUTF8="1")  # venv writes its path as UTF-8, and fails on one it holds as escaped bytes
LAUNCH_ROLES = {"keeper": ("-E", "-s"), "watchdog": ()}
STARTUPS: dict[tuple[str, str], str | None] = {}  # (interpreter, role): the sitecustomize it loads so, as a real path
SITECUSTOMIZE_PROBE = ("import json, os, sys\n"
                       "m = sys.modules.get('sitecustomize')\n"
                       "print(json.dumps(os.path.realpath(m.__file__) if getattr(m, '__file__', None) else None))\n")


def startup_sitecustomize(python: str, role: str) -> str | None:
    """The sitecustomize (a real path, or None) a process of ROLE started with PYTHON must report having run at its
    start: what PYTHON loads when started with that role's flags, asked of it once, with this runner's environment
    without the recording hook's variables."""
    if (python, role) not in STARTUPS:
        env = {k: v for k, v in os.environ.items()
               if k != "HOLDSHORT_RECORD" and not k.startswith("HOLDSHORT_RECORD_HOOK_")}
        done = run_bounded([python, *LAUNCH_ROLES[role], "-c", SITECUSTOMIZE_PROBE], capture_output=True, text=True,
                              timeout=60, env=env, check=False)
        if done.returncode != 0:
            raise AssertionError(f"the startup probe failed under {python} ({done.returncode}): {done.stderr[-2000:]}")
        STARTUPS[(python, role)] = json.loads(done.stdout.strip().splitlines()[-1])
    return STARTUPS[(python, role)]


# How the processes production starts are recorded (GPT's seventy-first review, F2: they ran under a second interpreter,
# a virtual environment of this one, whose context was compared with this runner's by a probe, and a difference the
# probe did not ask about, such as a policy acting only in the recorded keeper, still turned a refusal there into a skip
# or an "unavailable" taken as production's). They now run this runner's own interpreter (sys.executable), exactly as
# production starts them, with production's flags, environment and startup: there is no second interpreter to compare.
# The hook is a .pth file in this interpreter's own site-packages (read at every start, -E -s included), written for
# this run alone and removed at its exit. Its one line (RECORD_PTH) does nothing unless the process's environment has
# this run's own variable, HOLDSHORT_RECORD_HOOK_<token> (-E keeps it, its name not being PYTHON*), whose value is the
# hook's file (RECORD_HOOK, beside it); then it only adds an audit hook, which at the script's start, and only where
# HOLDSHORT_RECORD is set, runs that file (RECORD_BOOT), which records only in a process that HOLDSHORT_RECORD names.
# Every other process of this interpreter, another run's included, finds no such variable. The run's three files
# (zzzz_holdshort_record_<token>.lock, .pth and .hook; the token random) sort after any other .pth, and are owned by the
# lock: the run holds it locked (flock) for its whole life, made under a temporary name, locked, and only then renamed
# into place, so that no sweep finds it unlocked while its owner lives. A run killed before its exit leaves them, and a
# later run removes them only once it can take that lock itself, without waiting: never from a pid or a start time,
# which name a process only in their own PID namespace and boot (GPT's seventy-second review, F3: a live run of another
# PID namespace, sharing this interpreter, was taken for gone, and its hook removed). What it cannot remove is said, not
# ignored. Where the hook's files cannot be made (EROFS, EACCES or EPERM: a read-only or closed site-packages), the
# tests that record skip with that reason, or fail with HOLDSHORT_REQUIRE_SECCOMP=1; where anything else goes wrong,
# a process of this interpreter started -E -s not recorded through the installed hook included, they fail, whatever
# the flag (GPT's seventy-second review, F4). They never run another interpreter.
RECORD_LOCK = re.compile(r"zzzz_holdshort_record_([0-9a-f]{16})\.lock")
PART_NAME = ".holdshort_record_{token}.part"  # a claim's temporary lock file, until its rename (claim_hook)
RECORD_PART = re.compile(r"\.holdshort_record_([0-9a-f]{16})\.part")
# The .pth line, which site runs while it reads that directory: with this run's variable set, an audit hook and nothing
# else (os and sys are site's own, loaded already: nothing is imported), which, at the first cpython.run_file and only
# where HOLDSHORT_RECORD is set, runs RECORD_BOOT with the hook's file (HOOK) and the script's path (SCRIPT); once
RECORD_PTH = ("import os, sys; (_hook := os.environ.get({variable})) and sys.addaudithook(lambda event, args, "
              "_hook=_hook, _done=[], _os=os: event == 'cpython.run_file' and not _done and not _done.append(1) and "
              "'HOLDSHORT_RECORD' in _os.environ and exec({boot}, {{'__name__': 'holdshort_record', 'HOOK': _hook, "
              "'SCRIPT': args[0]}}))\n")
RECORD_BOOT = ("with open(HOOK, 'rb') as f:  # its file closed before it runs\n"
               "    code = compile(f.read(), HOOK, 'exec')\n"
               "exec(code, globals())\n")
RECORDINGS: dict[str, dict] = {}  # each interpreter's hook once asked for: variable, value (its file), pth, hook,
# lock_path, lock (its descriptor); or unavailable, or failed
RECORDING: dict = RECORDINGS.setdefault(sys.executable, {})  # this runner's own
# The answers by which a hook's files cannot be made in a site-packages here: the one inability that makes the recorded
# tests' prerequisite unmet (GPT's seventy-second review, F4: anything the installed hook's probe answered, a failure or
# a missing, damaged or foreign record, was taken for it too, and skipped them)
HOOK_REFUSALS = (errno.EROFS, errno.EACCES, errno.EPERM)


MAC_FRAMEWORK_APP = "/Python.app/Contents/MacOS/Python"  # what a macOS framework build's python execs into


# Errors close(2) gives only once it has released the descriptor (on Linux, EINTR and EIO among them): a retry could
# close a number another open reused meanwhile, so none is retried, and the descriptor is no longer this runner's.
# EBADF is a descriptor that was not open. Any other error is a refusal before close(2) ran
CLOSE_RELEASED = frozenset(getattr(errno, name) for name in ("EINTR", "EIO", "ENOSPC", "EDQUOT") if hasattr(errno, name))
# Descriptors whose closes were refused where they were opened, and that no record of their owner's keeps (close_all):
# closed again by the run's teardown (tearDownModule), which fails the run, naming each, where one still cannot be
UNCLOSED: list = []


def close_owned(owned: list, close=os.close) -> list[str]:
    """Each descriptor in OWNED (its owner's record: a descriptor's number, or a file object) closed, each on its own,
    and taken out of OWNED only once its close is known to have taken effect (GPT's seventy-seventh review, F2: a close
    refused before close(2) ran, as a seccomp filter's EPERM, or a stand-in that raises, refuses it, was taken for a
    close, and the descriptor, still open, was forgotten, or its error ignored). A close that returns, or that fails
    with an error close(2) gives only once it has released the descriptor (CLOSE_RELEASED: never retried), takes it
    out; so does EBADF (not open: closed elsewhere, or never this runner's); any other error leaves it in OWNED, still
    open, for a later call. A file object forgets its descriptor whatever its close answers (FileIO), so one refused is
    replaced in OWNED by its descriptor's number; one closed already is taken out. Returns each failure, of whatever
    kind: none is silent. CLOSE closes a number: os.close, or a stand-in in this file's tests."""
    problems: list[str] = []
    for entry in list(owned):
        number = isinstance(entry, int)
        if not number and entry.closed:
            owned.remove(entry)
            continue
        fd = entry if number else entry.fileno()
        try:
            if number:
                close(fd)
            else:
                entry.close()
        except OSError as e:
            if e.errno == errno.EBADF:
                owned.remove(entry)
                problems.append(f"descriptor {fd} was not open ({e!r})")
            elif e.errno in CLOSE_RELEASED:
                owned.remove(entry)
                problems.append(f"descriptor {fd} was closed, with an error ({e!r})")
            else:
                owned[owned.index(entry)] = fd
                problems.append(f"descriptor {fd}'s close was refused ({e!r}): it is still open")
        else:
            owned.remove(entry)
    return problems


def close_all(owned: list, close=os.close) -> list[str]:
    """Each descriptor in OWNED closed (close_owned), those refused tried once more; one still open then is kept in
    UNCLOSED, for the run's teardown, and OWNED is emptied. Returns every failure, a refusal its retry closed among
    them: its caller fails, or reports, on any."""
    problems = close_owned(owned, close)
    if owned:
        problems += close_owned(owned, close)
    UNCLOSED.extend(owned)
    owned.clear()
    return problems


def remove_dir(path: str) -> None:
    """PATH and everything under it removed by path, bottom up (os.walk: os.scandir of a path, never of a descriptor),
    each error raised: shutil.rmtree reads each directory through a duplicate of its descriptor (os.scandir of a
    descriptor, F_DUPFD_CLOEXEC), a prerequisite a sandbox can refuse, and its refusal replaced the failure of the
    hook's probe it cleaned up after (the sweep of GPT's seventy-seventh review, F5). A link is removed, never
    followed."""
    def raised(e: OSError) -> None:
        raise e
    for root, dirs, files in os.walk(path, topdown=False, onerror=raised):
        for name in files:
            os.unlink(os.path.join(root, name))
        for name in dirs:
            entry = os.path.join(root, name)
            if os.path.islink(entry):
                os.unlink(entry)
            else:
                os.rmdir(entry)
    os.rmdir(path)


def closing_through(theirs: list, close=os.close, failures: list | None = None):
    """A stand-in for os.close, for code under test that closes a descriptor the test gave it: each close through
    close_owned (CLOSE: os.close, or a test's stand-in), the descriptor taken out of THEIRS (the test's record) once
    that close has taken effect, a failure raised (OSError) and kept in FAILURES. The test closes what THEIRS still
    holds (close_all) once that code returns, so that it never closes a number the code closed already, which another
    open may have reused (GPT's seventy-seventh review, F2)."""
    def closing(fd: int) -> None:
        owned = [fd]
        failed = close_owned(owned, close)
        if not owned and fd in theirs:
            theirs.remove(fd)
        if failed:
            if failures is not None:
                failures.extend(failed)
            raise OSError(errno.EIO, "; ".join(failed))
    return closing


def os_closing_through(theirs: list, close=os.close, failures: list | None = None):
    """os, for code under test (B3's reaper's main, exec'd here), with its close through closing_through(THEIRS)."""
    import types
    names = {name: getattr(os, name) for name in dir(os) if not name.startswith("__")}
    return types.SimpleNamespace(**dict(names, close=closing_through(theirs, close, failures)))


def read_to_end(fd: int, seconds: float, who: str) -> bytes:
    """What the pipe FD gives until its end (a read of 0 bytes), each read polled with the time left of SECONDS:
    never a read that waits for an end of file without bound (GPT's seventy-eighth review, F3: a report read after a
    writer that could not be closed waited for ever). Where no end comes within SECONDS, an AssertionError naming WHO
    and what was read. FD is its caller's, and is not closed here."""
    import select
    ready = select.poll()
    ready.register(fd, select.POLLIN)
    chunks, deadline = [], time.monotonic() + seconds
    while True:
        left = deadline - time.monotonic()
        if left <= 0 or not ready.poll(left * 1000):
            raise AssertionError(f"{who}: no end of file within {seconds} s (read so far: {b''.join(chunks)[:200]!r})")
        chunk = os.read(fd, 65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def close_or_fail(owned: list, who: str) -> None:
    """OWNED closed (close_all); an AssertionError naming WHO and each failure, where any close failed."""
    unclosed = close_all(owned)
    if unclosed:
        raise AssertionError(f"{who} could not be closed as it must be: {unclosed}")


class HookUnavailable(Exception):
    """A recording hook's file could not be made: an errno of HOOK_REFUSALS."""


def made(what: str, make):
    """MAKE()'s answer; where it raises an OSError of HOOK_REFUSALS, HookUnavailable, naming WHAT."""
    try:
        return make()
    except OSError as e:
        if e.errno in HOOK_REFUSALS:
            raise HookUnavailable(f"{what} cannot be made: {e!r}") from e
        raise


def as_here(named):
    """What another process recorded of its command line, or named (a text, or a list of them; anything else as it is),
    read there as UTF-8, any other byte escaped, as this runner holds the same bytes: in the C locale without UTF-8 mode
    a non-ASCII path is all escapes here, and not in a process started with -E or -I."""
    if isinstance(named, list):
        return [as_here(n) for n in named]
    return os.fsdecode(named.encode("utf-8", "surrogateescape")) if isinstance(named, str) else named


def recording_site(python: str) -> str:
    """The site-packages directory of PYTHON whose .pth files it reads at every start: its purelib where site lists it,
    else the first directory site lists that exists (asked of PYTHON itself, -I)."""
    ask = ("import json, os, site, sysconfig; u = lambda p: os.fsencode(p).decode('utf-8', 'surrogateescape'); "
           "print(json.dumps([[u(p) for p in site.getsitepackages()], u(sysconfig.get_path('purelib'))]))")
    done = run_bounded([python, "-I", "-c", ask], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode != 0:
        raise AssertionError(f"{python} could not name its site-packages ({done.returncode}): {done.stderr[-1000:]}")
    sites, purelib = as_here(json.loads(done.stdout.strip().splitlines()[-1]))
    listed, purelib = [os.path.realpath(d) for d in sites], os.path.realpath(purelib)
    found = purelib if purelib in listed else next((d for d in listed if os.path.isdir(d)), None)
    if found is None:
        raise OSError(errno.ENOENT, f"site lists no site-packages directory of {python}: {listed}")
    return found


def hook_files(site_dir: str, token: str) -> dict[str, str]:
    """The files of the recording hook TOKEN in SITE_DIR: its lock, its .pth and its hook."""
    return {kind: os.path.join(site_dir, f"zzzz_holdshort_record_{token}.{kind}") for kind in ("lock", "pth", "hook")}


class HookLeft(AssertionError):
    """A claim of a recording hook's lock refused, whose rollback then failed (claim_hook): its temporary lock file,
    PART, may be left, and is named here. Never an unmet prerequisite: a failure (recording_hook)."""

    def __init__(self, message: str, part: str):
        super().__init__(message)
        self.part = part


def claim_hook(site_dir: str) -> tuple[dict[str, str], int]:
    """A new recording hook's files in SITE_DIR (hook_files), claimed for this process: their lock made under a
    temporary name (PART_NAME), locked (flock, without waiting: it is new), and only then renamed into place, so that a
    sweep (remove_left_hooks) never finds it unlocked while this process holds the descriptor returned, which it keeps
    open until its hook is removed (remove_recording_hook). Neither the .pth nor the hook is written yet. A refused
    creation leaves nothing. A refused lock or rename is rolled back, each step on its own: the descriptor closed and the
    temporary file removed; the refusal is then raised as it came (made(): HookUnavailable for EROFS, EACCES or EPERM).
    A rollback that fails is HookLeft, naming the temporary file, never a refusal (GPT's seventy-fourth review, F1: it
    was the refusal, so a run that left its temporary file skipped, and nothing named the file). A lock already taken,
    or a rename that finds the temporary file gone, is a sweep of another run's that took the new file for a dead
    claim's in the instant before it was locked: the claim starts again under a new name, three times at most."""
    import fcntl
    import secrets
    for attempt in range(3):
        token = secrets.token_hex(8)
        files, part = hook_files(site_dir, token), os.path.join(site_dir, PART_NAME.format(token=token))
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.rename(part, files["lock"])
        except BaseException as refused:
            # each step of the rollback on its own: the descriptor closed whatever the removal does (close_all: one
            # still open is kept for the run's teardown, GPT's seventy-seventh review, F2)
            left = [f"its descriptor: {problem}" for problem in close_all([fd])]
            try:
                Path(part).unlink(missing_ok=True)
            except OSError as e:
                left.append(f"{part}: {e!r}")
            if left:
                raise HookLeft(f"the claim of {part} was refused ({refused!r}), and its rollback failed: {left}",
                               part) from refused
            if attempt == 2 or not isinstance(refused, (BlockingIOError, FileNotFoundError)):
                raise
            continue
        return files, fd
    raise AssertionError("claim_hook: three attempts, none returned or raised")


def remove_left_hooks(site_dir: str) -> tuple[list[str], dict[str, str]]:
    """The files of each recording hook in SITE_DIR whose owner has ended, removed: those whose lock this process can
    take at once (flock, without waiting), which only the owner's end releases; one whose lock is held is left, wherever
    its owner runs. So is a claim's temporary lock file (PART_NAME), by the same rule: one this process can lock is a
    dead claim's, and is removed; one held is a claim under way, and is left (GPT's seventy-fourth review, F1: a claim
    killed or failed before its rename left it, and nothing removed it). Returns (the locks and temporary files
    removed, {name: why} for those not removed). Nothing is signalled, and no pid is read."""
    import fcntl
    removed, failed = [], {}
    for name in sorted(os.listdir(site_dir)):
        named = RECORD_LOCK.fullmatch(name) or RECORD_PART.fullmatch(name)
        if not named:
            continue
        try:
            fd = os.open(os.path.join(site_dir, name), os.O_RDONLY)
        except FileNotFoundError:  # removed meanwhile, by its owner or another sweep
            continue
        except OSError as e:
            failed[name] = repr(e)
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:  # held: its owner runs
                continue
            except OSError as e:
                failed[name] = repr(e)
                continue
            if RECORD_LOCK.fullmatch(name):
                files = hook_files(site_dir, named[1])
                paths = [files["pth"], files["hook"], files["lock"]]  # the lock last, still held
            else:  # a dead claim's temporary lock file
                paths = [os.path.join(site_dir, name)]
            try:
                for path in paths:
                    Path(path).unlink(missing_ok=True)
                removed.append(name)
            except OSError as e:
                failed[name] = repr(e)
        finally:  # its descriptor closed (close_all), a failure named with the file's (GPT's seventy-seventh, F2)
            unclosed = close_all([fd])
            if unclosed:
                failed[name] = "; ".join([*filter(None, [failed.get(name)]), *unclosed])
    return removed, failed


def hide_from_proc(mode: str, owner: int) -> None:
    """The lock-owner test's stand-in for a sweep that cannot see the hook's owner, made in the sweeper's own process
    (test_a_recording_hook_is_removed_only_once_its_owner_has_ended). MODE "hidden": every read of /proc refused
    (EACCES), a /proc-access-denied fixture (GPT's eighty-first review, P3). MODE "hidden, outside the PID view": as
    for a process of another PID namespace, the owner alone is absent: its /proc entries answer ENOENT and are left out
    of /proc's listing, and kill(2) and pidfd_open(2) of its pid answer ESRCH, while the sweeper's own /proc, /proc/self
    included, reads as it is. It answered ENOENT for all of /proc before, so a pid sweep that asks first whether /proc
    shows its own view (as alive() and production do), or that looks for the lock's holder in /proc/<pid>/fd, fell back
    to the lock and passed both hidden rows (the break test of 5b74ae4, H1 and H2). os.access answers False, as the
    call does. Each stand-in is in each os.supports_* set its real call is in, so a sweep that asks which forms a call
    takes (os.stat in os.supports_dir_fd, as shutil's copystat asks) is answered as without it, and the preflight asks
    that this holds (the break test of 15e763d, H1: they were in none, so such a sweep took another branch in the
    hidden rows alone, and shutil.copy2(link, follow_symlinks=False) failed there).
    A path given relative to a directory's descriptor (dir_fd), and a descriptor given as the path (a
    listing by descriptor, as os.fwalk makes), are read as the file that descriptor names, its /proc/self/fd link read
    with the real os.readlink (the break test of e40e7c2, H1: they were read as relative to the working directory, or
    as no name, so a sweep that opened /proc through a descriptor of / saw the owner). A descriptor is taken as
    CPython takes one, an object with __index__ included, and a dir_fd of AT_FDCWD (-100) as the working directory
    (the break test of 15e763d, H2: either was read as no name, so the owner was found through it). A descriptor
    whose name is past PATH_MAX, so that no name of it can be read (the break test of e195b9a, H4: it was read as no
    name), is hidden only where it is of /proc, by its device; and a name relative to one is walked from it by
    descriptors (walked_at; ChatGPT's review of c1c32136, P2-01: each was answered as the hidden entry, so an
    ordinary directory there was refused). Each kind of read
    is shown
    answered so before the sweep, os.open's and those relative to a descriptor included, and outside the PID view each
    listing of /proc, by name and by descriptor, shown to leave the owner out and this process in (GPT's eighty-third
    review), or the sweeper exits non-zero and its row fails. It is Python-level, and covers only the calls named here
    as builtins, io, os and 3.10's pathlib accessor bind them when it is made: not a copy bound elsewhere before it
    (glob's on 3.13; an opener given to open() that calls such a copy of os.open: GPT's review of 3779ba3), io.FileIO,
    a native call (os.DirEntry's is_dir(), is_file() and stat(), which follow a link natively: the break test of
    3779ba3, H10) or another process (ps) (GPT's eighty-second review). Outside the PID
    view it hides the owner's own entries (its pid's, and each of its other threads' /proc/<tid>: the break test of
    3779ba3, H12) and its pid only: a file of /proc that names other processes reads as it is
    (/proc/locks lists the owner's lock, which a PID namespace's own /proc leaves out), and calls on the owner's pid
    other than kill and pidfd_open (getpgid, getsid) still find it (the break test of e40e7c2, H2); the preflight
    asks that this process's /proc/self/fd and /proc/locks read, that /proc's listing leaves out the owner's entry
    alone, and that a pid beginning with the owner's digits is not hidden, and in either row that open() given a
    descriptor of the hidden entry, and a descriptor past PATH_MAX given as the path, are answered as hidden (the break
    test of 3779ba3, H7 and H8: a stand-in that hid more, or those not, passed it). Each argument
    is converted once, where and as the real call converts it, and what it answered then is both what the stand-in
    reads and what the real call is given (Codex's ninety-second review: an object with __index__ for the owner's pid
    was compared as it was, and found it; its ninety-third: it was converted to be checked and passed on as it was,
    so that the real call converted it again; its ninety-fourth: the stand-in converted them in another order than
    the real call, open()'s file before its buffering and closefd, os.open's and os.access's mode after dir_fd, and
    read a buffer's bytes but passed on the buffer, so that a hook that changed another argument's value was taken
    otherwise). Os's calls are given each argument as a tap, which the real call converts where it would, by the
    tap's __index__, __fspath__ or __bool__, as its converter asks; that converts the one given there as the
    converter would (a str or bytes as it is, read by its own characters, not its methods; on 3.10 a buffer's bytes,
    its deprecation said; a descriptor by __index__ before a name by __fspath__; a bool descriptor said, as 3.13 says
    it) and keeps what it answered. The last argument's tap stops the call before it does anything else, and the
    real call is then given what was taken, which it converts with no hook to ask. An argument it refuses as given (a
    keyword it takes none of, a descriptor where it takes none, a float) is passed to it so, to be refused where it
    would be. Open() converts its arguments itself: a descriptor is read where FileIO converts it, and a name where
    FileIO opens it, with the flags it made of the mode, by the stand-in's opener, or by the caller's where one is
    given; the file it returns is named by the file as given (the break test of 3779ba3, H2: a descriptor's file was
    named by the stand-in's tap). Os.kill and os.pidfd_open convert the pid first, so the stand-in converts it before
    the real call, which converts the rest. The owner's pid, and a name or descriptor the stand-in hides, are passed on
    as a pid of no process (2**31 - 1), a name of nothing (/proc/2147483647/none) or a descriptor not open, so that the
    real call refuses what it refuses of the rest as it would: for a pid, its answer is the stand-in's (ESRCH, or EINVAL
    for flags it refuses); for a name, the stand-in answers then, ENOENT, or EACCES in the "hidden" row, its error named
    by what the call was given and with the system's text, as the real call's is (the break test of 3779ba3, H4: it was
    named by the hidden prefix, with a text of the stand-in's, and an os.PathLike's error by its str). A warning the
    conversion gives is given where the real call gives it, but names a line of the stand-in. A pid of 0 or below (a
    process group, or every process) is left to the real call as it is: the owner's pid is hidden, not its place in a
    process group.
    A name is walked
    as the kernel walks it, part by part, each link read with the real os.lstat and os.readlink and its target
    followed as a name, whatever the target holds (its last part only by a call that follows it, not os.lstat,
    os.readlink, a false follow_symlinks, O_NOFOLLOW or O_CREAT | O_EXCL (open()'s "x" too: the break test of
    e195b9a, H3), unless the name ends in "/", which follows it
    for every call; a descriptor given as the path names its own file, and open() with an opener is asked where the
    opener opens it), and it is hidden if any directory or link it passes through is. The walk ends where the
    kernel's ends: at a part it cannot read (absent, say), or one not a directory with more to walk, the real call
    then giving the kernel's own error; and it is never normalised by its characters alone (the break test of
    3779ba3, H3 and H11: a link and then ".." into a plain directory's proc/self was refused as /proc/self, and a name
    through an absent part or a file was walked on into /proc).
    So a name into /proc through a link (/dev/fd/..,
    /proc/self/root/proc, /dev/stdin) is hidden as /proc is, and so is one that passes through the owner's entry and
    leaves it (/proc/<pid>/.., /proc/self/root/proc/<pid>/cwd/.), while a link into /proc read as a link is not (the
    break tests of 5768d51, H4, and of 722941b, H1, H2 and H5: names were only normalised, then read only where they
    ended, with the last part followed for every call; Codex's eighty-seventh review: a last part before a trailing
    slash, and a relative target holding "[", were not followed; the break test of 15e763d, H4: a descriptor's own
    link, follow_symlinks=0, O_CREAT | O_EXCL and an opener's O_NOFOLLOW were followed, and so refused).
    A walk that reaches a name too long to ask about
    (ENAMETOOLONG: past PATH_MAX once its directory's name and its links' targets are joined in) goes on from the
    last directory it read, by descriptors, to wherever it reaches (the break test of 15e763d, H3: it was read as
    written from there, so a short name through a link to a directory that deep reached the owner; P2-01: it was then
    taken for the hidden entry, wherever it reached), and only where that directory cannot be opened is it still
    taken for the hidden entry, a limit; one part past NAME_MAX is not, but left
    to the call, which the kernel refuses with its own ENAMETOOLONG (the break test of e195b9a, H5).
    The preflight reads through links it makes, which must be answered so: one to /proc (followed, and passed
    through with ".."), one to the hidden entry
    (by os.lstat, os.readlink, follow_symlinks=False and O_NOFOLLOW with a trailing slash, and with "//", "/." and
    "/.."), and a relative one whose target, pipe:[1], is a link to /proc; and, by a descriptor of it, a directory of
    4094 bytes (its name as os.fsencode gives it to the kernel, which counts bytes: Codex's eighty-ninth review,
    characters were counted, so under a multibyte TMPDIR the fixture passed PATH_MAX and could not be made) that holds
    a link to /proc. No link names that directory: its target would be 4094 bytes, and a file system such as XFS
    refuses one of 1024 or more (the break test of e195b9a, H1: the links could not be made there, and both hidden
    rows failed). It reads the first two links as links (os.lstat, os.readlink,
    follow_symlinks=False, O_NOFOLLOW), which must not be refused. Outside the PID view it reads two pids
    relative to a descriptor of /proc (the owner not found, this process found), and in the "hidden" row one relative
    to a descriptor of /proc that the real os.open opened must be refused, so a stand-in that read such a path from
    the working directory, or from /, fails it in either row (the break tests of 5768d51, H1, and of 722941b, H3).
    One more read relative to a descriptor, outside /proc, must not be refused (this interpreter, by a descriptor of
    its directory). The directories these reads are given (/, the interpreter's, and the "hidden" row's /proc) are
    opened first with the real os.open, with O_PATH, so that a refusal of one is said, never taken for the stand-in's
    answer (the break tests of 5768d51, H2, and of 722941b, H6); the descriptors of /proc the other reads list and
    read by are opened through the stand-in, which is what they test (its H7). It gives each argument the stand-ins
    read by a hook that answers otherwise when asked again, which must be asked once and the call given what it
    answered then, and makes calls the real call refuses (a keyword, a mode not a str, a float, a descriptor to
    os.lstat), which must be refused so; outside the PID view each pid read must be answered as the real call answers
    a pid of no process (Codex's ninety-third review). It gives each call's arguments by hooks that say when they are
    asked, a later one changing the name or descriptor given: the stand-in must ask them in the order the real call
    asks them, answer as it answers, and take the name as it was where the real call takes it, for a hidden name too,
    which the preflight learns from the real call on names it does not hide (Codex's ninety-fourth review). The real
    case is the test's PID namespace row."""
    import builtins
    import io
    import operator
    import pathlib
    refused = mode == "hidden"
    names = {str(owner), str(owner).encode()}
    import atexit
    import stat
    import tempfile
    import warnings
    readlink = os.readlink  # the real one, taken before any stand-in: the file a descriptor names, a link's target
    real_lstat = os.lstat  # the real one too: whether a part of a name is a link
    real_open = os.open  # the real one too: the preflight's directories opened
    real_kill, real_pidfd = os.kill, getattr(os, "pidfd_open", None)  # and these: a pid of no process asked
    by_path = getattr(os, "O_PATH", 0) | getattr(os, "O_DIRECTORY", 0)  # a directory opened only to name it
    at_cwd = -100  # Linux's AT_FDCWD: a dir_fd that names the working directory
    no_pid = no_fd = 2**31 - 1  # past any pid_max (2**22) and any descriptor (nr_open): no process, none open
    no_name = f"/proc/{no_pid}/none"  # a name of nothing: its lookup fails (ENOENT), whatever the call asks of it
    with warnings.catch_warnings():  # 3.10 takes a path given as a buffer (bytearray), deprecated; 3.12 takes none
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            os.stat(bytearray(b"/"))
            buffers = True
        except TypeError:
            buffers = False
    with warnings.catch_warnings(record=True) as said:  # 3.13 on: a bool taken as a descriptor is said
        warnings.simplefilter("always")
        try:
            os.stat(False)
        except OSError:
            pass
    bool_fd = (said[0].category, str(said[0].message)) if said else None
    exclusive = getattr(os, "O_CREAT", 0) | getattr(os, "O_EXCL", 0)  # follows no last link (EEXIST)
    exe = os.path.realpath(sys.executable)  # each asked before any stand-in
    dev_fd = os.path.islink("/dev/fd")  # a link (to /proc/self/fd), through which a name reaches /proc
    links = tempfile.mkdtemp(prefix="hide-from-proc-")  # the preflight's own links: to /proc, to the hidden entry,
    # and a relative one to a link to /proc, named as /proc's own links name what is no file (pipe:[...])
    to_proc, to_entry, bracketed, alias = (os.path.join(links, name)
                                           for name in ("proc", "entry", "pipe:[1]", "alias"))
    longest = 200  # the length of its longest names, or what the file system takes where that is less (eCryptfs: 143)
    try:
        longest = min(longest, os.pathconf(links, "PC_NAME_MAX") % 2 ** 32)  # -1: no limit stated
    except (OSError, ValueError):  # not said: the runner has tried a name of 200 bytes
        pass
    past_name = "e" * longest  # under the deepest directory, one whose name is past PATH_MAX (H4)
    entry_name = "self" if refused else str(owner)
    plain = os.path.join(links, "plain")  # a plain proc/<entry> under it, reached through a link and "..", which a
    climb = [plain]  # name normalised as written takes for /proc's (H3); the link's target this deep under it
    deep = [links]  # the directories down to one of 4094 bytes (H3): with one more part, a name past PATH_MAX; read by
    # a descriptor of it, never by a link, whose 4094-byte target XFS would refuse (the break test of e195b9a, H1)

    def unlinked():  # at the sweeper's exit (os.unlink and os.rmdir are not stood in for); a sweeper killed skips
        # it, so the test makes them in its own directory, its sweepers' TMPDIR, which its teardown removes (H5).
        # Each step is tried whatever the others did: one that fails, or finds its entry never made (the fixture
        # stopped part way), stops none of the rest (Codex's ninety-first review: where the link in the directory past
        # PATH_MAX was never made, that directory was left, and with it every directory above)
        def tried(step, *args, **kwargs):
            try:
                step(*args, **kwargs)
            except OSError:
                pass

        try:  # the links in the deepest directories, by a descriptor of the deepest: their names are past PATH_MAX
            fd = real_open(deep[-1], by_path)
        except OSError:  # never made, nor anything under it
            fd = None
        if fd is not None:
            try:
                tried(os.unlink, f"{past_name}/p", dir_fd=fd)
                tried(os.unlink, f"{past_name}/f", dir_fd=fd)
                tried(os.rmdir, past_name, dir_fd=fd)
                tried(os.unlink, "p", dir_fd=fd)
            finally:
                os.close(fd)
        tried(os.unlink, os.path.join(plain, "proc", entry_name))
        tried(os.unlink, os.path.join(plain, "up"))
        for name in (os.path.join(plain, "proc"), *reversed(climb)):
            tried(os.rmdir, name)
        for name in (to_proc, to_entry, bracketed, alias, *reversed(deep)):
            tried(os.rmdir if name in deep else os.unlink, name)
    atexit.register(unlinked)
    try:  # a filesystem that refuses links is said (the break test of 15e763d, H5: it raised without a cause)
        for link, text in ((to_proc, "/proc"), (to_entry, "/proc/self" if refused else f"/proc/{owner}"),
                           (bracketed, "/proc"), (alias, "pipe:[1]")):
            os.symlink(text, link)
        for _ in range(len([part for part in plain.split("/") if part]) + 2):
            os.mkdir(climb[-1])
            climb.append(os.path.join(climb[-1], "x"))
        climb.pop()
        os.mkdir(os.path.join(plain, "proc"))
        os.close(os.open(os.path.join(plain, "proc", entry_name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
        os.symlink(climb[-1], os.path.join(plain, "up"))
        while len(os.fsencode(deep[-1])) < 4094:  # in bytes, as the kernel counts; parts of 1 to LONGEST ("d"s)
            more = 4094 - len(os.fsencode(deep[-1]))
            deep.append(os.path.join(deep[-1], "d" * (min(longest + 1, more) - (more - min(longest + 1, more) == 1) - 1)))
            os.mkdir(deep[-1])
        fd = real_open(deep[-1], by_path)
        try:
            os.symlink("/proc", "p", dir_fd=fd)
            os.mkdir(past_name, dir_fd=fd)
            past = real_open(past_name, by_path, dir_fd=fd)
            try:
                os.symlink("/proc", "p", dir_fd=past)
                os.close(os.open("f", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=past))  # a plain file there
            finally:
                os.close(past)
        finally:
            os.close(fd)
    except OSError as e:
        raise SystemExit(f"hide_from_proc({mode!r}): the preflight's links could not be made in {links}: {e!r}")

    try:  # /proc's own directory (its device and inode), asked before any stand-in: what is of /proc where no name of
        # it can be read (past PATH_MAX) is told by its device (ChatGPT's review of c1c32136, P2-01)
        proc_root = (os.stat("/proc").st_dev, os.stat("/proc").st_ino)
    except OSError:
        proc_root = None

    def described(fd: int) -> str | None:  # the file descriptor FD names, or "" where it names none this process
        # can read, or None where its name is past PATH_MAX (it names one, which cannot be read: H4)
        try:
            return readlink(f"/proc/self/fd/{fd}")
        except OSError as e:
            return None if e.errno == errno.ENAMETOOLONG else ""

    def walked(name: str, follow: bool) -> tuple:
        """Each directory and link the kernel passes through for NAME (absolute), and the name it ends at: each link
        read with the real os.lstat and os.readlink and its target followed as a name, whatever it holds (a target
        that /proc's own links give what is no file, pipe:[...], names nothing in /proc), the last part only where
        FOLLOW or where NAME ends in "/", which follows it for every call; 40 links end the walk (Codex's
        eighty-seventh review), and so does a part too long to ask about (ENAMETOOLONG), the walk then taken to reach
        the hidden entry (the break test of 15e763d, H3); a part that cannot be read (absent, say) ends it, and so does
        one not a directory with more to walk, where the kernel's walk ends (the break test of 3779ba3, H11)."""
        follow = follow or name.endswith("/")
        todo, here, passed, hops = [part for part in name.split("/") if part], "/", {"/"}, 0
        while todo:
            part = todo.pop(0)
            if part == ".":
                continue
            if part == "..":  # HERE holds no link: its parent is its directory's
                here = os.path.dirname(here)
                passed.add(here)
                continue
            there = os.path.join(here, part)
            passed.add(there)
            try:
                kind = real_lstat(there).st_mode if todo or follow else None
                link = kind is not None and stat.S_ISLNK(kind)
                target = readlink(there) if link else ""
            except OSError as e:  # past PATH_MAX: the hidden entry; else (absent, not readable, one part past
                # NAME_MAX: H5) the kernel's walk ends here, with its own error, which the real call gives (the break
                # test of 3779ba3, H11: the walk went on as written, into /proc)
                if e.errno == errno.ENAMETOOLONG and len(os.fsencode(there)) >= 4096:  # walked on by descriptors
                    try:  # from HERE, the last directory read by name (P2-01)
                        at = real_open(here, by_path)
                    except OSError:  # HERE not opened: taken for the hidden entry, the limit stated
                        return passed | {f"/proc/{owner}"}, there
                    try:
                        return walked_at(at, [part, *todo], follow, passed, hops)
                    finally:
                        os.close(at)
                return passed, there
            if link and hops < 40:
                hops += 1
                todo[:0] = [part for part in target.split("/") if part]
                here = "/" if target.startswith("/") else here
                continue
            if todo and kind is not None and not stat.S_ISDIR(kind):  # not a directory, with more to walk: the
                # kernel's ENOTDIR here (H11)
                return passed, there
            here = there
        return passed, here

    def walked_at(fd: int, todo: list, follow: bool, passed: set, hops: int) -> tuple:
        """The rest of a walk, its parts TODO, from the directory FD names, whose name is past PATH_MAX: each part
        read relative to a descriptor of its directory (the real os.lstat and os.readlink with dir_fd, the real os.open
        with O_PATH), as the kernel walks it, so that no name past PATH_MAX is asked about. A link's absolute target
        goes on by name (walked()), and so does /proc's own directory met by descriptor; anything else of /proc met by
        descriptor alone (its device) is taken for the hidden entry. Nothing else is hidden (ChatGPT's review of
        c1c32136, P2-01: every walk or descriptor past PATH_MAX was taken for the hidden entry, so an ordinary
        directory there was refused, which the kernel reaches)."""
        here = real_open(".", by_path, dir_fd=fd)
        try:
            while todo:
                part = todo.pop(0)
                if part == ".":
                    continue
                try:
                    st = real_lstat(part, dir_fd=here)
                    link = (bool(todo) or follow) and stat.S_ISLNK(st.st_mode)
                    target = readlink(part, dir_fd=here) if link else ""
                except OSError:  # the kernel's walk ends here, with its own error (H11)
                    return passed, ""
                if link and hops < 40:
                    hops += 1
                    rest = [*(piece for piece in target.split("/") if piece), *todo]
                    if target.startswith("/"):
                        more, end = walked("/" + "/".join(rest), follow)
                        return passed | more, end
                    todo[:] = rest
                    continue
                if proc_root and (st.st_dev, st.st_ino) == proc_root:  # /proc's own directory: on by name
                    more, end = walked("/proc/" + "/".join(todo), follow)
                    return passed | more, end
                if proc_root and st.st_dev == proc_root[0]:
                    return passed | {f"/proc/{owner}"}, ""
                if not todo:
                    return passed, ""
                if not stat.S_ISDIR(st.st_mode):  # not a directory, with more to walk: the kernel's ENOTDIR (H11)
                    return passed, ""
                below = real_open(part, by_path, dir_fd=here)
                os.close(here)
                here = below
            return passed, ""
        finally:
            os.close(here)

    def absolute(path: object, listing: bool, dir_fd: object = None, follow: bool = True) -> tuple:
        """Each name PATH reaches (as the real call converts it: a str or bytes, a descriptor, or None for a listing
        of the working directory), from DIR_FD (None, or a descriptor), walked (walked(): //proc and /proc/../proc
        too, as the kernel walks them, never by their characters alone), and the name it ends at."""
        if path is None:  # no path given: a listing reads the working directory
            path = "." if listing else ""
        if isinstance(path, int):  # a descriptor given as the path (listdir(fd), scandir(fd), stat(fd)): its file
            name = described(path)
            if name is None:  # past PATH_MAX: hidden only if it is of /proc, by its device (P2-01)
                try:
                    of_proc = proc_root is not None and os.fstat(path).st_dev == proc_root[0]
                except OSError:  # not open: the real call refuses it, as it would
                    of_proc = False
                return ({f"/proc/{owner}"} if of_proc else set()), ""
            return (walked(name, False)[0] if name.startswith("/") else set()), name  # its file itself, a link too
        name = os.fsdecode(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
        if name and not name.startswith("/"):  # a relative path: from DIR_FD's file where given, else (or for
            # AT_FDCWD) the working directory, each asked only then; where that file cannot be read, no name
            base = described(dir_fd) if isinstance(dir_fd, int) and dir_fd != at_cwd else os.getcwd()
            if base is None:  # past PATH_MAX: walked from that descriptor, by descriptors (P2-01)
                return walked_at(dir_fd, [part for part in name.split("/") if part], follow or name.endswith("/"),
                                 set(), 0)
            name = os.path.join(base, name) if base else ""
        if not name:
            return set(), ""
        return walked(name, follow)  # not normalised as written too (the break test of 3779ba3, H3: a link and then
        # ".." into a plain directory's proc/self were refused, as /proc/self, which the kernel does not reach)

    def hidden(name: str) -> bool:
        if name != "/proc" and not name.startswith("/proc/"):
            return False
        if refused:
            return True
        pid = name[len("/proc/"):].split("/", 1)[0]  # outside the PID view the owner's own entries: its pid's, and
        return pid == str(owner) or pid.isdigit() and threaded(pid)  # each of its other threads' (H12)

    def threaded(tid: str) -> bool:  # a thread of the owner's other than its first, whose /proc/<tid> names the owner's
        # process as /proc/<owner> does (the break test of 3779ba3, H12: it was read there), asked of the real os.lstat
        try:
            real_lstat(f"/proc/{owner}/task/{tid}")
        except OSError:
            return False
        return True

    class Listing:  # os.scandir("/proc") outside the PID view: the owner's entry left out
        def __init__(self, entries):
            self.entries = entries

        def __iter__(self):
            return self

        def __next__(self):
            while True:
                entry = next(self.entries)
                if entry.name not in names:
                    return entry

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def close(self):
            self.entries.close()

    def binding(real) -> tuple:
        """REAL's parameters, in order, and a function that binds arguments to them as REAL does, made from REAL's own
        signature: it raises TypeError where REAL refuses them as given (a keyword it takes none of, too many, one
        missing), before REAL converts any."""
        text = getattr(real, "__text_signature__", None)
        if not text:
            raise SystemExit(f"hide_from_proc({mode!r}): {real.__name__}'s signature could not be read")
        params = [part.strip() for part in text.strip()[1:-1].split(",")]
        params = params[2:] if params[:2] == ["$module", "/"] else params[1:] if params[:1] == ["$module"] else params
        order = [part.split("=")[0] for part in params if part not in ("/", "*")]
        return order, eval(f"lambda {', '.join(params)}: locals()", {"locals": locals})  # REAL's own text

    def passed_on(real, order, args, kwargs, values):  # REAL called with ARGS and KWARGS, each of VALUES in its own
        # argument's place: by position where it was given so, else by keyword
        args, kwargs = list(args), dict(kwargs)
        for name, value in values.items():
            if name not in kwargs and order.index(name) < len(args):
                args[order.index(name)] = value
            else:
                kwargs[name] = value
        return real(*args, **kwargs)

    # Each argument is converted once, where and as the real call converts it, and what it answered then is what the
    # stand-in reads and what the real call is given (Codex's ninety-fourth review: the stand-in converted them in
    # another order than the real call, and read a buffer's bytes but passed on the buffer, so that a hook that
    # changed another argument's value was taken otherwise). For os's calls each argument is passed to the real call
    # as a tap, which the real call converts where it would, by the tap's hook (__index__, __fspath__ or __bool__,
    # as its converter asks); the hook converts the one given there, as that converter would, and keeps what it
    # answered. The last argument's tap stops the call (Taken) before it does anything else; the real call is then
    # given what was taken, which it converts with no hook to ask. One the real call refuses as given (a float, a
    # descriptor where it takes none) is passed to it as given, to be refused where it would be.
    def as_own(text):  # a str or bytes (a subclass too) by its own characters, as a str or bytes of its own
        return (str if issubclass(type(text), str) else bytes).__getitem__(text, slice(None))

    def as_number(value):  # a pid: an int (a bool, an IntEnum), or by its __index__: (what is read, what is passed)
        if issubclass(type(value), int):
            return operator.index(value), value
        if hasattr(type(value), "__index__"):
            value = operator.index(value)
            return value, value
        return None

    class Taken(BaseException):  # the last tap's: every argument converted, so the real call goes no further
        pass

    class Tap:  # an argument passed to the real call for one given: its hook converts that one by CONVERT, where the
        # real call converts it; GIVEN: the one given, where the real call names it as given in its errors (a
        # descriptor, a buffer), not as converted
        def __init__(self, convert, last: bool, given: object = None):
            self.convert, self.last, self.given, self.value = convert, last, given, None
            self.passed = self

        def take(self):
            self.value = self.convert()
            if self.last:
                raise Taken
            return self.value

    class TapIndex(Tap):
        __index__ = Tap.take

    class TapPath(Tap):
        __fspath__ = Tap.take

    class TapTruth(Tap):
        __bool__ = Tap.take

    class Given(Tap):  # passed on as given: one the real call converts with no hook to ask (None), or refuses
        def __init__(self, value):
            super().__init__(None, False)
            self.value = self.passed = value

    def descriptor(value):  # a descriptor by its __index__, a bool said as the real call says it (3.13 on)
        if isinstance(value, bool) and bool_fd:
            warnings.warn(bool_fd[1], bool_fd[0], stacklevel=2)
        return operator.index(value)

    def path_tap(value, last: bool, by_fd: bool, said):  # posixmodule's path_converter, its branches in its order: a
        # str or bytes; on 3.10 a buffer, its bytes taken there and the deprecation said (SAID); a descriptor where
        # the call takes one (an __index__ before an __fspath__); else __fspath__'s answer. None: refused as given
        kind = type(value)
        if issubclass(kind, (str, bytes)):
            return TapPath(lambda: value, last)
        if buffers:
            try:
                memoryview(value).release()
            except TypeError:
                pass
            else:
                def copied():
                    if said:
                        warnings.warn(said[1].rsplit("bytearray", 1)[0] + kind.__name__, said[0], stacklevel=2)
                    with memoryview(value) as view:
                        return view.tobytes()
                return TapPath(copied, last, value)
        if by_fd and hasattr(kind, "__index__"):
            return TapIndex(lambda: descriptor(value), last, value)
        if hasattr(kind, "__fspath__"):
            return TapPath(lambda: os.fspath(value), last)
        return None

    def dir_fd_tap(value, last: bool):  # dir_fd_converter: None, or a descriptor by __index__
        if value is None:
            return TapIndex(lambda: None, True) if last else Given(None)
        return TapIndex(lambda: descriptor(value), last) if hasattr(type(value), "__index__") else None

    def number_tap(value, last: bool):  # an int (os.open's flags, a mode): by __index__
        return TapIndex(lambda: operator.index(value), last) if hasattr(type(value), "__index__") else None

    def truth_tap(value, last: bool):  # a truth (follow_symlinks, effective_ids): bool(), any object
        return TapTruth(lambda: bool(value), last)

    taps_of = {"dir_fd": dir_fd_tap, "flags": number_tap, "mode": number_tap, "follow_symlinks": truth_tap,
               "effective_ids": truth_tap}

    def warned(call):  # the warning CALL gives, as (its category, its message), or None
        with warnings.catch_warnings(record=True) as given:
            warnings.simplefilter("always")
            try:
                call()
            except OSError:
                pass
        return (given[0].category, str(given[0].message)) if given else None

    def hidden_by(filename):  # the stand-in's answer for a hidden name, as the real call answers: its error named by
        # what it was given (FILENAME; None: unnamed, as FileIO names none for a descriptor), with the system's text
        # (the break test of 3779ba3, H4: named by the hidden prefix, with a text of the stand-in's)
        number, kind = (errno.EACCES, PermissionError) if refused else (errno.ENOENT, FileNotFoundError)
        return kind(number, os.strerror(number)) if filename is None else kind(number, os.strerror(number), filename)

    def standing_in(real):  # os's calls that read a path
        listing = real in (os.listdir, os.scandir)  # each asked here: once made, os.access and the rest are stand-ins
        access, scandir = real is os.access, real is os.scandir
        as_link = real in (os.lstat, os.readlink)  # the last part not followed
        by_fd = real in getattr(os, "supports_fd", ())  # a descriptor taken as its path (listdir, scandir, stat)
        order, bind = binding(real)
        slot = order[0]  # its path
        if slot != "path" or set(order[1:]) - set(taps_of):
            raise SystemExit(f"hide_from_proc({mode!r}): {real.__name__} takes an argument no stand-in converts")
        said = warned(lambda: real(bytearray(no_name.encode()), *[0] * (real in (os.open, os.access)))) if buffers \
            else None  # 3.10: what it says of a path given as a buffer

        def call(*args, **kwargs):
            try:
                given = bind(*args, **kwargs)
            except TypeError:  # arguments it refuses as given (a keyword it takes none of, too many): to it to refuse
                return real(*args, **kwargs)
            taps = {}
            for name in order:
                last = name == order[-1]
                tap = (Given(None) if given[name] is None and listing else
                       path_tap(given[name], last, by_fd, said) if name == slot else taps_of[name](given[name], last))
                taps[name] = tap if tap is not None else Given(given[name])
            if not (listing and given[slot] is None):  # a listing given no path converts none
                try:
                    real(**{name: tap.passed for name, tap in taps.items()})
                except Taken:
                    pass
                else:
                    raise SystemExit(f"hide_from_proc({mode!r}): {real.__name__} went past its last argument")
            values = {name: tap.value for name, tap in taps.items()}
            path = values[slot]
            flags = values.get("flags", 0)
            follow = not (as_link or not values.get("follow_symlinks", True) or flags & getattr(os, "O_NOFOLLOW", 0)
                          or exclusive and flags & exclusive == exclusive)
            reached, end = absolute(as_own(path) if isinstance(path, (str, bytes)) else path, listing,
                                    values.get("dir_fd"), follow)
            name = min((n for n in reached if hidden(n)), default="")
            if name:  # passed on as a name of nothing, or a descriptor not open, so that the real call refuses
                # what it refuses of the rest as it would; then answered as the condition answers
                try:
                    answer = real(**{**values, slot: no_fd if isinstance(path, int) else no_name})
                except OSError:
                    answer = False
                if access:
                    return answer
                raise hidden_by(given[slot])
            try:
                result = real(**values)
            except OSError as e:  # named as the real call names it: by what it was given (a descriptor, a buffer, an
                # os.PathLike: H4)
                if e.filename is path:
                    e.filename = given[slot]
                raise
            if listing and end == "/proc":  # outside the PID view: the owner left out of /proc's listing
                result = Listing(result) if scandir else [n for n in result if n not in names]
            return result
        return call

    class TapFile:  # open()'s file given as a number: FileIO converts it once the mode is read, by __index__ as a
        # descriptor (a bool said, 3.13 on), and where that fails, whatever the error, by __fspath__ as a name
        def __init__(self, given):
            self.given, self.name, self.hidden = given, None, ""

        def __index__(self):
            if isinstance(self.given, bool) and bool_fd:
                warnings.warn(bool_fd[1], bool_fd[0], stacklevel=2)
            fd = operator.index(self.given)
            if not -2**31 <= fd < 2**31:
                raise OverflowError("Python int too large to convert to C int")
            if fd >= 0:
                self.hidden = min((n for n in absolute(fd, False)[0] if hidden(n)), default="")
            return no_fd if self.hidden else fd

        def __fspath__(self):
            self.name = os.fspath(self.given)
            return self.name

    def opening(real):  # io.open (open() too): the real call converts each argument itself, in its own order; a
        # descriptor is read where FileIO converts it (TapFile), and a name where FileIO opens it, with the flags it
        # made of the mode, by the stand-in's opener, or by the caller's where one is given (os.open, stood in)
        bind = binding(real)[1]

        def call(*args, **kwargs):
            try:
                given = bind(*args, **kwargs)
            except TypeError:  # arguments it refuses as given: passed to it to refuse
                return real(*args, **kwargs)
            kind, theirs, tap, original = type(given["file"]), given["opener"], None, given["file"]
            if (any(hasattr(kind, hook) for hook in ("__index__", "__int__", "__float__")) or issubclass(kind, complex)
                    ) and not issubclass(kind, float):  # a number, as _io.open asks (PyNumber_Check): FileIO's
                tap = given["file"] = TapFile(given["file"])

            def opener(name, flags):  # FileIO's: NAME as it gives it (the tap, where a number was taken as a name)
                taken = tap.name if name is tap else name
                if name is tap:
                    name = tap.given
                if theirs is not None:
                    return theirs(name, flags)
                follow = not (flags & getattr(os, "O_NOFOLLOW", 0) or exclusive and flags & exclusive == exclusive)
                reached = absolute(as_own(taken), False, None, follow)[0]
                hid = min((n for n in reached if hidden(n)), default="")
                if hid:
                    raise hidden_by(original)
                try:
                    return real_open(taken, flags, 0o666)
                except OSError as e:  # named as FileIO names it: by the file as given (H4)
                    e.filename = original
                    raise
            given["opener"] = opener
            try:
                opened = real(**given)
            except OSError:
                if tap is not None and tap.hidden:
                    raise hidden_by(None) from None
                raise
            if tap is not None:  # named as FileIO names it, by the file as given, not the tap (the break test of
                # 3779ba3, H2: open(fd).name was the tap, which json.dumps refuses)
                raw = getattr(opened, "buffer", opened)
                getattr(raw, "raw", raw).name = tap.given
            return opened
        return call

    def gone(real):  # os.kill and os.pidfd_open: the owner's pid passed on as a pid of no process, which the real
        # call answers (ESRCH), its other arguments converted and refused by it as they are
        order, bind = binding(real)

        def call(*args, **kwargs):
            try:
                given = bind(*args, **kwargs)
            except TypeError:  # arguments it refuses as given (os.kill takes no keyword): passed to it to refuse
                return real(*args, **kwargs)
            pid = as_number(given["pid"])  # as the real call converts it, once: an int, any object with __index__
            if pid is None:  # one it refuses with no hook to ask (a float): passed to it to refuse
                return real(*args, **kwargs)
            return passed_on(real, order, args, kwargs, {"pid": no_pid if pid[0] == owner else pid[1]})
        return call

    reads = [io.open, os.open, os.listdir, os.scandir, os.stat, os.lstat, os.access, os.readlink]  # io.open: open too
    supports = [getattr(os, name) for name in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks",
                                                "supports_effective_ids") if isinstance(getattr(os, name, None), set)]

    def capable():  # which of os's calls stood in for each os.supports_* set holds (as os.py made them at import)
        return [[getattr(os, name) in supported for name in ("open", "listdir", "scandir", "stat", "lstat", "access",
                                                              "readlink")] for supported in supports]
    capable_before = capable()
    stand_ins = [(real, opening(real) if real is io.open else standing_in(real)) for real in reads]
    if not refused:
        stand_ins += [(real, gone(real)) for real in (os.kill, getattr(os, "pidfd_open", None)) if real]
    accessor = getattr(pathlib, "_NormalAccessor", None)  # 3.10: pathlib's own copies, bound at its import
    for where in filter(None, (builtins, io, os, accessor)):
        for attr, value in list(vars(where).items()):
            for real, stand_in in stand_ins:
                if value is real:
                    setattr(where, attr, staticmethod(stand_in) if where is accessor else stand_in)
    for supported in supports:  # each stand-in in the sets its real call is in (the break test of 15e763d, H1)
        supported.update([stand_in for real, stand_in in stand_ins if real in supported])
    if capable() != capable_before:
        raise SystemExit(f"hide_from_proc({mode!r}): os.supports_* no longer hold the calls they held")
    # shown in effect before the sweep: each kind of read of the hidden entry answered so, and outside the PID view the
    # owner left out of /proc's listing while the sweeper's own /proc reads as it is
    target = "/proc/self" if refused else f"/proc/{owner}"
    answered = PermissionError if refused else FileNotFoundError
    directory = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)

    def opened():
        with open(f"{target}/stat"):
            pass

    try:  # the directories the reads relative to a descriptor are given, opened with the real os.open: a refusal is
        # said here, and never taken for the stand-in's answer (the break test of 5768d51, H2)
        root, exe_dir = real_open("/", by_path), real_open(os.path.dirname(exe), by_path)
        proc_dir = real_open("/proc", by_path) if refused else -1
    except OSError as e:
        raise SystemExit(f"hide_from_proc({mode!r}): a directory for the reads relative to a descriptor could not be "
                         f"opened: {e!r}")

    def listed_by(fd):  # os.listdir given FD, which it then closes
        try:
            return os.listdir(fd)
        finally:
            os.close(fd)

    def relative(read):  # READ given a descriptor of /
        read(root)

    def at_deep(read, past=False):  # READ given a descriptor of the 4094-byte directory, or of the one under it past
        # PATH_MAX, opened with the real os.open
        fd = real_open(deep[-1], by_path)
        try:
            if not past:
                return read(fd)
            under = real_open(past_name, by_path, dir_fd=fd)
            try:
                return read(under)
            finally:
                os.close(under)
        finally:
            os.close(fd)

    class Index:  # a descriptor as an object with __index__, which CPython's calls take as one (H2)
        def __init__(self, fd):
            self.fd = fd

        def __index__(self):
            return self.fd

    class Twice:  # a conversion hook that answers FIRST when first asked and THEN after: the real call asks it once
        def __init__(self, first, then):
            self.first, self.then, self.asked = first, then, 0

        def answer(self):
            self.asked += 1
            return self.first if self.asked == 1 else self.then

    class ByIndex(Twice):
        __index__ = Twice.answer

    class ByFspath(Twice):
        __fspath__ = Twice.answer

    class ByBool(Twice):
        __bool__ = Twice.answer

    class Lying(str):  # open()'s mode "r", whose str() is "x"
        def __str__(self):
            return "x"

    class Sly(str):  # a name whose own methods answer otherwise than its characters
        def startswith(self, *args):
            return False

        def split(self, *args):
            return []

    def opened_stat(*args, **kwargs):  # open()'s file's own
        with open(*args, **kwargs) as f:
            return os.fstat(f.fileno())

    def opened_by_descriptor():  # open() given a descriptor of the hidden entry that the real os.open opened, which
        # FileIO converts (TapFile: the break test of 3779ba3, H7, a TapFile that hid nothing passed the preflight)
        fd = real_open(f"{target}/stat", os.O_RDONLY)
        try:
            with open(fd, closefd=False):
                pass
        finally:
            os.close(fd)

    reads_of = [opened, lambda: pathlib.Path(f"{target}/stat").read_text(),
                lambda: os.close(os.open(f"{target}/stat", os.O_RDONLY)),
                lambda: os.stat(target), lambda: os.lstat(target), lambda: os.readlink(f"{target}/exe"),
                lambda: os.listdir(f"{target}/fd"), lambda: os.scandir(f"{target}/fd"),
                lambda: relative(lambda root: os.close(os.open(f"{target[1:]}/stat", os.O_RDONLY, dir_fd=root))),
                lambda: relative(lambda root: os.stat(target[1:], dir_fd=root)),
                # by an __index__ dir_fd, and relative to AT_FDCWD (the break test of 15e763d, H2)
                lambda: relative(lambda root: os.stat(target[1:], dir_fd=Index(root))),
                lambda: os.stat(os.path.relpath(target), dir_fd=at_cwd)]
    if refused:
        reads_of += [lambda: os.listdir("/proc"), lambda: os.scandir("/proc"),
                     lambda: os.close(os.open("/proc", directory)),
                     lambda: relative(lambda root: os.close(os.open("proc", directory, dir_fd=root)))]
    entry = target[len("/proc/"):]
    nothing_path = pathlib.Path(links, "none")  # a name of nothing outside /proc, as an os.PathLike
    reads_of += [lambda: os.stat(f"{to_proc}/{entry}"),  # through the preflight's own link to /proc
                 lambda: os.stat(f"{to_proc}/{entry}/.."),  # passing through the entry and leaving it
                 lambda: os.stat(f"{target}/.."),  # the same, by name (the break test of 722941b, H1)
                 # through the link to the entry by calls that follow no last part: a trailing slash follows it, as
                 # "//", "/." and "/.." do (Codex's eighty-seventh review, its first P2)
                 lambda: os.lstat(f"{to_entry}/"), lambda: os.readlink(f"{to_entry}/"),
                 lambda: os.stat(f"{to_entry}/", follow_symlinks=False),
                 lambda: os.close(os.open(f"{to_entry}/", by_path | os.O_NOFOLLOW)),
                 lambda: os.lstat(f"{to_entry}//"), lambda: os.lstat(f"{to_entry}/."),
                 lambda: os.lstat(f"{to_entry}/.."),
                 lambda: os.stat(f"{alias}/{entry}"),  # through a relative link whose target holds "[" (its second)
                 # a walk past PATH_MAX (the break test of 15e763d, H3), from a descriptor of the deep directory
                 lambda: at_deep(lambda fd: os.stat(f"p/{entry}", dir_fd=fd)),
                 # from a descriptor whose name is past PATH_MAX (the break test of e195b9a, H4)
                 lambda: at_deep(lambda fd: os.stat(f"p/{entry}", dir_fd=fd), past=True),
                 opened_by_descriptor]
    if refused:
        reads_of.append(lambda: os.stat(to_proc))  # the link followed: to /proc itself
    for given in (f"{target}/stat", f"{target}/stat".encode(), pathlib.Path(f"{target}/stat"), nothing_path):
        for label, read in (("os.stat", os.stat), ("open", open)):  # named by what it was given, with the system's
            # text, as the real call names it
            try:  # (H4: a hidden name's error named by the hidden prefix, with a text of the stand-in's; an
                read(given)  # os.PathLike's by the str it gave)
            except OSError as e:
                if e.filename == given and type(e.filename) is type(given) and e.strerror == os.strerror(e.errno):
                    continue
                raise SystemExit(f"hide_from_proc({mode!r}): {label}({given!r}) was answered {e!r}, not "
                                 "named as the real call names it") from None
            raise SystemExit(f"hide_from_proc({mode!r}): {label}({given!r}) was not refused")
    if dev_fd:  # a name into /proc through /dev/fd (the break test of 5768d51, H4)
        reads_of.append(lambda: os.stat(f"/dev/fd/../../{entry}"))
    reads_of += [lambda: opened_stat(to_entry, Lying("r")),  # open()'s mode and a name by their own characters, not
                 lambda: os.stat(Sly(target))]  # by what str() or the name's methods answer (Codex's 93rd review)
    if buffers:  # 3.10: a name given as a buffer, which the real call takes (deprecated)
        reads_of.append(lambda: os.stat(bytearray(target.encode())))
    for number, read in enumerate(reads_of):
        try:
            read()
        except answered:
            continue
        except OSError as e:
            raise SystemExit(f"hide_from_proc({mode!r}): read {number} of {target} was not answered "
                             f"{answered.__name__}: {e!r}")
        raise SystemExit(f"hide_from_proc({mode!r}): read {number} of {target} was not answered {answered.__name__}")
    try:  # one read relative to a descriptor outside /proc, and the links to /proc and to the entry read as links:
        # none refused
        os.stat(os.path.basename(exe), dir_fd=exe_dir)
        # an ordinary directory past PATH_MAX, by its descriptor, a plain file in it relative to that descriptor, and
        # by a name past PATH_MAX: found, as the real call finds them (ChatGPT's review of c1c32136, P2-01: each was
        # taken for the hidden entry, there being no name of it to read)
        at_deep(lambda fd: os.stat(fd), past=True)
        at_deep(lambda fd: listed_by(real_open(past_name, directory, dir_fd=fd)))  # read: not O_PATH, which
        # no listing takes
        at_deep(lambda fd: os.stat("f", dir_fd=fd), past=True)
        at_deep(lambda fd: os.stat(f"{past_name}/f", dir_fd=fd))
        try:  # one part past NAME_MAX, no /proc: the kernel's own ENAMETOOLONG (the break test of e195b9a, H5)
            os.stat(os.path.join(links, "n" * 300))
        except OSError as e:
            if e.errno != errno.ENAMETOOLONG:
                raise

        plain_entry = os.lstat(os.path.join(plain, "proc", entry_name))  # a plain file, through a link and ".."
        got = os.stat(f"{plain}/up/" + "../" * (len(climb) - 1) + f"proc/{entry_name}")  # where the kernel goes (H3)
        if (got.st_dev, got.st_ino) != (plain_entry.st_dev, plain_entry.st_ino):
            raise SystemExit(f"hide_from_proc({mode!r}): a name through a link and \"..\" reached another file")
        named = real_open(exe, os.O_RDONLY)  # open()'s files named as given: a descriptor by the int, a name by the str
        try:  # (the break test of 3779ba3, H2: a descriptor was named by the stand-in's tap)
            with open(named, "rb", closefd=False) as by_fd, open(exe, encoding="latin-1") as by_name:
                names_given = [by_fd.name, by_name.name]
        finally:
            os.close(named)
        if names_given != [named, exe] or type(names_given[0]) is not int:
            raise SystemExit(f"hide_from_proc({mode!r}): open()'s files were named {names_given!r}, not as given")

        def no_follow(name, flags):  # an opener that adds O_NOFOLLOW (the break test of 15e763d, H4)
            return os.open(name, flags | os.O_NOFOLLOW)
        for link in (to_proc, to_entry):
            os.lstat(link)
            os.readlink(link)
            os.stat(link, follow_symlinks=False)
            os.stat(link, follow_symlinks=0)  # any false value (the break test of 15e763d, H4)
            fd = os.open(link, getattr(os, "O_PATH", 0) | os.O_NOFOLLOW)
            try:
                os.stat(fd)  # the descriptor's own file: the link
            finally:
                os.close(fd)
            for made in (lambda at: os.close(os.open(at, os.O_WRONLY | os.O_CREAT | os.O_EXCL)),
                         lambda at: open(at, "x").close(), lambda at: open(at, opener=no_follow).close()):
                try:  # the link not followed: the kernel's EEXIST and ELOOP, not the stand-in's answer
                    made(link)
                except OSError as e:
                    if e.errno not in (errno.EEXIST, errno.ELOOP):
                        raise
    except OSError as e:
        raise SystemExit(f"hide_from_proc({mode!r}): a read outside /proc was refused: {e!r}")
    if refused:  # relative to a descriptor of /proc the real os.open opened: refused (the break test of 722941b, H3)
        for read in (lambda: os.stat("self", dir_fd=proc_dir), lambda: os.stat("self", dir_fd=Index(proc_dir)),
                     lambda: os.stat(Index(proc_dir))):  # also by an __index__ object (the break test of 15e763d, H2)
            try:
                read()
            except PermissionError:
                continue
            raise SystemExit(f"hide_from_proc({mode!r}): a read by or relative to a descriptor of /proc was not "
                             "refused")
    if os.access(target, os.F_OK):
        raise SystemExit(f"hide_from_proc({mode!r}): os.access found {target}")

    def os_opened_stat(*args):  # os.open's
        fd = os.open(*args)
        try:
            return os.fstat(fd)
        finally:
            os.close(fd)
    exe_file = real_open(exe, os.O_RDONLY)
    try:  # each argument a stand-in reads, by a hook that answers otherwise when asked again: asked once, and the
        # call given what it answered then (Codex's ninety-third review)
        exe_own, dir_own, link_own = os.stat(exe), os.stat(exe_dir), os.lstat(to_entry)
        hook_flags = (getattr(os, "O_PATH", 0) | os.O_NOFOLLOW, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        for number, (hook, read, own) in enumerate((
                (ByFspath(exe, target), lambda hook: os.stat(hook), exe_own),
                (ByFspath(exe, f"{target}/stat"), lambda hook: opened_stat(hook, "rb"), exe_own),
                (ByIndex(exe_dir, root), lambda hook: os.stat(hook), dir_own),
                (ByIndex(exe_file, root), lambda hook: opened_stat(hook, "rb", closefd=False), exe_own),
                (ByIndex(exe_dir, root), lambda hook: os.stat(os.path.basename(exe), dir_fd=hook), exe_own),
                (ByIndex(*hook_flags), lambda hook: os_opened_stat(to_entry, hook), link_own),
                (ByBool(False, True), lambda hook: os.stat(to_entry, follow_symlinks=hook), link_own))):
            got = read(hook)
            if (got.st_dev, got.st_ino) != (own.st_dev, own.st_ino) or hook.asked != 1:
                raise SystemExit(f"hide_from_proc({mode!r}): read {number} by a hook was not given what the hook "
                                 f"answered first (asked {hook.asked} times)")
    except OSError as e:
        raise SystemExit(f"hide_from_proc({mode!r}): a read by a hook was refused: {e!r}")
    finally:
        os.close(exe_file)

    class Traced:  # an argument whose conversion hook says in LOG that it was asked, then makes THEN's change
        def __init__(self, log, label, value, then=None):
            self.log, self.label, self.value, self.then = log, label, value, then

        def asked(self, hook):
            self.log.append(f"{self.label}.{hook}")
            if self.then:
                self.then()
            return self.value

    class TracedIndex(Traced):
        def __index__(self):
            return self.asked("index")

    class TracedPath(Traced):
        def __fspath__(self):
            return self.asked("fspath")

    class TracedTruth(Traced):
        def __bool__(self):
            return self.asked("bool")

    class TracedEither(Traced):  # open()'s closefd, which 3.10 converts by __index__ and 3.12 on by __bool__
        def __index__(self):
            return int(self.asked("index"))

        def __bool__(self):
            return bool(self.asked("bool"))

    class TracedFallback(TracedPath):  # open()'s file: a number whose __index__ fails, so FileIO takes it as a name
        def __index__(self):
            self.log.append(f"{self.label}.index")
            raise ValueError("not a descriptor")

    def outcome(got):  # what a call answered, as compared: the file it reached, or what it gave
        if isinstance(got, os.stat_result):
            return "stat", got.st_dev, got.st_ino
        if isinstance(got, io.IOBase):
            with got:
                return (type(got).__name__, *os.fstat(got.fileno())[1:3])
        if isinstance(got, int) and not isinstance(got, bool):  # a descriptor os.open opened
            try:
                return ("descriptor", *os.fstat(got)[1:3])
            finally:
                os.close(got)
        if isinstance(got, (bool, str, list)):
            return type(got).__name__, sorted(got) if isinstance(got, list) else got
        with got:  # os.scandir's entries
            return "entries", sorted(entry.name for entry in got)

    def traced(call, make, first, second):  # the hooks CALL asks, and the warnings it gives, in order, and what it
        # answers, for the arguments MAKE makes of FIRST, a name or descriptor that a later hook changes to SECOND
        log = []
        with warnings.catch_warnings():
            warnings.simplefilter("always")
            warnings.showwarning = lambda message, category, *args, **kwargs: log.append(
                f"{category.__name__}: {message}")
            try:
                got = outcome(make(log, first, second)(call))
            except Exception as e:  # noqa: BLE001 - compared, not handled
                got = "raised", type(e).__name__, getattr(e, "errno", None), str(e)
        return log, got

    def to(tracer, value):  # a hook's change: TRACER gives VALUE from then on
        return lambda: setattr(tracer, "value", value)

    def by_buffering(log, first, second):  # open() converts its buffering and closefd before its file
        file = TracedPath(log, "file", first)
        return lambda call: call(file, "rb", buffering=TracedIndex(log, "buffering", -1, to(file, second)),
                                 closefd=TracedEither(log, "closefd", True))

    def by_buffering_fd(log, first, second):  # and a descriptor, which FileIO converts once the mode is read
        file = TracedIndex(log, "file", first)
        return lambda call: call(file, "rb", buffering=TracedIndex(log, "buffering", -1, to(file, second)),
                                 closefd=False)

    def fallen_back(log, first, second):
        return lambda call: call(TracedFallback(log, "file", first), "rb")

    def by_flags(log, first, second):  # os.open: its path, flags, mode, dir_fd
        path = TracedPath(log, "path", first)
        return lambda call: call(path, TracedIndex(log, "flags", os.O_RDONLY, to(path, second)),
                                 TracedIndex(log, "mode", 0o777), dir_fd=TracedIndex(log, "dir_fd", root))

    def by_follow(log, first, second):  # os.stat: its path, dir_fd, follow_symlinks
        path = TracedPath(log, "path", first)
        return lambda call: call(path, dir_fd=TracedIndex(log, "dir_fd", root),
                                 follow_symlinks=TracedTruth(log, "follow", True, to(path, second)))

    def by_follow_fd(log, first, second):
        path = TracedIndex(log, "path", first)
        return lambda call: call(path, follow_symlinks=TracedTruth(log, "follow", True, to(path, second)))

    def by_follow_buffer(log, first, second):  # 3.10: a buffer, whose bytes the real call takes as it converts it
        path = bytearray(first.encode())
        return lambda call: call(path, follow_symlinks=TracedTruth(
            log, "follow", True, lambda: path.__setitem__(slice(None), second.encode())))

    def by_dir_fd(log, first, second):  # os.lstat and os.readlink: the path, dir_fd
        path = TracedPath(log, "path", first)
        return lambda call: call(path, dir_fd=TracedIndex(log, "dir_fd", root, to(path, second)))

    def by_mode(log, first, second):  # os.access: its path, mode, dir_fd, effective_ids, follow_symlinks
        path = TracedPath(log, "path", first)
        return lambda call: call(path, TracedIndex(log, "mode", os.F_OK, to(path, second)),
                                 dir_fd=TracedIndex(log, "dir_fd", root), effective_ids=TracedTruth(log, "eff", False),
                                 follow_symlinks=TracedTruth(log, "follow", True))

    def listed(log, first, second):
        return lambda call: call(TracedPath(log, "path", first))

    def refusing(build):  # a call that the real call refuses at an argument, after it converted those before it
        return lambda log, first, second: lambda call: build(log, call)

    orders = [lambda log, call: call(TracedPath(log, "file", exe), "rb", buffering=TracedIndex(log, "buffering", -1),
                                     encoding=5),
              lambda log, call: call(TracedPath(log, "file", exe), "q", buffering=TracedIndex(log, "buffering", -1)),
              lambda log, call: call(TracedPath(log, "path", exe), TracedIndex(log, "flags", 0), 1.5,
                                     dir_fd=TracedIndex(log, "dir_fd", root)),
              lambda log, call: call(TracedPath(log, "path", exe), dir_fd=1.5,
                                     follow_symlinks=TracedTruth(log, "follow", True)),
              lambda log, call: call(TracedPath(log, "path", exe), 1.5, dir_fd=TracedIndex(log, "dir_fd", root),
                                     effective_ids=TracedTruth(log, "eff", False)),
              lambda log, call: call(False, follow_symlinks=TracedTruth(log, "follow", True)),  # a bool descriptor
              lambda log, call: call(exe, dir_fd=False, follow_symlinks=TracedTruth(log, "follow", True)),
              lambda log, call: call(False, "rb", buffering=TracedIndex(log, "buffering", -1), closefd=False),
              lambda log, call: call(TracedIndex(log, "pid", no_pid), TracedIndex(log, "signal", 0)),
              lambda log, call: call(TracedIndex(log, "pid", no_pid), TracedIndex(log, "flags", 0))]
    real_io_open, real_os_open, real_listdir, real_scandir, real_stat, real_lstat, real_access, real_readlink = reads
    stood, nothing = dict(stand_ins), os.path.join(links, "none")  # a name of nothing outside /proc
    exe_file, devnull = real_open(exe, os.O_RDONLY), real_open("/dev/null", os.O_RDONLY)
    try:
        cases = [  # (the real call, how its arguments are made, the two names it is given, a hidden one, or None)
            (real_io_open, by_buffering, (exe, "/dev/null"), f"{target}/stat"),
            (real_io_open, by_buffering_fd, (exe_file, devnull), None),
            (real_io_open, fallen_back, (exe, "/dev/null"), f"{target}/stat"),
            (real_os_open, by_flags, (exe, "/dev/null"), f"{target}/stat"),
            (real_stat, by_follow, (exe, "/dev/null"), target), (real_stat, by_follow_fd, (exe_dir, root), None),
            (real_lstat, by_dir_fd, (to_proc, alias), target), (real_access, by_mode, (exe, nothing), target),
            (real_readlink, by_dir_fd, (to_proc, alias), f"{target}/exe"),
            (real_listdir, listed, (os.path.dirname(exe), "/"), f"{target}/fd"),
            (real_scandir, listed, (os.path.dirname(exe), "/"), f"{target}/fd"),
            *[(real, refusing(build), (None, None), None) for real, build in zip(
                (real_io_open, real_io_open, real_os_open, real_stat, real_access, real_stat, real_stat, real_io_open,
                 real_kill, real_pidfd), orders)
              if real is not None]]
        if buffers:
            cases.append((real_stat, by_follow_buffer, (exe, "/dev/null"), target))
        for number, (real, make, (first, second), hid) in enumerate(cases):
            asked = traced(real, make, first, second)
            own = traced(stood.get(real, real), make, first, second)
            if own != asked:
                raise SystemExit(f"hide_from_proc({mode!r}): traced call {number} asked {own[0]} and answered "
                                 f"{own[1]}, where the real call asked {asked[0]} and answered {asked[1]}")
            if hid is None:
                continue
            taken = [traced(real, make, name, name)[1] for name in (first, second)]
            if taken[0] == taken[1] or asked[1] not in taken:
                raise SystemExit(f"hide_from_proc({mode!r}): traced call {number}: which name the real call took "
                                 f"could not be told ({asked[1]}, {taken})")
            hid_answer = (("bool", False) if real is real_access else
                          ("raised", answered.__name__, errno.EACCES if refused else errno.ENOENT))
            took_first = asked[1] == taken[0]
            for given_names, expected in (((first, hid), taken[0] if took_first else hid_answer),
                                          ((hid, first), hid_answer if took_first else taken[0])):
                log, got = traced(stood.get(real, real), make, *given_names)
                if (log, got[:3] if got[0] == "raised" else got) != (asked[0], expected):
                    raise SystemExit(f"hide_from_proc({mode!r}): traced call {number} given {given_names} asked {log} "
                                     f"and answered {got}, not {asked[0]} and {expected}")
    finally:
        os.close(exe_file)
        os.close(devnull)
    def parts(name):
        return len([part for part in name.split("/") if part])
    for name, expected in ((f"{nothing}/..{'/..' * parts(links)}{target}", errno.ENOENT),  # through an absent part,
                           (f"{exe}/..{'/..' * parts(os.path.dirname(exe))}{target}", errno.ENOTDIR)):  # and a file,
        try:  # and then ".." into /proc: the kernel's own error there, not the stand-in's answer (H11)
            os.stat(name)
        except OSError as e:
            if e.errno == expected:
                continue
            raise SystemExit(f"hide_from_proc({mode!r}): {name} was answered {e!r}, not as the kernel answers it "
                             f"({errno.errorcode[expected]})") from None
        raise SystemExit(f"hide_from_proc({mode!r}): {name} was found")
    for number, made in enumerate((  # what the real call refuses, refused as it is, not answered as hidden
            lambda: os.stat(file=target), lambda: os.listdir(f"{target[1:]}/fd", dir_fd=root),  # keywords
            lambda: opened_stat(f"{target}/stat", 5), lambda: os.stat(os.path.relpath(target), dir_fd=1.5),
            lambda: os.open(f"{target}/stat", os.O_RDONLY, 1.5), lambda: os.access(target, 1.5),  # not read here
            lambda: at_deep(lambda fd: os.lstat(fd), past=True),  # a descriptor, which os.lstat takes none of
            lambda: at_deep(lambda fd: os.stat(fd, follow_symlinks=False), past=True))):  # ValueError
        try:
            made()
        except (TypeError, ValueError):
            continue
        except OSError as e:
            raise SystemExit(f"hide_from_proc({mode!r}): call {number}, which the real call refuses, was answered "
                             f"{e!r}")
        raise SystemExit(f"hide_from_proc({mode!r}): call {number}, which the real call refuses, was not refused")
    if not refused:  # the owner's pid answered as the real call answers a pid of no process: given as an int, as an
        # object with __index__ (Codex's ninety-second review), by a hook that answers otherwise when asked again
        # (its ninety-third), to os.pidfd_open by name too, and with arguments the real call refuses
        def answer(call, *args):  # what CALL answers: its error's type and errno, or "found"
            try:
                got = call(*args)
            except Exception as e:  # noqa: BLE001 - compared, not handled
                return type(e).__name__, getattr(e, "errno", None)
            if isinstance(got, int):  # os.pidfd_open's
                os.close(got)
            return "found"
        none = answer(real_kill, no_pid, 0)
        pids = [(none, lambda: os.kill(owner, 0)), (none, lambda: os.kill(Index(owner), 0)),
                 (none, lambda: os.kill(ByIndex(no_pid, owner), 0)),
                 (none, lambda: os.kill(ByIndex(owner, os.getpid()), 0)),
                 (answer(real_kill, no_pid, 1.5), lambda: os.kill(owner, 1.5))]
        if real_pidfd:
            none = answer(real_pidfd, no_pid)
            pids += [(none, lambda: os.pidfd_open(owner)), (none, lambda: os.pidfd_open(Index(owner))),
                      (none, lambda: os.pidfd_open(pid=Index(owner))),
                      (none, lambda: os.pidfd_open(ByIndex(no_pid, owner))),
                      (none, lambda: os.pidfd_open(pid=ByIndex(no_pid, owner))),
                      (none, lambda: os.pidfd_open(ByIndex(owner, os.getpid()))),
                      (answer(real_pidfd, no_pid, 1 << 30), lambda: os.pidfd_open(owner, 1 << 30))]
        for number, (expected, call) in enumerate(pids):
            got = answer(call)
            if got != expected:
                raise SystemExit(f"hide_from_proc({mode!r}): pid {owner} was answered {got} by call {number}, not "
                                 f"{expected}, as a pid of no process is")
        for taken in (lambda: os.kill(pid=owner, signal=0), lambda: os.kill(float(owner), 0)):  # what the real
            try:  # os.kill refuses (a keyword, a float), refused as it is, not answered for the owner
                taken()
            except TypeError:
                continue
            except ProcessLookupError:
                pass
            raise SystemExit(f"hide_from_proc({mode!r}): os.kill took a pid the real call refuses")
        def by_descriptor(read):  # READ given a descriptor of /proc, opened through one of / (as os.fwalk opens it)
            listings = []
            relative(lambda root: listings.append(at(read, os.open("proc", directory, dir_fd=root))))
            return listings[0]

        def at(read, fd):
            try:
                return read(fd)
            finally:
                os.close(fd)

        def scanned(where):
            with os.scandir(where) as entries:
                return [e.name for e in entries]
        proc = os.open("proc", directory, dir_fd=root)
        try:  # by a descriptor of /proc: the owner not found, this process found (H1)
            for pid, seen in ((owner, False), (os.getpid(), True)):
                try:
                    os.stat(str(pid), dir_fd=proc)
                    shown = True
                except FileNotFoundError:
                    shown = False
                if shown != seen:
                    raise SystemExit(f"hide_from_proc({mode!r}): pid {pid} was {'not ' * seen}found relative to a "
                                     "descriptor of /proc")
        finally:
            os.close(proc)
        listings = {"listdir": os.listdir("/proc"), "scandir": scanned("/proc"),
                    "listdir by descriptor": by_descriptor(os.listdir), "scandir by descriptor": by_descriptor(scanned),
                    "listdir by an __index__ descriptor": by_descriptor(lambda fd: os.listdir(Index(fd))),
                    "listdir through /proc/self/root": os.listdir("/proc/self/root/proc")}
        for how, listed in listings.items():
            if str(owner) in listed or str(os.getpid()) not in listed:
                raise SystemExit(f"hide_from_proc({mode!r}): /proc's listing ({how}) shows the owner, or not this "
                                 "process")
        pathlib.Path("/proc/self/status").read_text()  # its own view as it is: raises if not
        # and nothing else of /proc hidden: this process's own descriptors and the lock table read as they are, each
        # entry the real listing shows both before and after the stand-in's is in the stand-in's, the owner's alone
        # left out, and a pid that begins with the owner's digits is not the owner's (the break test of 3779ba3, H8: a
        # stand-in that hid /proc/self/fd and /proc/locks too, or every pid that begins with the owner's, passed)
        try:
            os.listdir("/proc/self/fd")
            pathlib.Path("/proc/locks").read_text()
        except OSError as e:
            raise SystemExit(f"hide_from_proc({mode!r}): a read of /proc outside the owner's entry was refused: {e!r}")
        before, shown, after = set(real_listdir("/proc")), set(os.listdir("/proc")), set(real_listdir("/proc"))
        if (before & after) - shown != (before & after) & {str(owner)}:
            raise SystemExit(f"hide_from_proc({mode!r}): /proc's listing left out {sorted((before & after) - shown)}, "
                             "not the owner's entry alone")
        try:  # the owner's threads, as they are now (H12)
            tids = [tid for tid in real_listdir(f"/proc/{owner}/task") if tid != str(owner)]
        except OSError:  # the owner has ended (a sweep once it has: the lock-owner test's last rows)
            tids = []
        near = next(f"{owner}{digit}" for digit in "0123456789" if f"{owner}{digit}" not in tids)  # not a thread of
        # the owner's, which may be one (owner 123, thread 1230: ChatGPT's review of c1c32136, P2-03)
        if any(hidden(name) for name in (f"/proc/{near}", f"/proc/{near}/stat", f"/proc/{owner}x")):
            raise SystemExit(f"hide_from_proc({mode!r}): a pid that begins with the owner's ({owner}) is hidden")
        for tid in tids:
            try:
                os.stat(f"/proc/{tid}/status")
            except FileNotFoundError:
                continue
            raise SystemExit(f"hide_from_proc({mode!r}): the owner's thread {tid} was found at /proc/{tid}")
    for fd in (root, exe_dir, proc_dir):
        if fd >= 0:
            os.close(fd)


# what a hook names until it is removed (remove_recording_hook), in order: a claim's temporary lock file left by a
# failed rollback (claim_hook), its .pth, its hook file, its lock
HOOK_FILES = ("part", "pth", "hook", "lock_path")


def remove_recording_hook(hook: dict, close=os.close) -> None:
    """HOOK removed: its .pth, its hook file, then its lock, still held, each named in HOOK until it is gone; its lock's
    descriptor is closed whatever happens (finally), which releases the lock. The first file that cannot be removed
    stops the removal there, and its error is raised: that file, those after it and the lock file stay named in HOOK,
    so that a later call can remove them, as can a later run's sweep (remove_left_hooks) once the lock is released
    (GPT's seventy-third review, F2: a failed removal lost both the paths and the descriptor, which was never closed).
    The lock's descriptor stays named in HOOK until its close is known to have taken effect (close_owned), and a
    failure of that close is raised once the files are removed (GPT's seventy-seventh review, F2: it was taken out of
    HOOK before its close, which a refusal then lost); where a removal and that close both fail, both are said in one
    OSError, chained to the removal's (its seventy-eighth). CLOSE: os.close, or a test's stand-in."""
    unclosed: list[str] = []
    removal: OSError | None = None
    try:
        for kind in HOOK_FILES:
            if hook.get(kind):
                Path(hook[kind]).unlink(missing_ok=True)
                del hook[kind]
    except OSError as e:
        removal = e
    finally:
        if hook.get("lock") is not None:
            owned = [hook["lock"]]
            unclosed = close_owned(owned, close)
            if not owned:
                del hook["lock"]
    if removal is not None and unclosed:  # both said: the first never hides the second (GPT's seventy-eighth review)
        raise OSError(f"{removal!r}; and a recording hook's lock descriptor: {'; '.join(unclosed)}") from removal
    if removal is not None:
        raise removal
    if unclosed:
        raise OSError(f"a recording hook's lock descriptor: {'; '.join(unclosed)}")


def kill_and_reap(proc, after_kill: float) -> list[str]:
    """PROC, this runner's own direct child, killed and reaped within bounds, each step on its own and none skipping
    the next: while its end is unknown (its returncode None), SIGKILL (a refusal named), then a wait of AFTER_KILL s (its
    timeout, or an error, named), twice at most (GPT's seventy-seventh review, F1: a refused kill, or a first refused
    wait after it, returned at once and left a live child unreaped). Returns each step that failed, and "it was not
    reaped" where it still was not; [] where it had ended, or was killed, and was reaped with nothing failing. No wait
    here is unbounded. end_bounded, end_child and B4's launcher end a child through it."""
    problems: list[str] = []
    for _ in range(2):
        if proc.returncode is not None:
            break
        try:
            proc.kill()  # its own unreaped child (its returncode unknown): its pid is still its own
        except Exception as e:  # noqa: BLE001 - any error, not only an OSError, named and never raised past the
            # reap (GPT's seventy-ninth review, F1's sweep)
            problems.append(f"its SIGKILL was refused ({e!r})")
        try:
            proc.wait(timeout=after_kill)
        except subprocess.TimeoutExpired:
            problems.append(f"it was not seen to end within {after_kill} s of its SIGKILL")
        except Exception as e:  # noqa: BLE001 - likewise: named, and the reap goes on
            problems.append(f"its wait after its SIGKILL failed ({e!r})")
    if proc.returncode is None:
        problems.append("it was not reaped")
    return problems


# Whether read_pipes reads a child's pipes in threads of this runner's own (Windows, where select.poll cannot poll a
# pipe) or polls them from the calling thread (elsewhere). A test of this file takes the threads' path on Linux too
READ_IN_THREADS = WINDOWS


def read_pipes(proc, deadline: float) -> tuple[bytes, bytes, bool, list[str]]:
    """What PROC's stdout and stderr give until each ends (a read of 0 bytes) or DEADLINE (time.monotonic()), read by
    this runner and never by Popen.communicate, which closed each pipe itself at its end, so that a close refused before
    close(2) left the descriptor open and its file object closed, out of close_owned's reach (GPT's seventy-eighth
    review, F2). No pipe is closed here: close_pipes closes them (close_owned). Returns (out, err, whether both ended,
    each read's failure). Elsewhere than Windows, each pipe is polled (select.poll) with the time left, and read once it
    is ready, in this thread. On Windows (READ_IN_THREADS) a thread of this runner's own per pipe (proc.stdout_thread,
    proc.stderr_thread, as Popen names its own) reads it to its end, never closes it, and is joined until DEADLINE; one
    still reading then is left to read, and its pipe left to it (close_pipes names it). The reading itself is guarded
    as a whole (GPT's seventy-ninth review, F1: a failure of the poller's setup or of a poll, or a reader thread that
    could not start, raised out of here before end_bounded's kill_and_reap, and left the child running): any error of
    it is returned as a failure, named, the pipes not seen to end, and what was read until then kept; a reader thread
    already started reads on, and its pipe is left to it (pipes_to_close)."""
    got: dict[str, list[bytes]] = {"stdout": [], "stderr": []}
    failed: list[str] = []
    ended = False
    try:
        pipes = [(name, pipe) for name, pipe in (("stdout", proc.stdout), ("stderr", proc.stderr)) if pipe is not None]
        if READ_IN_THREADS:
            import threading

            def reader(fd, chunks, name):  # to its end; its pipe never closed here
                try:
                    while True:
                        chunk = os.read(fd, 65536)
                        if not chunk:
                            return
                        chunks.append(chunk)
                except Exception as e:  # noqa: BLE001 - named, never lost in the thread
                    failed.append(f"its {name}'s read failed ({e!r})")
            for name, pipe in pipes:
                thread = threading.Thread(target=reader, args=(pipe.fileno(), got[name], name), daemon=True)
                setattr(proc, f"{name}_thread", thread)
                thread.start()
            for name, _ in pipes:
                getattr(proc, f"{name}_thread").join(max(0.0, deadline - time.monotonic()))
            ended = not any(getattr(proc, f"{name}_thread").is_alive() for name, _ in pipes)
        else:
            import select
            ready, names = select.poll(), {}
            for name, pipe in pipes:
                names[pipe.fileno()] = name
                ready.register(pipe.fileno(), select.POLLIN)
            while names:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                for fd, _ in ready.poll(left * 1000):
                    try:
                        chunk = os.read(fd, 65536)  # ready: it does not wait
                    except OSError as e:
                        failed.append(f"its {names[fd]}'s read failed ({e!r})")
                        chunk = b""
                    if chunk:
                        got[names[fd]].append(chunk)
                    else:  # its end (or a failed read): not polled again
                        ready.unregister(fd)
                        del names[fd]
            ended = not names
    except Exception as e:  # noqa: BLE001 - the reading itself failed: named, its pipes not seen to end
        # (end_bounded then kills and reaps the child: GPT's seventy-ninth review, F1)
        failed.append(f"its pipes' reading failed ({e!r})")
        ended = False
    return b"".join(got["stdout"]), b"".join(got["stderr"]), ended, failed


def end_bounded(proc, limit: float, after_kill: float, who: str, held_why: str):
    """PROC (this runner's own direct child, its stdout and stderr piped, in bytes) waited for at most LIMIT s, with
    what it writes read meanwhile (read_pipes, never Popen.communicate: GPT's seventy-eighth review, F2); past LIMIT,
    still running, it is sent SIGKILL and waited for at most AFTER_KILL s more: no wait here is unbounded, and its
    pipes are never read to their end (the caller closes them, each on its own). Returns (out, err, hung, held,
    unended): what it wrote by then; HUNG, LIMIT where it did not end within it; HELD (HELD_WHY) where it ended but its
    pipes were still held at LIMIT, by something it started; UNENDED, naming WHO, where its SIGKILL was refused, or it
    was not seen to end within AFTER_KILL s of it, or its wait, its status check at LIMIT (GPT's seventy-eighth review,
    F1) or a read of its pipes failed (an error: it is then killed and reaped as past LIMIT, and named, GPT's
    seventy-sixth review, F1). Past LIMIT it is ended by kill_and_reap, which never stops at a refused kill or wait
    (its seventy-seventh, F1). B3's runner's bounds (b3_reap, GPT's fiftieth review, F2), shared with the recording
    hook's probe (its seventy-third review, F3)."""
    hung = held = None
    deadline = time.monotonic() + limit
    out, err, ended, failed = read_pipes(proc, deadline)
    if failed:  # not read: not seen to end, so killed and reaped as past its limit, and named
        first = f"{who}'s pipes could not be read ({'; '.join(failed)})"
    elif ended:  # both pipes at their end: its own end waited for within the time left
        try:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            return out, err, None, None, None
        except subprocess.TimeoutExpired:
            hung = limit
            first = f"{who} did not end within {hung} s"
        except Exception as e:  # noqa: BLE001 - its wait failed (refused, or any other error: GPT's seventy-ninth
            # review, F1's sweep): not seen to end, so killed and reaped as past its limit, and named (GPT's
            # seventy-sixth review, F1: a failed wait skipped the kill and the bounded reap after it)
            first = f"{who}'s wait failed ({e!r})"
    else:  # its pipes still open at LIMIT: it ended (something it started holds them), or it runs on
        try:
            gone = proc.poll() is not None
        except Exception as e:  # noqa: BLE001 - its status check refused, or any other error (GPT's seventy-ninth
            # review, F1's sweep): not seen to end, so killed and reaped, and named (GPT's seventy-eighth review, F1: a
            # refused poll escaped here before kill_and_reap, and left it running)
            gone, first = False, f"{who}'s status check failed ({e!r})"
        else:
            first = None
        if gone:
            return out, err, None, held_why, None
        if first is None:
            hung = limit
            first = f"{who} did not end within {hung} s"
    problems = kill_and_reap(proc, after_kill)  # bounded; never ends at the first refusal (its seventy-seventh, F1)
    if not problems:
        return out, err, hung, held, (None if hung else f"{first}; it was then ended and reaped ({proc.returncode})")
    tail = ("it and what it held may run on" if proc.returncode is None else
            f"it was then reaped ({proc.returncode})")
    return out, err, hung, held, f"{first}; then {'; '.join(problems)}: {tail}"


def pipes_to_close(proc, names: tuple[str, ...]) -> tuple[list, list[str]]:
    """PROC's pipes of NAMES (stdin, stdout, stderr) that are there: (those to close, each left to a reader thread of
    read_pipes's that still reads it, named). On Windows a reader still reading is blocked in its read, which a close
    could not end and might wait for (GPT's seventy-fourth review, F4: no unbounded wait on Windows either): its pipe is
    left to it, and named, never closed under it (GPT's seventy-eighth review, F2)."""
    closing, left = [], []
    for name in names:
        pipe, reader = getattr(proc, name), getattr(proc, f"{name}_thread", None)
        if pipe is None:
            continue
        if reader is not None and reader.is_alive():
            left.append(f"its {name} is still read by its reader thread: left to it, open")
        else:
            closing.append(pipe)
    return closing, left


def close_pipes(proc) -> list[str]:
    """PROC's stdout and stderr pipes closed (close_all: each on its own, a refused close tried once more, one still
    open then kept for the run's teardown), and never waited on. Returns each close's failure, and each pipe left to a
    reader thread that still reads it (pipes_to_close): none is ignored (GPT's seventy-seventh review, F2: every error
    here was, so a pipe left open was never named). Nothing but this runner closes them: read_pipes reads them, never
    Popen.communicate, which closed each itself at its end (GPT's seventy-eighth review, F2)."""
    closing, left = pipes_to_close(proc, ("stdout", "stderr"))
    return [*close_all(closing), *left]


def restore_handlers(saved: dict) -> list[str]:
    """Each signal handler in SAVED ({number: handler}) restored on its own: each failure returned, none skipping the
    next (GPT's seventy-seventh review: a refused restore of the first handler skipped the second)."""
    failed: list[str] = []
    for number, handler in saved.items():
        try:
            signal.signal(number, handler)
        except (OSError, ValueError, TypeError) as e:
            failed.append(f"signal {int(number)}'s handler: {e!r}")
    return failed


def ready_line(stream, seconds: float, who: str) -> bytes:
    """The first line STREAM (a pipe from this runner's own child) gives, read with a deadline of SECONDS: never a
    blocking read. Where none comes within it, or the pipe ends first, an AssertionError naming WHO. B4's read of its
    launcher's marker (GPT's sixth review of #179), shared with the hook's lock-owner test (its seventy-third review,
    F3: that test read its owner's first line with no bound)."""
    import select
    out = stream.fileno()
    os.set_blocking(out, False)
    ready = select.poll()
    ready.register(out, select.POLLIN)
    line, deadline = b"", time.monotonic() + seconds
    while b"\n" not in line:
        left = deadline - time.monotonic()
        if left <= 0:
            raise AssertionError(f"{who} did not say ready within {seconds} s: {line!r}")
        if ready.poll(left * 1000):
            chunk = os.read(out, 64)
            if not chunk:
                raise AssertionError(f"{who} ended before it said ready: {line!r}")
            line += chunk
    return line.split(b"\n")[0]


def run_bounded(args, *, capture_output: bool = True, text: bool = False, timeout: float = 60.0, check: bool = False,
                after_kill: float = 10.0, **popen_kwargs) -> subprocess.CompletedProcess:
    """ARGS run as subprocess.run(ARGS, capture_output=True, timeout=TIMEOUT, ...) runs it, but with every wait bounded
    (GPT's seventy-fourth review, F4: past its timeout, subprocess.run kills its child and then waits for it with no
    bound, and its Popen's context manager waits again on exit; on Windows its cleanup can read to the pipes' end): no
    context manager; end_bounded's reads within TIMEOUT (read_pipes, never Popen.communicate), then a kill (SIGKILL;
    TerminateProcess on Windows) and a wait of AFTER_KILL s; its pipes never read to their end after the deadline, and
    closed by close_pipes, which never waits (a pipe a reader thread still reads, on Windows, is left to it). A child
    that did not end within TIMEOUT (killed), whose kill was refused or that was not seen to end within AFTER_KILL s of
    it, or that ended with its pipes still held (by something it started), is an AssertionError naming it, and the run
    fails; so is a pipe of its whose close failed (close_pipes: GPT's seventy-seventh review, F2). Otherwise its
    CompletedProcess, its output decoded where TEXT as text=True decodes it (the locale's encoding, universal
    newlines), and, where CHECK, CalledProcessError for a status but 0. The same on every platform."""
    if not capture_output:
        raise ValueError("run_bounded captures its child's output")
    import io
    shown = " ".join(map(str, args))
    shown = shown if len(shown) <= 120 else shown[:117] + "..."
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen_kwargs)
    try:
        out, err, hung, held, unended = end_bounded(
            proc, timeout, after_kill, f"`{shown}`", f"`{shown}` ended, but its pipes were still held: something it "
                                                    "started runs on")
    finally:
        unclosed = close_pipes(proc)
    failed = [unended or held or (f"`{shown}` did not end within {hung} s (killed)" if hung else None)]
    failed = [*filter(None, failed), *(f"`{shown}`'s pipe: {problem}" for problem in unclosed)]
    if failed:
        raise AssertionError("; ".join(failed))
    if text:
        out, err = (io.TextIOWrapper(io.BytesIO(data)).read() for data in (out, err))
    done = subprocess.CompletedProcess(args, proc.returncode, out, err)
    if check:
        done.check_returncode()
    return done


# The recording hook's probe: its bound, and its bound after a SIGKILL (end_bounded); and the lock-owner test's bound
# for its owner's first line (ready_line). This file's tests of those bounds make them short
HOOK_PROBE_BOUNDS = (60.0, 10.0)
LOCK_OWNER_READY = 30.0

# The pipes a test's child is to leave held: under holding_pipes, a stand-in for subprocess.Popen._execute_child, the
# launch of a child whose argv LAUNCH accepts keeps, in this process, the child's stdout and stderr write ends
# themselves (its c2pwrite and errwrite, named in the method's own signature), which CPython closes once the child is
# launched (Popen._close_pipe_fds): that close is given -1 for their read ends (c2pread and errread), so that it
# closes neither, and the two are taken into HELD, the test's record, instead. The child's pipes stay held, as a
# descendant holding them would hold them, until the test closes them (release_pipes: close_all) in a finally. No
# other process, no descriptor passed between processes, no pidfd, and no duplicate (GPT's seventy-sixth review, F1
# and F4: a holder process, given them over a socket, could be refused that passing; its seventy-seventh, F5: a
# duplicate, os.dup's F_DUPFD_CLOEXEC, was a prerequisite a sandbox can refuse too); each is not inheritable (PEP
# 446), so no other child holds it
def holding_pipes(held: list, launch):
    real = subprocess.Popen._execute_child
    signature = inspect.signature(real)

    def execute_child(self, *args, **kwargs):
        if launch(signature.bind(self, *args, **kwargs).arguments["args"]):
            close_pipe_fds = self._close_pipe_fds  # CPython's own, bound to this Popen

            def keeping(p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite):
                held.extend(fd for fd in (c2pwrite, errwrite) if fd != -1)
                close_pipe_fds(p2cread, p2cwrite, -1, c2pwrite, -1, errwrite)
            self._close_pipe_fds = keeping
        return real(self, *args, **kwargs)
    return execute_child


def release_pipes(held: list) -> list[str]:
    """Each descriptor in HELD (holding_pipes) closed (close_all: one refused is kept until a close of it takes effect,
    GPT's seventy-seventh review, F2), HELD emptied: each close's failure returned."""
    return close_all(held)


def end_child(proc, release: float = 0.0) -> tuple[bool, list[str]]:
    """PROC, this runner's own direct child, ended and reaped, each step on its own, so that none that fails skips
    another (GPT's seventy-sixth review, F1: a wait that raised PermissionError skipped the kill, the bounded reap and
    the closes after it). Where RELEASE, a wait of RELEASE s for it to end on its own; then kill_and_reap (10 s): while
    it is not seen to end, SIGKILL and a wait of 10 s, twice at most, so that a refused kill or a wait that failed (its
    timeout, or an error) still leads to another kill and a bounded reap; then each of its pipes closed (close_all), but one that
    a reader thread of read_pipes's still reads (Windows), left to it and named (pipes_to_close). Every failure is collected, never raised, and one not
    reaped is named too. Returns (whether it ended within its release, each step that failed); its caller asserts
    both, and its returncode."""
    problems: list[str] = []
    released = False
    if release:
        try:
            proc.wait(timeout=release)
            released = True
        except subprocess.TimeoutExpired:
            pass
        except Exception as e:  # noqa: BLE001 - any error, not only an OSError (GPT's seventy-ninth review, F1's sweep)
            problems.append(f"its wait for its release failed ({e!r})")
    problems += kill_and_reap(proc, 10.0)
    closing, left = pipes_to_close(proc, ("stdin", "stdout", "stderr"))
    problems += [*close_all(closing), *left]
    return released, problems


def install_recording_hook(python: str, hook: dict) -> None:
    """The recording hook installed for PYTHON into HOOK: {"variable": ..., "value": ...} to add to the environment of a
    process to record (with HOLDSHORT_RECORD naming its script), and its files and lock ("pth", "hook", "lock_path",
    "lock"; removed by remove_recording_hook, also where this raises). A sweep of the files left by runs that have ended
    comes first (remove_left_hooks; what it could not remove is said on stderr). The hook is shown working first: a
    script of this run's, started with PYTHON -E -s as production starts its keeper, must be recorded through it, as
    the very process launched (its pid), with the launch's arguments, its command line naming PYTHON (on macOS, or the
    framework's Python.app that PYTHON execs into)."""
    site_dir = recording_site(python)
    _, failed = remove_left_hooks(site_dir)
    if failed:
        sys.stderr.write(f"recording hooks left in {site_dir} that could not be removed: {failed}\n")
    try:
        files, hook["lock"] = made(f"its lock in {site_dir}", lambda: claim_hook(site_dir))
    except HookLeft as left:  # its temporary lock file named, for the removal and the run's teardown (tearDownModule)
        hook["part"] = left.part
        raise
    hook.update(lock_path=files["lock"], hook=files["hook"])
    made(f"its hook {files['hook']}", lambda: Path(files["hook"]).write_text(RECORD_HOOK))
    variable = f"HOLDSHORT_RECORD_HOOK_{RECORD_LOCK.fullmatch(os.path.basename(files['lock']))[1]}"
    with made(f"its .pth {files['pth']}", lambda: open(files["pth"], "x")) as out:
        hook.update(variable=variable, value=files["hook"], pth=files["pth"])
        out.write(RECORD_PTH.format(variable=repr(variable), boot=repr(RECORD_BOOT)))
    where = tempfile.mkdtemp(prefix="holdshort-record-probe-")
    try:
        probe, log = os.path.join(where, "probe.py"), os.path.join(where, "probe.jsonl")
        Path(probe).write_text("pass\n")
        env = dict(os.environ, HOLDSHORT_RECORD=json.dumps({os.path.realpath(probe): {"calls": log}}),
                   **{variable: files["hook"]})
        launched = [*LAUNCH_ROLES["keeper"], probe]
        proc = subprocess.Popen([python, *launched], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        try:  # bounded, and its pipes closed without waiting for their end (GPT's seventy-third review, F3: a
            # descendant holding them made the wait after the kill unbounded)
            _, err, hung, held, unended = end_bounded(
                proc, *HOOK_PROBE_BOUNDS, "the hook's probe",
                "the hook's probe's pipes were still held once it ended: something it started runs on")
        finally:
            unclosed = close_pipes(proc)  # each failure named (GPT's seventy-seventh review, F2)
        failed = [unended or held or (f"it did not end within {hung} s" if hung else None)]
        failed = [*filter(None, failed), *(f"its pipe: {problem}" for problem in unclosed)]
        if failed:
            raise AssertionError(f"the probe of the recording hook in {python} did not end as it must: "
                                 f"{'; '.join(failed)}")
        err = err.decode(errors="replace")
        lines = Path(log).read_text().splitlines() if os.path.exists(log) else []
    finally:
        remove_dir(where)
    try:
        head = json.loads(lines[0]) if lines else None
    except ValueError:
        head = lines[0]
    # the probe's own record: its pid the one launched (exec keeps it), its arguments the launch's, and its command line
    # naming PYTHON, or, on macOS, the framework's Python.app, which a framework build's python execs into (its
    # sys.orig_argv, without /proc: C8 skipped there on fb214b4 for it, which F4 made a failure)
    argv = as_here(head.get("argv")) if isinstance(head, dict) else None
    named = (isinstance(argv, list) and argv[1:] == launched and argv[:1] != []
             and (argv[0] == python or (sys.platform == "darwin" and str(argv[0]).endswith(MAC_FRAMEWORK_APP))))
    if proc.returncode != 0 or not named or head.get("pid") != proc.pid:
        raise AssertionError(f"a process of {python} started -E -s (pid {proc.pid}) was not recorded through "
                             f"{files['pth']}: {proc.returncode} {head!r} {err[-1000:]!r}")


def recording_hook(python: str = sys.executable) -> dict:
    """This run's recording hook in PYTHON (this runner's own interpreter, but in this file's own tests), installed on
    first use (install_recording_hook) and removed at this run's exit; or {"unavailable": why} where its files cannot be
    made there (HookUnavailable), or {"failed": why} where anything else went wrong, the probe of the installed hook
    included. A refusal whose files cannot then all be removed is {"failed": why} too, never unavailable: files are
    left. Where removing them failed, HOOK still names those left ("pth", "hook", "lock_path"), for the run's teardown
    (tearDownModule), which removes every hook this run installed before its result is final and fails it on any
    left (GPT's seventy-third review, F2: such a refusal skipped, and the paths and the lock's descriptor were dropped
    from HOOK; the removal ran only at exit, where its failure changed nothing). atexit removes them only as a last
    resort, for a run that ends before its teardown."""
    import atexit
    hook = RECORDINGS.setdefault(python, {})
    if hook:
        return hook
    atexit.register(remove_recording_hook, hook)
    try:
        install_recording_hook(python, hook)
    except (HookUnavailable, OSError, ValueError, AssertionError, subprocess.SubprocessError) as e:  # else raised
        kind = "unavailable" if isinstance(e, HookUnavailable) else "failed"
        why = (f"the recording hook cannot be used in {python}'s site-packages here: {e}" if kind == "unavailable" else
               f"the recording hook was not shown working in {python}'s site-packages: {e!r}")
        try:
            remove_recording_hook(hook)
        except OSError as left:
            kind = "failed"
            why += (f"; and its files could not all be removed ({left!r}): left "
                    f"{[hook[k] for k in HOOK_FILES if hook.get(k)]}")
        for key in ("variable", "value"):  # nothing is recorded through it
            hook.pop(key, None)
        hook[kind] = why
    return hook


def tearDownModule():
    """Every recording hook this run installed, removed before the run's result is final (unittest runs this after
    the module's last test, and an error here fails the run), and checked: a removal that fails, or a file still named,
    fails it (GPT's seventy-third review, F2). Each hook is tried, whatever another left."""
    left = {}
    for python, hook in RECORDINGS.items():
        try:
            remove_recording_hook(hook)
        except OSError as e:
            left[python] = repr(e)
        named = [hook[k] for k in HOOK_FILES if hook.get(k)]
        if named or hook.get("lock") is not None:
            left[python] = f"{left.get(python, '')} left: {named}, lock {hook.get('lock')}"
    # and each descriptor whose close was refused where it was opened (close_all), closed now, or named (GPT's
    # seventy-seventh review, F2)
    unclosed = close_owned(UNCLOSED)
    if unclosed or UNCLOSED:
        left["descriptors"] = f"{unclosed}; still open: {UNCLOSED}"
    if left:
        raise AssertionError(f"recording hooks or descriptors of this run could not be removed or closed: {left}")


def record_env(test: unittest.TestCase, python: str = sys.executable) -> dict[str, str]:
    """What to add to the environment of a process TEST records (with its HOLDSHORT_RECORD) under PYTHON. Where the hook's
    files cannot be made here, TEST skips with the reason, or fails with HOLDSHORT_REQUIRE_SECCOMP=1; where anything
    else went wrong with it, TEST fails, whatever the flag (GPT's seventy-second review, F4)."""
    hook = recording_hook(python)
    if "failed" in hook:
        test.fail(hook["failed"])
    if "unavailable" in hook:
        if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
            test.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {hook['unavailable']}")
        test.skipTest(hook["unavailable"])
    return {hook["variable"]: hook["value"]}

REUSE = r'''
#@SETTLE_IMPORTS@
settle_imports()  # first: every import below is made where it is written (SETTLE_IMPORTS)
import errno, json, mmap, os, signal, socket, subprocess, sys, time, types
sys.path.insert(0, sys.argv[1])
import host_execution as he
d, tree, case = sys.argv[2], sys.argv[3], sys.argv[4]
#@PIDFD_RECORD@
# The cases whose tests read production's kills through a pidfd: every pidfd call made in their process is recorded
# (PIDFD_RECORD), each passed through as it is, and the record is reported (out["pidfd_calls"])
RECORDED_CASES = ("alive", "member-after-reap", "keeper-killed", "keeper-autoreaped", "keeper-reaped-elsewhere",
                  "sigchld-ignored", "group-outcomes")
# whether this Python has the two calls, asked before anything is recorded, and reported with the record: an empty
# record of an open is "no open was made" only where pidfd_open is missing (GPT's sixty-eighth review, F3)
PIDFD_API = {"pidfd_open": hasattr(os, "pidfd_open"), "pidfd_send_signal": hasattr(signal, "pidfd_send_signal")}
PIDFD_CALLS = record_pidfd_calls() if case in RECORDED_CASES else []
#@RECORD_KEEPER@
#@ACK_REPORT@
# a kernel before 6.9 refuses pidfd_send_signal's flags with EINVAL; only where this Python has the call (the class
# check of GPT's sixty-first review: it was read unchecked, and R6's and R9's older-kernel cases failed at their start on
# a Python without it, where their test now skips). It answers a call with flags before the call is made, and records
# that answer as its own ("simulated"): in these rows no call with flags reaches the kernel (GPT's sixty-seventh review)
if os.environ.get("OLD_KERNEL") == "1" and hasattr(he.signal, "pidfd_send_signal"):
    real_send = he.signal.pidfd_send_signal
    def send(fd, sig, info=None, flags=0):
        if flags:
            PIDFD_CALLS.append({"call": "pidfd_send_signal", "fd": fd, "signal": int(sig), "flags": flags,
                                "result": errno.EINVAL, "simulated": True})
            raise OSError(errno.EINVAL, "flags (simulated kernel before 6.9)")
        return real_send(fd, sig, info, flags)
    he.signal.pidfd_send_signal = send
def recorded_kills(name):  # production's kill NAME, wrapped: for each call, the pidfd it was given, every pidfd call
    kills, real = [], getattr(he, name)  # made during it (PIDFD_CALLS), and what it returned
    def kill(*args):
        fd = args[0].pidfd if name == "_signal_command_group" else args[2]
        before = len(PIDFD_CALLS)
        outcome = real(*args)
        kills.append({"fd": fd, "calls": PIDFD_CALLS[before:], "outcome": outcome})
        return outcome
    setattr(he, name, kill)
    return kills
PID_VIEW = []  # whether this process's /proc is its own PID view, asked at its first read of a pid there
def pid_view_problem():  # the runner's own_pid_view_problem(), asked in this case's own process: why not, or None
    try:
        status = open("/proc/self/status", errors="replace").read()
    except OSError as e:
        return f"this case's /proc cannot show whose PID view it is ({e!r})"
    nspid = [line.split()[1:] for line in status.splitlines() if line.startswith("NSpid:")]
    if not nspid:
        return "this case's /proc shows no NSpid, so whose PID view it is cannot be shown"
    if nspid[0] == [str(os.getpid())]:
        return None
    return f"this case's /proc is not its own PID view (it shows {' '.join(nspid[0])} for pid {os.getpid()})"
def alive(pid):  # where /proc is not this case's own PID view, the runner is told (a file "pid-view"): its test skips
    if he.LINUX:
        if not PID_VIEW:
            PID_VIEW.append(pid_view_problem())
            if PID_VIEW[0]:
                with open(os.path.join(d, "pid-view"), "w") as view:
                    view.write(PID_VIEW[0])
        # only an entry shown gone (ENOENT; ESRCH while it is read) is "not alive"; any other error, and a stat that
        # does not parse, is raised, and the case ends with it, so its test fails: never read as an end (the class
        # check of GPT's sixty-ninth review, F3)
        try:
            with open(f"/proc/{pid}/stat") as f:
                st = f.read()
        except (FileNotFoundError, ProcessLookupError):
            return False
        return parse_stat(st, pid)[0] != "Z"  # a damaged record raises ValueError (GPT's seventieth review, F5)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:  # it exists (another user's)
        return True
def wait_file(name):
    path = os.path.join(d, name)
    while not (os.path.exists(path) and open(path).read().strip()):
        time.sleep(0.02)
    return int(open(path).read())
def wait_until(predicate, what, seconds=30):  # a bounded wait: a setup that never happens fails the case
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise SystemExit(f"timed out waiting for {what}")
        time.sleep(0.01)
def start_tree(mode):
    proc = subprocess.Popen([sys.executable, tree, d, mode], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc, wait_file("grandchild.pid")
def pidfd_as_the_keeper(proc):  # opened while proc is this process's unreaped child, as the keeper opens it
    return os.pidfd_open(proc.pid) if hasattr(os, "pidfd_open") else None
Child = getattr(he, "_Child", subprocess.Popen)  # a child held from its start; a plain Popen before GPT's fifth review
# The process production kills where a case has no command or keeper of production's own (R12's and R12b's keeper,
# R16's command), started as the cases' commands are: this Python, leading its own session (start_new_session=True;
# GPT's sixty-sixth review). What their tests expect of that kill comes from the record of production's own calls on
# it (PIDFD_CALLS), never from a probe of another process (GPT's sixty-seventh review)
SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]
def own_pidfd(proc):  # stands in for the pidfd the keeper sends for itself before anything else (Linux)
    # as host_keeper._pidfd opens it: pidfd_open alone, where this Python has it; no signal 0 is asked (the fresh
    # reader's audit of the round-65 fix: production's _pidfds() was asked here, which the keeper never asks)
    if not hasattr(os, "pidfd_open"):
        return None
    try:
        return os.pidfd_open(proc.pid)
    except OSError:
        return None
def reaped_by_kernel(pid, seconds=5.0):  # whether the kernel reaped this child at its exit: waitpid then finds no child
    deadline = time.monotonic() + seconds
    while True:
        try:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return False  # a zombie, now reaped here: the kernel did not reap it
        except ChildProcessError:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
def disposition_ways():  # each way to make the kernel reap this process's children at their exit
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.signal.restype, libc.signal.argtypes = ctypes.c_void_p, [ctypes.c_int, ctypes.c_void_p]
    class Act(ctypes.Structure):  # struct sigaction: Linux (glibc, musl) on x86_64 and aarch64; macOS
        _fields_ = ([("handler", ctypes.c_void_p), ("mask", ctypes.c_ubyte * 128), ("flags", ctypes.c_int),
                     ("restorer", ctypes.c_void_p)] if he.LINUX else
                    [("handler", ctypes.c_void_p), ("mask", ctypes.c_uint32), ("flags", ctypes.c_int)])
    libc.sigaction.restype = ctypes.c_int
    libc.sigaction.argtypes = [ctypes.c_int, ctypes.POINTER(Act), ctypes.POINTER(Act)]
    def nocldwait():  # SA_NOCLDWAIT with the default handler; reaped_by_kernel shows whether the kernel took it
        act = Act()
        act.flags = 0x2 if he.LINUX else 0x20
        if libc.sigaction(signal.SIGCHLD, act, None) != 0:
            raise OSError(ctypes.get_errno(), "sigaction")
    return {"python": lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN),
            "native": lambda: libc.signal(signal.SIGCHLD, 1),  # SIG_IGN where Python's signal module does not see it
            "nocldwait": nocldwait}
class NoWaitid:  # host_execution's os as on macOS, whose Python has no waitid
    def __getattr__(self, name):
        if name == "waitid":
            raise AttributeError(name)
        return getattr(os, name)
class Keeper:
    pid = 0
    returncode = None
def fake_run(pidfd, pgid):  # the supervisor's side of a keeper that has ended: its report socket at end of file
    mine, theirs = socket.socketpair()
    theirs.close()
    cr, cw = os.pipe()
    run = he._KeeperRun(Keeper(), cw, he._Reports(mine), None, None, 0.2)
    run.pgid, run.pidfd = pgid, pidfd
    return run
#@PROC_STAT_OWNER@
#@STAT_PARSER@
#@B3_CONTROL@
#@KEEPER_KILLER@
def command_saw(d):  # KEEPER_KILLER's own records: what it saw before the kill, and how it killed (None if missing)
    def load(name):
        try:
            with open(os.path.join(d, name)) as f:
                return json.load(f)
        except FileNotFoundError:
            return None
    saw = load("command-saw")
    return saw if saw is None else dict(saw, kill=load("command-kill"))
def deny_pidfd_send_signal(err, trap=False):  # B1, B3: a real seccomp filter on this process and its children; why not
    # it could not be installed, or None. With trap, the call raises SIGSYS (SECCOMP_RET_TRAP) instead of failing with err
    import ctypes, platform, struct
    arch = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}.get(platform.machine())  # AUDIT_ARCH_*
    if arch is None or ctypes.sizeof(ctypes.c_void_p) != 8:  # the native 64-bit ABIs, where pidfd_send_signal is 424
        return f"no filter written for {platform.machine()} with {8 * ctypes.sizeof(ctypes.c_void_p)}-bit pointers"
    class SockFprog(ctypes.Structure):  # struct sock_fprog
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
    ins = [(0x20, 0, 0, 4),                    # A = seccomp_data.arch
           (0x15, 0, 3, arch),                 # another ABI: allow
           (0x20, 0, 0, 0),                    # A = seccomp_data.nr
           (0x15, 0, 1, 424),                  # not pidfd_send_signal (424 on both): allow
           (0x06, 0, 0, 0x00030000 if trap else 0x00050000 | err),  # SECCOMP_RET_TRAP, or SECCOMP_RET_ERRNO | err
           (0x06, 0, 0, 0x7FFF0000)]           # SECCOMP_RET_ALLOW
    code = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *i) for i in ins))
    prog = SockFprog(len(ins), ctypes.addressof(code))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        return f"PR_SET_NO_NEW_PRIVS: {os.strerror(ctypes.get_errno())}"
    if libc.prctl(22, 2, ctypes.c_void_p(ctypes.addressof(prog)), 0, 0) != 0:  # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        return f"PR_SET_SECCOMP: {os.strerror(ctypes.get_errno())}"
    return None
calls = []
real_killpg = he.os.killpg
def killpg(pgid, sig):
    calls.append([pgid, int(sig)])
    if case in ("nosubreaper-reaped", "keeper-autoreaped", "keeper-reaped-elsewhere", "sigchld-ignored",
                "autoreaped-at-start", "group-outcomes"):
        return None  # the id answers as a group would once another group has taken it; nothing is really sent
    return real_killpg(pgid, sig)
he.os.killpg = killpg
out = {}
if case in RECORDED_CASES:
    out["pidfd_calls"], out["pidfd_api"] = PIDFD_CALLS, PIDFD_API  # the record as it stands when the case reports
# R6's and R9's cases: their tests read production's kill through a pidfd (_signal_command_group; the keeper's group,
# _kill_keeper_group), made by production on its own target, and what they expect comes from the record of the calls it
# made (GPT's sixty-seventh review: kill_path() made that kill on a stand-in first, which a policy keyed on its argv
# refused while production's kill could be made, and the case then ended before production ran). Only a Python
# without a call the case's own process makes ends them here, before production runs: an identified unmet
# prerequisite, reported as the reason and as data (the call, no errno), which their tests skip on, or fail on with
# HOLDSHORT_REQUIRE_SECCOMP=1. R6's cases open a pidfd of their command, as the keeper does, and production signals
# through it: both calls. R9's supervisor opens no pidfd: it is given the keeper's, and signals through them, so it
# needs pidfd_send_signal alone (GPT's sixty-ninth review, F4: a supervisor without pidfd_open ended R9 here, though
# its keeper, a process of its own, opens and sends both pidfds, and production then kills through them)
if he.LINUX and case in ("alive", "member-after-reap"):
    if not (hasattr(os, "pidfd_open") and hasattr(he.signal, "pidfd_send_signal")):
        out["pidfds_unusable"], out["pidfds_refused"] = "this Python has no pidfds", {"call": "python", "errno": None}
        print(json.dumps(out))
        sys.exit(0)
if he.LINUX and case == "keeper-killed" and not hasattr(he.signal, "pidfd_send_signal"):
    out["pidfds_unusable"] = "this Python has no pidfd_send_signal"
    out["pidfds_refused"] = {"call": "python", "errno": None}
    print(json.dumps(out))
    sys.exit(0)
if case in ("exit", "timeout"):
    he._become_subreaper()
    proc = subprocess.Popen([sys.executable, tree, d, "detach-setsid"], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_file("grandchild.pid")
    proc.wait()  # the leader is reaped: its pid, which is its group id, may be reused from here
    fn = he._terminate_posix if case == "timeout" else he._cleanup_after_exit
    out["cleanup"], out["detail"] = fn(proc, 1.0)
elif case == "nosubreaper-reaped":  # no subreaper (macOS; Linux forced), and the keeper had to reap the command
    proc, grand = start_tree("detach")
    proc.wait()
    he._subreaper = False
    out["exit"] = he._cleanup_after_exit(proc, 1.0)
    out["timeout"] = he._terminate_posix(proc, 1.0)
    out["grand_alive"] = alive(grand)
elif case == "nosubreaper-unreaped":  # no subreaper: the command exited, and the keeper learned it without a reap
    # The command starts a member of its group, then exits only once released, after the watch is registered: a watch
    # begun as the command exits is refused by XNU with ESRCH, and its status is then unknown (macOS CI hit that twice
    # here). The order is explicit, never left to timing (GPT's fourth review of #175).
    release = os.path.join(d, "release")
    code = ("import os, subprocess, sys, time; d = sys.argv[1]\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL,\n"
            "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "open(os.path.join(d, 'grandchild.pid.tmp'), 'w').write(str(g.pid))\n"
            "os.replace(os.path.join(d, 'grandchild.pid.tmp'), os.path.join(d, 'grandchild.pid'))\n"
            "while not os.path.exists(os.path.join(d, 'release')):\n"
            "    time.sleep(0.02)\n")
    if os.path.exists(release):
        os.unlink(release)
    proc = Child([sys.executable, "-c", code, d], start_new_session=True,  # as the keeper starts it
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    grand = wait_file("grandchild.pid")
    watch = he._ExitWatch(proc)  # the command cannot exit yet: it waits for the release
    out["watch_began_before_exit"] = watch.available and not watch.exited and not watch.poll()
    open(release, "w").close()
    deadline = time.monotonic() + 30
    while not watch.poll() and time.monotonic() < deadline:
        time.sleep(0.02)
    out["exited"], out["status"], out["unreaped"] = watch.exited, watch.status, proc.returncode is None
    he._subreaper = False
    out["cleanup"], out["detail"] = he._cleanup_after_exit(proc, 1.0)
    time.sleep(0.3)
    out["grand_alive"], out["pgid"] = alive(grand), proc.pid
    out["rc"] = proc.wait(timeout=10)
elif case == "misplaced":  # the scan lists a process under the keeper's tree that is not in it, with its real row
    sh = subprocess.Popen(["sh", "-c", 'sleep 30 & echo $! > "$1"', "sh", os.path.join(d, "unrelated.pid")])
    sh.wait()  # the sleep is orphaned before this process is a subreaper: its parent is now outside the keeper's tree
    unrelated = wait_file("unrelated.pid")
    he._become_subreaper()
    child = subprocess.Popen(["sleep", "30"])
    real_table = he._proc_table
    for parent, key in ((child.pid, "under_descendant"), (os.getpid(), "under_keeper")):
        def table(parent=parent):
            t = real_table()
            row = list(t[unrelated])
            row[1] = parent  # every other field, a start time included where a row has one, is the process's own
            t[unrelated] = tuple(row)
            return t
        he._proc_table = table
        he._signal_descendants(signal.SIGTERM, child)
        time.sleep(0.3)
        out[key] = alive(unrelated)
    out["child_rc"] = child.wait(timeout=10)
    os.kill(unrelated, signal.SIGKILL)
elif case == "unreported":
    out["cleanup"], out["detail"], out["rc"] = he._keeper_cleanup(fake_run(None, 424242), "reap", 424242, 0)
elif case == "reaped-unreported":  # the keeper reaped the command, then ended before reporting the exit
    proc, grand = start_tree("detach-setsid")
    run = fake_run(pidfd_as_the_keeper(proc), proc.pid)
    proc.wait()
    out["cleanup"], out["detail"], out["rc"] = he._keeper_cleanup(run, "reap", proc.pid, None)
    out["outcome"] = run.group_signal
    time.sleep(0.3)
    out["descendant_alive"] = alive(grand)
elif case in ("alive", "member-after-reap"):
    proc, grand = start_tree("plain" if case == "alive" else "detach")
    try:  # the pidfd production is given: the keeper's open of this very command, made here as the keeper makes it
        fd = pidfd_as_the_keeper(proc)
    except OSError as e:  # refused here (EPERM, ENOSYS: any other errno is raised, so the case fails; GPT's seventy-
        if e.errno not in (errno.EPERM, errno.ENOSYS):  # second review, F5): an identified unmet prerequisite, reported
            raise  # (its call and errno); the command's group is ended by its id while the command is this process's
        # unreaped child, and the case ends before production runs
        real_killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        out["pidfds_unusable"] = f"pidfd_open was refused here: {os.strerror(e.errno)}"
        out["pidfds_refused"] = {"call": "pidfd_open", "errno": e.errno}
        print(json.dumps(out))
        sys.exit(0)
    out["pid"], run = proc.pid, types.SimpleNamespace(pidfd=fd, pgid=proc.pid)
    if case == "member-after-reap":
        proc.wait()  # the command exited and is reaped; its grandchild is still in its group
    before = len(PIDFD_CALLS)
    out["outcome"] = he._signal_command_group(run, signal.SIGKILL)
    out["command_kill"] = {"fd": fd, "calls": PIDFD_CALLS[before:], "outcome": out["outcome"]}  # what its test reads
    # its end is awaited only where a signal through the pidfd was answered: R6 reads command_rc only then (a refused
    # kill leaves it running, and the wait would last its whole timeout)
    if case == "alive" and any(c["call"] == "pidfd_send_signal" and c["result"] == "ok"
                               for c in out["command_kill"]["calls"]):
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    time.sleep(0.5)
    out["command_rc"], out["member_alive"] = proc.returncode, alive(grand)
    if proc.returncode is None:
        proc.kill()
elif case == "reuse":  # run as PID 1 of a pid namespace of its own, so that the test can choose the next pid
    leader = subprocess.Popen(["sleep", "0.2"], start_new_session=True)
    run = types.SimpleNamespace(pidfd=pidfd_as_the_keeper(leader), pgid=leader.pid)
    leader.wait()
    while True:  # an empty group: no member, no zombie
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                break
        except ChildProcessError:
            break
    with open("/proc/sys/kernel/ns_last_pid", "w") as f:
        f.write(str(leader.pid - 1))
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)  # an unrelated group, with the old id
    out["reused"] = other.pid == leader.pid
    try:
        real_killpg(leader.pid, 0)
        out["probe_finds_a_group"] = True
    except ProcessLookupError:
        out["probe_finds_a_group"] = False
    out["outcome"] = he._signal_command_group(run, signal.SIGKILL)
    time.sleep(0.3)
    out["other_alive"] = other.poll() is None
    other.kill()
    other.wait()
elif case == "alive-unreadable":  # this program's alive(), asked of a live process whose /proc/<pid>/stat cannot be
    # read (EACCES), or does not parse (the test's stand-ins, in open() here): it must not answer that the process ended
    # (the class check of GPT's sixty-ninth review, F3)
    import builtins
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    target, real_open = f"/proc/{sleeper.pid}/stat", builtins.open
    def unreadable(file, *args, **kwargs):
        if file == target:
            raise PermissionError(errno.EACCES, "Permission denied (the test's stand-in)", file)
        return real_open(file, *args, **kwargs)
    import io
    def malformed(file, *args, **kwargs):
        if file == target:
            return io.StringIO("the test's stand-in: not a stat")
        return real_open(file, *args, **kwargs)
    with real_open(target) as f:  # the structured damage, made from its real record (GPT's seventieth review, F5)
        damage = stat_malformations(f.read())
    def damaged(text):
        def stand_in(file, *args, **kwargs):
            if file == target:
                return io.StringIO(text)
            return real_open(file, *args, **kwargs)
        return stand_in
    out["damaged"] = {}
    for key, stand_in in (("unreadable", unreadable), ("malformed", malformed),
                          *((kind, damaged(text)) for kind, text in damage.items())):
        builtins.open = stand_in
        try:
            said = f"answered {alive(sleeper.pid)!r}"
        except (OSError, ValueError, IndexError) as e:
            said = type(e).__name__
        finally:
            builtins.open = real_open
        if key in damage:
            out["damaged"][key] = said
        else:
            out[key] = said
    out["readable"] = alive(sleeper.pid)
    sleeper.kill()
    sleeper.wait()
elif case == "nopidfd":
    def refuse(pid, flags=0):
        raise OSError(errno.ENOSYS, "pidfd_open made to fail")
    he.os.pidfd_open = refuse
    he._become_subreaper()
    child = subprocess.Popen(["bash", "-c", 'sleep 300 & echo $! > "$1"; wait', "bash", os.path.join(d, "deep.pid")])
    deep = wait_file("deep.pid")
    out["pidfds"] = he._pidfds()
    he._signal_descendants(signal.SIGKILL, child)  # one sweep: the keeper's child, by pid, and not the child's child
    out["child_rc"] = child.wait(timeout=10)
    time.sleep(0.3)
    out["deep_alive"] = alive(deep)
    out["cleanup_deep"] = he._terminate_posix(child, 1.0)[0]  # deep is the keeper's child now: the sweep reaches it
    out["deep_alive_after_sweep"] = alive(deep)
    proc, grand = start_tree("detach-setsid")
    proc.wait()
    out["cleanup"], out["detail"] = he._terminate_posix(proc, 1.0)
    out["setsid_alive"] = alive(grand)
elif case == "keeper-killed":  # end to end: the command kills its keeper, and the supervisor's fallback runs
    opened, had_open = [], hasattr(he.os, "pidfd_open")
    real_open = getattr(he.os, "pidfd_open", None)
    def record(pid, flags=0):  # only for itself (_pidfds' probe): the keeper sends its own pidfd, and the command's
        if made_by_subprocess(sys._getframe(1)):  # Python 3.15's Popen.wait() polls its own child: not production's
            return real_open(pid, flags)
        opened.append(pid)
        if pid != os.getpid():
            raise OSError(errno.EPERM, "the supervisor must not open a pidfd by pid but for itself")
        return real_open(pid, flags)
    if had_open:  # this process only; a Python without pidfd_open keeps none (GPT's sixty-ninth review, F4: the watch
        he.os.pidfd_open = record  # was installed over None, and production would have found a call its Python lacks)
    out["supervisor_open"] = hasattr(he.os, "pidfd_open")  # what production is given here, which its test checks
    command_kills, keeper_kills = recorded_kills("_signal_command_group"), recorded_kills("_kill_keeper_group")
    keeper_log = os.path.join(d, "keeper-calls.jsonl")  # what production's keeper itself opens, as it opens it
    record_keeper(he, keeper_log)
    # the command kills its keeper once it has seen the supervisor's mark that it took the keeper's report of it
    # (ACK_REPORT), within its deadline (10 s); past that it kills it all the same, and its own record says it saw no
    # mark, so the test fails (GPT's sixty-ninth review, F2; its seventieth, F2: the mark was looked for after the run)
    ack = os.path.join(d, "report-taken")
    if os.path.exists(ack):
        os.unlink(ack)
    acknowledge_report(he, ack)
    code = KEEPER_KILLER  # the command's own record of the mark it saw, then its keeper's kill (GPT's seventieth, F2)
    for f in ("command-saw", "command-kill"):
        if os.path.exists(os.path.join(d, f)):
            os.unlink(os.path.join(d, f))
    out["python"], out["command"] = sys.executable, [sys.executable, "-c", code, d,  # the keeper's launch, its test
                                                     os.environ.get("CASE_ACK_DEADLINE", "10")]  # checks
    try:
        he.run(out["command"], 30, grace_s=1.0)
        out["error"] = None
    except he.OutcomeUnknown as e:
        out["error"] = str(e)
    out["report_taken"] = os.path.exists(ack)
    time.sleep(0.5)
    out["command_saw"] = command_saw(d)
    if had_open:  # this process's own pidfd_open again (recorded), as before the run
        he.os.pidfd_open = real_open
    out["opened_by_pid"] = [pid for pid in opened if pid != os.getpid()]
    out["keeper_fd_used"] = [k["fd"] is not None for k in keeper_kills]
    out["command_kills"], out["keeper_kills"] = command_kills, keeper_kills  # what its test reads
    out["keeper_kill"] = (out["error"] or "").partition("; the keeper: ")[2]  # what was done to the keeper's own group
    out["keeper"], out["child"] = wait_file("keeper.pid"), wait_file("child.pid")
    out["command_alive"], out["member_alive"] = alive(out["child"]), alive(wait_file("grandchild.pid"))
    out["keeper_record"] = ([json.loads(line) for line in open(keeper_log).read().splitlines()]
                            if os.path.exists(keeper_log) else [])
elif case == "keeper-autoreaped":  # GPT's fourth review: the supervisor ignores SIGCHLD, so the kernel reaps the keeper
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)  # at its death, and Popen's returncode still says None
    command_kills = recorded_kills("_signal_command_group")
    keeper_log = os.path.join(d, "keeper-calls.jsonl")  # what production's keeper itself opens, as it opens it
    record_keeper(he, keeper_log)
    # the command kills its keeper once it has seen the supervisor's mark that it took the keeper's report of it
    # (ACK_REPORT), within its deadline (10 s); past that it kills it all the same, and its own record says it saw no
    # mark, so the test fails (GPT's sixty-ninth review, F2; its seventieth, F2: the mark was looked for after the run)
    ack = os.path.join(d, "report-taken")
    if os.path.exists(ack):
        os.unlink(ack)
    acknowledge_report(he, ack)
    code = KEEPER_KILLER  # the command's own record of the mark it saw, then its keeper's kill (GPT's seventieth, F2)
    for f in ("command-saw", "command-kill"):
        if os.path.exists(os.path.join(d, f)):
            os.unlink(os.path.join(d, f))
    out["python"], out["command"] = sys.executable, [sys.executable, "-c", code, d,  # the keeper's launch, its test
                                                     os.environ.get("CASE_ACK_DEADLINE", "10")]  # checks
    try:
        he.run(out["command"], 30, grace_s=1.0)
        out["error"] = None
    except he.OutcomeUnknown as e:
        out["error"] = str(e)
    out["report_taken"] = os.path.exists(ack)
    time.sleep(0.5)
    out["command_saw"] = command_saw(d)
    out["keeper"], out["child"] = wait_file("keeper.pid"), wait_file("child.pid")
    out["command_alive"], out["member_alive"] = alive(out["child"]), alive(wait_file("grandchild.pid"))
    out["command_kills"] = command_kills  # what its test reads
    out["keeper_record"] = ([json.loads(line) for line in open(keeper_log).read().splitlines()]
                            if os.path.exists(keeper_log) else [])
elif case == "keeper-reaped-elsewhere":  # GPT's fourth review: the keeper is reaped behind its Popen's back
    keeper = Child(SLEEPER, start_new_session=True)  # Python, as the keeper is and the evidence's target (SLEEPER)
    mine, theirs = socket.socketpair()
    theirs.close()
    cr, cw = os.pipe()
    run = he._KeeperRun(keeper, cw, he._Reports(mine), None, None, 0.2)
    run.watch = he._ExitWatch(keeper)
    before = len(PIDFD_CALLS)
    run.keeper_fd = own_pidfd(keeper)
    out["keeper_opens"] = PIDFD_CALLS[before:]  # the open that stands in for the keeper's own, as it ended
    os.kill(keeper.pid, signal.SIGKILL)
    os.waitpid(keeper.pid, 0)  # another reaper takes it; its id is free, and Popen's returncode still says None
    out["keeper"], out["returncode"] = keeper.pid, keeper.returncode
    run.finished = True  # as after finish: abort then kills only the keeper's own group, as it may
    run.abort()
    if hasattr(he, "_owns_unreaped"):
        out["owns"], out["lost"] = he._owns_unreaped(keeper, run.watch), run.watch.lost
        before = len(PIDFD_CALLS)
        out["kill"] = he._kill_keeper_group(keeper, run.watch, run.keeper_fd)
        out["keeper_kill_calls"] = {"fd": run.keeper_fd, "calls": PIDFD_CALLS[before:], "outcome": out["kill"]}
elif case == "sigchld-ignored":  # the keeper still runs when the kernel is set to reap this process's children at exit
    for how, set_it in disposition_ways().items():
        keeper = Child(SLEEPER, start_new_session=True)  # Python, as the keeper is and the evidence's target (SLEEPER)
        seen = Child(["sleep", "30"], start_new_session=True)  # checked while the kernel reaps at exit, never signalled
        opened_at = len(PIDFD_CALLS)
        fd = own_pidfd(keeper)
        keeper_opens = PIDFD_CALLS[opened_at:]  # the open that stands in for the keeper's own, as it ended
        set_it()
        before = len(calls)
        res = {"getsignal_says_ignored": signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN,
               "owns": he._owns_unreaped(keeper), "seen_owns": he._owns_unreaped(seen),
               "kill_without_pidfd": he._kill_keeper_group(keeper, None, None)}
        sent_at = len(PIDFD_CALLS)
        res["kill"] = he._kill_keeper_group(keeper, None, fd)
        res["kill_calls"], res["keeper_opens"] = {"fd": fd, "calls": PIDFD_CALLS[sent_at:], "outcome": res["kill"]}, keeper_opens
        res["killpg"] = calls[before:]
        res["kernel_reaped_at_exit"] = reaped_by_kernel(Child(["true"]).pid)  # the way took effect in the kernel
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # the real disposition too, whichever way it was set
        # GPT's fifth review: a check that can pass with nothing held proves nothing. A child that still runs, seen
        # while the kernel reaped children at exit, is not held again; one started after the reset is, while it runs.
        res["seen_owned_after_reset"], res["seen_running"] = he._owns_unreaped(seen), seen.poll() is None
        seen.kill()
        seen.wait()
        probe = Child(["sleep", "30"])
        res["probe_owned"] = he._owns_unreaped(probe)
        res["probe_running"] = probe.poll() is None
        probe.kill()
        probe.wait()
        keeper.kill()  # poll()s first: a keeper the kernel reaped is not signalled
        keeper.wait()
        if fd is not None:
            os.close(fd)
        out[how] = res
    if hasattr(he, "_sigaction"):  # GPT's fifth review: an ABI whose struct sigaction is not verified reads as auto-reaped
        import platform
        real_machine, platform.machine = platform.machine, lambda: "mips"
        he._SIGACTION = None
        out["unknown_abi_auto_reaped"] = he._children_auto_reaped()
        if hasattr(he, "_libc_waitid"):
            he._WAITID = None
            out["unknown_abi_waitid"] = bool(he._libc_waitid())
        platform.machine = real_machine
        he._SIGACTION = None
        out["known_abi_auto_reaped"] = he._children_auto_reaped()
        if hasattr(he, "_libc_waitid"):
            he._WAITID = None
            out["known_abi_waitid"] = bool(he._libc_waitid())
elif case == "autoreaped-at-start":  # GPT's fifth review: the keeper starts while the kernel reaps children at exit,
    # exits and is reaped, then the disposition is restored before the supervisor kills its group; with this process's
    # waitid, and without it as on macOS (whose Python has none)
    variants = [("as-is", he.os)] + ([("no-waitid", NoWaitid())] if hasattr(os, "waitid") else [])
    out["ways"] = {}
    for how, set_it in disposition_ways().items():
        for variant, he_os in variants:
            he.os = he_os
            set_it()
            keeper = Child(["true"], start_new_session=True)
            watch = he._ExitWatch(keeper)
            res = {"kernel_reaped": reaped_by_kernel(keeper.pid)}
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # restored, SA_NOCLDWAIT cleared with it
            before = len(calls)
            res["owns"] = he._owns_unreaped(keeper, watch)
            res["kill"] = he._kill_keeper_group(keeper, watch, None)
            res["killpg"] = calls[before:]
            watch.close()
            # The fresh-context review of the fifth-round fixes: a keeper held from its start, reaped by the kernel
            # while the disposition is changed mid-run, then restored. A reaped child stays unlisted to waitid, also
            # to libc's (macOS, whose Python has none; here without os.waitid). `live` shows the check is not vacuous.
            keeper, live = Child(["sleep", "0.3"], start_new_session=True), Child(["sleep", "30"], start_new_session=True)
            mid = {"held_at_start": getattr(keeper, "held", None)}
            set_it()
            mid["kernel_reaped"] = reaped_by_kernel(keeper.pid)
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            before = len(calls)
            mid["owns"] = he._owns_unreaped(keeper)
            mid["kill"] = he._kill_keeper_group(keeper, None, None)
            mid["killpg"] = calls[before:]
            mid["live_owned"] = he._owns_unreaped(live)
            live.kill()
            live.wait()
            he.os = os
            out["ways"][f"{how}/{variant}"] = res
            out.setdefault("mid_run", {})[f"{how}/{variant}"] = mid
elif case == "replaced":  # GPT's fifth review, as PID 1 of a pid namespace of its own: the keeper starts while SIGCHLD
    # is ignored, sends its own pidfd, and the kernel reaps it at its exit; another child of this process takes its pid
    # before the supervisor kills the keeper's group. 01384eb opened the keeper's pidfd by pid after starting it
    # (_child_pidfd): a reap in that window is made to happen first here.
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    mine, theirs = socket.socketpair()
    hello = ("import json, os, socket, sys\n"
             "fd = os.pidfd_open(os.getpid())\n"
             "line = (json.dumps({'keeper': os.getpid(), 'fds': 1}) + '\\n').encode()\n"
             "socket.send_fds(socket.socket(fileno=int(sys.argv[1])), [line], [fd])\n")
    keeper = Child([sys.executable, "-c", hello, str(theirs.fileno())], start_new_session=True,
                   pass_fds=(theirs.fileno(),))
    theirs.close()
    watch = he._ExitWatch(keeper)
    reports = he._Reports(mine)
    out["hello"] = (reports.next(time.monotonic() + 30) or {}).get("keeper") == keeper.pid
    sent_fd = reports.take_fd() if hasattr(reports, "take_fd") else None
    out["kernel_reaped"] = reaped_by_kernel(keeper.pid)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    # A child the kernel reaps at its exit is no child to waitpid a moment before its pid is free (exit_notify() marks it
    # dead, then release_task() frees the pid): a fork in between is given the pid after it. On one CPU that failed a
    # test in 25, and refused commits. So a child given another pid is ended and reaped, and the pid chosen again,
    # for at most 10 s; "reused" says whether the kernel gave it.
    out["pid_tries"], given_by = 0, time.monotonic() + 10
    while True:
        out["pid_tries"] += 1
        with open("/proc/sys/kernel/ns_last_pid", "w") as f:
            f.write(str(keeper.pid - 1))
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)  # this process's child, with the keeper's pid
        out["reused"] = other.pid == keeper.pid
        if out["reused"] or time.monotonic() >= given_by:
            break
        other.kill()
        other.wait()
        time.sleep(0.01)
    keeper_fd = he._child_pidfd(keeper) if hasattr(he, "_child_pidfd") else sent_fd
    out["owns"] = he._owns_unreaped(keeper, watch)
    out["kill"] = he._kill_keeper_group(keeper, watch, keeper_fd)
    time.sleep(0.3)
    out["other_alive"] = other.poll() is None
    other.kill()
    other.wait()
elif case == "group-outcomes":  # GPT's fifth review: what a group signal did is returned, and a refusal is not swallowed
    def fake_killpg(error, xnu=False):  # records; a probe (0) is real, any other signal raises `error` or is not sent
        refused = []  # xnu: once a signal is refused, the probe is too, as XNU answers both alike (killpg1)
        def f(pgid, sig):
            calls.append([pgid, int(sig)])
            if sig == 0 and not refused:
                return real_killpg(pgid, sig)
            if error is not None:
                if xnu:
                    refused.append(sig)
                raise error
        return f
    eperm, esrch = PermissionError(errno.EPERM, "injected"), ProcessLookupError(errno.ESRCH, "injected")
    he.os.killpg = fake_killpg(eperm)
    out["denied"] = he._signal_group(424242, signal.SIGKILL)
    he.os.killpg = fake_killpg(esrch)
    out["empty"] = he._signal_group(424242, signal.SIGKILL)
    he.os.killpg = killpg
    plain = subprocess.Popen(["sleep", "30"], start_new_session=True)  # not a _Child: never held
    before = len(calls)
    out["plain"] = he._signal_group_unreaped(plain, signal.SIGKILL)
    out["plain_killpg"] = calls[before:]
    plain.kill()
    plain.wait()
    he._subreaper = False  # the keeper without a subreaper (macOS; Linux forced)
    proc = Child(SLEEPER, start_new_session=True)  # the command, which leads its group (Python, as SLEEPER says)
    out["pid"] = proc.pid
    he.os.killpg = fake_killpg(eperm, xnu=not he.LINUX)  # Linux's probe is /proc; macOS's is killpg(0)
    out["refused"] = he._terminate_posix(proc, 0.3)
    out["refused_killpg"] = [c for c in calls if c[0] == proc.pid]
    real_members = he._group_has_members
    he._group_has_members = lambda pgid: None  # as where /proc is another pid namespace's
    out["refused_unchecked"] = he._terminate_posix(proc, 0.3)
    he.os.killpg = fake_killpg(esrch)
    out["empty_unchecked"] = he._terminate_posix(proc, 0.3)
    he.os.killpg = fake_killpg(None)
    real_owns = he._owns_unreaped
    def losing():  # held at the start and at SIGTERM, lost before SIGKILL
        checks = []
        def owns(proc, watch=None, pidfd=None):
            checks.append(1)
            return len(checks) <= 2 and real_owns(proc, watch, pidfd)
        return owns
    he._owns_unreaped = losing()
    out["lost"] = he._terminate_posix(proc, 0.3)  # no member can be checked
    he._group_has_members = real_members
    he._owns_unreaped = losing()
    out["lost_checked"] = he._terminate_posix(proc, 0.3)  # members checked: the group still has one after SIGTERM
    he._owns_unreaped = real_owns
    he.os.killpg = fake_killpg(eperm)
    out["keeper_denied"] = he._kill_keeper_group(proc, None, None)
    he.os.killpg = killpg
    before = len(PIDFD_CALLS)
    fd = own_pidfd(proc)  # the pidfds production holds are the keeper's: opened, never checked with signal 0
    out["opens"] = PIDFD_CALLS[before:]  # that open, as it ended: R16 expects production's answers where it worked
    if fd is not None:
        real_send = getattr(he.signal, "pidfd_send_signal", None)
        def refuse(fd, sig, info=None, flags=0):
            raise PermissionError(errno.EPERM, "injected")
        he.signal.pidfd_send_signal = refuse
        out["keeper_pidfd_denied"] = he._kill_keeper_group(proc, None, fd)
        out["command_denied"] = he._signal_command_group(types.SimpleNamespace(pidfd=fd, pgid=proc.pid), signal.SIGKILL)
        if real_send is None:
            del he.signal.pidfd_send_signal
        else:
            he.signal.pidfd_send_signal = real_send
        os.close(fd)
    proc.kill()
    proc.wait()
elif case == "proc-ours":  # whether host_execution takes this process's /proc for its own pid namespace's
    out["ours"] = he._proc_is_ours() if hasattr(he, "_proc_is_ours") else None
elif case == "proc-namespace":  # GPT's fourth review: PID 1 of a pid namespace whose /proc is its parent namespace's
    # The test gives host pids K and X, X a child of K there. Here the keeper's stand-in gets pid K, and an unrelated
    # process, this process's child, gets pid X: a scan of the parent's /proc lists X as the stand-in's child.
    k, x = map(int, open(os.path.join(d, "hostpids")).read().split())
    out["ours"] = he._proc_is_ours() if hasattr(he, "_proc_is_ours") else None
    def spawn_at(pid, argv, **kw):
        with open("/proc/sys/kernel/ns_last_pid", "w") as f:  # this namespace's, through the parent's /proc
            f.write(str(pid - 1))
        return subprocess.Popen(argv, **kw)
    other = spawn_at(x, ["sleep", "30"])
    stand_in = ("import json, signal, sys, types; sys.path.insert(0, sys.argv[1]); import host_execution as he\n"
                "sub = he._become_subreaper()\n"
                "found = he._signal_descendants(signal.SIGKILL, types.SimpleNamespace(pid=-1, returncode=None))\n"
                "print(json.dumps({'subreaper': bool(sub), 'found': found}))\n")
    keeper = spawn_at(k, [sys.executable, "-c", stand_in, sys.argv[1]], stdout=subprocess.PIPE, text=True)
    out["placed"] = [keeper.pid, other.pid] == [k, x]
    out["keeper"] = json.loads(keeper.communicate(timeout=60)[0])
    time.sleep(0.3)
    out["other_alive"] = other.poll() is None
    other.kill()
    other.wait()
elif case == "proc-namespace-run":  # the same namespace, end to end: a timeout's cleanup without a scan
    r = he.run([sys.executable, tree, d, "plain"], 3.0, grace_s=1.0)
    out["timed_out"], out["cleanup"], out["detail"] = r.timed_out, r.cleanup, r.cleanup_detail
    pids = [wait_file("child.pid"), wait_file("grandchild.pid")]
    time.sleep(0.5)
    while True:  # this process is the namespace's init: what was killed and orphaned is its zombie to reap
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                break
        except ChildProcessError:
            break
    left = []
    for pid in pids:
        try:
            os.kill(pid, 0)
            left.append(pid)
        except ProcessLookupError:
            pass
    out["left"] = left
elif case == "killall-empty-scan":  # the supervisor's death: one scan misses a child the kernel still reports
    import host_keeper
    he._become_subreaper()
    child = subprocess.Popen(["sleep", "30"])
    real_sweep, sweeps = he._signal_descendants, []
    def sweep(sig, command):
        sweeps.append(1)
        return [] if len(sweeps) == 1 else real_sweep(sig, command)
    he._signal_descendants = sweep
    host_keeper._kill_all(child)
    out["sweeps"], out["child_rc"] = len(sweeps), child.poll()
    if child.returncode is None:
        child.kill()
elif case == "watch":  # the exit watch learns an exit and its status, and reaps nothing
    late = subprocess.Popen([sys.executable, "-c", "raise SystemExit(5)"])
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5); raise SystemExit(7)"])
    k = subprocess.Popen(["sleep", "30"])
    wp, wk = he._ExitWatch(p), he._ExitWatch(k)
    out["available"], out["running"] = wp.available and wk.available, wp.poll()
    os.kill(k.pid, signal.SIGKILL)
    deadline = time.monotonic() + 30
    while not (wp.poll() and wk.poll()) and time.monotonic() < deadline:
        time.sleep(0.02)
    out["status"], out["killed_status"] = wp.status, wk.status
    out["unreaped"] = p.returncode is None and k.returncode is None
    out["rc"], out["killed_rc"] = p.wait(timeout=10), k.wait(timeout=10)
    time.sleep(1.0)  # `late` exited long ago: its watch begins after its exit
    wl = he._ExitWatch(late)
    out["late_exited"], out["late_status"] = wl.poll(), wl.status
    out["late_rc"] = late.wait(timeout=10)
elif case.startswith("send-refused-"):  # B1: a sandbox refuses pidfd_send_signal and allows pidfd_open
    # SIGTERM's disposition is inherited across exec: a launcher that leaves it ignored (seen on CI's Ubuntu 22.04 job,
    # where the timeout's command then ended only by the SIGKILL after the grace period) would make every child here
    # ignore the cleanup's SIGTERM; one that leaves it blocked (the mask is inherited too) would leave it pending. Both
    # recorded, then the default disposition set and SIGTERM unblocked, so the case tests the cleanup and not its launcher.
    out["sigterm_at_start"] = "ignored" if signal.getsignal(signal.SIGTERM) == signal.SIG_IGN else "not ignored"
    out["sigterm_blocked_at_start"] = signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, [])
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    how, err = case.split("-")[2:]
    err = errno.ENOSYS if err == "enosys" else errno.EPERM
    def own_pidfd_calls():  # what this process can do through its own pidfd: (open works, send's errno or None)
        try:
            fd = os.pidfd_open(os.getpid())
        except OSError as e:
            return False, e.errno
        try:
            he.signal.pidfd_send_signal(fd, 0)
            return True, None
        except OSError as e:
            return True, e.errno
        finally:
            os.close(fd)
    if not (hasattr(os, "pidfd_open") and hasattr(he.signal, "pidfd_send_signal")):  # asked here, where the case runs
        out["unusable"] = "this Python has no pidfds"  # (the runner asked before: GPT's sixty-fifth review, item 6)
        print(json.dumps(out))
        sys.exit(0)
    out["before"] = own_pidfd_calls()  # the positive control: both calls work before the refusal
    if out["before"] != (True, None):
        out["unusable"] = f"pidfds are not usable here before any refusal: {out['before']}"
        print(json.dumps(out))
        sys.exit(0)
    send_calls = []  # every call that reaches pidfd_send_signal: [signal, the errno it failed with, or None]
    if how == "seccomp":
        out["filter"] = deny_pidfd_send_signal(err)  # why no filter could be installed here, or None
        if out["filter"]:
            print(json.dumps(out))
            sys.exit(0)
        real_send = he.signal.pidfd_send_signal
        def record(fd, sig, info=None, flags=0):  # passes every call to the kernel, and records how it ended
            try:
                done = real_send(fd, sig, info, flags)
            except OSError as e:
                send_calls.append([int(sig), e.errno])
                raise
            send_calls.append([int(sig), None])
            return done
        he.signal.pidfd_send_signal = record
    else:
        def refuse(fd, sig, info=None, flags=0):
            send_calls.append([int(sig), err])
            raise OSError(err, os.strerror(err) + " (injected)")
        he.signal.pidfd_send_signal = refuse
    out["after"] = own_pidfd_calls()  # the refusal is in force: open still works, send fails with err
    he._become_subreaper()
    send_calls.clear()  # from here, only _pidfds() itself
    out["pidfds"] = he._pidfds()
    out["probe_calls"] = list(send_calls)  # what _pidfds() sent, and how each call ended
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],  # a timeout's command, running
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out["timeout"] = he._terminate_posix(child, 1.0)
    try:
        out["child_rc"] = child.wait(timeout=10)
    except subprocess.TimeoutExpired:  # what the defect leaves: end it here, by pid while it is this unreaped child
        out["child_rc"] = None
        child.kill()
        child.wait()
    proc, grand = start_tree("detach-setsid")  # the command exited and left a setsid descendant
    proc.wait()
    out["exit"] = he._cleanup_after_exit(proc, 1.0)
    out["grand_alive"] = alive(grand)  # read only: whatever is left ends with this pid namespace, never by its pid
elif case == "send-trapped":  # B3: a policy that traps pidfd_send_signal (SIGSYS), and nothing left to signal
    # Every module this case uses is imported here, and the codecs it may need looked up, before its first child: a
    # child runs as this case's uid and can write where Python looks for a module (this script's directory, tools/,
    # a standard library the uid owns). The control wrote platform.py next to this script, the case imported it only
    # later (for the filter), and the child's code ran inside the case: it hid a process the probe left, and B3
    # passed with it running (the break test of 1cd1d18, H1). Once the first child may run, no new module is loaded
    # through the import system at all (see the guard before the control). The guard covers imports only: the files
    # the code already loaded is mapped from (the Python binary, its extension modules, libc) stay trusted. A child
    # that can write one can change code already in memory (a private mapping does not hide later writes to its
    # file), which no guard here sees: a run whose Python install its children can write (as setup-python's is, for
    # the runner's uid in CI) trusts its children with those files, as a run holding the capabilities named below
    # trusts them with those (GPT's thirtieth review)
    import codecs, ctypes, locale, platform, resource, struct, tempfile
    for _encoding in {sys.getfilesystemencoding(), locale.getpreferredencoding(False), "ascii", "utf-8"}:
        codecs.lookup(_encoding)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Every file this case and its children write is bounded at 1 MiB, the soft and the hard limit both, so no child
    # can raise it again (without CAP_SYS_RESOURCE): with only the soft limit lowered, a probe raised it to its hard
    # limit, unlimited, and wrote 50 MiB to its output (GPT's eighteenth review). This case writes only to case()'s
    # pipe, which the limit does not touch, and is B3's own: nothing after it needs the limit back. It bounds each
    # file, not how many there are nor the disk they use in all
    fsize = min(v for v in (1 << 20, *resource.getrlimit(resource.RLIMIT_FSIZE)) if v != resource.RLIM_INFINITY)
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
    # SIGCHLD at its default before any child starts: inherited as ignored (a launcher can leave it so across exec),
    # the kernel reaps the children itself and Popen reports 0 for each, so the control and the probe would prove
    # nothing, and a probe ended by SIGSYS read as one that went through the filter (the break test of c6aead8, H1 on
    # the delta). What was inherited is recorded, as B1 records SIGTERM's
    out["sigchld_ignored_at_start"] = signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    # No child of this case can gain a privilege this case lacks: PR_SET_NO_NEW_PRIVS is set before the first child
    # starts, every descendant inherits it, and none can unset it, so a setuid or file-capability program they run
    # keeps their credentials. A member of a child's group that outlives the group kill and hides from the scan below
    # then needs privileges this case itself holds: to escape the kill (CAP_SETUID to change its uid, CAP_SYS_PTRACE
    # to trace this case, see below, or an LSM that refuses the signal), and to keep ns_last_pid unchanged while it
    # starts a process (CAP_SYS_ADMIN or CAP_CHECKPOINT_RESTORE over this PID namespace, to write the counter back or
    # to choose the pid with clone3's set_tid, which does not move it). Without this, as uid 1000, a setuid-root member
    # the kill could not reach forked a child, put ns_last_pid back to what the scan had read and ended; the scan read
    # as settled and empty, and B3 passed with the child running (GPT's twenty-fifth review). Nor can a child trace
    # this case: it is made non-dumpable (PR_SET_DUMPABLE 0), so tracing it takes CAP_SYS_PTRACE. Without that, as
    # uid 1000 where no Yama policy restricts ptrace, a member traced the case, skipped its kill(2) of the member's
    # group (returning 0), left the session while the case was stopped, and B3 passed with it running (the break test
    # of 71dbfc5, H8). A run that itself holds these capabilities (CAP_SETUID, CAP_SYS_PTRACE, CAP_SYS_ADMIN or
    # CAP_CHECKPOINT_RESTORE: a run as root normally does, though uid 0 alone does not give them) leaves them to its
    # children, so such a run trusts its children. So does a run in which a child can reach root (or those
    # capabilities) outside no_new_privs: through a root service its uid may use (the docker daemon, for a member of
    # the docker group), or through a process of its uid that no_new_privs does not bind and that a child can drive
    # (one it may trace, or a command server such as a tmux server or systemd --user) together with a setuid route to
    # root (sudo without a password, as on GitHub's runners). What such a process starts is not this case's
    # descendant, is in none of its children's sessions, and no PID namespace of the run bounds it. Under
    # no_new_privs, a uid-1000 control had a stand-in root service start a process, and B3 passed with it running
    # (the break test of 4c109ee, H5); another had a command server of its uid run a setuid-root helper, whose
    # process traced the runner and rewrote the case's result, and B3 passed with a process left in the control's
    # session (the break test of 3537c73, H4). What is in force is read back and recorded, and B3 checks it
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        out["unusable"] = ("B3's children could gain privileges here: PR_SET_NO_NEW_PRIVS: "
                           f"{os.strerror(ctypes.get_errno())}")
        print(json.dumps(out))
        sys.exit(0)
    # Each readback is required here, before the first child, not only recorded for the runner to assert once the
    # children have run: while they run, a case that is dumpable or without no_new_privs is theirs to change. With
    # PR_SET_DUMPABLE answered 0 and not made, and the getter answering truly (1), the case started its children; one
    # traced it, skipped its kill, left the session and rewrote the case's result to say dumpable 0 and owner root,
    # and B3 passed with it running (GPT's review of eac3c3f)
    out["no_new_privs"] = libc.prctl(39, 0, 0, 0, 0) == 1  # PR_GET_NO_NEW_PRIVS: what every child inherits
    if not out["no_new_privs"]:
        out["unusable"] = ("B3's children could gain privileges here: PR_GET_NO_NEW_PRIVS does not answer 1 after "
                           "PR_SET_NO_NEW_PRIVS reported success")
        print(json.dumps(out))
        sys.exit(0)
    if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE 0
        out["unusable"] = f"B3's children could trace its case here: PR_SET_DUMPABLE: {os.strerror(ctypes.get_errno())}"
        print(json.dumps(out))
        sys.exit(0)
    out["dumpable"] = libc.prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE: 0, so no child without CAP_SYS_PTRACE can trace it
    dumpable_error = os.strerror(ctypes.get_errno())
    # and seen so outside prctl, which an outer policy can answer with a made-up 0 for both calls: the case then
    # reported itself non-dumpable, a child traced it, skipped its kill, and B3 passed (GPT's thirty-first review)
    out["proc_owner"], unknown = proc_stat_owner()
    if out["dumpable"] != 0 or unknown or out["proc_owner"] != 0:  # owner required at any uid (see proc_stat_owner)
        out["unusable"] = "B3's children could trace its case here: " + (
            f"its dumpability could not be read back: {dumpable_error}" if out["dumpable"] < 0
            else "it is still dumpable after PR_SET_DUMPABLE 0 reported success" if out["dumpable"] != 0
            else unknown or f"its /proc entries are owned by uid {out['proc_owner']}, not root, though PR_GET_DUMPABLE "
                            "answered 0")
        print(json.dumps(out))
        sys.exit(0)

    if sys.version_info >= (3, 14):  # every module needed once the guard is armed is imported before it: from Python
        import ctypes._layout  # 3.14, ctypes imports this one when a Structure is first made (SockFprog, below); the
        # check read 3.15, so on 3.14 the guard refused it and B3 failed (the break test of f92b645, 3.14)
    # and none of them is deferred to its first use: the case program's start turned Python 3.15's lazy imports off.
    # With PYTHON_LAZY_IMPORTS=all, tempfile, imported above and first used by run_bounded, was imported only then,
    # and the guard refused it (SETTLE_IMPORTS)
    class NoImports:  # first on sys.meta_path: any module not yet imported is refused, so no child's file is run here
        @staticmethod
        def find_spec(name, path=None, target=None):
            raise ImportError(f"B3's case imports no module once its children may run: {name}")
    sys.meta_path.insert(0, NoImports)
    out["imports_closed"] = True
    CUT = "[run_bounded: the output's start was cut; its last 64 KiB follow]\n"  # what a cut output starts with
    def run_bounded(argv, seconds):
        """B3's children (the control and the probe): both outputs written to temporary files of this case's own, the
        child waited for at most SECONDS, then killed and waited for at most 10 s more, so this case never waits without
        limit, also after a refused kill (GPT's thirteenth review; the break test of 5753185, H1 and H3 on the delta).
        What is waited for is the child's own exit, not the end of its output: a descendant that keeps the output open
        cannot make a child that ended look like one that did not (the break test of c6aead8, H6 on the delta), and no
        pipe of case()'s is inherited.

        The child leads a session and process group of its own, and what it leaves in that group is sent SIGKILL when
        it ends, by SIGSYS, normally or at the timeout (GPT's sixteenth review). The kill is sent every time, whatever
        /proc shows: kill(2) on a group reaches every member, one whose main thread has ended (reading Z in /proc)
        included, and a member that forks races it safely, where a kill sent only when /proc showed a live member
        missed both, and B3 passed with them running (the break test of 3667ff0, H1 and H2). So a policy that traps
        kill(2) ends this case by SIGSYS, and B3 fails (-31), as it did at e7eff8b (whose break test, H3, made the kill
        conditional; reverted here): a failure in that environment, never a pass. The child's exit is seen without
        reaping it (waitid with WNOWAIT): until it is reaped, its pid, and
        with it the group's id, cannot name another process or group, so the group signal reaches only the child's own
        group; the child is reaped after it. Then the group is shown empty, not assumed so from the kill's result:
        kill(2) on a group succeeds when it reaches any member, the child's own zombie included, so a member it may not
        signal (a setuid program the child started) ran on unseen, and an ESRCH answered by a sandbox read as nothing
        left (the break test of e7eff8b, H1 and H2 on the delta). /proc is read, while the child is still unreaped,
        until the child's session, not only its group, holds no live process, for at most 10 s: a descendant that left
        the group with setpgid stays in the session, out of the kill's reach, and could come back into the group after
        the scan had read it (setpgid takes no pid), so a scan of the group read it as empty with that process in it
        (the break test of 71dbfc5, H1). A process of the session the kill did not reach is seen, wherever its group,
        and once seen it counts while it lives, wherever it goes: under an outer policy that answered the case's
        kill(2) with ESRCH, a member the kill did not reach was seen by the scans, then left the session (setsid), and
        the next scan was empty (the break test of 71dbfc5, H2). If its pid is freed and taken by a new process
        meanwhile, that one counts too, which only keeps the session from being shown empty (fail closed).
        A descendant that left the session (setsid), which it cannot come back into, is neither reached nor seen. A PID
        namespace or a cgroup bounds that, as would a subreaper made before the child (an orphan is handed to its
        nearest living ancestor that is a subreaper); this case becomes a subreaper only for the cleanup it checks, once
        its own children are reaped (the break test of 29e724b, H5: it said "only a PID namespace or a cgroup").
        A policy that answers a call CPython retries with a made-up EINTR (waitid, read: PEP 475) makes that call spin:
        its reaper then ends the case, 60 s in where it is still in its preflight, 120 s in after it, and B3 fails as
        inconclusive, after any trap-control or cleanup
        failure the case reported before that stall, never passes (the break test of 360fb6d, H3; the owner's decision
        of 2026-12-09). Only the cleanup's waitid with P_ALL is asked first in a child, given 5 s and then SIGKILL and 5
        s more. That preflight skips B3 only on an identified unavailable prerequisite (a refusal with an errno from a
        named call, or the child ended by SIGSYS, a seccomp trap's); an inconclusive one (no acknowledgement, the budget
        spent, an unexpected exit, signal or answer) fails B3 and says what was seen (the owner's decision of
        2026-12-09, after a brainstorm with GPT). A child whose kill is refused, or not seen to take effect, or whose
        wait answers a made-up ECHILD, may run on past this case: B3's reaper, a subreaper that starts the case as its
        only child, gets back what the case leaves and ends and reaps it once the case ends (GPT's forty-first and
        forty-ninth reviews; the break test of e1f3223, H4; it ran on after B3 returned). A policy that ends its caller
        (SIGSYS from SECCOMP_RET_TRAP, or a kill) on any other call this case makes ends the case too, as one on kill(2)
        does, and B3 fails (-31), never passes: waitid matched by its number alone, which the case first makes to see
        the control end (only a policy on waitid with P_ALL reaches the preflight, which asks that call in a child), and
        the fork of that child (the break test of e9c2101, H1 and H2: they said only kill(2)). A fork of that child
        answered with a made-up 0, which starts no child, fails B3 as inconclusive (the break test of e1f3223, H3). That
        child's exit 0 counts only with a byte it sets, once waitid has returned, in a page it shares with the case,
        which the case reads from memory after reaping it, with no call that a policy could hold (GPT's forty-seventh
        review: an at-fork hook that ended it with 0 before it asked passed the preflight; GPT's forty-eighth review: a
        pipe's read, retried on a made-up EINTR, held the case to its timeout). Code that runs in the case's own
        interpreter, as an at-fork hook does in that child before it asks, can set that byte itself, as it can make up
        any answer: the preflight then passes, and the case's own waitid with P_ALL, trapped, ends the case, so B3 fails
        (-31), never passes.

        An empty listing shows an empty session only where /proc shows every process of this case's PID namespace:
        /proc's NSpid for this process is its own pid alone (not another namespace's /proc), the proc mount on /proc
        has no hidepid option (which hides or locks other users' processes from this case), and every
        /proc/<pid>/status listed can be read (an LSM may refuse one). Where any of the three fails, or /proc itself
        cannot be read (the status, the mount table or the listing refused), or the listing lacks the child's own
        record (see live_members), the session cannot be shown empty, an unmet prerequisite: with
        hidepid=invisible or hidepid=noaccess, a setuid-root sleeper the control left (as uid 1000) ran on and B3
        passed (GPT's twentieth review). And an empty scan counts only when no pid was given out in this namespace
        while it ran (ns_last_pid unchanged), else /proc is read again: a process started during the scan, or onto a
        pid the scan had already read, was not seen (GPT's twenty-fourth review). Read again, the session shows such a
        process if it is still in it; one that has left it by then (setsid) is the limit above, as one that left before
        the kill is. A read error is not retried away: the first one any scan met is kept to the end, so the session
        cannot be shown empty (GPT's twenty-eighth review). The 10 s bound the retries, not one
        scan: the deadline is read between scans, so a scan that has started runs to its end (milliseconds here; with
        very many processes, longer), and the wait is at most 10 s and one scan. The counter is cyclic, so only a full
        cycle brings it back unchanged, or a process with CAP_SYS_ADMIN or CAP_CHECKPOINT_RESTORE over this PID
        namespace (it can write the counter back, or choose a new process's pid with clone3's set_tid, which does not
        move it); no child gains those here, as this case sets PR_SET_NO_NEW_PRIVS before its first child (GPT's
        twenty-fifth review).

        Returns (returncode, stdout, stderr, timed_out, refused, cut): returncode is None when the child ran past
        SECONDS, and timed_out is then its TimeoutExpired (else None); refused says why the session is not shown empty
        (the kill refused, a live process left in it, or a /proc that cannot show every process), or is None. Either
        way the callers treat it as an unmet prerequisite of their own, never as a clean end (GPT's seventeenth review).
        Each output is its last 64 KiB at most, and cut says whether stdout was longer, changed size while it was read
        or was read short, from its size, never from its text (the break test of 71dbfc5, H5; GPT's twenty-seventh
        review). Each output file is bounded too: the child and what it starts write at most 1 MiB to any one file (this
        case's RLIMIT_FSIZE, soft and hard, inherited: a write beyond it fails with EFBIG, or SIGXFSZ ends a writer that
        does not ignore it), so a flood fills neither this case's memory nor a file of its (GPT's seventeenth and
        eighteenth reviews). That holds for a child without CAP_SYS_RESOURCE: one with it (a test run as real root, or a
        setuid program the control starts) can raise the hard limit; not shown here, as the break test's root lacked the
        capability. A child whose kill was refused may run on, unreaped."""

        def ended(pid, deadline):
            """Waits until DEADLINE for the child's exit, seen without reaping it. Returns (exited, in_time). The exit
            is in time only if the clock, read after the waitid that saw it, is still before DEADLINE: an exit seen at
            or after the deadline is a timeout, though the child may have ended just before it, and never the other
            way, so a child that ran past its time is never taken for one that ended within it (GPT's seventeenth
            review: the poll that saw the exit could come after the deadline, and it counted as in time)."""
            while True:
                exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
                in_time = time.monotonic() < deadline
                if exited or not in_time:
                    return exited, exited and in_time
                time.sleep(0.01)

        def tail(f, limit=65536):  # the output's last LIMIT bytes, so a flood of output cannot fill this case's memory
            # and whether it was cut, from its size. A cut output's text starts with CUT, for a reader, but whether it
            # was cut is never read from the text: a startup hook in the probe printed CUT first, and a filter that
            # traps another call skipped B3 instead of failing it (the break test of 71dbfc5, H5). At most LIMIT bytes
            # are read, and an output that grew while it was read (a process that left the session can still write to
            # it) counts as cut: what was read may not be its end (GPT's twenty-seventh review: a file that grew
            # between the size and the read gave more than LIMIT bytes, marked not cut)
            # Read by position (fstat, pread), never through the file offset: the child's stdout shares this file's
            # open description, so a seek here moved the offset a process still holding it writes at, and its write
            # overwrote the marker without growing the file; B3 then failed with the real filter as one that "traps
            # another call" (the break test of 1cd1d18, H3). What a process holding the description does on purpose
            # (seek, truncate) is the setsid limit's
            fd = f.fileno()
            size = os.fstat(fd).st_size
            start = max(0, size - limit)
            data = os.pread(fd, size - start, start)
            cut = start > 0 or len(data) != size - start or os.fstat(fd).st_size != size
            return (CUT if cut else "") + data.decode(errors="replace"), cut

        def read_all(f):  # a /proc file's whole content, read to its end: a read(2) that returns 0 bytes
            # Read with os.read, never with the file's own read of everything: that returned None when the first read(2)
            # answered EAGAIN, so proc_blind's parse raised AttributeError, the case ended, and B3 failed with "1 != 0"
            # where it should skip (the break test of 8462ad0, H3); and it returned what it had when a later read(2)
            # answered EAGAIN, so a record cut short read as the whole of it (GPT's thirty-seventh review). os.read
            # raises BlockingIOError there instead, an OSError handled where the other read errors are.
            # The bound is 64 MiB read, not a number of reads: a /proc file gives a page or so per read(2) whatever
            # the count (a seq_file such as mountinfo gives at most its buffer, one record when a record is over half a
            # page), so a bound of 1,024 reads stopped a mount table of 1,100 mounts on long paths (2.3 MB) with "no end
            # of file within 64 MiB", and B3 skipped where it should pass (the break test of 652c581, H2; GPT's
            # thirty-eighth review)
            chunks, size = [], 0
            while True:
                chunk = os.read(f.fileno(), 65536)
                if not chunk:
                    return b"".join(chunks)
                size += len(chunk)
                if size > 64 << 20:
                    raise OSError(errno.EFBIG, f"{f.name}: more than 64 MiB read, and no end of file")
                chunks.append(chunk)

        # Both fail closed: a /proc that cannot be read or parsed is one that cannot show the group empty, never an
        # empty listing, and never an error that ends this case (GPT's twenty-first review: a refused read of
        # /proc/self, of /proc/self/mountinfo or of the listing ended the case, and B3 failed with "1 != 0")
        def proc_blind():  # why /proc may not show every process of this case's PID namespace, or None
            try:
                # /proc/self/status's NSpid lists this process's pid in each PID namespace from /proc's own down to
                # this process's: one entry, equal to getpid(), means /proc is this namespace's, as production's
                # _proc_is_ours reads it. /proc/self naming getpid() does not show it: in an ancestor namespace's /proc
                # the case's pid can be the same number by chance, while its children's are not, and a leftover went
                # unseen (the break test of 3667ff0, H5)
                with open("/proc/self/status", "rb") as f:
                    nspid = [line.split()[1:] for line in read_all(f).splitlines() if line.startswith(b"NSpid:")]
                if nspid != [[str(os.getpid()).encode()]]:
                    return ("this /proc is another PID namespace's" if nspid
                            else "/proc/self/status gives no NSpid, so whose PID namespace /proc shows is not known")
                # read as bytes: a mount point is any bytes, and one that is not UTF-8 anywhere in this namespace made
                # the whole table unreadable as text, so /proc read as blind and B3 skipped (failed in CI) though
                # /proc was fine (the break test of 3667ff0, H6). Only the /proc lines are decoded
                with open("/proc/self/mountinfo", "rb") as f:
                    mounts = [line.partition(b" - ") for line in read_all(f).splitlines()]
                # the mount /proc resolves to, by its device number: mountinfo's order does not say which of two proc
                # instances stacked on /proc is on top, and its last /proc line was a plain one mounted beneath a
                # hidepid one, which hid a root process and B3 passed (the break test of 3667ff0, H7)
                dev = os.stat("/proc").st_dev
                here = f"{os.major(dev)}:{os.minor(dev)}".encode()
                opts = [after.split()[2].decode("ascii", "replace") for before, _, after in mounts
                        if before.split()[4] == b"/proc" and after.split()[0] == b"proc" and before.split()[2] == here]
            except OSError as e:
                return f"/proc could not be read ({e!r})"
            except (IndexError, ValueError) as e:
                return f"/proc/self/mountinfo could not be parsed ({e!r})"
            if not opts:
                return "the mount /proc resolves to is not a proc filesystem in /proc/self/mountinfo"
            # several lines can match one device number (bind mounts of one proc instance): they share that instance's
            # superblock options, hidepid among them (set per instance since Linux 5.8), so the first stands for all
            hidepid = [o.split("=", 1)[1] for o in opts[0].split(",") if o.startswith("hidepid=")]  # that mount's
            if hidepid and hidepid[0] not in ("0", "off"):
                return f"/proc is mounted with hidepid={hidepid[0]}, which hides or locks other users' processes"
            return None

        def last_pid():  # the last pid this PID namespace gave out: any new process or thread in it moves it
            with open("/proc/sys/kernel/ns_last_pid", "rb") as f:
                return int(read_all(f))

        def live_members(sid, seen, deadline):  # the session's live processes from /proc (a zombie is not one), with
            # those in SEEN still live wherever they are, and why the answer may be short. A record's retries, and the
            # listings they make, stop at DEADLINE, the scans' own: the record is then unreadable. Without that, a slow
            # listing and a record whose open kept failing held one scan past 120 s, and B3 ended with case()'s
            # timeout instead of skipping (GPT's thirty-seventh review)
            try:
                names = os.listdir("/proc")
            except OSError as e:
                return [], f"/proc could not be listed ({e!r})"
            found, unreadable, own, first = [], [], False, None
            for name in names:
                if name.isdigit():
                    try:
                        # The state, the thread count and the session, from one read of /proc/<pid>/status, so from
                        # one task's record (the kernel prints each field as it reads it: one record, not an atomic
                        # snapshot of the three): read from stat and then from status, they could be of two tasks. A
                        # process whose main thread had ended (stat Z) had its last other thread exec between the
                        # reads; the exec moved that thread onto the process's pid, status then gave "Threads: 1",
                        # and the process, running the new program, read as gone, with no pid given out (the break
                        # test of 71dbfc5, H4).
                        # A process whose main thread ended alone reads Z while another thread runs on: it is live
                        # while it has another (the break test of 3667ff0, H1). Threads is the kernel's own count of
                        # the process's threads not yet released, the ended main thread included, so 1 means none
                        # other is left, and none can start again, as only a live thread of the process could start
                        # one; a listing of /proc/<pid>/task read thread by thread was not one snapshot (GPT's
                        # twenty-third review). NSsid's first entry is the session in /proc's PID namespace, as
                        # stat's session field is
                        # A record that reads X (dead), or counts no thread, is of a task being released while it was
                        # read: when a thread other than the main one execs, the kernel moves it onto the process's pid
                        # and releases the old main thread, and a read that had taken the old one printed "X" or "Z"
                        # with "Threads: 0" (or "X" with "Threads: 2") while the process ran on. A "Z" with "Threads: 1"
                        # cannot come from that race: the count is read under the task's signal-handler lock, and
                        # releasing the old main thread drops it from the count and clears its handlers under that lock,
                        # so a read of the old one counts it with the live thread (2 or more) or gets the fallback 0
                        # (GPT's thirtieth review); in 4 million reads of a process exec'ing that way none read "Z" with
                        # 1, while 809 read X, and B3 passed 5 times in 20 with such a process running (the break test
                        # of 1cd1d18, H6). So such a record is read again: the pid then names the process's live thread,
                        # or nothing (gone). One that still reads so after 100 reads is unreadable, as is a thread count
                        # below 1 otherwise, never a sign the process is gone (GPT's twenty-seventh review)
                        # A record is gone only when its entry is: the open fails (ENOENT). A read that fails once
                        # the entry is open is read again, from a fresh open, and one that keeps failing is
                        # unreadable: an outer filter answered the second read CPython makes of a /proc file N bytes
                        # long (its count 8192 - N) with ESRCH, a process the control left, whose status was N bytes,
                        # read as gone, and B3 passed with it running (the break test of 3537c73, H3). A process that
                        # ends between the open and the read is not found by the next open. The open alone is in the
                        # handler that takes a record as gone: a close that failed with ENOENT after a successful read
                        # reached it as well, and B3 passed with that process running (GPT's thirty-fifth review).
                        # And a failed open shows the process gone only when a fresh listing no longer holds its pid:
                        # the first lookup of a live process's status can race an exec by one of its threads other
                        # than the main one (here 72 of 197,145 fresh lookups of a process exec'ing so failed, with
                        # ENOENT or ESRCH, while it lived), and a first open answered so made B3 pass with that
                        # process running (the break test of 8462ad0, H4). Still listed, it is opened again, and one
                        # that keeps failing is unreadable
                        last, gone = None, False
                        for attempt in range(100):
                            if attempt and time.monotonic() >= deadline:  # no retry past the scans' deadline
                                raise ValueError(f"/proc/{name}/status {last}, and the scan's 10 s ran out")
                            try:
                                f = open(f"/proc/{name}/status", "rb")
                            except (FileNotFoundError, ProcessLookupError) as e:
                                if time.monotonic() >= deadline:  # nor a listing to tell whether it is gone
                                    raise ValueError(f"/proc/{name}/status could not be opened ({e!r}), and the "
                                                     "scan's 10 s ran out") from None
                                try:
                                    listed = name in os.listdir("/proc")
                                except OSError as again:
                                    last = f"could not be opened ({e!r}), nor /proc listed again ({again!r})"
                                    continue
                                if not listed:  # its entry is gone and its pid unlisted: the process too
                                    gone = True
                                    break
                                last = f"could not be opened ({e!r}), though /proc still lists it"
                                continue
                            try:
                                with f:
                                    data = read_all(f)
                            except OSError as e:  # opened, then not read or not closed: read again, from a fresh open
                                last = f"could not be read once open ({e!r})"
                                continue
                            fields = dict(line.split(b":", 1) for line in data.splitlines() if b":" in line)
                            state = fields[b"State"].split()[0]
                            threads = int(fields[b"Threads"].split()[0])
                            if state != b"X" and threads >= 1:
                                break
                            last = f"read {state!r} with Threads {threads}"
                        else:
                            raise ValueError(f"/proc/{name}/status {last} 100 times")
                        if gone:
                            continue
                        session = int(fields[b"NSsid"].split()[0])
                        live = (session == sid or int(name) in seen) and (state != b"Z" or threads > 1)
                    # refused, or no record: may be the session's
                    except (OSError, ValueError, IndexError, KeyError) as e:
                        unreadable.append(int(name))
                        first = first or (str(e) if isinstance(e, ValueError) else repr(e))
                        continue
                    own = own or int(name) == sid
                    if live:
                        found.append(int(name))
            if unreadable:  # with what the first one gave: an open refused, a read failed once open, a record of X
                # (a refusal was reported where /proc had opened the record and its read failed: the break test of
                # 8462ad0, H2)
                return found, f"/proc could not show processes {unreadable[:10]} (the first: {first})"
            # The child's own record is in every complete listing: it is not reaped until the scans are done. A
            # listing without it is short: an outer policy that answered getdents64 with 0 (SECCOMP_RET_ERRNO with 0)
            # made the listing empty without an error, the scan read as settled and empty, and B3 passed with a
            # process left in the control's session (the break test of 4c109ee, H2). A policy that picks its answer
            # per call (a seccomp user notifier) can still end a listing after the child's entry, or answer one record
            # with ENOENT: as with one that makes up data, no check made of calls can rule that out
            if not own:
                return found, f"/proc did not show this case's unreaped child {sid}, so its listing is not complete"
            return found, None

        with tempfile.TemporaryFile() as child_out, tempfile.TemporaryFile() as child_err:
            child = subprocess.Popen(argv, stdout=child_out, stderr=child_err, start_new_session=True)
            # A refused waitid leaves the child's exit unseen, which is reported as the group's state is, never an error
            # that ends this case: an outer policy that refused waitid with P_PID ended it, and B3 failed "1 != 0" (the
            # break test of 360fb6d, H1). The child is then reaped only after the scan, by its pid (wait4)
            unseen = None
            try:
                exited, in_time = ended(child.pid, time.monotonic() + seconds)
            except OSError as e:
                exited, in_time, unseen = False, True, e
            refused = None
            try:  # the child's group: the child (unreaped) and whatever it left in it; at the timeout, the child too
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError as e:
                refused = f"the kill of its group was refused ({e!r})"
            blind = proc_blind()
            timed_out = None if in_time else subprocess.TimeoutExpired(argv, seconds)
            if not exited and unseen is None:
                try:
                    # bounded: after a refused kill it may never end
                    exited, _ = ended(child.pid, time.monotonic() + 10)
                except OSError as e:
                    unseen = e
            # still unreaped, so the group's and the session's id is the child's own (the session is read, not only the
            # group: see the docstring); bounded, as a member may never end. A scan of /proc
            # is not one snapshot: a member the kill could not reach could start a process the listing did not hold,
            # or take a freed pid between two reads of it, and end, so the scan read the group as empty while that
            # process ran (GPT's twenty-fourth review: a root fork-hopper, and a root member that reaped a zombie of
            # the group and forked a child onto its pid between the zombie's stat and status reads; B3 passed both
            # times). An empty scan counts only when this namespace gave out no pid while it ran (ns_last_pid the
            # same before and after): then every process alive at its end was listed, under the pid it was read by.
            # The deadline bounds the retries: it is read between scans, and a record's retries within a scan stop at
            # it too, so the wait is at most 10 s and one scan, which past it makes no retry and no listing again
            deadline = time.monotonic() + 10
            seen = set()  # every process seen live in the session after the kill: it counts while it lives
            # The first read error any scan met (a process's record, the listing or the counter) is kept to the end: a
            # later settled scan shows the session at its end, not what an earlier one could not read. A process whose
            # record was refused, or one started while the counter could not be read, left the session before the next
            # scan, and B3 passed (GPT's twenty-eighth review). A counter that moved is ordinary activity, not an
            # error: the scan is read again, and a process started during it that has left the session by then
            # (setsid) is the limit the docstring states, as one that left before the kill is
            trouble = None
            while True:
                # What a scan saw is kept whatever the counter's reads give: a failed read makes the scan unsettled,
                # never empty. A failed second read discarded the live process the scan had just found, and once the
                # failures stopped it had left, and B3 passed (GPT's twenty-seventh review)
                counter = None
                try:
                    before = last_pid()
                except (OSError, ValueError) as e:
                    before, counter = None, e
                members, unknown = live_members(child.pid, seen, deadline)
                seen.update(members)
                try:
                    settled = before is not None and last_pid() == before
                except (OSError, ValueError) as e:
                    settled, counter = False, e
                if counter is not None and unknown is None:
                    unknown = f"/proc/sys/kernel/ns_last_pid could not be read ({counter!r})"
                trouble = trouble or unknown
                if (not members and settled) or time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
            if blind:
                left = f"{blind}, so its session cannot be shown empty"
            elif members:
                left = f"processes {members}, seen live in its session after its group's kill, were still live"
            elif trouble:
                left = f"{trouble}, so its session cannot be shown empty"
            elif not settled:
                left = ("its last scan, at 10 s, found nothing live in its session, but this PID namespace gave out "
                        "a pid while it ran, so its session cannot be shown empty")
            else:
                left = None
            if unseen is not None:
                left = f"{left}; " if left else ""
                left += f"its exit could not be seen without reaping it (waitid was refused: {unseen!r})"
            if left:
                refused = f"{refused}; {left}" if refused else left
            if exited:
                child.wait()  # reaped only now, after the group signal and the check that the session is empty
            elif unseen is not None:  # reaped now too, if it has ended; a child that runs on is left (refused says why)
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            (out_text, out_cut), (err_text, _) = tail(child_out), tail(child_err)
            return (None if timed_out else child.returncode), out_text, err_text, timed_out, refused, out_cut

    def ended_with(rc):  # how run_bounded's child ended, as its return code says; None: it was not seen to end
        return "was not seen to end" if rc is None else f"ended with {rc}"

    def control_answer(rc, output, errors, timed_out, refused, token):
        """How B3's control child ended, from run_bounded's RC, OUTPUT, ERRORS, TIMED_OUT and REFUSED, and its answer:
        a line of its own carrying TOKEN, as the probe's marker does, so that a startup hook's output cannot stand for
        it. (None, None): it answered "ok" and ended with 0. ("unavailable", why), an identified unmet prerequisite:
        its group not shown empty after it ended (a refused kill, or a process left), its one answer "unavailable"
        with its reason (pidfd_send_signal or pidfd_open missing from this Python, or pidfd_open refused with an
        errno) and an end with 0, or an end by SIGSYS with no answer (a seccomp trap on what it calls).
        ("inconclusive", why) for anything else: a stall, another end, no answer, more than one, or one it does not
        recognize (GPT's fifty-fifth review's class audit: any end other than 0 was taken for a missing prerequisite,
        and a stall too)."""
        answers = [line for line in output.splitlines() if line.startswith(f"CONTROL {token} ")]
        if timed_out is not None:
            return "inconclusive", ("the control child did not end within 30 s"
                                    + (f"; {refused}, so it may run on" if refused else ""))
        if refused is not None:
            # The control ended, but its group is not shown empty (its kill refused, or a live process left in it):
            # what it left may run on, and this case cannot clean up after its children here, so nothing it runs next
            # would start clean (GPT's seventeenth review: B3 went on as if the control had ended clean; the break test
            # of e7eff8b, H1 and H2: so did it when the kill reached only some of the group). A child not seen to end
            # (its exit unseen, as waitid was refused, and not reaped within 10 s after its group's kill) is said to be
            # so: it was reported as "ended with None" (the break test of e9c2101, H4)
            return "unavailable", (f"the control child {ended_with(rc)}, but {refused}: what it left may run on, and "
                                   "B3 cannot clean up after its children here")
        if rc == 0 and answers == [f"CONTROL {token} ok"]:
            return None, None
        unavailable = f"CONTROL {token} unavailable: "
        if rc == 0 and len(answers) == 1 and answers[0].startswith(unavailable) and answers[0][len(unavailable):]:
            return "unavailable", f"pidfds are not usable here: the control child answered {answers[0][len(unavailable):]}"
        if rc == -signal.SIGSYS and not answers:
            return "unavailable", ("pidfds are not usable here: the control child ended by SIGSYS before it answered "
                                   "(a seccomp trap on pidfd_open, or on its read of pidfd_send_signal)")
        return "inconclusive", (f"the control child {ended_with(rc)} with no answer that B3 recognizes: its answers "
                                f"{answers}, its output {output.strip()[-160:]!r}, {errors.strip()[-160:]!r}")

    # The positive control the filter's check needs. It shows only that this Python exposes pidfd_send_signal (the
    # attribute is read, the call is not made) and that pidfd_open works; whether pidfd_send_signal reaches seccomp is
    # what the filter's own check below shows (GPT's twelfth review). The signal call is not made here: the check's
    # own pidfd_send_signal has to reach the filter, and an outer policy that refuses the call (ERRNO) does not stop
    # it, since the filter's TRAP takes precedence. A control that also needed signal 0 to succeed skipped there,
    # and missed a regression B3 exists to catch (the break test of 3666d19, contract probe H1 on the delta). Without
    # the signal call in this Python, the check could not pass: skip (GPT's tenth review). The control runs in a
    # child, so a policy that traps or kills on pidfd_open ends the child, not this case (the break test of c9d5db0,
    # H2 on the delta). One that holds pidfd_open (a notification never answered, a tracer) leaves the child running
    # past its 30 s: that stall, as any answer or end the control does not give, makes B3's preflight inconclusive
    # (control_answer), which fails B3; only an identified unmet prerequisite skips it.
    control_token = os.urandom(16).hex()
    # its source is the runner's B3_CONTROL, which the runner's tests run as it is, with each API it needs removed
    rc, ctl_out, ctl_err, timed_out, refused, _ = run_bounded([sys.executable, "-c", B3_CONTROL, control_token], 30)
    kind, why = control_answer(rc, ctl_out, ctl_err, timed_out, refused, control_token)
    if kind:
        out["unusable" if kind == "unavailable" else "preflight_inconclusive"] = why
        print(json.dumps(out))
        sys.exit(0)
    out["filter"] = deny_pidfd_send_signal(0, trap=True)
    if out["filter"]:
        print(json.dumps(out))
        sys.exit(0)
    # the probe's outputs are files of this case's own (run_bounded): a probe that outlived a refused kill would
    # otherwise hold this case's stderr, which is case()'s pipe, so case() would wait for its own 120 s timeout and
    # report only that (the break test of 5753185, H1 on the delta)
    # The probe's marker carries a token made here, fresh for this run, so output that is not the probe's own (a
    # startup hook that prints "opened" in every Python child) cannot stand for it (GPT's twentieth review: with such a
    # hook, a filter that traps pidfd_open passed B3). The token is passed in argv; code that reads it and prints it
    # on purpose is not guarded against, as nothing in a child can be
    token = os.urandom(16).hex()
    rc, opened, probe_err, timed_out, refused, cut = run_bounded(
        [sys.executable, "-c", "import os, signal, sys; fd = os.pidfd_open(os.getpid()); "
         "print('opened', sys.argv[1], flush=True); signal.pidfd_send_signal(fd, 0)", token], 30)
    if timed_out is not None:
        # A probe that does not end within its time had a call held: pidfd_open before its marker (a tracer, or a
        # notification never answered, as in the control), or pidfd_send_signal after it. That one only a tracer can
        # hold before seccomp: an outer seccomp notifier holds it only if B3's filter does not trap it, since TRAP
        # outranks USER_NOTIF (the break test of e7eff8b, H4), and the two cannot be told apart here. Either way the
        # filter cannot be shown in force, and no refusal is identified: B3's preflight is inconclusive, which fails
        # it, as the control's own stall now does (GPT's fifty-fifth review's class audit; until then an unmet
        # prerequisite, the break test of c6aead8, H3 on the delta). The timeout and a refused kill are in the
        # reason, so neither is masked (GPT's thirteenth review)
        killing = f"; {refused}, so it may run on" if refused else ""
        so_far = (f"; its output so far: {opened.strip()[-80:]!r}, {probe_err.strip()[-120:]!r}"
                  if opened.strip() or probe_err.strip() else "")
        out["probe_stalled"] = ("its probe child did not end within 30 s (a call held by a tracer, or by an outer "
                                f"seccomp notifier that B3's filter did not outrank?){killing}{so_far}")
        print(json.dumps(out))
        sys.exit(0)
    # the filter is in force: pidfd_open works, and the pidfd_send_signal after it ends the caller by SIGSYS. The
    # marker is a line of its own anywhere in the output, not the whole output: a startup hook that prints in every
    # Python child (a sitecustomize or .pth file) made a probe that went through a filter that does not trap read as
    # one without its marker, and B3 skipped where it should fail, and skipped with the real filter too (the break
    # test of e7eff8b, H6). The line must be the probe's own, "opened" and this run's token: a plain "opened" from a
    # hook does not count (GPT's twentieth review). The output itself is kept for the diagnosis.
    # The marker is found anywhere in the output, not only as a whole line, and an output cut to its last 64 KiB
    # without it is "unclear", never "no marker": only a complete output without it shows the probe trapped before
    # its marker. A hook that wrote on the marker's line ("[hook] " with no newline), or more than 64 KiB after the
    # marker, made the real filter fail B3 as one that "traps another call" (the break test of 3667ff0, H4)
    if f"opened {token}" in opened:
        marker = "opened"
    else:
        marker = "unclear" if cut else ""  # cut, by the output's size (not by its text: see tail)
    out["trap_works"] = marker == "opened" and rc == -signal.SIGSYS
    out["trap_probe"] = {"marker": marker, "output": opened.strip()[-200:], "returncode": rc,
                         "stderr": probe_err.strip()[-200:], "cut": cut}
    print(json.dumps(out), flush=True)  # what the probe showed, reported now: a later step that stalls the case until
    # case()'s timeout cannot hide it (the owner's decision of 2026-12-09, after a brainstorm with GPT)
    if refused is not None:
        # The probe ended, but its group is not shown empty (its kill refused, or a live process left in it): what it
        # left may run on, so B3 cannot show that its own children are gone, and the cleanup under test does not run
        # (GPT's seventeenth review: a probe ended by SIGSYS passed B3 here). What the probe showed of the filter is
        # kept for the test's own checks
        out["probe_cleanup_refused"] = f"its probe child {ended_with(rc)}, but {refused}: what it left may run on"
        print(json.dumps(out))
        sys.exit(0)
    # The cleanup under test is the subreaper's, and it shows an empty tree only on the kernel's answer that the case
    # has no child (waitid with P_ALL: host_execution._has_children). Without a subreaper, _terminate_posix and
    # _cleanup_after_exit take the path that needs no scan, which cannot clean up after a command it had to reap, and
    # report "failed". So the case requires both, as prerequisites, and is unusable without either. An outer policy
    # that refused PR_SET_CHILD_SUBREAPER, or that answered the 8192-byte reads host_execution makes of /proc with
    # EAGAIN or EIO (so that it took /proc for another PID namespace's), made B3 fail where it should skip (the break
    # test of 652c581, H1 and H3). So did one that refused waitid with P_ALL: _has_children's PermissionError ended the
    # case, and B3 failed "1 != 0"; one that answered it with 0 made the cleanup report "failed" (the break test of
    # 29e724b, H2). The runner checks this after what the probe showed of the filter, which still fails B3 on its own.
    # The call is first made by a child of the case's own, which has no child and ends at once, given 5 s and then
    # SIGKILL and 5 s more (ask_in_child), a refused kill and a child not seen to end reported, not raised: a policy
    # that ends its caller on that call (SIGSYS, from SECCOMP_RET_TRAP or a kill) ended the case before it could say so
    # (GPT's review of 360fb6d; one on every waitid ends the case at its first, the control's, as run_bounded's
    # docstring says: the break test of e9c2101, H2), and one that answers it with a made-up EINTR, which CPython
    # retries without end, held the case until case()'s 120 s timeout (the break test of 360fb6d, H3). Then the case
    # asks itself: both of its children are reaped, and a child it has that has ended (a startup hook's, say) is reaped
    # here, as the cleanup reaps one, before "no child" (ECHILD) is required; such a child made B3 skip where the
    # cleanup would have reaped it and verified (the break test of 360fb6d, H4)
    def ask_in_child(limit=5):  # ("unavailable" or "inconclusive", why) from how a child asking waitid ends, or None
        # Two kinds of answer (the owner's decision of 2026-12-09, after a brainstorm with GPT): an identified
        # prerequisite unavailable, a refusal with an errno from a named call or the asker ended by SIGSYS (a seccomp
        # trap), skips B3, or fails it with HOLDSHORT_REQUIRE_SECCOMP=1; an inconclusive preflight (no acknowledgement,
        # the budget spent with no explanation, an unexpected exit, signal or answer) fails B3 and says what was seen.
        # A missing acknowledgement establishes nothing: a typo that crashed the asker would otherwise skip B3 on every
        # run (it skipped since GPT's forty-seventh review)
        # The asker has no child, so its call returns at once. It closes case()'s pipes before any call that can hold
        # it: one that could not be ended held case() to its 120 s timeout. It is given LIMIT seconds to end, then
        # SIGKILL and LIMIT seconds more to be seen ended; a refused kill, or one not seen to take effect, is reported,
        # and the asker may run on (GPT's forty-first review: the kill's refusal ended the case, and the wait after it
        # had no bound)
        # Stdout and stderr, case()'s pipes, are both closed and then both shown closed (fstat answers EBADF), or the
        # asker ends with status 3 before it asks: kept, the descriptor was case()'s pipe, and under a policy that also
        # refused the kill, the asker held case() to its 120 s timeout (GPT's forty-second review). Any error of the
        # close counts, EBADF too: case() gives the case both, so neither was closed before, and a policy can answer a
        # close with EBADF, or with 0, and leave the descriptor open (GPT's forty-third review). Stdin is not one of
        # case()'s pipes (case() captures stdout and stderr only), so a refused close of it does not stop the asker: it
        # did, and a usable preflight skipped (GPT's forty-third review)
        # The fork and the waits for the asker are the preflight's own calls, which the cleanup does not make: a
        # refusal of either is reported, never raised. A refused fork (EPERM, or ENOMEM where the kernel will not commit
        # a copy of this process, as under strict overcommit, though Popen's vfork works) ended the case, and B3 failed
        # "1 != 0", as did a refused wait4 with WNOHANG, where B3 had passed before the asker (the break test of
        # e9c2101, H1)
        # Exit 0 shows the asker asked only with its acknowledgement: a byte it sets, once waitid has returned or raised
        # an OSError (an answer too), in a page it shares with the case (an anonymous shared mapping made before the
        # fork, zero-filled). An at-fork hook that ended it with 0 before it asked was taken as an ask, and the case's
        # own waitid with P_ALL, trapped, then ended the case (GPT's forty-seventh review). The case reads the byte from
        # memory, only once it has reaped the asker with 0: no call is made there, so none can be held. A pipe's read,
        # which CPython retries on EINTR, held the case to case()'s 120 s timeout under a made-up EINTR (GPT's
        # forty-eighth review)
        try:
            ack = mmap.mmap(-1, 1)  # MAP_SHARED | MAP_ANONYMOUS, readable and writable
        except OSError as e:
            return ("unavailable", f"the child that was to ask waitid with P_ALL could not be started (its "
                                   f"acknowledgement page: {e!r})")

        def done(why):  # the page unmapped here, on every way out of the case's side (mmap's close raises nothing)
            ack.close()
            return why
        me = os.getpid()
        try:
            asker = os.fork()
        except OSError as e:
            return done(("unavailable", f"the child that was to ask waitid with P_ALL could not be started ({e!r})"))
        if asker == 0 and os.getpid() == me:  # a made-up 0 from a fork that started no child: this is the case, which
            # does not run the child's branch; it did, closed case()'s pipes and ended with 0 and no result, and with
            # waitid with P_ALL trapped too, that call ended it (the break test of e1f3223, H3)
            return done(("inconclusive", "the fork of the child that was to ask waitid with P_ALL answered 0 but "
                                         "started no child (this process's pid is unchanged)"))
        if asker == 0:  # asks, and ends whatever the answer; how it ends, and its acknowledgement, count
            code = 3  # until stdout and stderr are shown closed
            try:
                try:
                    os.close(0)
                except OSError:  # held, it holds nothing case() waits on
                    pass
                for fd in (1, 2):  # both, before any call that can be held (fstat; waitid): held at fstat(1), the
                    # asker kept stderr, and with its wait answered ECHILD (made up), it was not killed and held case()
                    # to its 120 s timeout (the break test of e1f3223, H4)
                    os.close(fd)  # an error, EBADF too, ends the asker with status 3
                for fd in (1, 2):
                    try:
                        os.fstat(fd)
                    except OSError as e:
                        if e.errno == errno.EBADF:  # shown closed
                            continue
                    break  # still open after a close answered as made, or not shown closed: status 3
                else:
                    code = 0
                    try:
                        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    except OSError:  # an answer too: the case asks again itself (no_child_left) and reads it
                        pass
                    ack[0] = 1  # only once that call has returned
            except BaseException:
                pass
            finally:
                os._exit(code)

        def ended_by(seconds):  # the asker's wait status once it has ended (it is then reaped), or None after SECONDS
            # SECONDS of this process's own polling, a heuristic and not a bound in wall time: a gap of more than 0.1 s
            # between two polls counts as 0.1 s, as time this process may not have run (stopped, frozen, in a paused
            # VM). Stopped with the asker for 6 s as the asker started, the case polled first on SIGCONT, took the 5 s
            # as gone, and killed a healthy asker: B3 skipped, 10 of 10 (the break test of e9c2101, H3). Ordinary late
            # polls are discounted alike: with every poll 0.3 s late, the 5 s take about 16 s of wall time (GPT's
            # forty-fifth review). Each poll counts at least its own sleep, so the wait ends within about 500 polls,
            # and B3's reaper bounds the whole preflight in wall time, at 60 s (b3_run)
            waited, last = 0.0, time.monotonic()
            while True:
                pid, status = os.waitpid(asker, os.WNOHANG)
                if pid:
                    return status
                now = time.monotonic()
                waited, last = waited + min(now - last, 0.1), now
                if waited >= seconds:
                    return None
                time.sleep(0.01)
        try:
            status = ended_by(limit)
            if status is None:  # said of the child, not of its call, which it may not have reached: held at its
                # fstat, it was said to be in waitid (the break test of e1f3223, H2)
                why = ("the child that was to ask waitid with P_ALL, whose answer the cleanup rests on, did not end "
                       f"within {limit} s, with no acknowledgement before that deadline (as when a made-up EINTR, "
                       "which CPython retries, holds its fstat or that call)")
                try:
                    os.kill(asker, signal.SIGKILL)
                except OSError as e:
                    return done(("inconclusive", f"{why}, and the kill of that child was refused ({e!r}): it may "
                                                 "run on until B3's reaper, a subreaper for this case, ends it"))
                status = ended_by(limit)
                if status is None:
                    return done(("inconclusive", f"{why}, and that child was not seen to end within {limit} s of "
                                                 "SIGKILL: it may run on until B3's reaper, a subreaper for this "
                                                 "case, ends it"))
                if os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL:
                    return done(("inconclusive", why))
                # it ended before SIGKILL reached it, and how it ended counts, as below: the status reaped after the
                # kill was taken as the kill's, a normal end too (the break test of e9c2101, H3)
        except ChildProcessError as e:  # ECHILD: the asker is no longer this process's child, as when something else
            # reaped it, so its pid may name another process by now and is not signalled (GPT's forty-fifth review:
            # ECHILD was handled as a refusal, with a SIGKILL to that pid). A made-up ECHILD leaves an asker that may
            # run on, as a refused wait (below) does, and the reason says so; it has closed case()'s pipes before any
            # call that can hold it (the break test of e1f3223, H4: "only a refused wait" was said)
            return done(("inconclusive", f"how the child that was to ask waitid with P_ALL ended could not be seen "
                                         f"(its wait answered {e!r}: it is no longer this case's child, and its exit "
                                         "status is lost; if that answer was made up, it may run on until B3's "
                                         "reaper, a subreaper for this case, ends it)"))
        except OSError as e:  # the wait for the asker refused: how it ends cannot be seen
            try:
                os.kill(asker, signal.SIGKILL)
            except OSError:
                pass
            return done(("unavailable", f"how the child that was to ask waitid with P_ALL ended could not be seen "
                                        f"(its wait was refused: {e!r}): it may run on until B3's reaper, a "
                                        "subreaper for this case, ends it"))
        if os.WIFSIGNALED(status):  # at a call of its own: its closes, its fstat or waitid (it does not say which:
            # "waitid ... ended the child" named one it may not have reached, GPT's forty-fourth review); SIGSYS is a
            # seccomp trap's, an identified policy, and any other signal an unexpected end
            return done(("unavailable" if os.WTERMSIG(status) == signal.SIGSYS else "inconclusive",
                         "the child that was to ask waitid with P_ALL, whose answer the cleanup rests on, was ended by "
                         f"signal {os.WTERMSIG(status)} during the preflight (at its closes, its fstat or that call)"))
        if os.WIFEXITED(status) and os.WEXITSTATUS(status) == 3:  # inconclusive: a crash before its closes ends it so
            return done(("inconclusive", "the child that was to ask waitid with P_ALL was not shown to have closed its "
                                         "copies of case()'s stdout and stderr, so it did not ask"))
        if status != 0:  # only exit 0 shows it asked, and it sets no other code: an exit with 1 (an at-fork hook's,
            # before its closes) was taken as an ask, and the case's own waitid with P_ALL, trapped, then ended the case
            # (the break test of e1f3223, H1)
            return done(("inconclusive", "the child that was to ask waitid with P_ALL did not end as one that asked "
                                         f"(wait status {status:#06x})"))
        if ack[0] != 1:  # exit 0 without its byte (read from memory, after the reap): as when an at-fork hook ended
            # it with 0 before it asked (GPT's forty-seventh review)
            return done(("inconclusive", "the child that was to ask waitid with P_ALL ended with 0 without "
                                         "acknowledging that it asked"))
        return done(None)

    def no_child_left(reaps=100):  # why the case cannot show it has no child, or None; it reaps its ended children
        # At most REAPS of them, each after the answer that showed it, and the answer after the last reap is read too:
        # with exactly 100 ended children, the 100th reap was taken for a 101st child and B3 skipped (GPT's forty-first
        # review)
        for reaped in range(reaps + 1):
            try:
                ended_child = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:  # ECHILD: no child, as required
                return None
            except OSError as e:
                return f"waitid with P_ALL, whose answer the cleanup rests on, was refused ({e!r})"
            if ended_child is None:
                return ("waitid with P_ALL answered that it has a child that has not ended (or made that answer up), "
                        "though both of its children are reaped")
            if reaped == reaps:
                return f"waitid with P_ALL still answered that it has an ended child after {reaps} were reaped"
            os.waitpid(ended_child.si_pid, 0)  # one it did not start as B3's: reaped, as the cleanup reaps one
    ctypes.set_errno(0)  # so that an errno read below is the subreaper call's own
    if not he._become_subreaper():
        err = ctypes.get_errno() if he._proc_is_ours() else 0  # no call is made where /proc is another view's
        if he._proc_is_ours() and not err:  # production said no, with no reason of its own and no errno: not identified
            out["preflight_inconclusive"] = ("it could not become a subreaper, and neither an errno nor production's "
                                             f"reason says why (host_execution: {he._why_no_subreaper()})")
        else:  # /proc is another PID view's, or the call was refused with an errno (GPT's fifty-fifth review's audit)
            out["cleanup_unusable"] = (f"it could not become a subreaper (host_execution: {he._why_no_subreaper()}"
                                       + (f": {os.strerror(err)})" if err else ")"))
    else:
        found = ask_in_child()  # an unavailable prerequisite skips B3; an inconclusive preflight fails it
        if found:
            out["cleanup_unusable" if found[0] == "unavailable" else "preflight_inconclusive"] = found[1]
        else:
            why = no_child_left()
            if why:
                out["cleanup_unusable"] = why
    if "cleanup_unusable" in out or "preflight_inconclusive" in out:
        print(json.dumps(out))
        sys.exit(0)
    if os.environ.get("B3_PREFLIGHT"):  # the preflight is over: B3's reaper, which bounds it, looks for this file
        os.close(os.open(os.environ["B3_PREFLIGHT"].partition(" ")[2], os.O_WRONLY | os.O_CREAT, 0o600))
    # The cleanup's commands get none of case()'s pipes: a `true` found first on PATH, in a directory a child could
    # write (setup-python's bin, ~/.local/bin), ran here and handed its stdout, case()'s pipe, to a process that had
    # left the session (setsid), which wrote a passing result line after the case's own; with the filter made not to
    # trap, B3 passed (the break test of 4c109ee, H4). What else such a command does is a child's, as the probe's is
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    proc = subprocess.Popen(["true"], start_new_session=True, **quiet)
    proc.wait()  # the tree is empty when the cleanup runs
    out["timeout"] = he._terminate_posix(proc, 0.5)
    print(json.dumps(out), flush=True)  # and so what the timeout's cleanup reported, before the exit's runs
    proc = subprocess.Popen(["true"], start_new_session=True, **quiet)
    proc.wait()
    out["exit"] = he._cleanup_after_exit(proc, 0.5)
elif case.startswith("pid-reused-"):  # B2, as PID 1 of a pid namespace of its own: a child takes the reaped command's pid
    shape, fn_name = case.split("-")[2:]
    he._become_subreaper()
    if shape == "adopted":  # a descendant forks X once told to, then ends: X becomes the keeper's child
        go, ready, xfile = (os.path.join(d, n) for n in ("go", "ready", "x.pid"))
        helper = subprocess.Popen([sys.executable, "-I", "-c", (
            "import os, subprocess, sys, time\n"
            "open(sys.argv[2], 'w').close()\n"
            "while not os.path.exists(sys.argv[1]): time.sleep(0.01)\n"
            "x = subprocess.Popen(['sleep', '300'])\n"
            "open(sys.argv[3] + '.tmp', 'w').write(str(x.pid)); os.replace(sys.argv[3] + '.tmp', sys.argv[3])\n"
            "os._exit(0)\n"), go, ready, xfile])
        wait_until(lambda: os.path.exists(ready), "the helper to start")
    proc = subprocess.Popen(["true"], start_new_session=True)
    proc.wait()  # the command is reaped: its pid is free from here
    with open("/proc/sys/kernel/ns_last_pid", "w") as f:
        f.write(str(proc.pid - 1))
    if shape == "direct":  # the keeper's own child, ended at once: a zombie with the command's old pid
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        wait_until(lambda: parse_stat(open(f"/proc/{pid}/stat").read(), pid)[0] == "Z", "the child's exit")
    else:
        open(go, "w").close()
        wait_until(lambda: os.path.exists(xfile), "the helper's fork")
        pid = int(open(xfile).read())
        helper.wait()  # X's parent has ended: X is this process's child now, running
    out["reused"] = pid == proc.pid
    fn = he._terminate_posix if fn_name == "terminate" else he._cleanup_after_exit
    out["cleanup"], out["detail"] = fn(proc, 0.5)
    out["pid_left"] = os.path.exists(f"/proc/{pid}")  # a zombie still has its entry; a reaped process has none
    out["has_children"] = he._has_children()
elif case.startswith("status-kept-"):  # B2, as PID 1 of a pid namespace of its own: the keeper's reaper keeps the status
    import host_keeper
    how = case.split("-")[2]
    he._become_subreaper()
    proc = subprocess.Popen(["sh", "-c", "exit 42"], start_new_session=True)
    wait_until(lambda: parse_stat(open(f"/proc/{proc.pid}/stat").read(), proc.pid)[0] == "Z", "the command's exit")
    host_keeper._reap(proc)  # the keeper's reaper collects the command's status, as in its run loop
    out["first"] = proc.returncode
    with open("/proc/sys/kernel/ns_last_pid", "w") as f:
        f.write(str(proc.pid - 1))
    pid = os.fork()
    if pid == 0:
        os._exit(7)  # another child takes the command's pid and ends with another status
    wait_until(lambda: parse_stat(open(f"/proc/{pid}/stat").read(), pid)[0] == "Z", "the child's exit")
    out["reused"] = pid == proc.pid
    if how == "reap":
        host_keeper._reap(proc)
    else:
        host_keeper._kill_all(proc)
    out["returncode"], out["poll"] = proc.returncode, proc.poll()
    out["pid_left"] = os.path.exists(f"/proc/{pid}")
    out["has_children"] = he._has_children()
out["killpg"] = calls
print(json.dumps(out))
'''
# B3's control child (its case runs it before its filter; control_answer reads its answer): this Python has the two
# pidfd calls B3 needs, and pidfd_open works here (pidfd_send_signal is read, not called). Each API is checked as an
# attribute before it is used: a build of Python can lack either one, as their syscalls came in different kernels, and
# that is an unmet prerequisite (GPT's fifty-ninth review: os.pidfd_open was not checked, so its absence ended the child
# with 1, which is no answer, and failed B3 where 6dbc5f5 skipped). Anything else it raises stays no answer
# R9's and R12's end-to-end command (KEEPER_KILLER). First of all, before it starts anything or waits, it pins its
# keeper, its parent: a pidfd of getppid(), kept only where getppid() still names the same parent after the open (had
# the keeper ended before the open, this command would have another parent, and the pidfd would be another process's),
# and only once that process is shown to be the keeper that launched this command (GPT's seventy-second review, F1: had
# the keeper ended before the command's first getppid(), both reads named its adopter, which was then killed). With the
# pidfd held, its /proc (this command's own PID view: NSpid) must show the keeper's launch of this very command,
# `python -E -s .../host_keeper.py REPORT CONTROL LC_CTYPE -- <this command's own command line>` (production's, and the
# command line names this run's own directory), and the pidfd must then show its process still running (poll: not
# readable), so the line read was that process's own: a pid is not reused while its process runs. Then it starts a
# grandchild, says its pids, and waits, within its deadline (argv[2], seconds), for the supervisor's mark that it took
# the keeper's report of this command (ACK_REPORT, which writes the pid that report named). It records what it saw, by
# rename (command-saw): the pid the mark named (None, if it saw none by its deadline), its own pid, and its pidfd API
# (GPT's seventieth review, F2). It kills its keeper only through the pidfd it pinned and confirmed, never by a pid
# number (GPT's seventy-first review, F1), and only once the mark names this command (GPT's seventy-second review, F1).
# How it kills is recorded (command-kill) before the kill: production may end this command as soon as its keeper has
# ended. Where no confirmed pidfd of its keeper can be had or used (its Python lacks a call, the open or the send is
# refused, its parent changed before the pin, or is not confirmed as its keeper), or no mark names it, it kills nothing,
# records why ("none: ..."), kills its own unreaped grandchild (Popen.kill), and ends. Otherwise it sleeps, as a stuck
# command would.
KEEPER_KILLER = '''import errno, json, os, select, signal, subprocess, sys, time
d, deadline = sys.argv[1], time.monotonic() + float(sys.argv[2])
def note(name, value):
    with open(os.path.join(d, name + '.part'), 'w') as f:
        json.dump(value, f)
    os.rename(os.path.join(d, name + '.part'), os.path.join(d, name))
def command_line(path):
    with open(path, 'rb') as f:
        return f.read().split(b'\\0')[:-1]
def not_its_keeper(pid, fd):  # why the process FD pins, PID here, is not shown to be this command's keeper, or None
    try:
        with open('/proc/self/status', 'rb') as f:
            nspid = [line.split()[1:] for line in f.read().splitlines() if line.startswith(b'NSpid:')]
    except OSError as e:
        return f'its /proc cannot show whose PID view it is ({errno.errorcode.get(e.errno, e.errno)})'
    if nspid != [[str(os.getpid()).encode()]]:
        return 'its /proc is not its own PID view'
    try:
        own, line = command_line('/proc/self/cmdline'), command_line(f'/proc/{pid}/cmdline')
    except OSError as e:
        return f'its command line cannot be read ({errno.errorcode.get(e.errno, e.errno)})'
    if not (len(line) == 8 + len(own) and line[1:3] == [b'-E', b'-s'] and os.path.basename(line[3]) == b'host_keeper.py'
            and line[7] == b'--' and line[8:] == own):
        return f'its command line is not the keeper\\'s launch of this command ({[a.decode(errors="replace")[:40] for a in line[:4]]})'
    if select.select([fd], [], [], 0)[0]:  # its pidfd is readable once it has ended: the line read may be another's
        return 'it ended while it was identified'
    return None
api = {'pidfd_open': hasattr(os, 'pidfd_open'), 'pidfd_send_signal': hasattr(signal, 'pidfd_send_signal')}
keeper, fd, why = os.getppid(), None, None
if not all(api.values()):
    why = 'this Python lacks ' + ' and '.join(name for name, has in api.items() if not has)
else:
    try:
        fd = os.pidfd_open(keeper)
    except OSError as e:
        why = f'os.pidfd_open of its parent refused ({errno.errorcode.get(e.errno, e.errno)})'
    else:
        if os.getppid() != keeper:
            why = 'its parent changed before its pidfd was pinned'
        else:
            problem = not_its_keeper(keeper, fd)
            if problem is not None:
                why = f'its parent ({keeper}) is not confirmed as its keeper: {problem}'
        if why is not None:
            os.close(fd)
            fd = None
g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
open(os.path.join(d, 'grandchild.pid'), 'w').write(str(g.pid))
open(os.path.join(d, 'keeper.pid'), 'w').write(str(keeper))
open(os.path.join(d, 'child.pid'), 'w').write(str(os.getpid()))
seen = None
while seen is None and time.monotonic() < deadline:
    try:
        with open(os.path.join(d, 'report-taken')) as f:
            seen = int(f.read())
    except FileNotFoundError:
        time.sleep(0.01)
note('command-saw', {'seen': seen, 'own': os.getpid(), 'api': api})
if fd is not None and seen != os.getpid():  # no mark of its own report: its keeper is not killed
    os.close(fd)
    fd = None
    why = ('the supervisor\\'s mark of its report did not come by its deadline' if seen is None else
           f'the supervisor\\'s mark named another process ({seen})')
if fd is not None:
    note('command-kill', 'pidfd')  # before the kill: production may end this command at once after it
    try:
        signal.pidfd_send_signal(fd, signal.SIGKILL)
    except OSError as e:
        why = f'signal.pidfd_send_signal to its parent refused ({errno.errorcode.get(e.errno, e.errno)})'
    finally:
        os.close(fd)
if why is not None:
    note('command-kill', 'none: ' + why)
    g.kill()  # its own unreaped child: SIGKILL, then a bounded wait (one not seen to end raises, and this ends with 1)
    g.wait(timeout=10)
    sys.exit(0)
time.sleep(60)
'''


# The stand-in case of B3's teardown test (test_b3_reaper_tears_down_whatever_ends_its_wait): it starts a sleeper in a
# session of its own, says its pid, signals its parent, B3's reaper, with argv[1] (none if 0), and sleeps argv[2]
# seconds. Its parent is signalled only through a pidfd pinned while it is shown to be the reaper that started this
# case: getppid() the same after the open, its command line B3's launch of this very case (`python -I -c SOURCE REPORT
# LIMIT <this case's own command line>`), and the pidfd not yet readable after that read (it still runs, so the line
# read was its own). Otherwise it signals nothing (the class audit of GPT's seventy-second review, F1: it signalled
# getppid() by number, the reaper's adopter where the reaper had ended before). It says what it did, a JSON line
# {"case": its pid, "result": ...} for each step, so that no way out is silent (GPT's seventy-third review, F5: it
# ended before checking its parent, on a refused or failed open or anything raised, and the test took that for a
# rejection): "none: no signal asked"; "rejected: <why>", once its parent is pinned and shown not to be its reaper,
# then it ends with 0; "sending" (with the signal) before the send, and "signalled" after it; "refused: <why>" where
# its Python lacks a pidfd call, or the open or the send is refused with EPERM or ENOSYS (PIDFD_REFUSALS: an ordinary
# sandbox's refusal), then it ends with 0; "error: <what>" for anything else, then it ends with 1
B3_SIGNALLING_CASE = ("import errno, json, os, select, signal, subprocess, sys, time\n"
                      "def say(result, **more):\n"
                      "    print(json.dumps(dict(more, case=os.getpid(), result=result)), flush=True)\n"
                      "p = subprocess.Popen(['sleep', '20'], start_new_session=True)\n"
                      "print(p.pid, flush=True)\n"
                      "number = int(sys.argv[1])\n"
                      "def refused(e, what):\n"
                      "    if e.errno not in (errno.EPERM, errno.ENOSYS):\n"
                      "        raise e\n"
                      "    say(f'refused: {what} ({errno.errorcode[e.errno]})')\n"
                      "    sys.exit(0)\n"
                      "try:\n"
                      "    if not number:\n"
                      "        say('none: no signal asked')\n"
                      "    elif not (hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal')):\n"
                      "        say('refused: this Python lacks a pidfd call')\n"
                      "        sys.exit(0)\n"
                      "    else:\n"
                      "        parent = os.getppid()\n"
                      "        try:\n"
                      "            fd = os.pidfd_open(parent)\n"
                      "        except OSError as e:\n"
                      "            refused(e, 'os.pidfd_open of its parent')\n"
                      "        def line(path):\n"
                      "            with open(path, 'rb') as f:\n"
                      "                return f.read().split(b'\\0')[:-1]\n"
                      "        own, theirs = line('/proc/self/cmdline'), line(f'/proc/{parent}/cmdline')\n"
                      "        if (os.getppid() != parent or len(theirs) != len(own) + 6 or theirs[1:3] != [b'-I', b'-c']\n"
                      "                or theirs[6:] != own or select.select([fd], [], [], 0)[0]):\n"
                      "            say(f'rejected: its parent ({parent}) is not shown to be the reaper that started it')\n"
                      "            sys.exit(0)\n"
                      "        say('sending', signal=number)\n"
                      "        try:\n"
                      "            signal.pidfd_send_signal(fd, number)\n"
                      "        except OSError as e:\n"
                      "            refused(e, 'signal.pidfd_send_signal to its parent')\n"
                      "        os.close(fd)\n"
                      "        say('signalled')\n"
                      "except Exception as e:\n"
                      "    say(f'error: {e!r}')\n"
                      "    sys.exit(1)\n"
                      "time.sleep(int(sys.argv[2]))\n")


# The keeper-killer test's recorder, run in its command's own process before the command (KEEPER_KILLER, or B3's
# stand-in case): its row (ROW, replaced) says what it stands in for. Every os.kill and os.killpg, and every
# pidfd_send_signal with the pid its pidfd names (/proc/self/fdinfo), is written to SIGNAL_LOG; a pidfd send to anything
# but the command's own children is recorded and not sent (or refused, EPERM, in the send-refused row), and os.kill
# reaches only its own unreaped children. A row "... gone before its first sample" holds the command until the parent
# that started it (HELD_PARENT) has ended and it is adopted, and says so ("adopted": its new parent, its own pid). The
# B3 case's rows "...; its open refused (EPERM)", "...; its open answers EBADF" and "...; it raises once adopted" stand
# in for a refusal and two defects (GPT's seventy-third review, F5)
SIGNAL_RECORDER = r"""
import atexit, errno, json, os, signal, subprocess, sys, time
_row, _log = ROW, os.environ['SIGNAL_LOG']
_parent, _children, _popens = os.getppid(), set(), []
if 'gone before its first sample' in _row:  # held until the parent that started it (HELD_PARENT) has ended
    _held, _until = int(os.environ['HELD_PARENT']), time.monotonic() + 30  # and it is adopted
    while os.getppid() == _held and time.monotonic() < _until:
        time.sleep(0.005)
    if os.getppid() == _held:
        sys.exit('its parent did not end within 30 s')
    _parent = os.getppid()
    with open(_log, 'a') as out:  # that it got here, adopted: a run that ended before records nothing, and fails
        out.write(json.dumps({'call': 'adopted', 'pid': _parent, 'self': os.getpid(), 'sig': None,
                              'own_child': True}) + '\n')
    if _row.endswith('it raises once adopted'):  # a stand-in for a defect: the case ends before its check
        raise RuntimeError('a stand-in defect, once adopted')
def _note(**entry):
    with open(_log, 'a') as out:
        out.write(json.dumps(entry) + '\n')
_init = subprocess.Popen.__init__
def _popen_init(self, *args, **kwargs):
    _init(self, *args, **kwargs)
    _children.add(self.pid)
    _popens.append(self)
subprocess.Popen.__init__ = _popen_init
_kill = os.kill
def _os_kill(pid, sig):
    _note(call='kill', pid=pid, sig=int(sig), own_child=pid in _children)
    if pid in _children:
        _kill(pid, sig)
def _os_killpg(pgid, sig):
    _note(call='killpg', pid=pgid, sig=int(sig), own_child=False)
os.kill, os.killpg = _os_kill, _os_killpg
def _target(fd):
    with open(f'/proc/self/fdinfo/{fd}') as f:
        return next(int(line.split()[1]) for line in f if line.startswith('Pid:'))
_send = signal.pidfd_send_signal
def _pidfd_send_signal(fd, sig, *args, **kwargs):
    pid = _target(fd)
    _note(call='pidfd_send_signal', pid=pid, sig=int(sig), own_child=pid in _children)
    if pid in _children:
        return _send(fd, sig, *args, **kwargs)
    if _row == 'send refused':
        raise PermissionError(errno.EPERM, 'refused (a stand-in)')
signal.pidfd_send_signal = _pidfd_send_signal
if _row == 'open refused' or _row.endswith('its open refused (EPERM)'):
    def _refused_open(pid, flags=0):
        raise PermissionError(errno.EPERM, 'refused (a stand-in)')
    os.pidfd_open = _refused_open
if _row.endswith('its open answers EBADF'):  # a stand-in for a defect: neither a refusal nor a pidfd
    def _ebadf_open(pid, flags=0):
        raise OSError(errno.EBADF, os.strerror(errno.EBADF) + ' (a stand-in)')
    os.pidfd_open = _ebadf_open
if _row == 'no pidfd_open':
    del os.pidfd_open
    if hasattr(subprocess, '_CAN_USE_PIDFD_OPEN'):  # as subprocess (3.15) finds it at its import where there is none
        subprocess._CAN_USE_PIDFD_OPEN = False
_ppids = {'parent lost before the pin': [_parent], 'parent lost during the wait': [_parent, _parent]}.get(_row)
if _ppids is not None:
    os.getppid = lambda: _ppids.pop(0) if _ppids else 1
def _end_children():  # each its own unreaped child: SIGKILL, then a bounded wait (one not seen to end raises)
    for p in _popens:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=10)
atexit.register(_end_children)  # its own children, however it ends
def _end(*_):  # its own children ended, then it ends
    _end_children()
    sys.exit(0)
_sleep = time.sleep
time.sleep = lambda seconds: _end() if seconds >= 60 else _sleep(seconds)
"""


# Why KEEPER_KILLER's record of its kill (command-kill) is an unmet prerequisite, or None (killer_refused)
KILLER_REFUSAL = re.compile(r"none: (?:os\.pidfd_open of its parent|signal\.pidfd_send_signal to its parent) refused "
                            r"\((?:EPERM|ENOSYS)\)")


def killer_refused(kill: str, api: dict) -> str | None:
    """Why KEEPER_KILLER's record KILL is an unmet prerequisite, or None: its Python lacks a pidfd call (API, its own
    answer, says so too), or the open or the send of its parent was refused with EPERM or ENOSYS (PIDFD_REFUSALS), its
    Python having both calls. ESRCH and any other errno, and a reason that API does not bear out, are none (GPT's
    seventy-second review, F5: any errno but ESRCH was taken for a refusal)."""
    both = all(api.values())
    if (kill.startswith("none: this Python lacks ") and not both) or (KILLER_REFUSAL.fullmatch(kill) and both):
        return kill[len("none: "):]
    return None


B3_CONTROL = r'''
import errno, os, signal, sys
for module, name in ((signal, "pidfd_send_signal"), (os, "pidfd_open")):
    if not hasattr(module, name):
        print("CONTROL", sys.argv[1], f"unavailable: {module.__name__}.{name} is not available in this Python", flush=True)
        sys.exit(0)
try:
    os.close(os.pidfd_open(os.getpid()))
except OSError as e:
    if e.errno not in (errno.EPERM, errno.ENOSYS):  # no identified refusal: raised, no answer (GPT's seventy-second, F5)
        raise
    print("CONTROL", sys.argv[1], "unavailable: pidfd_open:", os.strerror(e.errno), flush=True)
    sys.exit(0)
print("CONTROL", sys.argv[1], "ok", flush=True)
'''
REUSE = REUSE.replace("#@SETTLE_IMPORTS@\n", SETTLE_IMPORTS.lstrip("\n"))
REUSE = REUSE.replace("#@PROC_STAT_OWNER@\n", PROC_STAT_OWNER.lstrip("\n"))
REUSE = REUSE.replace("#@STAT_PARSER@\n", STAT_PARSER.lstrip("\n"))  # the runner's parser, the same source
REUSE = REUSE.replace("#@PIDFD_RECORD@\n", PIDFD_RECORD.lstrip("\n"))
REUSE = REUSE.replace("#@RECORD_KEEPER@\n", RECORD_KEEPER)
REUSE = REUSE.replace("#@ACK_REPORT@\n", ACK_REPORT.lstrip("\n"))
REUSE = REUSE.replace("#@B3_CONTROL@\n", f"B3_CONTROL = {B3_CONTROL!r}\n")
REUSE = REUSE.replace("#@KEEPER_KILLER@\n", f"KEEPER_KILLER = {KEEPER_KILLER!r}\n")


# Run as PID 1 of a new pid namespace: whether the next pid can be chosen there (/proc/sys/kernel/ns_last_pid), as R7
# and R13 need. Prints the pid the kernel gave after 99 was written.
# B1 and B2: a pid namespace of the case's own that ends with its launcher. unshare forks the namespace's pid 1; if
# unshare is killed (case()'s timeout kills it), --kill-child makes the kernel SIGKILL that pid 1, and every process in
# the namespace ends with it (GPT's fifth review of #179; B4 shows it). R7, R13 and R15 keep the older prefix.
CASE_NS = ("unshare", "-rpf", "--mount-proc", "--kill-child=SIGKILL")

# B3's reaper (GPT's forty-ninth review, F1 to F3): a process of its own, which B3's runner starts with -I (no site
# hooks of the run's), that makes itself a subreaper and starts B3's case as its only child. So every process it can
# ever be given is the case or one of the case's descendants: what the case leaves when it ends comes back to it, and
# it ends and reaps all of it, so that nothing runs on after B3 returns (the owner's decision of 2026-12-09; the asking
# child, held by made-up answers, ran on after B3 returned). It finds its children in /proc only once /proc is shown to
# be its own PID view, and each is its own unreaped child when it signals it. It bounds the case (LIMIT seconds, then
# SIGKILL to its own direct child) and its teardown (10 s, checked before each kill), and reports on a pipe of the
# runner's what it reaped, what was still its child at that deadline, and the kills refused, after a first record sent
# before it starts the case, by which the runner tells a reaper that never started it. The runner's own subreaper
# setting is never touched. Its sweep in the runner (8abb248) took for B3's whatever was the runner's child in /proc,
# whatever started it and whatever /proc that was (F1), took a teardown not done for one done (F2), and set and cleared
# the runner's own subreaper setting (F3)
B3_REAPER = r'''
import ctypes, json, os, signal, subprocess, sys, time

#@PROC_STAT_OWNER@
#@STAT_PARSER@
#@PID_KEY@

def own_view(read=None, getpid=os.getpid):
    """Why /proc is not this process's own PID view, or None: /proc/self/status's NSpid must be this pid alone (another
    namespace's /proc numbers other processes, and its parent fields name them). status is read as bytes, as the census
    reads stat: its Name line shows this process's name (comm) as it is, and one that is not UTF-8 raised here (the
    class audit of the break test of 1a06ad7, H2)."""
    try:
        status = (read or (lambda path: open(path, "rb").read().decode("ascii", "replace")))("/proc/self/status")
    except OSError as e:
        return f"/proc/self/status cannot be read ({e!r})"
    for line in status.splitlines():
        if line.startswith("NSpid:"):
            ids = line.split()[1:]
            if not ids or not all(i.isdigit() for i in ids):  # not an answer it knows: raised, so B3 fails, not skips
                raise ValueError(f"/proc/self/status's NSpid line is not a list of pids: {line!r}")
            if ids == [str(getpid())]:
                return None
            return f"/proc is not its own PID view (NSpid {' '.join(ids)}, pid {getpid()})"
    return "/proc shows no NSpid, so whose PID view it is cannot be seen"


def children(listdir=os.listdir, read=None, me=None):
    """This process's children as /proc names them, a zombie too: (each entry whose parent field is this process, {pid:
    why} for each entry whose stat could not be read or parsed, other than one gone). A census shows only what /proc
    lists and lets this process read: it never shows that no child is left (teardown: ECHILD alone shows that). Its
    stat is read as bytes: a name (comm) is any bytes, and one that is not UTF-8, of any process in this PID view, ended
    the census and the teardown with it (the break test of 1a06ad7, H2). No listing names nothing, and says why."""
    read = read or (lambda path: open(path, "rb").read().decode("ascii", "replace"))
    me, found, unreadable = str(os.getpid() if me is None else me), [], {}
    try:
        names = listdir("/proc")
    except OSError as e:
        return [], {"/proc": repr(e)}
    for name in names:
        if not name.isdigit():
            continue
        try:
            stat = read(f"/proc/{name}/stat")
        except (FileNotFoundError, ProcessLookupError):  # it ended and was reaped meanwhile
            continue
        except (OSError, ValueError) as e:  # refused (a restricted /proc, an LSM), or not read: whose child is unseen
            unreadable[int(name)] = repr(e)
            continue
        try:  # parse_stat(): a damaged record is unreadable, never a child, nor taken for gone (GPT's seventieth
            parent = str(parse_stat(stat, int(name))[1])  # review, F5)
        except ValueError as e:
            unreadable[int(name)] = repr(e)
            continue
        if parent == me:
            found.append(int(name))
    return found, unreadable


def take_census(census):
    """CENSUS's answer, or ([], {"census": why}) when it fails: a census that fails names nothing, and never ends a
    teardown before its deadline (the break test of 1a06ad7, H2)."""
    try:
        return census()
    except Exception as e:
        return [], {"census": repr(e)}


def teardown(until, kill=os.kill, waitpid=os.waitpid, census=children, clock=time.monotonic, sleep=time.sleep):
    """Kill and reap this reaper's children until none is left, or until the clock reaches UNTIL, which is checked
    before each kill: {"reaped", "pending", "refused", "unreadable", "no_children"}. no_children is true only when
    waitpid answered ECHILD, the one proof that this reaper has no child left; at UNTIL it is false, since waitpid still
    showed a child, whatever /proc named (GPT's fiftieth review, F1: an empty census was taken for none left). pending
    is what /proc named as its children then, unreadable {pid: why} the entries it could not read, and refused
    {pid: why} the kills refused. Each is this reaper's own unreaped child when it is signalled (only this reaper reaps
    them), so its pid names no other process; an entry it cannot read is never signalled. ECHILD counts only once a
    census after it names no child of this reaper and was taken: a made-up ECHILD (a policy on wait4 with pid -1) left
    the case's leftovers running while B3 passed (the break test of 1a06ad7, H3); with it, "echild" says that the
    kernel's answer and /proc disagreed. A refused wait is no proof either: the teardown goes on with what /proc names
    to its deadline, and "wait_refused" says why (GPT's fifty-second review, F1: a refused wait raised out of the
    teardown before any census)."""
    reaped, refused, wait_refused = [], {}, None
    while True:
        echild = False
        while True:  # reap each that has ended
            try:
                pid, _ = waitpid(-1, os.WNOHANG)
            except ChildProcessError:  # ECHILD: no child at all, as the kernel answers it; /proc must agree
                echild = True
                break
            except OSError as e:  # refused (a sandbox): its children cannot be shown gone, nor reaped
                wait_refused = repr(e)
                break
            if not pid:  # a child is left, whether or not /proc names it
                break
            reaped.append(pid)
        named, unreadable = take_census(census)
        if echild and not named and not {"census", "/proc"} & set(unreadable):  # both agree: none is left
            return {"reaped": reaped, "pending": [], "refused": refused, "unreadable": unreadable, "no_children": True,
                    "wait_refused": wait_refused}
        if clock() >= until:
            return {"reaped": reaped, "pending": sorted(named), "refused": refused, "unreadable": unreadable,
                    "no_children": False, "echild": echild, "wait_refused": wait_refused}
        for pid in named:
            if clock() >= until:  # a batch stops at the deadline too
                break
            # Why PID names the process the census saw: /proc is this reaper's own PID view (own_view, before the case
            # started), so an entry whose parent field is this reaper is its own child; it stays its child until this
            # reaper waits on it, only here (a subreaper's children are reparented to it, never away), and its pid
            # cannot be reused before that wait. So this kill reaches that process, a zombie at worst, never another
            try:
                kill(pid, signal.SIGKILL)
            except OSError as e:
                refused[pid] = repr(e)
        sleep(0.01)


def hold(*numbers):
    """NUMBERS ignored from here in this process, where this is its main thread (the reaper); in a test's other thread,
    which cannot set them, nothing."""
    for number in numbers:
        try:
            signal.signal(number, signal.SIG_IGN)
        except ValueError:  # not the main thread
            pass


def ended(number, frame):
    """SIGTERM's handler in the reaper: an exception, so that the teardown runs as for Ctrl-C's KeyboardInterrupt."""
    raise SystemExit(f"ended by signal {number}")


def capped(report, keep=50, size=10, chars=300):
    """REPORT as one line of at most about 4 KiB, which fits a pipe's buffer even at its smallest (one page), so that
    writing it never waits on the runner, which reads it only once this reaper has ended: each list cut to KEEP
    entries, and each map to SIZE, with its full count; each text cut to CHARS characters (GPT's fiftieth review, F2:
    no wait after a deadline without a bound). The unreadable map is checked whole before it is cut: every key that is
    not a pid's (pid_key: a census not taken, "census" or "/proc", or anything malformed) is kept ahead of every other
    entry, and "unreadable_invalid" names them, so that no cut can make an unclean map look clean (GPT's seventy-eighth
    review, F5); then the entries this process's own pid names, and those a test's prelude names (UNREADABLE_FIRST, a
    global of this program's), so that a cut never drops the entry a test checks (its F6); then the rest."""
    out = dict(report)
    for key, cut in (("reaped", keep), ("pending", keep), ("refused", size), ("unreadable", size)):
        value = out.get(key)
        if not isinstance(value, (list, dict)):  # missing, None or of another type: sent as it is, never as a clean
            continue  # empty one (GPT's seventy-seventh review, F3)
        if len(value) > cut:
            out[f"{key}_count"] = len(value)
        if isinstance(value, list):
            out[key] = value[:cut]
            continue
        items = list(value.items())
        if key == "unreadable":
            invalid = [(k, v) for k, v in items if not pid_key(k)]
            if invalid:
                out["unreadable_invalid"] = [repr(k)[:100] for k, _ in invalid][:cut]
            first = {str(pid) for pid in (os.getpid(), *globals().get("UNREADABLE_FIRST", ()))}
            items = (invalid + [(k, v) for k, v in items if pid_key(k) and str(k) in first]
                     + [(k, v) for k, v in items if pid_key(k) and str(k) not in first])
        out[key] = {(k if isinstance(k, str) or pid_key(k) else repr(k)): str(v)[:100] for k, v in items[:cut]}
    for key in ("error", "unavailable", "wait_refused"):
        if isinstance(out.get(key), str):
            out[key] = out[key][:chars]
    out["cleanup_errors"] = [str(e)[:chars] for e in (out.get("cleanup_errors") or [])[:3]]
    return json.dumps(out).encode() + b"\n"


def main(argv, prctl=None, popen=subprocess.Popen, clock=time.monotonic, sigchld_ignored=None):
    report_fd, limit, case = int(argv[1]), float(argv[2]), argv[3:]
    report = {"unavailable": None, "error": None, "dumpable": None, "proc_owner": None, "case": None, "stalled": False,
              "reaped": [], "pending": [], "refused": {}, "unreadable": {}, "no_children": False,
              "sigchld_ignored": sigchld_ignored, "cleanup_errors": []}
    try:
        if prctl is None:
            libc = ctypes.CDLL(None, use_errno=True)

            def prctl(*args):
                return libc.prctl(*args), ctypes.get_errno()
        rc, err = prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
        if rc != 0:
            report["unavailable"] = f"B3's reaper cannot become a subreaper: {os.strerror(err)}"
            return report
        why = own_view()
        if why:
            report["unavailable"] = f"B3's reaper cannot tell its children apart: {why}"
            return report
        # Not dumpable, and seen so outside prctl, before the case starts, as B3's runner and case are: a process the
        # case's children left traced this reaper, dumpable after its exec, where the runner had refused it (the
        # verification of 69c9e8c, b9h2), and through /proc could have opened its descriptors, case()'s pipes
        rc, err = prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE 0
        if rc != 0:
            report["unavailable"] = f"B3's reaper cannot be made non-dumpable: {os.strerror(err)}"
            return report
        report["dumpable"], _ = prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE: what is in force
        report["proc_owner"], unknown = proc_stat_owner()
        if report["dumpable"] != 0 or unknown or report["proc_owner"] != 0:
            report["unavailable"] = ("B3's reaper cannot be shown non-dumpable: "
                                     + (unknown or f"PR_GET_DUMPABLE answered {report['dumpable']}, and its /proc "
                                                   f"entries are owned by uid {report['proc_owner']}"))
            return report
        # Its first record, sent before the case starts, and the case only once it is sent: the runner takes a reaper
        # that never sent it for one that never started its case, inconclusive, and not a teardown left undone (the
        # coordinator, on the reaper's design)
        first = b'{"starting": true}\n'
        if os.write(report_fd, first) != len(first):
            raise OSError("its first record was cut short")
        proc = None
        try:
            proc = popen(case)  # its only child; stdin, stdout and stderr are this reaper's, which are the runner's
            deadline = clock() + limit
            # B3's preflight has a shorter bound of its own (B3_PREFLIGHT: its seconds, and the file the case makes once
            # it is over), kept here, outside the process its policies and its filter are in force in
            seconds, _, over = os.environ.get("B3_PREFLIGHT", "").partition(" ")
            preflight = clock() + float(seconds or limit)
            while proc.poll() is None and clock() < deadline and (
                    clock() < preflight or not over or os.path.exists(over)):
                time.sleep(0.05)
            if proc.poll() is None:  # the outer bound: its own direct child, killed and reaped
                report["stalled"] = True
                report["preflight_stalled"] = bool(over) and not os.path.exists(over)
                proc.kill()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:  # still its child: the teardown reports it
                    pass
            report["case"] = proc.returncode
        finally:
            # Whatever ends the wait for the case (Ctrl-C, SIGTERM, an error), the case is ended and the teardown runs,
            # with SIGINT and SIGTERM ignored from here so that neither cuts it short (the break test of 1a06ad7, H5:
            # a SIGINT to the reaper, or to its group as Ctrl-C sends it, ended it with no teardown, and what the case
            # left ran on). The case started before this, with both at their default
            hold(signal.SIGINT, signal.SIGTERM)
            # each step on its own: a refused kill, poll or wait of the case never skips the teardown, and nothing
            # raised here replaces the error that ended the wait, which stays first (GPT's fifty-second review, F1)
            try:
                if proc is not None and proc.poll() is None:  # ended early: its own direct child, killed and reaped
                    proc.kill()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:  # still its child: the teardown reports it
                        pass
            except BaseException as e:
                report["cleanup_errors"].append(repr(e))
            try:
                report.update(teardown(clock() + 10, clock=clock))
            except BaseException as e:
                report["cleanup_errors"].append(repr(e))
        return report
    except BaseException as e:  # reported, so that the runner fails B3 on it
        report["error"] = repr(e)
        return report
    finally:
        try:  # never a wait: a report that cannot be written whole is lost, and its teardown is then unresolved
            os.set_blocking(report_fd, False)
            os.write(report_fd, capped(report))
        except OSError:  # a report the runner cannot read: it decides by the first record alone
            pass
        try:
            os.close(report_fd)
        except OSError:
            pass


if __name__ == "__main__":
    # SIGCHLD at its default before anything else, as B3's case sets its own: a launcher's SIG_IGN survives exec, and
    # with it the kernel releases each child of this reaper as it ends, so a pid it signals could name another process,
    # and Popen reads the case's lost status as 0 (the break test of 1a06ad7, H1)
    ignored = signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:  # a handler, which the case's exec resets to the default
        signal.signal(signal.SIGTERM, ended)
    main(sys.argv, sigchld_ignored=ignored)
'''

B3_REAPER = B3_REAPER.replace("#@PROC_STAT_OWNER@\n", PROC_STAT_OWNER.lstrip("\n"))  # the same check as the runner's
B3_REAPER = B3_REAPER.replace("#@STAT_PARSER@\n", STAT_PARSER.lstrip("\n"))  # and the same stat parser
B3_REAPER = B3_REAPER.replace("#@PID_KEY@\n", PID_KEY)  # and the same test of a pid

# The keeper-killer test's stand-in adopter (GPT's seventy-third review, F6: its own teardown took one census of its
# children, killed them, then waited with no bound for every child, a descendant adopted after that census included, so
# that one held alive held it past the test's outer wait). It is B3's reaper's own code (own_view, children, teardown,
# hold, capped, ended) with another main: a subreaper that starts its command (argv[3:]) and reaps every child it is
# given, each as it ends, signalling none, until none is left or LIMIT seconds (argv[2]) have passed (B3's teardown, its
# kill a no-op); then B3's teardown proper ends and reaps whatever is left, by repeated census, each kill's answer kept,
# bounded at 10 s. Every child's end is kept ("statuses": {pid: its exit code, or minus the signal that ended it}), and
# its report goes to the runner's pipe (argv[1]) as B3's reaper's does, a first record before it starts its command,
# so that B3's runner (b3_reap) reads and bounds it as it does B3's reaper
B3_ADOPTER = B3_REAPER.replace('\nif __name__ == "__main__":\n', '\nif False:  # B3_ADOPTER runs adopt() instead\n') + r'''

def adopt(argv):
    report_fd, limit, command = int(argv[1]), float(argv[2]), argv[3:]
    report = {"unavailable": None, "error": None, "case": None, "stalled": False, "reaped": [], "pending": [],
              "refused": {}, "unreadable": {}, "no_children": False, "cleanup_errors": [], "statuses": {},
              "self": os.getpid(), "child": None}

    def waitpid(pid, flags):  # B3's teardown reaps through this: each child's end kept
        got = os.waitpid(pid, flags)
        if got[0]:
            report["statuses"][str(got[0])] = os.waitstatus_to_exitcode(got[1])
        return got
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            report["unavailable"] = f"the stand-in adopter cannot become a subreaper: {os.strerror(ctypes.get_errno())}"
            return
        why = own_view()
        if why:
            report["unavailable"] = f"the stand-in adopter cannot tell its children apart: {why}"
            return
        first = b'{"starting": true}\n'
        if os.write(report_fd, first) != len(first):
            raise OSError("its first record was cut short")
        waited = {}
        try:
            child = subprocess.Popen(command)  # kept: a Popen dropped would poll, and could reap, its child itself
            report["child"] = child.pid  # its own child, reaped below as every other is, its end kept
            waited = teardown(time.monotonic() + limit, kill=lambda pid, number: None, waitpid=waitpid)
            report["stalled"] = not waited["no_children"]
        finally:  # whatever ended that wait, what is left is ended and reaped, SIGINT and SIGTERM ignored meanwhile
            hold(signal.SIGINT, signal.SIGTERM)
            try:
                report.update(teardown(time.monotonic() + 10, waitpid=waitpid))
            except BaseException as e:
                report["cleanup_errors"].append(repr(e))
            report["reaped"] = waited.get("reaped", []) + report["reaped"]
            # what its waiting was refused kept too: a refused wait, or a /proc entry not read, while it waited
            # (GPT's seventy-fifth review, F3, its class: only what it reaped was kept)
            if waited.get("wait_refused"):
                report["wait_refused"] = f"while it waited: {waited['wait_refused']}" + (
                    f"; in its teardown: {report['wait_refused']}" if report.get("wait_refused") else "")
            report["unreadable"] = {**waited.get("unreadable", {}), **report.get("unreadable", {})}
            report["case"] = report["statuses"].get(str(report["child"]))
    except BaseException as e:  # reported, so that the runner fails on it
        report["error"] = repr(e)
    finally:
        try:  # never a wait: a report that cannot be written whole is lost, and its teardown is then unresolved
            os.set_blocking(report_fd, False)
            os.write(report_fd, capped(report))
        except OSError:
            pass
        try:
            os.close(report_fd)
        except OSError:
            pass


if __name__ == "__main__":
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # its children's ends kept: none released by the kernel
    if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:
        signal.signal(signal.SIGTERM, ended)
    adopt(sys.argv)
'''

# Each field of a B3 reaper's report (B3_REAPER's, or the stand-in adopter's, B3_ADOPTER's) that says how its cleanup
# went, with its clean value: its teardown's (B3_REAPER.teardown: no_children, pending, refused, unreadable,
# wait_refused, and echild, reported only where no_children is false), its own cleanup of its case (cleanup_errors), and
# that it ran and reported (started, unstarted, unavailable). What it reaped (reaped, statuses), its error, its case's
# end (case) and stalled are each test's own to check (GroupIdReuse.b3_unclean; GPT's seventy-fifth review, F3: a
# teardown test that named the fields it checked omitted wait_refused). unreadable is not here: an individual /proc
# entry the census could not read is a diagnostic, kept in the report, once no_children holds (a genuine ECHILD and a
# census after it naming none, teardown's own contract, which b3_unresolved accepts too); a census not taken at all
# (unreadable "census" or "/proc") is never clean (b3_unclean) (GPT's seventy-sixth review, F3), nor is a report
# whose unreadable is missing, None, not a map, or names anything but a pid (its seventy-seventh, F3), whatever the
# reaper's cut kept (unreadable_invalid: its seventy-eighth, F5). Each value is compared by type too: 1 is not True
B3_CLEAN = (("started", True), ("unstarted", None), ("unavailable", None), ("cleanup_errors", []), ("no_children", True),
            ("pending", []), ("refused", {}), ("wait_refused", None), ("echild", None), ("unreadable_invalid", None))

# The probes a test runs before its cases, each in a process of its own, under the case's prefix. Each answers by one
# protocol (GroupIdReuse.probe_answer): its whole stdout is one line, "NAME ok" or "NAME unavailable: <why>", the latter only
# for an identified refusal; any other line, or none, is no answer it gives (GPT's fifty-fifth review)
# A pid namespace of the test's own: a process started in it answers
PIDNS_PROBE = 'print("PIDNS ok")'

# Whether a process can become a child subreaper, as production's keeper must for the Linux cleanup it verifies: asked
# through production's own _become_subreaper. Unavailable only with production's reason: /proc another view's (no call
# is made), or the call refused with its errno
SUBREAPER_PROBE = r'''
import ctypes, os, sys
sys.path.insert(0, sys.argv[1])
import host_execution as he
ctypes.set_errno(0)
if he._become_subreaper():
    print("SUBREAPER ok")
elif not he._proc_is_ours():
    print(f"SUBREAPER unavailable: {he._why_no_subreaper()}")
elif ctypes.get_errno():
    print(f"SUBREAPER unavailable: {he._why_no_subreaper()} ({os.strerror(ctypes.get_errno())})")
else:
    print(f"SUBREAPER said no, with no errno: {he._why_no_subreaper()}")
'''

# Whether the next pid can be chosen in the namespace: written to ns_last_pid, then shown given. Unavailable only where
# the write is refused, with its errno; a pid other than the one chosen is no answer the probe knows
CHOOSE_PID = r'''
import os, subprocess
try:
    with open("/proc/sys/kernel/ns_last_pid", "w") as f:
        f.write("99")
except OSError as e:
    print(f"CHOOSE_PID unavailable: /proc/sys/kernel/ns_last_pid could not be written: {os.strerror(e.errno)}")
else:
    p = subprocess.Popen(["true"])
    p.wait()
    print("CHOOSE_PID ok" if p.pid == 100 else f"CHOOSE_PID gave pid {p.pid}, not 100")
'''



def c_locale_env() -> dict:
    """This run's environment with every message in the C locale: LC_ALL=C, and LANGUAGE removed, which gettext would
    honour over a locale other than C. The probes run under it, so that what unshare prints when it refuses is in the
    same locale as the errno texts it is matched with (GPT's fifty-sixth review: under an inherited locale whose
    messages are translated, unshare's refusal was not recognized, and an ordinary sandbox denial failed the test)."""
    env = {name: value for name, value in os.environ.items() if name != "LANGUAGE"}
    env["LC_ALL"] = "C"
    return env


@functools.lru_cache(maxsize=1)
def c_errno_texts() -> frozenset:
    """Every errno's text in the C locale, as a process under c_locale_env() prints it: asked of this Python in a child
    of its own (-I -S: no startup hook can add to its output), so this runner's own locale does not decide it."""
    ran = run_bounded([sys.executable, "-I", "-S", "-c", ("import errno, json, os\n"
                                                         "print(json.dumps([os.strerror(n) for n in sorted(errno.errorcode)]))")],
                         capture_output=True, text=True, timeout=60, check=True, env=c_locale_env())
    texts = json.loads(ran.stdout)
    if len(texts) != len(errno.errorcode):
        raise ValueError(f"the C locale's errno texts are not one for each errno: {ran.stdout[-300:]!r}")
    return frozenset(texts)


# What production's kills through a pidfd must have answered, from the record of the calls each made (PIDFD_RECORD;
# GPT's sixty-seventh review: the answers were asked before production ran, of a stand-in that a policy could tell from
# production's target, and with calls production does not make). The record holds what production's own calls on its
# own target were answered in the process that made them; what production must then report is written here, never
# taken from its tables. The calls themselves are checked too: the kill was made, through the pidfd production was
# given, with the signal and flags its branch sends, in that order, and nothing else was sent
GROUP_FLAG = 1 << 2  # PIDFD_SIGNAL_PROCESS_GROUP (include/uapi/linux/pidfd.h), never production's constant (Constants)


def require(condition: bool, message: str) -> None:
    """A failure of the test that asked (AssertionError, unittest's failureException), under python -O too."""
    if not condition:
        raise AssertionError(message)


# The answers by which a pidfd call is refused here, as a sandbox, or a kernel or Python without the call, refuses it:
# EPERM, and ENOSYS (no such call; a Python without the call is told by its attribute). Only these make a pidfd test's
# prerequisite unmet; ESRCH (its process is gone) and any other errno fail the test that met them (GPT's seventy-second
# review, F5: any errno of a refused open was taken for that prerequisite)
PIDFD_REFUSALS = (errno.EPERM, errno.ENOSYS)


def answered(result) -> str:
    """A recorded call's result (PIDFD_RECORD) in words: "ok", or its errno's text."""
    return os.strerror(result) if isinstance(result, int) else str(result)


# The start of production's reason where its kill of the command through the keeper's pidfd is refused, in words
# written here (never production's table, GROUP_SIGNAL_TEXT): EPERM ("denied"), or any other failure ("error")
REFUSED_KILL_WORDS = {"denied": "the kernel refused SIGKILL through the command's pidfd (EPERM)",
                      "error": "SIGKILL through the command's pidfd failed"}

# What production says it did to the keeper's own group (keeper_kill_expected's answers), in words written here; None:
# by its group id, while it holds the keeper unreaped
KEEPER_KILL_WORDS = {"pidfd-group": "SIGKILL was sent to its own process group through its pidfd",
                     None: "SIGKILL was sent to its own process group",
                     "empty": "its own process group had no member left",
                     "denied": ("the kernel refused SIGKILL to its own process group (EPERM), so a member may still run "
                                "(macOS also answers so for a group with only zombies left)"),
                     "keeper": "SIGKILL was sent to the keeper alone, as its process group could not be signalled safely",
                     "nothing": "nothing was sent to its own process group, which could not be signalled safely"}


def command_kill_expected(kill: dict, old: bool = False, pid: int | None = None) -> tuple[str, str | None]:
    """What production's kill of the command through the pidfd it is given (_signal_command_group: SIGKILL with the
    group flag, then, only after EINVAL, without it) must have returned, from the record of that kill (KILL: "fd", the
    pidfd it was given or None, and "calls", every pidfd call made during it): "unavailable" where it was given none,
    and then made no call; else what the answers it got make of it: the flag's call made, "sent"; ESRCH, "empty"; EPERM,
    "denied"; anything else but EINVAL, "error"; after EINVAL the call without the flag decides: made, "command"; ESRCH,
    "exited"; EPERM, "denied"; else "error". With an identified refusal (PIDFD_REFUSALS: EPERM, ENOSYS) comes why, the
    refused call in words, which its test skips on once it has checked production's report of the refusal
    (REFUSED_KILL_WORDS); with "error" for any other errno, why is None, and its test fails (refused_kill). Each call is checked:
    SIGKILL through that pidfd, naming PID where one is given (the record's target, read before the call); the first
    with the group flag, answered by the older kernel's stand-in where OLD (EINVAL, "simulated") and never otherwise;
    a second only after EINVAL, without the flag, made for real; nothing more. Any other record fails the test."""
    fd, calls = kill["fd"], kill["calls"]
    if fd is None:
        require(calls == [], f"production was given no pidfd of the command, yet made pidfd calls: {kill}")
        return "unavailable", None
    require(bool(calls), f"production made no call through the command's pidfd it was given: {kill}")
    require(all(c["call"] == "pidfd_send_signal" and c["fd"] == fd and c["signal"] == signal.SIGKILL
                and (pid is None or c.get("simulated") or c["target"] == pid) for c in calls),
            f"production made a call other than SIGKILL through the command's pidfd (pid {pid}): {kill}")
    first = calls[0]
    require(first["flags"] == GROUP_FLAG, f"production's first SIGKILL to the command was not sent with the group flag: {kill}")
    require(bool(first.get("simulated")) == old and (not old or first["result"] == errno.EINVAL),
            f"the group flag's call was {'not ' if old else ''}answered by the older kernel's stand-in: {kill}")
    if first["result"] != errno.EINVAL:
        require(len(calls) == 1, f"production signalled the command again after the group flag's call: {kill}")
        word = {"ok": "sent", errno.ESRCH: "empty", errno.EPERM: "denied"}.get(first["result"], "error")
        return word, (f"pidfd_send_signal(SIGKILL) with the group flag was refused here: {answered(first['result'])}"
                      if first["result"] in PIDFD_REFUSALS else None)
    require(len(calls) == 2 and calls[1]["flags"] == 0 and not calls[1].get("simulated"),
            f"after EINVAL, production did not send SIGKILL once without the group flag: {kill}")
    word = {"ok": "command", errno.ESRCH: "exited", errno.EPERM: "denied"}.get(calls[1]["result"], "error")
    return word, (f"pidfd_send_signal(SIGKILL) was refused here: {answered(calls[1]['result'])}"
                  if calls[1]["result"] in PIDFD_REFUSALS else None)


def keeper_opened(record: list, child: int, keeper: int, python: str, command: list) -> tuple[str | int, str | int]:
    """What production's keeper itself opened, from its own record (GPT's sixty-eighth review, F1: it was inferred from
    a later open of the command in another process): (its own pidfd, the command's), each "ok", the errno of a refused
    pidfd_open, or "missing" where the keeper's Python has no pidfd_open. The record (the recording hook)
    starts, once, with the keeper's pid (KEEPER), its command line from /proc, which must be production's own
    (`PYTHON -E -s <the real host_keeper.py> REPORT CONTROL LC_CTYPE -- COMMAND`: GPT's sixty-ninth review, F1, the
    keeper was started as a wrapper of the test's), the sitecustomize its Python ran, which must be the one this
    runner's Python runs when started as the keeper is, -E -s (startup_sitecustomize: so what this runner's Python is
    given reaches it; never one from the user site or PYTHONPATH, which -E -s does not read), and whether its Python
    has pidfd_open; where it has it, the keeper opened exactly two pidfds and made no other pidfd call (it is killed
    before any cleanup of its own): itself first, as _hello does, then the command (CHILD), as it reports the command's
    pid; where it has not, none. An open that failed must have been refused (PIDFD_REFUSALS). Any other record fails
    the test."""
    require(bool(record) and set(record[0]) == {"api", "argv", "pid", "sitecustomize"}
            and all("call" in e for e in record[1:]),
            f"the keeper's record does not start with its launch and whether its Python has pidfd_open, once: {record}")
    expected = startup_sitecustomize(python, "keeper")
    require(record[0]["sitecustomize"] == expected,
            f"the keeper's Python did not run, at its start, the sitecustomize this runner's Python runs when started "
            f"as the keeper is, -E -s ({expected}): {record[0]}")
    head, argv = record[0], as_here(record[0]["argv"])
    try:
        lc_ctype = json.loads(argv[6]) if len(argv) > 6 else False
    except ValueError:
        lc_ctype = False
    require(head["pid"] == keeper and len(argv) == 8 + len(command) and argv[:3] == [python, "-E", "-s"]
            and argv[3] == PRODUCTION_KEEPER and os.path.realpath(argv[3]) == REAL_KEEPER
            and argv[4].isdigit() and argv[5].isdigit()
            and (lc_ctype is None or isinstance(lc_ctype, str)) and argv[7:] == ["--", *command],
            f"the keeper ({keeper}) was not started as production starts it, `{python} -E -s {PRODUCTION_KEEPER} REPORT "
            f"CONTROL LC_CTYPE -- {command}`: {head}")
    if not record[0]["api"]["pidfd_open"]:
        require(record[1:] == [], f"the keeper's Python has no pidfd_open, yet it made pidfd calls: {record}")
        return "missing", "missing"
    require([(e["call"], e.get("pid"), e.get("self")) for e in record[1:]]
            == [("pidfd_open", keeper, True), ("pidfd_open", child, False)],
            f"the keeper did not open its own pidfd and then the command's (keeper {keeper}, command {child}), and "
            f"nothing else: {record}")
    require(all(e["result"] == "ok" or e["result"] in PIDFD_REFUSALS for e in record[1:]),
            f"the keeper's pidfd_open failed with no identified refusal (EPERM, ENOSYS: GPT's seventy-second review, "
            f"F5): {record}")
    return record[1]["result"], record[2]["result"]


def keeper_kill_expected(kill: dict, old: bool = False, held: bool = False) -> str | None:
    """What production's kill of the keeper's own group through the keeper's pidfd (_kill_keeper_group) must have
    returned, from the record of that kill (KILL as for command_kill_expected, its pidfd the keeper's), as its docstring
    states: no pidfd, "nothing" (None where the keeper is HELD: by its group id); SIGKILL with the group flag made,
    "pidfd-group"; ESRCH, "empty"; EPERM, "denied"; anything else (EINVAL before Linux 6.9): by the group id where
    production still holds the keeper (None: that answer is the id's, which this record does not cover), else SIGKILL
    without the flag: made, "keeper"; EPERM, "denied"; anything else, "nothing". HELD: the keeper is the caller's
    unreaped child; production asks signal 0 through its pidfd whether it still holds it (_unreaped()), and an answer
    other than "ok" or EPERM means that it cannot show it, so it does not go by the id. The calls are checked as
    command_kill_expected checks the command's: through the keeper's pidfd only, SIGKILL with the flag first (the older
    kernel's stand-in's answer where OLD), a second without it only where the keeper is not held after a refusal of
    the flag that is neither ESRCH nor EPERM, and signal 0 (production's _unreaped()) the one other call."""
    fd, calls = kill["fd"], kill["calls"]
    require(all(c["call"] == "pidfd_send_signal" and c["fd"] == fd
                and (c["signal"], c["flags"]) in ((signal.SIGKILL, GROUP_FLAG), (signal.SIGKILL, 0), (0, 0))
                for c in calls), f"production made a call other than SIGKILL or signal 0 through the keeper's pidfd: {kill}")
    if fd is None:
        require(calls == [], f"production was given no pidfd of the keeper, yet made pidfd calls: {kill}")
        return None if held else "nothing"
    kills = [c for c in calls if c["signal"] == signal.SIGKILL]
    require(bool(kills) and kills[0]["flags"] == GROUP_FLAG,
            f"production did not first send SIGKILL with the group flag through the keeper's pidfd: {kill}")
    require(bool(kills[0].get("simulated")) == old and (not old or kills[0]["result"] == errno.EINVAL),
            f"the group flag's call was {'not ' if old else ''}answered by the older kernel's stand-in: {kill}")
    first = kills[0]["result"]
    if first in ("ok", errno.ESRCH, errno.EPERM):
        require(len(kills) == 1, f"production signalled the keeper again after the group flag's call: {kill}")
        return {"ok": "pidfd-group", errno.ESRCH: "empty", errno.EPERM: "denied"}[first]
    held = held and all(c["result"] in ("ok", errno.EPERM) for c in calls if c["signal"] == 0)
    if held:
        require(len(kills) == 1, f"production signalled the keeper through its pidfd while it held it: {kill}")
        return None
    require(len(kills) == 2 and kills[1]["flags"] == 0 and not kills[1].get("simulated"),
            f"production did not send SIGKILL once without the group flag to the keeper it does not hold: {kill}")
    return {"ok": "keeper", errno.EPERM: "denied"}.get(kills[1]["result"], "nothing")


# The prelude the refused-signal test runs in each case's own process, before the case program (case()'s PRELUDE):
# whether this Python has pidfd_open there ({'api': ...}), then every pidfd_open the case makes, recorded with its
# result and whether it was of itself, and pidfd_send_signal replaced by a stand-in that records each call (its signal,
# its flags, the errno) and refuses it with ERR. No call is made to probe what the case's own calls meet (GPT's
# sixty-seventh review: such probes were of other processes than production's targets); the test reads what each
# call of the case's met from this record. Each record is a JSON line in LOG, a file of the runner's that the case can
# write, in its namespace too.
# R9's rows without the supervisor's pidfd_open: run in the supervisor's own case process before the case program (a
# prelude, as STAND_IN is); the keeper, started by production as a process of its own, keeps the call (F4 of GPT's
# sixty-ninth review)
R9_NO_OPEN = "import os\nif hasattr(os, 'pidfd_open'):\n    del os.pidfd_open\n"
STAND_IN = """import errno, json, os, signal, sys
def by_subprocess(frame):  # as made_by_subprocess: an open the subprocess module makes itself is not the case's
    while frame is not None and frame.f_globals.get('__name__') == '__main__':
        frame = frame.f_back
    return frame is not None and frame.f_globals.get('__name__') == 'subprocess'
def note(entry):
    with open({log!r}, 'a') as record:
        record.write(json.dumps(entry) + '\\n')
note({{'api': hasattr(os, 'pidfd_open')}})
if hasattr(os, 'pidfd_open'):
    def recorded_open(pid, *args, _open=os.pidfd_open, **kwargs):
        if by_subprocess(sys._getframe(1)):
            return _open(pid, *args, **kwargs)
        try:
            fd = _open(pid, *args, **kwargs)
        except OSError as e:
            note({{'call': 'pidfd_open', 'self': pid == os.getpid(), 'result': e.errno}})
            raise
        note({{'call': 'pidfd_open', 'self': pid == os.getpid(), 'result': 'ok'}})
        return fd
    os.pidfd_open = recorded_open
def refused(fd, sig, info=None, flags=0):
    note({{'call': 'pidfd_send_signal', 'signal': int(sig), 'flags': flags, 'errno': errno.{err}}})
    raise OSError(errno.{err}, 'pidfd_send_signal refused (a stand-in for a sandbox)')
signal.pidfd_send_signal = refused
"""


class DrivenRows(unittest.TestResult):
    """Every outcome a test this file drives (DRIVEN, run with test.run(this)) reports, in the order it reports them, as
    rows: (its subtest's parameters, or "whole" for the test itself; "pass", "skip", "fail" or "error"; the skip's
    reason, the failure's message, the error's repr, or None). Successful subtests and the whole test's own success are
    rows too, so a test's complete outcome is compared, not only its failures and skips (GPT's sixty-third review, F2:
    counts by kind missed an extra passing subtest, and a subtest run with the wrong parameters)."""

    def __init__(self, driven: unittest.TestCase):
        super().__init__()
        self.driven, self.rows = driven, []

    def where(self, test) -> object:
        return "whole" if test is self.driven else dict(test.params)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.rows.append((self.where(test), "pass", None))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.rows.append((self.where(test), "skip", reason))

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.rows.append((self.where(test), "fail", str(err[1])))

    def addError(self, test, err):
        super().addError(test, err)
        self.rows.append((self.where(test), "error", repr(err[1])))

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is None:
            self.rows.append((self.where(subtest), "pass", None))
        elif issubclass(err[0], test.failureException):
            self.rows.append((self.where(subtest), "fail", str(err[1])))
        else:
            self.rows.append((self.where(subtest), "error", repr(err[1])))


class Lifeline:
    """B4's namespace's ownership, made before the namespace is launched and released only once every process of it is
    shown ended (GPT's seventieth review, F3 and F4: B4b's namespace, made to outlive its launcher, was owned only
    through the pids B4's refused open recorded, so a failure before that open left it running, as did a refused
    cleanup signal, and that cleanup fell back to a SIGKILL by pid number). Three pipes this runner makes:
    - LIFE: the namespace's pid 1 blocks reading it, and ends at its end of file, when this runner's write end is closed
      (end(), or the kernel's own close if this runner ends first); the namespace ends with its pid 1, the kernel killing
      every other process of it;
    - INIT, whose write end only the namespace's pid 1 holds (and its launcher, until the launcher is reaped), and ALL,
      whose write end pid 1 and its descendant hold: an end of file on a read end shows that every process that held
      its write end has ended.
    Nothing here names a process by its pid, or signals one: no pidfd, no pid number."""

    def __init__(self) -> None:
        # each pipe's ends closed again should a later one not be made (EMFILE: GPT's seventy-first review, F5, the
        # first ones were left open, with no Lifeline to end them), by close_all, each failure raised (its
        # seventy-seventh, F2); kept only once all three are made
        made: list[int] = []
        try:
            pipes = []
            for _ in range(3):
                pipe = os.pipe()
                made.extend(pipe)
                pipes.append(pipe)
        except BaseException as refused:
            unclosed = close_all(made)
            if unclosed:
                raise AssertionError(f"Lifeline(): {refused!r}, and its descriptors' closes failed: {unclosed}") \
                    from refused
            raise
        (self.life_r, self.life_w), (self.init_r, self.init_w), (self.all_r, self.all_w) = pipes
        self.given = (self.life_r, self.init_w, self.all_w)  # the namespace's: passed to its launcher (pass_fds)
        self.kept = True  # whether this runner still holds its copies of them
        self.unclosed: list[str] = []  # each close's failure (close_all), which end() reports
        self.outcome: list[str] | None = None  # end()'s, once it has run

    def launched(self) -> None:
        """This runner's copies of the namespace's ends closed (after its launch, or before an end that had none), by
        close_all, each failure kept for end() to report."""
        if self.kept:
            self.kept = False
            self.unclosed += close_all(list(self.given))

    @staticmethod
    def held(fd: int) -> bool:
        """Whether a process still holds the write end of the pipe FD reads: no end of file yet (nothing is written)."""
        import select
        ready = select.poll()
        ready.register(fd, select.POLLIN)
        return not ready.poll(0)

    def runs(self) -> bool:
        """Whether the namespace's pid 1 still runs (INIT's write end still held), once its launcher is reaped."""
        return self.held(self.init_r)

    def end(self, seconds: float = 10.0) -> list[str]:
        """LIFE's write end closed; then, within SECONDS, an end of file on INIT and ALL: those still held then (a
        process of the namespace that outlived its lifeline), or []. Then this runner's ends are closed; each close
        by close_all, and each close's failure is named in the answer too (GPT's seventy-seventh review, F2). A second
        call answers as the first did."""
        if self.outcome is not None:
            return self.outcome
        self.launched()
        if self.life_w is not None:
            self.unclosed += close_all([self.life_w])
            self.life_w = None
        left = {"the namespace's pid 1": self.init_r, "the namespace's pid 1 or its descendant": self.all_r}
        deadline = time.monotonic() + seconds
        while True:
            left = {what: fd for what, fd in left.items() if self.held(fd)}
            if not left or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        self.unclosed += close_all([self.init_r, self.all_r])
        self.outcome = [*sorted(left), *(f"a lifeline's descriptor: {problem}" for problem in self.unclosed)]
        return self.outcome


class Constants(unittest.TestCase):
    """Checks that need no process: they run on every platform, and whatever this runner's /proc shows (GPT's sixty-
    fifth review: a skip meant for the tests that read pids in /proc also skipped this one)."""

    def test_a_close_refused_before_it_ran_leaves_its_descriptor_owned_and_named(self):
        """GPT's seventy-seventh review, F2: a close refused before close(2) ran (EPERM from a seccomp filter, or a
        stand-in that raises before it calls os.close) was taken for a close: the descriptor, still open, was taken out
        of its owner's record first, or its error ignored. close_owned keeps it, names it, and a later call closes it;
        an error close(2) gives once it has released the descriptor (EINTR) takes it out, named, never retried; EBADF
        takes it out, named; a file object refused (which forgets its descriptor, as FileIO does) leaves its
        descriptor's number in the record; one closed already is taken out; close_all tries a refusal once more, and
        keeps one still open for the run's teardown (UNCLOSED); close_pipes returns what close_all names."""
        import io
        import types

        def is_open(fd: int) -> bool:
            try:
                os.fstat(fd)
            except OSError as e:
                self.assertEqual(e.errno, errno.EBADF, fd)
                return False
            return True
        calls: list[int] = []

        def refused_once(fd: int) -> None:  # its first call refused before any close(2), as a seccomp filter refuses it
            calls.append(fd)
            if len(calls) == 1:
                raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
            os.close(fd)

        def interrupted(fd: int) -> None:  # close(2) ran, and released the descriptor, then answered EINTR (Linux)
            calls.append(fd)
            os.close(fd)
            raise InterruptedError(errno.EINTR, "Interrupted system call (a stand-in)")

        def not_open(fd: int) -> None:  # EBADF, here for a descriptor the test still holds, which it closes itself
            raise OSError(errno.EBADF, "Bad file descriptor (a stand-in)")

        def refused(fd: int) -> None:
            raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")

        class Refusing:  # a file object whose close is refused before close(2) runs, and that forgets its descriptor
            # all the same, as FileIO does
            def __init__(self, fd: int) -> None:
                self.fd, self.closed = fd, False

            def fileno(self) -> int:
                return self.fd

            def close(self) -> None:
                self.closed = True
                raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
        before = list(UNCLOSED)
        # each pipe's ends in a record from the moment they exist, and what is left of them closed in each segment's
        # finally, whatever fails in it (GPT's seventy-eighth review, F4: a failed assertion left raw descriptors open)
        owned: list = []
        try:  # a close refused once before close(2): kept, named, open; closed by the next call
            owned.extend(os.pipe())
            r, w = owned
            problems = close_owned(owned, refused_once)
            self.assertEqual((owned, len(problems), is_open(r), is_open(w)), ([r], 1, True, False), problems)
            self.assertIn(f"descriptor {r}'s close was refused (PermissionError(1, ", problems[0])
            self.assertEqual((close_owned(owned, refused_once), owned, is_open(r), calls), ([], [], False, [r, w, r]))
        finally:
            self.assertEqual(close_all(owned), [])
        owned, rest = [], []
        try:  # a close that ran and then answered EINTR: taken out, named, never retried; EBADF: taken out, named
            owned.extend(os.pipe())
            rest.append(owned.pop())
            r, w = owned[0], rest[0]
            calls.clear()
            problems = close_owned(owned, interrupted)
            self.assertEqual((owned, calls, is_open(r)), ([], [r], False), "a close that answered EINTR was retried")
            self.assertEqual(len(problems), 1, problems)
            self.assertIn(f"descriptor {r} was closed, with an error (InterruptedError({errno.EINTR}, ", problems[0])
            record = [w]  # a record of its own: EBADF from a stand-in, while REST still holds it open
            problems = close_owned(record, not_open)
            self.assertEqual((record, len(problems), is_open(w)), ([], 1, True), problems)
            self.assertIn(f"descriptor {w} was not open (OSError({errno.EBADF}, ", problems[0])
        finally:
            self.assertEqual(close_all(owned) + close_all(rest), [])
        ends: list[int] = []
        try:  # a file object whose close is refused: its number kept, open; close_all refused twice: kept in UNCLOSED
            ends.extend(os.pipe())
            r = ends[0]
            owned = [Refusing(r)]
            problems = close_owned(owned)
            self.assertEqual((owned, len(problems), is_open(r)), ([r], 1, True), problems)
            self.assertIn(f"descriptor {r}'s close was refused (PermissionError(1, ", problems[0])
            problems = close_all(owned, refused)  # refused twice: kept for the run's teardown
            self.assertEqual((owned, UNCLOSED, len(problems), is_open(r)), ([], [*before, r], 2, True), problems)
        finally:
            for fd in ends:
                if fd in UNCLOSED:
                    UNCLOSED.remove(fd)
            self.assertEqual(close_all(ends), [])
        ends = []
        try:  # a file object closed already: taken out
            ends.extend(os.pipe())
            f = io.FileIO(ends[1], "wb")
            ends.pop()  # F's now
            self.assertEqual(close_owned([f]), [])
            owned = [f]
            self.assertEqual((close_owned(owned), owned), ([], []))
        finally:
            self.assertEqual(close_all(ends), [])
        ends = []
        try:  # close_pipes with stdout's close refused once: named, closed by close_all's retry, nothing in UNCLOSED
            ends.extend(os.pipe())
            r = ends[0]
            proc = types.SimpleNamespace(stdout=Refusing(r), stderr=None)
            problems = close_pipes(proc)
            if not is_open(r):
                ends.remove(r)
            self.assertEqual((len(problems), r in ends, UNCLOSED), (1, False, before), problems)
            self.assertIn(f"descriptor {r}'s close was refused (PermissionError(1, ", problems[0])
        finally:
            self.assertEqual(close_all(ends), [])

    def test_the_group_flag_is_the_kernels_value(self):
        """Production's PIDFD_SIGNAL_PROCESS_GROUP is the kernel's (include/uapi/linux/pidfd.h: 1 << 2). The tests that
        expect a branch by what the kernel did with that flag check the literal (command_kill_expected()); the
        containment tests' pidfd_kill_reach sends production's constant, which a wrong value, refused with EINVAL,
        would make read as an older kernel (the class audit of GPT's sixty-third review)."""
        import host_execution as he
        self.assertEqual(he.PIDFD_SIGNAL_PROCESS_GROUP, 1 << 2)


@unittest.skipIf(WINDOWS, "process groups are POSIX")
class GroupIdReuse(unittest.TestCase):
    b3_signalling_case = B3_SIGNALLING_CASE  # B3's teardown test's stand-in case; another in this file's test of it
    b3_reaper_source = B3_REAPER  # and the reaper it runs that case under; another in this file's test of it

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="wd reuse-"))  # a space, as a TMPDIR can hold: R2 and R8 hung on it
        (self.dir / "tree.py").write_text(TREE, encoding="utf-8")
        (self.dir / "reuse.py").write_text(REUSE, encoding="utf-8")
        self.pids: list[int] = []

    def tearDown(self):
        for pid in self.pids:
            kill_quietly(pid)
        shutil.rmtree(self.dir, ignore_errors=True)

    def no_pid_namespace(self, why: str) -> None:
        """R7, R13 and R15 skip where a pid namespace cannot be made or used, unless HOLDSHORT_REQUIRE_PIDNS=1 says that
        it can here (CI's Linux watchdog job, which allows unprivileged user namespaces): then that is a failure. A
        missing unshare goes through here too (GPT's fifth review of #175: a decorator skipped it before)."""
        if os.environ.get("HOLDSHORT_REQUIRE_PIDNS") == "1":
            self.fail(f"HOLDSHORT_REQUIRE_PIDNS=1, but {why}")
        self.skipTest(why)

    @staticmethod
    def driven_outcome(result: DrivenRows) -> str:
        """How a test this file drives, one without subtests, ended: its one row's kind ("pass", "skip", "fail" or
        "error"); anything else, a subtest's row or more than one row, is "mixed", with every row (GPT's sixty-second
        review, F3: one failure and one skip passed for two failures; its sixty-third, F2: a passing subtest is a row
        too, and was not counted)."""
        if len(result.rows) == 1 and result.rows[0][0] == "whole":
            return result.rows[0][1]
        return f"mixed: {result.rows}"

    def pidfds_unusable(self, why: str) -> None:
        """R6, R9 and R12 read production's kill of the command through a pidfd: where this Python lacks pidfds, the
        case, or the keeper (its own record, keeper_opened()), could not open the pidfd production is given, or
        production's own kill was refused (an identified refusal, with its call and errno: the case's report, the
        keeper's record, or the record of production's calls read by command_kill_expected(), after production's
        report of the refusal is checked), the test skips, or fails with
        HOLDSHORT_REQUIRE_SECCOMP=1 (CI's Linux watchdog job), as B1 does (GPT's sixty-first, sixty-fifth and
        sixty-seventh reviews). C8, in the Crash class, does the same inline."""
        if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
            self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
        self.skipTest(why)

    def refused_kill(self, why: str | None, r: dict) -> None:
        """Production's kill of the command was refused (command_kill_expected's "denied" or "error", whose report the
        caller has checked): an identified refusal (WHY: EPERM or ENOSYS, PIDFD_REFUSALS) is an unmet prerequisite
        (pidfds_unusable); any other errno (WHY None) fails the test (GPT's seventy-second review, F5)."""
        if why is None:
            self.fail(f"production's kill of the command failed with no identified refusal: {r}")
        self.pidfds_unusable(why)

    def keeper_pidfd(self, opens: list, api: dict, pid: int | None = None) -> int | None:
        """The pidfd a case opened as the keeper opens its own (own_pidfd: pidfd_open alone), from the record of that
        open (OPENS): its descriptor, or None where the open was refused, or where this Python has no pidfd_open (API,
        the case's own answer, asked before anything was recorded). Exactly one open where it has the call, none where
        it has not (GPT's sixty-eighth review, F3: an empty record was taken for a Python without the call, so a case
        that made no open passed for one); never of the case itself, and of PID where given."""
        self.assertEqual(len(opens), 1 if api["pidfd_open"] else 0,
                         f"the case's open of the process production is given was not made exactly where this Python "
                         f"has pidfd_open ({api}): {opens}")
        self.assertTrue(all(o["call"] == "pidfd_open" and not o["self"] and pid in (None, o["pid"]) for o in opens), opens)
        return opens[0]["fd"] if opens and opens[0]["result"] == "ok" else None

    def need_unshare(self) -> None:
        if not shutil.which("unshare"):
            self.no_pid_namespace("unshare is not installed")

    @staticmethod
    def probe_answer(probe, name: str) -> tuple[str | None, str]:
        """A probe's answer (PROBE: its subprocess.CompletedProcess), by the one protocol every probe here keeps: it
        ended with 0, and its whole stdout is one line, "NAME ok" or "NAME unavailable: <why>". Under a namespace
        prefix, unshare's own refusal is an answer too: unshare ended with 1, printed nothing on stdout, and its whole
        stderr is one line of its own naming the step it failed at and an errno's text. ("ok", ""), ("unavailable",
        why), or (None, what was seen) for anything else, which fails the test that asked, never skips it (GPT's
        fifty-fifth review: an answer other than "ok", startup output before it included, was taken for a refusal)."""
        line = re.fullmatch(rf"{name} (ok|unavailable: (\S.*))\n", probe.stdout)
        if probe.returncode == 0 and line:
            return ("ok", "") if line.group(1) == "ok" else ("unavailable", line.group(2))
        refused = re.fullmatch(r"unshare: (.+): (.+)\n", probe.stderr)  # in the C locale, as need_probe runs it
        if probe.returncode == 1 and not probe.stdout and refused and refused.group(2) in c_errno_texts():
            return "unavailable", probe.stderr.strip()
        return None, f"it ended with {probe.returncode} and printed {probe.stdout[-200:]!r} and {probe.stderr[-200:]!r}"

    def need_probe(self, prefix: tuple[str, ...], name: str, code: str, args: tuple, unavailable: str, cannot,
                   run=run_bounded) -> None:
        """Probe NAME (CODE, with ARGS) run under PREFIX, in a process of its own, with every message in the C locale
        (c_locale_env): on "ok" the test goes on; on an identified refusal, CANNOT(UNAVAILABLE: why), a skip or, under
        the test's strict flag, a failure; on anything else, a failure (probe_answer). RUN is run_bounded, but in this
        file's tests of the probes."""
        kind, why = self.probe_answer(run([*prefix, sys.executable, "-I", "-c", code, *args], capture_output=True,
                                          text=True, timeout=60, check=False, env=c_locale_env()), name)
        if kind == "unavailable":
            # The same probe once more, run as case() runs the cases: the same code, arguments and prefix, so the same
            # operations; only the invocation differs (no -I, as the cases run, and OLD_KERNEL=0, which only the case
            # program reads; no probe makes a pidfd call), its messages still in the C locale so that a refusal reads
            # as the first run's does. Its answer, by the same protocol (probe_answer): "ok" there means the refusal
            # was only the probe's own invocation's, and a skip would hide cases that can run (GPT's sixty-fifth
            # review, item 7): that fails; an identified refusal again keeps the skip; anything else fails, as it does
            # in the first run (the fresh reader of cf6ac7d: any answer but "ok" kept the skip)
            again, again_why = self.probe_answer(run([*prefix, sys.executable, "-c", code, *args], capture_output=True,
                                                     text=True, timeout=60, check=False,
                                                     env=dict(c_locale_env(), OLD_KERNEL="0")), name)
            if again == "ok":
                self.fail(f"the {name} probe was refused as probes are run ({why}), but answered ok as the cases are run: "
                          "the refusal is the probe's own, not the cases'")
            if again is None:
                self.fail(f"the {name} probe was refused as probes are run ({why}), and gave no answer it knows as the "
                          f"cases are run: {again_why}")
            cannot(f"{unavailable}: {why}")
        elif kind is None:
            self.fail(f"the {name} probe gave no answer it knows (neither '{name} ok' nor an identified refusal): {why}")

    def need_namespace(self, prefix: tuple[str, ...], cannot, run=run_bounded) -> None:
        """A pid namespace of the test's own, as PREFIX makes it (PIDNS_PROBE)."""
        self.need_probe(prefix, "PIDNS", PIDNS_PROBE, (), "no pid namespace here", cannot, run)

    def need_chosen_pid(self, prefix: tuple[str, ...], cannot, run=run_bounded) -> None:
        """The next pid chosen in the pid namespace PREFIX makes (CHOOSE_PID)."""
        self.need_probe(prefix, "CHOOSE_PID", CHOOSE_PID, (), "the next pid cannot be chosen in a pid namespace here",
                        cannot, run)

    def need_chosen_pids(self, prefix: tuple[str, ...]) -> None:
        """Two capabilities are probed before a case that reuses pids, and only their identified absence skips (GPT's
        fourth review of #175; its fifty-fifth review): a pid namespace of the test's own, and choosing the next pid in
        it. Once both are shown, a case that does not give the chosen pid fails; R15's, whose keeper the kernel reaps on
        its own, chooses it again for 10 s, then skips, or fails with HOLDSHORT_REQUIRE_PIDNS=1."""
        self.need_unshare()
        self.need_namespace(prefix, self.no_pid_namespace)
        self.need_chosen_pid(prefix, self.no_pid_namespace)

    def need_subreaper(self, prefix: tuple[str, ...], cannot, run=run_bounded) -> None:
        """B1 and B2 check production's Linux cleanup, which its keeper verifies as a child subreaper. A process started
        as their case is (PREFIX) is asked through production's own _become_subreaper (SUBREAPER_PROBE), in a child of
        its own, so this runner's setting is never touched. Where it answers with production's own reason that it
        cannot become one (a sandbox that refuses PR_SET_CHILD_SUBREAPER), the test goes to CANNOT: a skip, or a failure
        under the test's strict flag, as for its other prerequisites. Any other answer fails the test (the coordinator,
        on the whole file run under that refusal for GPT's fifty-fourth review: B1 and B2 failed there, as production
        reported the cleanup it could not verify as "failed"; GPT's fifty-fifth review: an unrecognized answer
        skipped them)."""
        self.need_probe(prefix, "SUBREAPER", SUBREAPER_PROBE, (str(ROOT / "tools"),),
                        "a process here cannot become a child subreaper, as production's keeper must", cannot, run)

    def case(self, name: str, old_kernel: bool = False, prefix: tuple[str, ...] = (), prelude: str = "") -> dict:
        """The case program (REUSE) run as case NAME under PREFIX, and its last JSON line. PRELUDE, if any, is Python run
        in the case's own process before the case program (runpy), as a sandbox's answer this test stands in for."""
        env = dict(os.environ, OLD_KERNEL="1" if old_kernel else "0")
        for f in ("child.pid", "grandchild.pid", "deep.pid", "unrelated.pid", "keeper.pid", "pid-view"):
            (self.dir / f).unlink(missing_ok=True)
        wrapper = (f"{prelude}\nimport runpy, sys\nsys.argv = sys.argv[1:]\n"
                   "runpy.run_path(sys.argv[0], run_name='__main__')")
        # a case whose keeper is recorded has the recording hook's variable, which production's keeper, started with
        # this runner's own interpreter as production starts it, inherits (GPT's sixty-ninth review, F1; its
        # seventy-first, F2)
        if LINUX and name in KEEPER_RECORDED_CASES:
            env.update(record_env(self))
        start = [sys.executable, "-c", wrapper] if prelude else [sys.executable]
        done = run_bounded([*prefix, *start, str(self.dir / "reuse.py"), str(ROOT / "tools"), str(self.dir),
                               str(self.dir / "tree.py"), name], capture_output=True, text=True, timeout=120, env=env)
        # a case in a pid namespace of its own (a prefix) writes that namespace's pids, which name other processes here;
        # whatever it started ends with the namespace's first process
        for f in () if prefix else ("child.pid", "grandchild.pid", "deep.pid", "unrelated.pid"):
            try:
                self.pids.append(int((self.dir / f).read_text()))
            except (OSError, ValueError):
                pass
        # the case read a pid in a /proc that is not its own PID view (no prefix mounting one): what it read names
        # other processes, or none, and a process that runs read as gone (the class audit of GPT's sixty-fifth review:
        # the runner's guard, per test, did not reach the case's own reads)
        if (self.dir / "pid-view").exists():  # with how the case ended, should it have ended badly (the fresh reader)
            own_pid_view((self.dir / "pid-view").read_text()
                         + (f"; the case then ended with {done.returncode}: {(done.stdout + done.stderr)[-600:]!r}"
                            if done.returncode else ""))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_a_refused_subreaper_skips_the_tests_that_rest_on_it(self):
        """A sandbox that refuses PR_SET_CHILD_SUBREAPER (a real seccomp filter, EPERM): each test of this file that
        expects the subreaper's cleanup failed there, though production reported a cleanup it could not verify, as it
        should. Each skips now, naming the refusal, or fails on it with HOLDSHORT_REQUIRE_SECCOMP=1."""
        number = {"x86_64": 157, "aarch64": 167}.get(os.uname().machine)  # prctl
        if number is None:
            self.skipTest(f"no filter written for {os.uname().machine}")
        subreaper_needed()  # refused here already: nothing of this test's own to show
        names = ["Crash.test_c2_linux_a_killed_watchdog_leaves_no_escaped_descendant",
                 "Crash.test_c9_cleanup_on_exit_ends_a_background_child_left_in_the_group",
                 "Crash.test_c10_cleanup_on_exit_and_a_background_child_that_left_the_group",
                 "Crash.test_c11_cleanup_on_exit_when_nothing_is_left",
                 "Crash.test_t1_a_timeout_ends_a_process_whose_main_thread_ended",
                 "Crash.test_t2_cleanup_on_exit_ends_a_process_whose_main_thread_ended",
                 "Crash.test_t3_a_killed_watchdog_ends_a_process_whose_main_thread_ended",
                 "GroupIdReuse.test_r1_linux_cleanup_signals_no_group_id_after_the_leader_is_reaped",
                 "GroupIdReuse.test_r8_linux_without_pidfds_only_the_keepers_children_are_signalled_by_pid",
                 "GroupIdReuse.test_r10_linux_the_supervisor_death_sweep_does_not_stop_at_an_empty_scan",
                 "GroupIdReuse.test_b3s_stand_in_case_passes_only_on_what_it_says_it_did"]
        refuse = ("import ctypes, os, struct, sys\n"
                  "ins = [(0x20, 0, 0, 0), (0x15, 0, 3, int(sys.argv[1])), (0x20, 0, 0, 16), (0x15, 0, 1, 36),\n"
                  "       (0x06, 0, 0, 0x00050001), (0x06, 0, 0, 0x7FFF0000)]  # prctl(36, ...): EPERM\n"
                  "code = ctypes.create_string_buffer(b''.join(struct.pack('HBBI', *i) for i in ins))\n"
                  "class Prog(ctypes.Structure):\n"
                  "    _fields_ = [('len', ctypes.c_ushort), ('filter', ctypes.c_void_p)]\n"
                  "libc, prog = ctypes.CDLL(None, use_errno=True), Prog(len(ins), ctypes.addressof(code))\n"
                  "if libc.prctl(38, 1, 0, 0, 0) or libc.prctl(22, 2, ctypes.byref(prog), 0, 0):\n"
                  "    sys.exit(f'no filter: {os.strerror(ctypes.get_errno())}')\n"
                  "os.execv(sys.executable, [sys.executable, *sys.argv[2:]])\n")
        for strict in ("", "1"):
            with self.subTest(strict=strict):
                r = run_bounded([sys.executable, "-c", refuse, str(number), str(Path(__file__).resolve()), *names],
                                capture_output=True, text=True, timeout=120,
                                env=dict(os.environ, HOLDSHORT_REQUIRE_SECCOMP=strict))
                if r.stderr.startswith("no filter: "):
                    self.pidfds_unusable(r.stderr.strip())
                why = "a process here cannot become a child subreaper, as production's keeper must"
                self.assertIn(f"Ran {len(names)} tests", r.stderr)
                if strict:
                    self.assertEqual(r.stderr.count(f"AssertionError: HOLDSHORT_REQUIRE_SECCOMP=1, but {why}"),
                                     len(names), r.stderr[-3000:])
                    self.assertIn(f"FAILED (failures={len(names)})", r.stderr)
                else:
                    self.assertEqual(r.returncode, 0, r.stderr[-3000:])
                    self.assertEqual(r.stderr.count(f"skipped '{why}") + r.stderr.count(f'skipped "{why}'), len(names),
                                     r.stderr[-3000:])

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_r1_linux_cleanup_signals_no_group_id_after_the_leader_is_reaped(self):
        own_pid_view()  # what production does here rests on its own /proc being its PID view (_proc_is_ours)
        subreaper_needed()
        for name in ("exit", "timeout"):
            with self.subTest(name):
                r = self.case(name)
                self.assertEqual(r["cleanup"], "verified", r)
                self.assertEqual([c for c in r["killpg"] if c[1] != 0], [], f"a process group id was signalled: {r}")
                self.assertTrue(gone_within(self.pids[-1], 10), "the setsid descendant survived the cleanup")

    @unittest.skipUnless(LINUX, "the subreaper and /proc are Linux")
    def test_r2_linux_a_process_the_scan_misplaces_is_not_signalled(self):
        own_pid_view()  # what production does here rests on its own /proc being its PID view (_proc_is_ours)
        r = self.case("misplaced")
        self.assertTrue(r["under_descendant"], f"a process listed under a descendant, but not its child, was signalled: {r}")
        self.assertTrue(r["under_keeper"], f"a process listed as the keeper's child, but not its child, was signalled: {r}")
        self.assertEqual(r["child_rc"], -15, r)

    def test_r3_no_group_signal_when_the_keeper_is_silent_after_the_commands_exit(self):
        r = self.case("unreported")
        self.assertEqual(r["cleanup"], "failed", r)
        self.assertEqual(r["killpg"], [], f"the supervisor signalled a process group after the command had exited: {r}")
        self.assertIn("nothing was signalled", r["detail"])

    def test_r4_without_a_subreaper_a_reaped_commands_group_id_is_never_used(self):
        r = self.case("nosubreaper-reaped")
        for key in ("exit", "timeout"):
            cleanup, detail = r[key]
            self.assertEqual(cleanup, "failed", r)
            self.assertIn("nothing was signalled", detail)
        self.assertEqual(r["killpg"], [], f"the reaped command's group id was probed or signalled: {r}")
        self.assertTrue(r["grand_alive"], r)  # what the reason says may still run

    def test_r4b_without_a_subreaper_an_unreaped_commands_group_is_cleaned(self):
        r = self.case("nosubreaper-unreaped")
        self.assertTrue(r["watch_began_before_exit"], f"the exit watch began after the command's exit: {r}")
        self.assertTrue(r["exited"] and r["unreaped"], f"the exit watch did not see the exit, or reaped: {r}")
        self.assertEqual(r["status"], 0, r)
        self.assertEqual(r["cleanup"], "not-verified", r)
        self.assertIn("were left and killed", r["detail"])
        self.assertFalse(r["grand_alive"], f"the member left in the command's group survived: {r}")
        self.assertEqual(r["rc"], 0, r)
        self.assertTrue(r["killpg"] and all(c[0] == r["pgid"] for c in r["killpg"]), r)

    def test_r5_no_group_signal_when_the_keeper_reaped_the_command_and_ended_unreported(self):
        for old in ((False, True) if LINUX else (False,)):
            with self.subTest(old_kernel=old):
                r = self.case("reaped-unreported", old)
                self.assertEqual(r["cleanup"], "failed", r)
                self.assertEqual(r["killpg"], [], f"the supervisor signalled the reaped command's group id: {r}")
                expected = ("exited" if old else ("empty", "exited")) if LINUX else ("unavailable",)
                self.assertIn(r["outcome"], expected, r)
                self.assertTrue(r["descendant_alive"], f"the setsid descendant was signalled: {r}")
                self.assertTrue("nothing was signalled" in r["detail"] or "had no member left" in r["detail"], r)

    @unittest.skipUnless(LINUX, "pidfds are Linux")
    def test_r6_linux_the_fallback_kills_through_the_pidfd_and_never_by_group_id(self):
        for old in (False, True):
            # production's kill is made on the command it is given (no probe first: GPT's sixty-seventh review), and
            # what it must return comes from the answers its own calls got (command_kill_expected); a refusal is
            # checked as production's answer, then skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1. Each case is a
            # subtest of its own, judged by its own calls: a refusal in one leaves the other to run (GPT's
            # sixty-eighth review, F2: a refusal of the live command's kill ended the subtest before the reaped
            # command's ran, though a policy may refuse one and not the other)
            with self.subTest(old_kernel=old, case="alive"):
                r = self.case("alive", old)
                if r.get("pidfds_unusable"):  # this Python has no pidfds, or the command's pidfd could not be opened
                    self.pidfds_unusable(r["pidfds_unusable"])
                self.assertEqual(r["killpg"], [], f"a process group id was signalled: {r}")
                kind, why = command_kill_expected(r["command_kill"], old, r["pid"])
                self.assertEqual(r["outcome"], kind, r)
                if kind in REFUSED_KILL_WORDS:
                    self.refused_kill(why, r)
                self.assertIn(kind, ("sent", "command"), r)  # the command ran: any other answer fails
                self.assertEqual(r["command_rc"], -9, r)
                if kind == "sent":  # Linux 6.9 or later: the command's own group, through its pidfd
                    self.assertFalse(r["member_alive"], f"the command's group survived: {r}")
                else:  # an older kernel (simulated when old): the command alone; the reason says its group may run
                    self.assertTrue(r["member_alive"], r)
            with self.subTest(old_kernel=old, case="member-after-reap"):
                r = self.case("member-after-reap", old)
                if r.get("pidfds_unusable"):
                    self.pidfds_unusable(r["pidfds_unusable"])
                self.assertEqual(r["killpg"], [], f"a process group id was signalled: {r}")
                kind, why = command_kill_expected(r["command_kill"], old)  # the command is reaped: its pidfd names no pid
                self.assertEqual(r["outcome"], kind, r)
                if kind in REFUSED_KILL_WORDS:
                    self.refused_kill(why, r)
                self.assertIn(kind, ("sent", "exited"), r)  # its group still had a member: any other answer fails
                if kind == "sent":  # reached after the command was reaped
                    self.assertFalse(r["member_alive"], r)
                else:
                    self.assertTrue(r["member_alive"], r)

    @unittest.skipUnless(LINUX, "pid namespaces are Linux")
    def test_r7_linux_a_group_that_took_the_reaped_commands_id_is_left_alone(self):
        prefix = ("unshare", "-rpf", "--mount-proc")
        self.need_chosen_pids(prefix)
        for old in (False, True):
            with self.subTest(old_kernel=old):
                r = self.case("reuse", old, prefix)
                self.assertTrue(r["reused"], f"the kernel did not give the old id again, though it gave a chosen pid: {r}")
                self.assertTrue(r["probe_finds_a_group"], r)  # what a numeric check would have found
                self.assertTrue(r["other_alive"], f"the unrelated group that took the id was killed: {r}")
                self.assertIn(r["outcome"], ("empty", "exited"), r)
                self.assertEqual(r["killpg"], [], r)

    @unittest.skipUnless(LINUX, "the subreaper and /proc are Linux")
    def test_r8_linux_without_pidfds_only_the_keepers_children_are_signalled_by_pid(self):
        own_pid_view()  # what production does here rests on its own /proc being its PID view (_proc_is_ours)
        subreaper_needed()
        r = self.case("nopidfd")
        self.assertFalse(r["pidfds"], r)
        self.assertEqual(r["child_rc"], -9, r)
        self.assertTrue(r["deep_alive"], f"a descendant that is not the keeper's child was signalled by pid: {r}")
        self.assertEqual(r["cleanup_deep"], "verified", r)
        self.assertFalse(r["deep_alive_after_sweep"], f"the sweep did not reach the re-parented descendant: {r}")
        self.assertEqual(r["cleanup"], "verified", r)
        self.assertFalse(r["setsid_alive"], r)

    def test_r9_the_supervisor_kills_only_through_the_pidfd_the_keeper_sent(self):
        # in each kernel's rows (Linux), R9 runs twice: with the supervisor's Python as it is, and without its pidfd_open
        # (R9_NO_OPEN, in the supervisor's own process only; its keeper, a process of its own, keeps it). The supervisor
        # opens no pidfd and kills through the keeper's, so the second row runs as the first (GPT's sixty-ninth review,
        # F4: it ended R9 before production ran, as an unmet prerequisite)
        rows = ([(old, supervisor) for old in (False, True) for supervisor in ("as is", "without pidfd_open")] if LINUX
                else [(False, "as is")])
        for old, supervisor in rows:
            with self.subTest(old_kernel=old, supervisor=supervisor):
                r = self.case("keeper-killed", old, prelude=R9_NO_OPEN if supervisor != "as is" else "")
                # the case ends before production runs only where its Python has no pidfd_send_signal, the one pidfd call
                # its supervisor makes; any other such end fails, the strict flag or not (GPT's sixty-ninth review, F4)
                self.assertIn(r.get("pidfds_unusable"), (None, "this Python has no pidfd_send_signal"), r)
                if r.get("pidfds_unusable"):
                    self.pidfds_unusable(r["pidfds_unusable"])
                if supervisor != "as is":  # the supervisor ran without pidfd_open, as its record's API line shows
                    self.assertEqual(r["pidfd_api"]["pidfd_open"], False, r)
                # production, in the supervisor, was given pidfd_open exactly where its Python has it: the case's watch
                # of its opens is installed only over a call that exists (GPT's sixty-ninth review, F4)
                self.assertEqual(r["supervisor_open"], r["pidfd_api"]["pidfd_open"], r)
                # the command killed its keeper after the supervisor took the keeper's report of it (GPT's sixty-ninth
                # review, F2): the path this test checks, not the keeper's end before it reported; seen by the command
                # itself before the kill, not only shown to exist after the run (its seventieth, F2)
                self.assertTrue(r["report_taken"], f"the supervisor did not take the keeper's report of the command "
                                                   f"within 10 s: {r}")
                self.assert_command_saw_the_mark(r)
                self.assertEqual(r["opened_by_pid"], [], f"the supervisor opened a pidfd by pid for another process: {r}")
                self.assertIn("the keeper ended while the command ran", r["error"] or "", r)
                self.assertEqual([c for c in r["killpg"] if c[0] == r["child"]], [], f"the command's group id was signalled: {r}")
                if LINUX:  # production's kill of the command was made once, through the pidfd the keeper sent, if any
                    self.assertEqual(len(r["command_kills"]), 1, f"production's kill of the command was not made once: {r}")
                    # what the keeper itself opened, from its own record (GPT's sixty-eighth review, F1: a later open of
                    # the command in the case stood for it): production was given the command's pidfd exactly where
                    # the keeper opened it, and kills the keeper's group through the keeper's own (GPT's fifth review)
                    # exactly where the keeper opened that
                    own, opened = keeper_opened(r["keeper_record"], r["child"], r["keeper"], r["python"],
                                                r["command"])
                    self.assertEqual(r["command_kills"][0]["fd"] is not None, opened == "ok",
                                     f"the keeper's open of the command was answered {answered(opened)}: {r}")
                    self.assertTrue(r["keeper_fd_used"] and all(used == (own == "ok") for used in r["keeper_fd_used"]),
                                    f"the keeper's open of its own pidfd was answered {answered(own)}: {r}")
                # what was done to the keeper's own group, in words written here (the class audit of GPT's sixty-third
                # review: any text of production's own table passed): on Linux, what the answers to production's own
                # calls through the keeper's pidfd make of it (keeper_kill_expected; the supervisor holds the keeper
                # unreaped); elsewhere, without a pidfd, by its id while held, or nothing
                said = ((KEEPER_KILL_WORDS[keeper_kill_expected(r["keeper_kills"][-1], old, held=True)],) if LINUX else
                        tuple(KEEPER_KILL_WORDS[k] for k in (None, "empty", "denied", "nothing")))
                self.assertIn(r["keeper_kill"], said, f"the reason does not say what was done to the keeper's group: {r}")
                if not LINUX:  # no pidfd: nothing is sent, and the reason says so
                    self.assertIn("nothing was signalled", r["error"])
                    self.assertTrue(r["command_alive"] and r["member_alive"], f"something was signalled: {r}")
                    continue
                # the command: production's kill through the pidfd the keeper sent, made on it (GPT's sixty-seventh
                # review: a stand-in's was asked first), and what it must report from the answers it got
                kind, why = command_kill_expected(r["command_kills"][0], old, r["child"])
                if kind in REFUSED_KILL_WORDS:  # production reports the refusal, then an identified unmet prerequisite
                    self.assertIn(REFUSED_KILL_WORDS[kind], r["error"], r)
                    self.refused_kill(why, r)
                if kind == "unavailable":  # no pidfd of the command reached production, as the keeper's own open of it
                    # was refused (above): nothing is sent, and the reason says so; an identified unmet prerequisite
                    self.assertIn("nothing was signalled", r["error"], r)
                    self.assertTrue(r["command_alive"], r)
                    self.pidfds_unusable("the keeper's Python has no pidfd_open" if opened == "missing" else
                                         f"the keeper's pidfd_open of the command was refused here: {answered(opened)}")
                self.assertIn(kind, ("sent", "command"), r)  # the command ran: any other answer fails
                if kind == "sent":
                    self.assertIn("SIGKILL was sent to the command's process group", r["error"])
                    self.assertIn("that every member died was not checked", r["error"])
                    self.assertFalse(r["command_alive"] or r["member_alive"], f"the command's group survived: {r}")
                else:
                    self.assertIn("SIGKILL was sent to the command itself", r["error"])
                    self.assertFalse(r["command_alive"], r)
                    self.assertTrue(r["member_alive"], r)

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_r10_linux_the_supervisor_death_sweep_does_not_stop_at_an_empty_scan(self):
        own_pid_view()  # what production does here rests on its own /proc being its PID view (_proc_is_ours)
        subreaper_needed()
        r = self.case("killall-empty-scan")
        self.assertEqual(r["child_rc"], -9, f"the sweep stopped at a scan that missed a child: {r}")
        self.assertGreaterEqual(r["sweeps"], 2, r)

    def test_r11_the_exit_watch_learns_an_exit_without_reaping(self):
        r = self.case("watch")
        self.assertTrue(r["available"], r)
        self.assertFalse(r["running"], r)
        self.assertEqual((r["status"], r["killed_status"]), (7, -9), r)
        self.assertTrue(r["unreaped"], r)
        self.assertEqual((r["rc"], r["killed_rc"]), (7, -9), f"the watch reaped a child: {r}")
        self.assertTrue(r["late_exited"], r)
        # Linux reads a zombie's status; macOS's kqueue cannot attach to a process already exiting, so it says so
        self.assertIn(r["late_status"], (5,) if LINUX else (5, None), r)
        self.assertEqual(r["late_rc"], 5, f"the watch reaped a child that had exited before it began: {r}")

    def test_r12_the_supervisor_signals_no_keeper_group_id_once_something_else_reaped_the_keeper(self):
        for old in ((False, True) if LINUX else (False,)):
            with self.subTest("SIGCHLD ignored, end to end", old_kernel=old):
                r = self.case("keeper-autoreaped", old)
                # the command killed its keeper after the supervisor took the keeper's report of it (GPT's sixty-ninth
                # review, F2): the path this test checks, not the keeper's end before it reported; seen by the command
                # itself before the kill, not only shown to exist after the run (its seventieth, F2)
                self.assertTrue(r["report_taken"], f"the supervisor did not take the keeper's report of the command "
                                                   f"within 10 s: {r}")
                self.assert_command_saw_the_mark(r)
                self.assertIn("the keeper ended while the command ran", r["error"] or "", r)
                self.assertEqual([c for c in r["killpg"] if c[0] == r["keeper"]], [],
                                 f"the keeper's group id was signalled after the kernel reaped the keeper: {r}")
                self.assertEqual([c for c in r["killpg"] if c[0] == r["child"]], [], f"the command's group id was signalled: {r}")
                if LINUX:  # the command is killed through the keeper's pidfd: what production must report and do comes
                    # from the answers its own calls got (GPT's sixty-seventh review: a stand-in's were asked first)
                    self.assertEqual(len(r["command_kills"]), 1, f"production's kill of the command was not made once: {r}")
                    # production was given the command's pidfd exactly where the keeper itself opened it, from the
                    # keeper's own record (GPT's sixty-eighth review, F1: a later open in the case stood for it)
                    _, opened = keeper_opened(r["keeper_record"], r["child"], r["keeper"], r["python"], r["command"])
                    self.assertEqual(r["command_kills"][0]["fd"] is not None, opened == "ok",
                                     f"the keeper's open of the command was answered {answered(opened)}: {r}")
                    kind, why = command_kill_expected(r["command_kills"][0], old, r["child"])
                    if kind == "unavailable":  # the keeper's own open of the command was refused, or its Python has no
                        # pidfd_open (above): nothing is sent, and the reason says so; then, as R9, an identified unmet
                        # prerequisite (the break test of 77f09aa, H2: this row passed here, in strict mode too)
                        self.assertIn("nothing was signalled", r["error"] or "", r)
                        self.assertTrue(r["command_alive"], r)
                        self.pidfds_unusable("the keeper's Python has no pidfd_open" if opened == "missing" else
                                             f"the keeper's pidfd_open of the command was refused here: {answered(opened)}")
                    elif kind in REFUSED_KILL_WORDS:  # refused: production says so, then an identified unmet
                        # prerequisite skips, once the checks above have run
                        self.assertIn(REFUSED_KILL_WORDS[kind], r["error"] or "", r)
                        self.refused_kill(why, r)
                    else:
                        self.assertIn(kind, ("sent", "command"), r)  # the command ran: any other answer fails
                        self.assertFalse(r["command_alive"], r)
            # macOS too, whose Python has no waitid: libc's shows the reap (the fresh-context review of the
            # fifth-round fixes; 3f2101d skipped this there, as it did not look)
            with self.subTest("reaped behind Popen's back", old_kernel=old):
                r = self.case("keeper-reaped-elsewhere", old)
                self.assertIsNone(r["returncode"], r)  # what the supervisor used to trust
                self.assertEqual(r["killpg"], [], f"the reaped keeper's group id was signalled: {r}")
                self.assertFalse(r["owns"], r)
                self.assertTrue(r["lost"], r)
                if LINUX:  # what production's own calls through the reaped keeper's pidfd were answered
                    self.assertEqual(self.keeper_pidfd(r["keeper_opens"], r["pidfd_api"], r["keeper"]),
                                     r["keeper_kill_calls"]["fd"], r)
                    self.assertEqual(r["kill"], keeper_kill_expected(r["keeper_kill_calls"], old), r)
                else:  # no pidfd, as before
                    self.assertIn(r["kill"], ("empty", "nothing"), r)

    def test_r12b_no_keeper_group_id_while_the_kernel_reaps_children_at_exit(self):
        for old in ((False, True) if LINUX else (False,)):
            with self.subTest(old_kernel=old):
                r = self.case("sigchld-ignored", old)
                self.assertTrue(r["python"]["getsignal_says_ignored"], r)
                self.assertFalse(r["native"]["getsignal_says_ignored"], r)  # what signal.getsignal alone would miss
                for how in ("python", "native", "nocldwait"):
                    got = r[how]
                    self.assertTrue(got["kernel_reaped_at_exit"], f"{how}: the kernel did not reap a child at exit: {r}")
                    self.assertFalse(got["owns"], f"{how}: a keeper the kernel will reap at exit was taken as held: {r}")
                    self.assertEqual(got["killpg"], [], f"{how}: the keeper's group id was signalled: {r}")
                    self.assertEqual(got["kill_without_pidfd"], "nothing", r)
                    if LINUX:  # through the keeper's pidfd: what production's own calls there were answered
                        self.assertEqual(self.keeper_pidfd(got["keeper_opens"], r["pidfd_api"]), got["kill_calls"]["fd"], r)
                        self.assertEqual(got["kill"], keeper_kill_expected(got["kill_calls"], old), r)
                    self.assertFalse(got["seen_owns"], r)
                    self.assertTrue(got["seen_running"], r)
                    self.assertFalse(got["seen_owned_after_reset"], f"{how}: a child seen while the kernel reaped at exit "
                                     f"was taken as held again: {r}")
                    self.assertTrue(got["probe_running"] and got["probe_owned"],
                                    f"{how}: a child started after the reset was not taken as held: {r}")
                self.assertTrue(r["unknown_abi_auto_reaped"], f"an unverified struct sigaction was read: {r}")
                self.assertFalse(r["known_abi_auto_reaped"], r)
                self.assertFalse(r["unknown_abi_waitid"], f"libc's waitid was loaded on an unverified ABI: {r}")
                self.assertTrue(r["known_abi_waitid"], r)

    def test_r14_a_keeper_started_while_children_are_reaped_at_exit_is_never_signalled_by_its_id(self):
        r = self.case("autoreaped-at-start")
        variants = ("as-is", "no-waitid") if LINUX else ("as-is",)
        self.assertEqual(sorted(r["ways"]), sorted(f"{how}/{v}" for how in ("python", "native", "nocldwait") for v in variants), r)
        for key, got in r["ways"].items():
            self.assertTrue(got["kernel_reaped"], f"{key}: the kernel did not reap the keeper at its exit: {r}")
            self.assertFalse(got["owns"], f"{key}: a keeper reaped at its exit was taken as held after the reset: {r}")
            self.assertEqual(got["killpg"], [], f"{key}: the reaped keeper's group id was signalled: {r}")
            self.assertEqual(got["kill"], "nothing", r)
        self.assertEqual(sorted(r["mid_run"]), sorted(r["ways"]), r)
        for key, got in r["mid_run"].items():  # held from its start, reaped by the kernel mid-run, then restored
            self.assertTrue(got["held_at_start"] and got["kernel_reaped"], f"{key}: {r}")
            self.assertTrue(got["live_owned"], f"{key}: a child still held and running was not taken as held: {r}")
            self.assertFalse(got["owns"], f"{key}: a keeper the kernel reaped mid-run was taken as held after the reset: {r}")
            self.assertEqual(got["killpg"], [], f"{key}: the reaped keeper's group id was signalled: {r}")
            self.assertEqual(got["kill"], "nothing", r)

    @unittest.skipUnless(LINUX, "pid namespaces and pidfds are Linux")
    def test_r15_linux_a_child_that_took_an_autoreaped_keepers_pid_is_never_signalled(self):
        prefix = ("unshare", "-rpf", "--mount-proc")
        self.need_chosen_pids(prefix)
        for old in (False, True):
            with self.subTest(old_kernel=old):
                r = self.case("replaced", old, prefix)
                self.assertTrue(r["hello"] and r["kernel_reaped"], r)
                if not r["reused"]:  # nothing took the keeper's pid, so nothing is shown of production
                    self.no_pid_namespace(f"the kernel did not give the keeper's pid again in {r['pid_tries']} tries over "
                                          "10 s, though it gave a chosen pid")
                self.assertTrue(r["other_alive"], f"the child that took the keeper's pid was killed: {r}")
                self.assertFalse(r["owns"], r)
                self.assertIn(r["kill"], ("empty", "nothing"), r)
                self.assertEqual(r["killpg"], [], r)

    @unittest.skipUnless(LINUX, "pid namespaces and pidfds are Linux")
    def test_r15_linux_a_pid_that_is_not_given_again_skips_or_fails_where_required(self):
        """The coordinator's follow-up to #239: R15's test failed where the kernel did not give the keeper's pid again,
        which says nothing of production and refused commits. It skips with that reason, and fails with
        HOLDSHORT_REQUIRE_PIDNS=1; a pid given again to a child that is then killed fails either way."""
        from unittest import mock
        name = "test_r15_linux_a_child_that_took_an_autoreaped_keepers_pid_is_never_signalled"
        not_given = {"hello": True, "kernel_reaped": True, "pid_tries": 7, "reused": False, "other_alive": True,
                     "owns": False, "kill": "nothing", "killpg": []}
        for strict in (False, True):
            for r, kind, words in ((not_given, "fail" if strict else "skip", "did not give the keeper's pid again in 7 tries"),
                                   (dict(not_given, reused=True), "pass", None),
                                   (dict(not_given, reused=True, other_alive=False), "fail", "keeper's pid was killed")):
                with self.subTest(required=strict, case=kind):
                    env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_PIDNS"}
                    if strict:
                        env["HOLDSHORT_REQUIRE_PIDNS"] = "1"
                    driven = type(self)(name)
                    result = DrivenRows(driven)
                    with mock.patch.dict(os.environ, env, clear=True), \
                            mock.patch.object(driven, "need_chosen_pids", lambda prefix: None), \
                            mock.patch.object(driven, "case", lambda *args, r=r: dict(r)):
                        driven.run(result)
                    rows = [row for row in result.rows if row[0] != "whole"]
                    self.assertEqual([(where, got) for where, got, _ in rows],
                                     [({"old_kernel": old}, kind) for old in (False, True)], result.rows)
                    for _, _, why in rows:
                        self.assertIn(words or "", why or "")

    def test_r16_a_group_signal_says_what_it_did_and_a_refusal_is_never_success(self):
        own_pid_view()  # what production does here rests on its own /proc being its PID view (_proc_is_ours)
        r = self.case("group-outcomes")
        self.assertEqual((r["denied"], r["empty"], r["plain"]), ("denied", "empty", "not-held"), r)
        self.assertEqual(r["plain_killpg"], [], f"a child not held from its start was signalled by its group id: {r}")
        if LINUX:  # a member this process may not signal is there: a failure
            self.assertEqual(r["refused"][0], "failed", r)
            self.assertIn("the kernel refused the signal to them (EPERM)", r["refused"][1])
        else:  # XNU then answers the probe alike: no member that the keeper can signal is left
            self.assertEqual(r["refused"][0], "not-verified", r)
            self.assertIn("no member of the command's process group that the keeper can signal is left", r["refused"][1])
            self.assertIn([r["pid"], int(signal.SIGTERM)], r["refused_killpg"], r)
        # the namespace path (Linux only), here on both
        self.assertEqual(r["refused_unchecked"][0], "failed", r)
        self.assertIn("the kernel refused SIGTERM to the command's process group", r["refused_unchecked"][1])
        self.assertEqual(r["empty_unchecked"][0], "not-verified", r)
        self.assertIn("found no process left in the command's process group", r["empty_unchecked"][1])
        for key in ("lost", "lost_checked"):  # SIGTERM was sent: not "nothing was signalled"
            self.assertEqual(r[key][0], "failed", r)
            self.assertIn(f"SIGTERM was sent to the command's process group {r['pid']}, then SIGKILL was not sent: the "
                          "keeper could no longer show that it held the command unreaped", r[key][1])
            self.assertNotIn("nothing was signalled", r[key][1])
        self.assertEqual(r["keeper_denied"], "denied", r)
        if LINUX:  # through the pidfds production would hold, exactly where the case opened one of its command (as the
            # keeper opens them: pidfd_open alone; the record of that open), and then refused
            usable = self.keeper_pidfd(r["opens"], r["pidfd_api"], r["pid"]) is not None
            self.assertEqual(("keeper_pidfd_denied" in r, "command_denied" in r), (usable,) * 2, r)
            if usable:
                self.assertEqual((r["keeper_pidfd_denied"], r["command_denied"]), ("denied", "denied"), r)

    @unittest.skipUnless(LINUX, "pid namespaces and /proc are Linux")
    def test_r13_linux_nothing_a_scan_of_another_pid_namespaces_proc_finds_is_signalled(self):
        own_pid_view()  # what production does here rests on its own /proc being its PID view (_proc_is_ours)
        self.assertTrue(self.case("proc-ours")["ours"], "this process's /proc was not taken for its own")
        self.need_unshare()
        mounted = ("unshare", "-rpf", "--mount-proc")
        inherited = ("unshare", "-rpf")  # no /proc of its own: the parent namespace's is the one mounted
        self.need_namespace(inherited, self.no_pid_namespace)
        self.assertTrue(self.case("proc-ours", prefix=mounted)["ours"], "a namespace's own /proc was not taken for its own")
        self.assertFalse(self.case("proc-ours", prefix=inherited)["ours"], "the parent namespace's /proc was taken for its own")
        self.need_chosen_pid(inherited, self.no_pid_namespace)
        helper = subprocess.Popen([sys.executable, "-c", "import subprocess, time\n"
                                   "c = subprocess.Popen(['sleep', '60'])\nprint(c.pid, flush=True)\ntime.sleep(60)"],
                                  stdout=subprocess.PIPE, text=True)
        x = None
        try:
            x = int(helper.stdout.readline())
            (self.dir / "hostpids").write_text(f"{helper.pid} {x}")
            r = self.case("proc-namespace", prefix=inherited)
        finally:  # each pid only while it is held: X is the helper's unreaped child until the helper is reaped
            if x is not None:
                kill_quietly(x)
            helper.kill()
            helper.wait()
            helper.stdout.close()
        self.assertTrue(r["placed"], f"the namespace did not give the chosen pids: {r}")
        self.assertTrue(r["other_alive"], f"a process that another namespace's /proc listed as the keeper's child was killed: {r}")
        self.assertEqual(r["keeper"], {"subreaper": False, "found": []}, r)
        r = self.case("proc-namespace-run", prefix=inherited)
        self.assertTrue(r["timed_out"], r)
        self.assertEqual(r["cleanup"], "not-verified", r)
        self.assertIn("whether a member is left cannot be checked", r["detail"])
        self.assertIn("/proc shows another pid namespace's processes", r["detail"])
        self.assertEqual(r["left"], [], f"the command's group outlived the cleanup: {r}")

    # B1 and B2: found by the break-test skill's seven-head benchmark (see the module docstring)
    @unittest.skipUnless(LINUX, "pidfds and the subreaper are Linux")
    def test_b1_linux_a_refused_pidfd_send_signal_leaves_the_cleanup_to_signals_by_pid(self):
        required = os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1"  # CI's Linux watchdog job: never skip B1
        def cannot(why: str) -> None:
            if required:
                self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
            self.skipTest(why)
        # The case runs as pid 1 of a pid namespace of its own: what it starts, and anything a failed cleanup leaves,
        # ends with it, and no id of its processes reaches tearDown (the #179 break test's H3; GPT's fourth review).
        prefix = CASE_NS
        if not shutil.which("unshare"):
            cannot("no pid namespace here: unshare is not installed")
        self.need_namespace(prefix, cannot)
        self.need_subreaper(prefix, cannot)  # its cases' "verified" needs the keeper a subreaper
        for how in ("inject", "seccomp"):
            for err in ("enosys", "eperm"):
                with self.subTest(how=how, err=err):
                    r = self.case(f"send-refused-{how}-{err}", prefix=prefix)
                    self.assertEqual(self.pids, [], "an id of B1's processes was left for tearDown to signal")
                    if r.get("unusable"):  # nothing to refuse: the code takes the fallback either way
                        cannot(r["unusable"])
                    if r.get("filter"):
                        cannot(f"no seccomp filter here: {r['filter']}")
                    code = errno.ENOSYS if err == "enosys" else errno.EPERM
                    self.assertEqual(r["after"], [True, code], f"the refusal is not what the case needs: {r}")
                    self.assertFalse(r["pidfds"], f"pidfds were taken as usable while pidfd_send_signal is refused: {r}")
                    # the answer came from the refusal, reached by _pidfds() itself, not from another failure: its one
                    # call, signal 0 through its own pidfd, refused with this errno (a hand-run GPT review of eac3c3f,
                    # P3: only the errno was checked, and a probe sending another signal, which the refusal stops too,
                    # passed)
                    self.assertEqual(r["probe_calls"], [[0, code]], f"_pidfds() did not ask as it should: {r}")
                    self.assertEqual(r["timeout"][0], "verified", r)
                    self.assertEqual(r["child_rc"], -15, f"the timeout's command was not ended by its SIGTERM: {r}")
                    self.assertEqual(r["exit"][0], "verified", r)
                    self.assertFalse(r["grand_alive"], f"the setsid descendant survived --cleanup-on-exit: {r}")

    @unittest.skipUnless(LINUX, "seccomp and the subreaper are Linux")
    def test_b3_linux_a_policy_that_traps_pidfd_send_signal_is_not_reached_when_nothing_is_left(self):
        """On supported Linux, B3 demonstrates that pidfd_send_signal is trapped, then exercises both production cleanup
        paths with nothing left to signal. Passing requires timeout cleanup to report verified and cleanup after exit to
        report none-left. A missing acknowledgement cannot establish a prerequisite. An observed trap-control or
        cleanup failure must remain visible even if a later step is inconclusive.

        B3 skips on other platforms. On Linux, an identified unavailable prerequisite produces a skip with the observed
        reason, or a failure when HOLDSHORT_REQUIRE_SECCOMP=1. Deliberate fault injection against the preflight may
        instead produce FAIL, ERROR, or expiration of the outer case deadline. That allowance assumes a functioning
        external runner and applies only to the preflight diagnostic."""
        # (The owner's decision of 2026-12-09, after a brainstorm with GPT: the two paragraphs above are GPT's wording.)
        # This runner reads the case's result and decides B3, so it is made non-dumpable before the case starts, as the
        # case makes itself: tracing it then takes CAP_SYS_PTRACE. A child of the case, left in its session, traced the
        # runner (no Yama policy), rewrote the case's result on the runner's read, and B3 passed with it running (the
        # break test of 1cd1d18, H2). The runner stays so after B3: a process the case's children left (the setsid
        # limit) could otherwise trace it once B3 has run and change what it records. B3 trusts every process of
        # its uid that runs while it starts. The runner is dumpable until B3, and the case from its exec until it
        # makes itself non-dumpable. Until then the kernel's own access check lets such a process trace them, unless
        # the host's ptrace policy refuses, and open their descriptors through /proc (read access, to which Yama adds
        # no check of its own). A tracer attached to the runner before B3 stays attached and can make every
        # check below answer as it likes: a process started before the run, not the runner's ancestor, traced it
        # from its start, skipped both prctl calls, wrote root into its statx result and the case's result into its
        # read, and B3 passed with a process left (the break test of 4c109ee, H6). One that stopped the case as it
        # started, opened its stdout (case()'s pipe) through /proc and wrote a passing line once the case had ended
        # made B3 pass with its filter made not to trap (the break test of 3537c73, H1). Such a process could as
        # well rewrite this file or the code under test before the run. Yama's ptrace_scope 1, as on GitHub's
        # runners, normally limits tracing to a process's descendants; a process can also name a tracer it allows,
        # and that tracer's descendants (PR_SET_PTRACER)
        # What is in force is read back, not taken from the setter's return: an outer policy can answer the call with
        # 0 and not make it (SECCOMP_RET_ERRNO with 0), and matched to the runner's call site alone it left the
        # runner dumpable while the case, after exec, made itself non-dumpable and reported so; a child traced the
        # runner and B3 passed (GPT's thirtieth review)
        # The getter's answer can be made up as well (GPT's thirty-first review), so the runner is also seen
        # non-dumpable outside prctl, from its /proc entries' owner (proc_stat_owner), at any uid
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        why = None
        if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE 0
            why = f"B3's runner cannot be made non-dumpable: {os.strerror(ctypes.get_errno())}"
        else:
            state = libc.prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE: what is in force
            state_error = os.strerror(ctypes.get_errno())
            owner, unknown = proc_stat_owner()
            if state < 0:
                why = f"B3's runner's dumpability could not be read back: {state_error}"
            elif state != 0:
                why = "B3's runner is still dumpable after PR_SET_DUMPABLE 0 reported success"
            elif unknown or owner != 0:  # required at any uid, never exempted by geteuid() (see proc_stat_owner)
                why = ("B3's runner cannot be shown non-dumpable: "
                       + (unknown or f"its /proc entries are owned by uid {owner}, not root, though PR_GET_DUMPABLE "
                                     "answered 0"))
        if why:
            if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
                self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
            self.skipTest(why)
        # The case runs under B3's reaper (B3_REAPER), which bounds it and ends and reaps what it leaves; the runner
        # bounds the reaper, its own direct child, and its own subreaper setting is never touched
        r, stalled, reaper, output = self.b3_run()
        # B3's prerequisites: a Python with pidfd_send_signal and a working pidfd_open before the filter (the call
        # itself is not made there), a filter, and the filter shown in force (its probe child ends by SIGSYS). Each
        # one unmet skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1 (CI's Linux watchdog job), as B1's first two do.
        # The last says nothing of the code under test, which has not run yet: where something refuses or handles the
        # call before seccomp does (a shim, ptrace), the filter cannot be shown in force and B3 cannot test anything
        # (the break test of c9d5db0, H1 on the delta). Two probe results point at this file's own filter instead,
        # and fail whatever the variable says, as B1's check that its refusal is in force does:
        # - the marker printed and exit 0: the call went through the installed filter and succeeded, so the filter
        #   did not trap (the break test of 5753185, H4 on the delta). Something before seccomp that emulates a
        #   successful call ends the same way and fails too: the two cannot be told apart, and failing keeps the
        #   coverage (GPT's fifteenth review);
        # - SIGSYS before the marker: the probe was trapped before pidfd_send_signal, though the control showed
        #   pidfd_open working without the filter, so the filter traps another call (the break test of c6aead8, H5).
        # Two limits remain, where a filter that does not trap looks like an unmet prerequisite, and B3 skips; CI's
        # watchdog job, with the variable, still fails there: under an outer policy that refuses pidfd_send_signal
        # with an errno, the probe ends as a refusal before seccomp would (marker, exit 1; the break test of c6aead8,
        # H4); under an outer seccomp notifier on it that is never answered, the probe stalls after its marker as
        # under a tracer (the break test of e7eff8b, H4).
        # B3's own cleanup is a prerequisite too: when the control's or the probe's session is not shown empty after
        # its group's kill (the kill refused, a live process left in it, or a /proc that cannot show every process:
        # another namespace's, mounted with hidepid, or refusing a process's status), what that child left may run on,
        # and B3 skips, or fails with the variable (GPT's seventeenth and twentieth reviews; the break test of
        # e7eff8b, H1 and H2). The two checks above still apply to what the probe showed before its session was found
        # not empty.
        verdict, why = self.b3_verdict(r, stalled, reaper, output)
        if verdict == "fail":
            self.fail(why)
        if not verdict:  # else its reaper would have taken a cleanup that stalls for the preflight
            self.assertTrue((self.dir / "preflight-over").exists(), "B3's case did not say that its preflight was over")
        if verdict == "skip":
            if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
                self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
            self.skipTest(why)
        # The case refuses before its first child where any of the next three does not hold: it is then unusable,
        # and B3 skips above, or fails with HOLDSHORT_REQUIRE_SECCOMP=1 (since GPT's review of eac3c3f; before it,
        # such a case failed B3 here, as the notes of GPT's twenty-fifth review and the break test of 71dbfc5 say).
        # The asserts check what the case reported once more.
        # B3's children cannot gain privileges (PR_SET_NO_NEW_PRIVS in force before the first): without it, a
        # setuid-root member left by the control hid a child from the group's scan (GPT's twenty-fifth review)
        self.assertIs(r.get("no_new_privs"), True, f"B3's children could gain privileges: {r}")
        # nor trace B3's case (PR_SET_DUMPABLE 0): a member that traced it skipped its kill and passed B3 (the break
        # test of 71dbfc5, H8)
        self.assertEqual(r.get("dumpable"), 0, f"B3's children could trace its case: {r}")
        # and seen so outside prctl: its /proc entries are root's, at any uid (GPT's thirty-first and thirty-second
        # reviews)
        self.assertEqual(r.get("proc_owner"), 0, f"B3's case's /proc entries are not root's: {r}")
        # nor have it import a module they wrote: it imports none once they may run (the break test of 1cd1d18, H1)
        self.assertIs(r.get("imports_closed"), True, f"B3's case could import a module its children wrote: {r}")
        self.assertEqual(r["timeout"], ["verified", ""], r)
        self.assertEqual(r["exit"], ["none-left", ""], r)

    @unittest.skipUnless(LINUX, "B3's reaper is Linux")
    def test_b3_preflight_has_a_bound_of_its_own_outside_its_case(self):
        """B3's preflight had only the whole case's 120 s. A case held in it (a stand-in: its fork of the child that
        asks waitid never returns) is now ended by its reaper at the preflight's own bound, its teardown clean, and B3
        is inconclusive, saying so. One whose preflight is over by then keeps the case's bound (held 13 s in
        its first cleanup): it goes on, and passes."""
        held = "import os, time\nos.fork = lambda: time.sleep(600)\n"
        r, stalled, reaper, output = self.b3_run(held, preflight=12.0)
        self.b3_skip_unavailable(reaper, self.pidfds_unusable)
        if r.get("unusable") or r.get("filter") or r.get("probe_cleanup_refused") or r.get("cleanup_unusable"):
            self.pidfds_unusable(f"B3's preflight does not reach the held call here: {r}")
        self.assertEqual((reaper["stalled"], reaper["case"]), (True, -int(signal.SIGKILL)), (reaper, output))
        self.assertEqual((stalled, reaper["unresolved"]), ("its preflight did not finish within its reaper's 12 s", None))
        verdict, why = self.b3_verdict(r, stalled, reaper, output)
        self.assertEqual(verdict, "fail")
        self.assertIn("B3 is inconclusive: its preflight did not finish", why)
        slow = ("import os, sys, time\nsys.path.insert(0, sys.argv[2])\nimport host_execution as he\n"
                "real = he._terminate_posix\n"
                "def held(*args):\n    time.sleep(13)\n    return real(*args)\nhe._terminate_posix = held\n")
        r, stalled, reaper, output = self.b3_run(slow, preflight=12.0)
        self.assertEqual((stalled, reaper["case"]), (None, 0), (reaper, output))
        self.assertEqual((r["timeout"], r["exit"]), (["verified", ""], ["none-left", ""]), r)

    def test_b3_reaper_signals_only_its_own_children_in_its_own_view(self):
        # B3's reaper (B3_REAPER) takes for its children only the entries of /proc whose parent field is itself, and
        # only once /proc is shown to be its own PID view: a new process that is not its child, and a /proc of another
        # PID namespace, are never signalled; a refused PR_SET_CHILD_SUBREAPER, or another view, is an unavailable
        # prerequisite, and nothing is started (GPT's forty-ninth review, F1 and F3: the runner's sweep took any new
        # child of the runner's for B3's, in whatever /proc it read). Here /proc and the calls are the test's own
        ns = {"__name__": "b3_reaper"}
        exec(B3_REAPER, ns)
        own_view, children = ns["own_view"], ns["children"]

        def status(ids):
            return lambda path: f"Name:\tpython3\nNSpid:\t{ids}\nPPid:\t1\n"
        self.assertIsNone(own_view(status("7"), getpid=lambda: 7))
        self.assertIn("not its own PID view (NSpid 4021 7, pid 7)", own_view(status("4021\t7"), getpid=lambda: 7) or "")
        self.assertIn("not its own PID view (NSpid 4021, pid 7)", own_view(status("4021"), getpid=lambda: 7) or "")
        self.assertIn("shows no NSpid", own_view(lambda path: "Name:\tpython3\n", getpid=lambda: 7) or "")

        def unreadable(path):
            raise PermissionError(errno.EACCES, "Permission denied")
        self.assertIn("cannot be read (PermissionError", own_view(unreadable, getpid=lambda: 7))

        def undecodable(path):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        with self.assertRaises(UnicodeDecodeError):  # no refusal, so no reason: raised, and B3 fails (GPT's fifty-fifth
            own_view(undecodable, getpid=lambda: 7)  # review's class audit: it was a reason, and B3 skipped)
        for nspid in ("NSpid:\n", "NSpid:\tseven\n", "NSpid:\t7 x\n"):  # and an NSpid line it does not know, too
            with self.assertRaises(ValueError, msg=nspid):
                own_view(lambda path, nspid=nspid: "Name:\tpython3\n" + nspid, getpid=lambda: 7)
        def record(pid: int, name: str, state: str, parent: int) -> str:  # a whole record: 50 fields after the name
            return f"{pid} ({name}) {state} {parent} " + " ".join(["1"] * 48) + "\n"
        stats = {"10": record(10, "sh", "S", 7), "11": record(11, "python3", "S", 99),  # 11: not the reaper's child
                 "12": record(12, "sleep", "Z", 7),  # ended and not reaped: still its child
                 "13": FileNotFoundError(errno.ENOENT, "gone"),  # ended and reaped between the listing and its read
                 "14": record(14, "a) b", "S", 7),  # a name with ") " in it
                 "15": PermissionError(errno.EACCES, "denied"),  # a restricted /proc: whose child it is cannot be seen
                 "16": ProcessLookupError(errno.ESRCH, "gone"),  # ended while its stat was read
                 "17": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),  # a reader that decodes
                 "18": "18 (cut)",  # no fields after its name
                 "19": "19 (sleep) S 7 19 19\n"}  # cut short after its parent (GPT's seventieth review, F5)

        def read(path):
            value = stats[path.split("/")[2]]
            if isinstance(value, Exception):
                raise value
            return value
        found, unreadable = children(listdir=lambda d: ["self", "10", "11", "12", "13", "14", "15", "16", "17", "18",
                                                         "19", "sys"], read=read, me=7)
        self.assertEqual((found, sorted(unreadable)), ([10, 12, 14], [15, 17, 18, 19]))  # never gone, nor signalled
        self.assertIn("PermissionError", unreadable[15])
        self.assertIn("UnicodeDecodeError", unreadable[17])  # and the census goes on (the break test of 1a06ad7, H2)

        def refused(path):
            raise PermissionError(errno.EACCES, path)
        self.assertEqual(children(listdir=refused, read=read, me=7), ([], {"/proc": "PermissionError(13, '/proc')"}))
        refused = (-1, errno.EPERM)
        for answers, own, owner, expected in (  # prctl's answers by option, own_view's, proc_stat_owner's
                ({36: refused}, None, (0, None), f"cannot become a subreaper: {os.strerror(errno.EPERM)}"),
                ({}, "/proc is not its own PID view (NSpid 4021 7, pid 7)", (0, None),
                 "cannot tell its children apart: /proc is not its own PID view"),
                # and not dumpable, seen so outside prctl, before the case starts (the verification of 69c9e8c: a
                # process the case's children left traced the reaper, dumpable after its exec)
                ({4: refused}, None, (0, None), f"cannot be made non-dumpable: {os.strerror(errno.EPERM)}"),
                ({3: (1, 0)}, None, (0, None), "cannot be shown non-dumpable: PR_GET_DUMPABLE answered 1"),
                ({}, None, (1000, None), "cannot be shown non-dumpable: PR_GET_DUMPABLE answered 0, and its /proc "
                                         "entries are owned by uid 1000"),
                ({}, None, (None, "statx of /proc/self/stat failed: EPERM"),
                 "cannot be shown non-dumpable: statx of /proc/self/stat failed")):
            started, torn = [], []
            ns["own_view"] = lambda own=own: own
            ns["proc_stat_owner"] = lambda owner=owner: owner
            # what would signal: teardown, observed here by its name in the reaper's globals (its kill is bound at its
            # definition, so a stand-in for os.kill would never see one; the break test of 1a06ad7, H4)
            ns["teardown"] = lambda *args, torn=torn, **kwargs: torn.append(args) or {}
            # the report read only once its write end is shown closed, and within a deadline (reaper_report: GPT's
            # seventy-eighth review, F3)
            report, raw, unclosed = self.reaper_report(ns, lambda w, r, answers=answers, started=started: ns["main"](
                ["reaper", str(w), "5", "case"], prctl=lambda option, *args: answers.get(option, (0, 0)),
                popen=lambda argv: started.append(argv)))
            sent = json.loads(raw)
            self.assertEqual(unclosed, [], "the report pipe could not be closed")
            self.assertEqual(report, sent)
            self.assertIn(expected, sent["unavailable"] or "")
            self.assertEqual((started, torn), ([], []))  # nothing started, nothing torn down or signalled
            self.assertEqual(self.b3_verdict({}, None, dict(sent, unresolved=None))[0], "skip")  # as B3 decides it

    def test_b3_reaper_teardown_is_bounded_and_says_what_it_left(self):
        # B3's reaper ends its children and reaps them until none is left, or until its deadline, which is checked
        # before each kill: what is still its child then is reported pending, and a refused kill refused, apart from
        # what it reaped; any of them leaves B3's teardown unresolved (GPT's forty-ninth review, F2: the sweep took
        # both for done, discarded refused kills, and checked its deadline only between batches). Only waitpid's
        # ECHILD shows that none is left: a child /proc does not name, or whose entry it cannot read, leaves the
        # teardown unresolved, with nothing pending named (GPT's fiftieth review, F1: an empty census at the deadline
        # was a clean teardown). Here the kills, waits, census and clock are the test's own
        ns = {"__name__": "b3_reaper"}
        exec(B3_REAPER, ns)

        def run(pids, ends_on_kill=True, refuse=(), tick=0.0, hidden=(), unreadable=None):  # (result, kills, clock)
            now, live, ended, kills = [0.0], list(pids) + list(hidden), [], []

            def kill(pid, sig):
                self.assertEqual(sig, signal.SIGKILL)
                now[0] += tick
                kills.append(pid)
                if pid in refuse:
                    raise PermissionError(errno.EPERM, "Operation not permitted")
                if ends_on_kill and pid in live:
                    live.remove(pid)
                    ended.append(pid)

            def waitpid(pid, flags):
                self.assertEqual((pid, flags), (-1, os.WNOHANG), "a wait that blocks, or not for any child")
                if ended:
                    return ended.pop(0), 9
                if not live:
                    raise ChildProcessError(errno.ECHILD, "No child processes")
                return 0, 0
            def census():  # what /proc names: not a hidden child
                return sorted(p for p in live + ended if p not in hidden), unreadable or {}
            result = ns["teardown"](10.0, kill=kill, waitpid=waitpid, census=census, clock=lambda: now[0],
                                    sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
            return result, kills, now[0]

        def unresolved(result):  # as the runner reads the reaper's report
            return self.b3_unresolved(dict(result, case=0))
        result, kills, at = run([10, 11])  # both end at their kill: both reaped, at once, then ECHILD
        self.assertEqual((sorted(result["reaped"]), result["pending"], result["refused"], result["no_children"],
                          at < 0.1), ([10, 11], [], {}, True, True))
        self.assertIsNone(unresolved(result))
        result, kills, at = run([10], ends_on_kill=False)  # never ends: pending at the deadline
        self.assertEqual((result["reaped"], result["pending"], result["refused"], result["no_children"]),
                         ([], [10], {}, False))
        self.assertTrue(10 <= at < 10.1, at)
        self.assertIn("still B3's reaper's children at its 10 s deadline (its wait answered no ECHILD): [10]",
                      unresolved(result))
        result, kills, at = run([10, 11], refuse=(11,))  # a refused kill: reported, still pending
        self.assertEqual((result["reaped"], result["pending"], sorted(result["refused"])), ([10], [11], [11]))
        self.assertIn("PermissionError", result["refused"][11])
        self.assertIn("kills refused: {11: ", unresolved(result))
        result, kills, at = run(list(range(100, 200)), tick=0.5)  # each kill takes 0.5 s
        self.assertEqual(len(kills), 20, "a kill after the deadline, inside a batch")
        self.assertTrue(10 <= at < 10.6, at)
        self.assertEqual((len(result["reaped"]), len(result["pending"])), (20, 80))
        # waitpid shows a child to the deadline, and /proc names none: hidden from its listing, or its entry unreadable
        # (a restricted /proc, an LSM). Never a clean teardown, and nothing it cannot name is signalled
        for hidden, unreadable, text in (((41,), None, "none that /proc named"),
                                         ((41,), {41: "PermissionError(13, 'denied')"},
                                          "/proc entries it could not read: {41: \"PermissionError(13, 'denied')\"}")):
            result, kills, at = run([], hidden=hidden, unreadable=unreadable)
            self.assertEqual((result["pending"], result["no_children"], kills), ([], False, []), result)
            self.assertTrue(10 <= at < 10.1, at)
            self.assertIn(text, unresolved(result) or "", result)
            self.assertEqual(self.b3_verdict(
                {"trap_works": True, "trap_probe": {"marker": "opened", "returncode": -int(signal.SIGSYS)},
                 "timeout": ["verified", ""], "exit": ["none-left", ""]}, None,
                dict(result, case=0, unresolved=unresolved(result)))[0], "fail")
        # a census that fails names nothing, and the teardown goes on to its deadline (the break test of 1a06ad7, H2)
        def failing():
            raise RuntimeError("a census that failed")
        now = [0.0]
        result = ns["teardown"](10.0, kill=lambda pid, sig: None, waitpid=lambda pid, flags: (0, 0), census=failing,
                                clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        self.assertEqual((result["no_children"], result["unreadable"], 10 <= now[0] < 10.1),
                         (False, {"census": "RuntimeError('a census that failed')"}, True))
        self.assertIn("census", unresolved(result))
        # ECHILD counts only once a census after it names no child: a made-up ECHILD with /proc naming the reaper's
        # child leaves the teardown unresolved, after the reaper ends what /proc names; an unreadable entry does not
        # decide, but a census that cannot be taken does (the break test of 1a06ad7, H3)
        def made_up(pid, flags):
            raise ChildProcessError(errno.ECHILD, "made up")
        for census, ends, expected, text in (
                (lambda: ([41], {}), False, False, ("answered ECHILD, but /proc did not agree by its 10 s deadline: it "
                                                    "named [41] as the reaper's children")),
                (lambda: ([], {9: "PermissionError(13, 'denied')"}), False, True, None),
                (failing, False, False, "its census could not be taken"),
                (lambda: ([], {"/proc": "PermissionError(13, '/proc')"}), False, False, "could not be taken")):
            now, kills = [0.0], []
            result = ns["teardown"](10.0, kill=lambda pid, sig, kills=kills: kills.append(pid), waitpid=made_up,
                                    census=census, clock=lambda now=now: now[0],
                                    sleep=lambda seconds, now=now: now.__setitem__(0, now[0] + seconds))
            self.assertEqual(result["no_children"], expected, result)
            if expected:
                self.assertEqual((now[0], kills), (0.0, []))  # at once
                self.assertIsNone(unresolved(result))
                # and an entry it could not read is a diagnostic, kept, not a cleanup refused: b3_unclean and B3's
                # verdict take the teardown for clean, as b3_unresolved does (GPT's seventy-sixth review, F3)
                self.assertEqual(self.b3_unclean(dict(result, started=True, cleanup_errors=[])), {}, result)
                self.assertIsNone(self.b3_verdict(
                    {"trap_works": True, "trap_probe": {"marker": "opened", "returncode": -int(signal.SIGSYS)},
                     "timeout": ["verified", ""], "exit": ["none-left", ""]}, None,
                    dict(result, case=0, unresolved=unresolved(result)))[0], result)
            else:
                self.assertTrue(10 <= now[0] < 10.1, now[0])
                self.assertIn(text, unresolved(result) or "", result)
                self.assertEqual(set(kills), {41} if result["pending"] else set())  # only what /proc names as its own
                self.assertEqual(self.b3_verdict(
                    {"trap_works": True, "trap_probe": {"marker": "opened", "returncode": -int(signal.SIGSYS)},
                     "timeout": ["verified", ""], "exit": ["none-left", ""]}, None,
                    dict(result, case=0, unresolved=unresolved(result)))[0], "fail")
        # a refused wait is no proof either: the teardown still ends what /proc names, to its deadline (GPT's
        # fifty-second review, F1: it raised out of the teardown before any census)
        def wait_refused(pid, flags):
            raise PermissionError(errno.EPERM, "Operation not permitted")
        now, kills = [0.0], []
        result = ns["teardown"](10.0, kill=lambda pid, sig: kills.append(pid), waitpid=wait_refused,
                                census=lambda: ([41], {}), clock=lambda: now[0],
                                sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        self.assertEqual((result["no_children"], result["pending"], set(kills), 10 <= now[0] < 10.1),
                         (False, [41], {41}, True), result)
        self.assertIn("B3's reaper's wait was refused (PermissionError", unresolved(result))
        # and a report that does not say no_children (an older or partial one) is no proof either
        self.assertIn("none that /proc named", self.b3_unresolved({"case": 0, "reaped": [], "pending": [],
                                                                    "refused": {}}))
        self.assertIn("kills were refused: {11: 'x'}", self.b3_unresolved(
            {"case": 0, "reaped": [11], "pending": [], "refused": {11: "x"}, "no_children": True}))
        # a wait refused once, then ECHILD and a census naming none: no child left, but a cleanup refused all the same,
        # recovered or not (GPT's seventy-fifth review, F3: it was taken for a clean teardown)
        refused_once = []

        def wait_refused_once(pid, flags):
            if not refused_once:
                refused_once.append(pid)
                raise PermissionError(errno.EPERM, "Operation not permitted")
            raise ChildProcessError(errno.ECHILD, "No child processes")
        now = [0.0]
        result = ns["teardown"](10.0, kill=lambda pid, sig: None, waitpid=wait_refused_once, census=lambda: ([], {}),
                                clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        self.assertEqual((result["no_children"], refused_once), (True, [-1]), result)
        self.assertIn("PermissionError", result["wait_refused"] or "", result)
        self.assertIn("none of B3's reaper's children is left, but its wait was refused: PermissionError",
                      unresolved(result) or "", result)
        self.assertEqual(self.b3_unclean(dict(result, started=True, cleanup_errors=[])),  # as the reaper's main adds them
                         {"wait_refused": result["wait_refused"]})
        # a census not taken at all is never clean, whatever else the report says (GPT's seventy-sixth review, F3)
        for whole in ({"census": "RuntimeError('a census that failed')"}, {"/proc": "PermissionError(13, '/proc')"}):
            self.assertEqual(self.b3_unclean({"started": True, "cleanup_errors": [], "no_children": True, "pending": [],
                                              "refused": {}, "unreadable": dict(whole, **{"9": "x"})}),
                             {"unreadable": whole})
        # nor one whose unreadable is missing, None, not a map, or names anything but a pid; a map of pids (as the
        # reaper keeps them, or as JSON sends them) is (GPT's seventy-seventh review, F3)
        clean = {"started": True, "cleanup_errors": [], "no_children": True, "pending": [], "refused": {}}
        self.assertEqual(self.b3_unclean(dict(clean, unreadable={"9": "x", 10: "y"})), {})
        self.assertEqual(self.b3_unclean(clean), {"unreadable": None})
        for value, unclean in ((None, None), ([], []), ("x", "x"), ({"9": "x", "nine": "y"}, {"nine": "y"}),
                               ({"9": "x", True: "y"}, {True: "y"}), ({"0": "x", "-1": "y"}, {"0": "x", "-1": "y"})):
            self.assertEqual(self.b3_unclean(dict(clean, unreadable=value)), {"unreadable": unclean}, value)
        for report, text in (({}, "reported nothing after it started its case (it ended with 1)"),
                             ({"error": "OSError(12)"}, "failed: OSError")):
            self.assertIn(text, self.b3_unresolved(report, 1))

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_b3_reaper_ends_what_its_case_leaves_and_leaves_the_runner_as_it_was(self):
        # B3's reaper, run for real, ends and reaps what a stand-in for B3's case leaves (a shell, and the sleeper the
        # shell leaves in turn), and this runner's own subreaper setting is as it was, whichever it was (GPT's
        # forty-ninth review, F3: the runner set its own and cleared it after, whatever it had been). A prerequisite
        # refused here skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1, as in B3
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)

        def cannot(why):
            if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
                self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
            self.skipTest(why)

        def setting():
            value = ctypes.c_int(-1)
            if libc.prctl(37, ctypes.byref(value), 0, 0, 0) != 0:  # PR_GET_CHILD_SUBREAPER
                cannot(f"this runner's subreaper setting cannot be read: {os.strerror(ctypes.get_errno())}")
            return value.value
        original = setting()
        stand_in = ("import subprocess\n"
                    "p = subprocess.Popen(['sh', '-c', 'sleep 300 & echo $!; wait'], stdin=subprocess.DEVNULL, "
                    "stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)\n"
                    "print(p.pid, p.stdout.readline().strip(), flush=True)\n")
        try:
            for wanted in (original, 1 - original):  # this runner as it is, and the other way
                if libc.prctl(36, wanted, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
                    cannot(f"this runner's subreaper setting cannot be made {wanted}: "
                           f"{os.strerror(ctypes.get_errno())}")
                reaper, output = self.b3_reap([sys.executable, "-c", stand_in], limit=30)
                self.b3_skip_unavailable(reaper, cannot)
                shell, sleeper = map(int, output.split()[:2])
                self.assertEqual(reaper["case"], 0, reaper)
                self.assertEqual((reaper["dumpable"], reaper["proc_owner"]), (0, 0), reaper)  # before the case started
                self.assertEqual(sorted(reaper["reaped"]), sorted([shell, sleeper]), reaper)
                self.assertEqual((reaper["pending"], reaper["refused"], reaper["unresolved"]), ([], {}, None), reaper)
                self.assertEqual((reaper["started"], reaper["unstarted"]), (True, None), reaper)
                # ECHILD seen, and the report clean (b3_unclean): an individual /proc entry its census could not
                # read, of this host's processes, which it reads too here, is a diagnostic, never asserted absent (the
                # sweep of GPT's seventy-seventh review, F4)
                self.assertEqual((reaper["no_children"], self.b3_unclean(reaper)), (True, {}), reaper)
                self.assertEqual(setting(), wanted, "B3's reaper changed this runner's subreaper setting")
        finally:
            libc.prctl(36, original, 0, 0, 0)
        self.assertEqual(setting(), original)

    def test_b3_reaper_that_never_started_its_case_is_inconclusive_not_an_unresolved_teardown(self):
        # B3's reaper sends a first record before it starts B3's case, and starts the case only once it is sent. One
        # that never sent it (it failed to start, or its write was refused) never started the case, so nothing of the
        # case's can be left: B3 fails as inconclusive, not as a teardown left undone; once it was sent, a reaper that
        # fails, reports nothing or does not end leaves the teardown unresolved (the coordinator, on the reaper's
        # design). Here the reaper's own main with its write refused, its report as the runner reads it, and real
        # reapers that end before and after their first record
        ns = {"__name__": "b3_reaper"}
        exec(B3_REAPER, ns)
        ns["own_view"], ns["proc_stat_owner"] = (lambda: None), (lambda: (0, None))
        started, torn = [], []
        # observed by a record, not by self.fail, which main's catch-all would record and return (H4)
        ns["teardown"] = lambda *args, **kwargs: torn.append(args) or {}
        read_end, write_end = os.pipe()
        mine, theirs = [read_end], [write_end]  # each in a record from the moment it exists (GPT's seventy-eighth
        # review, F4); the write end main's to close until its own close of it takes effect
        unclosed: list[str] = []
        try:
            ns["os"] = os_closing_through(theirs)
            unclosed += close_all(mine)  # its write refused: EPIPE (Python ignores SIGPIPE)
            report = ns["main"](["reaper", str(write_end), "5", "case"], prctl=lambda option, *args: (0, 0),
                                popen=lambda argv: started.append(argv))
        finally:  # what main did not get to close, closed here (close_all: GPT's seventy-seventh review, F2; a close
            # of a number main had closed already could have closed another's)
            unclosed += close_all(mine) + close_all(theirs)
        self.assertEqual(unclosed, [], "the report pipe could not be closed")
        self.assertEqual((started, torn), ([], []), "the case started, or a teardown ran, though the first record was "
                                                    "refused")
        self.assertIn("BrokenPipeError", report["error"] or "")
        first, final = b'{"starting": true}\n', json.dumps({"case": 0, "reaped": [], "pending": [], "refused": {},
                                                             "no_children": True})
        failed = json.dumps({"error": "OSError(12)", "case": None, "reaped": [], "pending": [], "refused": {}})
        unavailable = json.dumps({"unavailable": "B3's reaper cannot become a subreaper: EPERM", "reaped": []})
        trapped = {"trap_works": True, "trap_probe": {"marker": "opened", "returncode": -int(signal.SIGSYS)}}
        for raw, hung, held, unstarted, unresolved, verdict in (
                (b"", None, None, "it ended with 1 and reported nothing", None, "B3 is inconclusive: B3's reaper"),
                (failed.encode(), None, None, "it failed: OSError(12)", None, "B3 is inconclusive"),
                (b"", 150.0, None, "it did not end within 150.0 s", None, "B3 is inconclusive"),
                (unavailable.encode(), None, None, None, None, "B3's reaper cannot become a subreaper"),
                (first, None, None, None, "reported nothing after it started its case", "B3's teardown is unresolved"),
                (first + failed.encode(), None, None, None, "B3's reaper failed: OSError(12)", "B3's teardown is"),
                (first, 150.0, None, None, "did not end within 150.0 s: what it held may run on", "B3's teardown is"),
                (b"", None, "case()'s pipes were still held", None, "case()'s pipes were still held", "B3's teardown"),
                (first + final.encode() + b"\n", None, None, None, None, None)):
            report = self.b3_reaper_report(raw, 1, hung, held)
            self.assertEqual(report["started"], raw.startswith(first), report)
            self.assertIn(unstarted or "", report["unstarted"] or "")
            self.assertEqual(bool(report["unstarted"]), bool(unstarted), report)
            self.assertIn(unresolved or "", report["unresolved"] or "")
            self.assertEqual(bool(report["unresolved"]), bool(unresolved), report)
            decided, why = self.b3_verdict(dict(trapped, timeout=["verified", ""], exit=["none-left", ""]), None,
                                           report)
            self.assertTrue((why or "").startswith(verdict) if verdict else why is None, (raw, why))
            self.assertEqual(decided, None if verdict is None else "skip" if "subreaper" in verdict else "fail")
            if report["unstarted"]:
                self.assertNotIn("teardown", why)
        # real reapers: one that ends before its first record, as one whose interpreter fails would, and one that ends
        # after it
        stand_in = [sys.executable, "-c", "pass"]
        reaper, _ = self.b3_reap(stand_in, limit=30, source="import sys; sys.exit(3)")
        self.assertEqual((reaper["started"], reaper["unresolved"]), (False, None), reaper)
        self.assertEqual(reaper["unstarted"],
                         "B3's reaper never started its case: it ended with 3 and reported nothing")
        self.assertEqual(self.b3_verdict({}, None, reaper), ("fail", f"B3 is inconclusive: {reaper['unstarted']}"))
        reaper, _ = self.b3_reap(stand_in, limit=30, source=("import os, sys\n"
                                                             "os.write(int(sys.argv[1]), b'{\"starting\": true}\\n')\n"
                                                             "sys.exit(3)\n"))
        self.assertEqual((reaper["started"], reaper["unstarted"]), (True, None), reaper)
        self.assertEqual(reaper["unresolved"],
                         "B3's reaper reported nothing after it started its case (it ended with 3)")
        self.assertEqual(self.b3_verdict({}, None, reaper)[0], "fail")

    def test_b3_runner_bounds_every_wait_after_its_deadline_and_closes_what_it_opened(self):
        # After its outer deadline (LIMIT + 30 s) the runner sends its reaper SIGKILL and waits for it only AFTER_KILL
        # s more: a kill that is refused, or one that returns while the reaper is not seen to end (an uninterruptible
        # wait), leaves B3's teardown unresolved and fails B3, in bounded time. The report pipe is read without
        # waiting for a writer not seen to end, and every descriptor the runner opened is closed. And the reaper's own
        # report is cut to fit a pipe's smallest buffer, so that writing it never waits on the runner (GPT's fiftieth
        # review, F2: the wait after the kill had no bound, a refused kill left the timeout's branch, and the report
        # pipe stayed open). Here the reaper is a fake process
        import io
        import threading
        import types

        made, ends = [], []  # ENDS: each fake reaper's stdout's and stderr's two ends, the test's, closed by it

        def fake(refuse=False, keep_writer=False):
            class Stuck:  # past the runner's deadline: SIGKILL does not end it, or is refused
                def __init__(self, argv, **kwargs):
                    self.args, self.returncode, self.waits, self.writer = argv, None, [], None
                    # its stdout and stderr: pipes of the test's (ENDS, from the moment they exist), their write ends
                    # held as a running process holds them, "partial" its output so far; read by b3_reap's own reads
                    # (read_pipes: GPT's seventy-eighth review, F2), and closed by close_pipes through file objects that
                    # leave the descriptors to the test (closefd=False)
                    ends.extend(os.pipe())
                    ends.extend(os.pipe())
                    os.write(ends[-3], b"partial")
                    self.stdout = io.FileIO(ends[-4], "rb", closefd=False)
                    self.stderr = io.FileIO(ends[-2], "rb", closefd=False)
                    if keep_writer:  # a writer of the report pipe not seen to end, which sent its first record: a
                        # child of the test's holding the pipe's write end (pass_fds), until the test ends it, not a
                        # duplicate in this process (GPT's seventy-seventh review, F5: os.dup, F_DUPFD_CLOEXEC, was
                        # a prerequisite a sandbox can refuse)
                        os.write(int(argv[4]), b'{"starting": true}\n')
                        self.writer = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                                       stdin=subprocess.PIPE, pass_fds=(int(argv[4]),))
                    made.append(self)

                def poll(self):
                    return None

                def kill(self):
                    if refuse:
                        raise PermissionError(errno.EPERM, "Operation not permitted")

                def wait(self, timeout=None):
                    self.waits.append(timeout)
                    if timeout is None:
                        raise AssertionError("an unbounded wait after the reaper's SIGKILL")
                    raise subprocess.TimeoutExpired(self.args, timeout)
            return Stuck

        def fds():  # this process's open descriptors: /dev/fd where there is no /proc (macOS, where this test runs
            # too: it counted 0 there, so a descriptor left open passed; the break test of 77f09aa, H10)
            return len(os.listdir("/proc/self/fd" if LINUX else "/dev/fd"))
        sigsys = -int(signal.SIGSYS)
        passing = {"trap_works": True, "trap_probe": {"marker": "opened", "returncode": sigsys},
                   "timeout": ["verified", ""], "exit": ["none-left", ""]}
        for refuse, keep_writer, text in (
                (False, False, "not seen to end within 0.2 s of its SIGKILL"),
                (True, False, "its SIGKILL was refused (PermissionError"),
                (False, True, "not seen to end within 0.2 s of its SIGKILL")):
            made.clear()
            before, done = fds(), []
            popen = fake(refuse, keep_writer)
            worker = threading.Thread(target=lambda done=done, popen=popen: done.append(
                self.b3_reap(["case"], limit=0.01, popen=popen, after_kill=0.2, margin=0.0)), daemon=True)
            worker.start()
            try:
                worker.join(10)
                in_time, stuck = bool(done), made[0]
            finally:  # the writer ends only now (end_child): b3_reap returned without waiting for it; then the fake
                # reaper's pipes, the test's own (close_all)
                ended = [problem for each in made if each.writer is not None for problem in end_child(each.writer)[1]]
                ended += close_all(ends)
            worker.join(10)
            self.assertEqual(ended, [], "the test's writer of the report pipe was not ended as it must be")
            self.assertTrue(in_time, f"b3_reap took over 10 s (a wait without a bound): {refuse, keep_writer}")
            reaper, output = done[0]
            self.assertIn(text, reaper["unresolved"] or "", reaper)
            self.assertEqual((reaper["started"], reaper["unstarted"]), (keep_writer, None), reaper)
            self.assertEqual(output, "partial")
            # two kills, each followed by a bounded wait, whatever each answered (kill_and_reap: GPT's seventy-seventh
            # review, F1, a refused kill no longer ends the teardown before its reap)
            self.assertEqual(stuck.waits, [0.2, 0.2])
            self.assertEqual((stuck.stdout.closed, stuck.stderr.closed), (True, True))
            self.assertEqual(fds(), before, "a descriptor of the runner's left open")
            decided, why = self.b3_verdict(passing, None, reaper)
            self.assertEqual(decided, "fail", why)
            self.assertIn("B3's teardown is unresolved: B3's reaper did not end within 0.01 s", why)
        # an unavailable prerequisite with a reaper not seen to end is no skip
        self.assertEqual(self.b3_verdict({}, None, {"unavailable": "x", "unresolved": "y"}),
                         ("fail", "B3's teardown is unresolved: y (B3 would have skipped: x)"))
        # the reaper's report: cut to fit a pipe's smallest buffer, written without waiting, on a pipe nobody reads
        ns = {"__name__": "b3_reaper"}
        exec(B3_REAPER, ns)
        ns["own_view"], ns["proc_stat_owner"] = (lambda: None), (lambda: (0, None))
        ns["teardown"] = lambda until, clock: {
            "reaped": list(range(100000, 200000)), "pending": list(range(1000)), "no_children": False,
            "refused": {pid: "PermissionError(1, 'Operation not permitted')" * 5 for pid in range(1000)},
            "unreadable": {pid: "PermissionError(13, 'denied')" for pid in range(1000)}}
        ended = types.SimpleNamespace(poll=lambda: 0, returncode=0)
        done = []

        def run_main(write_end, read_end):  # in a thread of its own: a write that waits on the pipe is seen
            worker = threading.Thread(target=lambda: done.append(ns["main"](
                ["reaper", str(write_end), "5", "case"], prctl=lambda option, *args: (0, 0),
                popen=lambda argv: ended)), daemon=True)
            worker.start()
            worker.join(10)
            if not done:
                os.set_blocking(read_end, False)
                while True:  # let the writer go, then fail
                    try:
                        os.read(read_end, 65536)
                    except BlockingIOError:
                        break
                worker.join(10)
        # the report read only once its write end is shown closed, and within a deadline (reaper_report: GPT's
        # seventy-eighth review, F3)
        _, raw, unclosed = self.reaper_report(ns, run_main)
        lines = raw.splitlines()
        self.assertEqual(unclosed, [], "the report pipe could not be closed")
        self.assertTrue(done, "the reaper's report waited on a pipe nobody read")
        self.assertEqual(lines[0], b'{"starting": true}')
        sent = json.loads(lines[1])
        self.assertLessEqual(len(lines[1]), 4000)
        self.assertEqual((len(sent["reaped"]), sent["reaped_count"], len(sent["refused"]), sent["refused_count"],
                          sent["unreadable_count"], sent["no_children"]), (50, 100000, 10, 1000, 1000, False))
        self.assertIn("still B3's reaper's children", self.b3_reaper_report(b"\n".join(lines), 0)["unresolved"])
        # a map missing, None or of another type is sent as it is, never as a clean empty one (GPT's seventy-seventh
        # review, F3), and b3_unclean names it
        lists = {"reaped": [], "pending": [], "refused": {}}
        self.assertNotIn("unreadable", json.loads(ns["capped"](lists)))
        # GPT's seventy-eighth review, F5: the cut kept the first ten pids, and dropped a key after them that is no
        # pid's, so the map read as clean. Every such key is now kept, ahead of the pids, and named; and a field whose
        # value is not of its clean one's type (1 for True) is not clean either
        clean = {"started": True, "no_children": True}
        for bad in ("census", "/proc", "nine", None):
            unreadable = {**{pid: "PermissionError(13, 'denied')" for pid in range(1, 12)}, bad: "failed"}
            sent = json.loads(ns["capped"](dict(lists, unreadable=unreadable)))
            self.assertEqual((len(sent["unreadable"]), sent["unreadable_count"], sent["unreadable_invalid"]),
                             (10, 12, [repr(bad)]), sent)
            self.assertIn(bad if isinstance(bad, str) else repr(bad), sent["unreadable"], sent)
            self.assertEqual(set(self.b3_unclean(dict(sent, **clean))), {"unreadable", "unreadable_invalid"}, sent)
        sent = json.loads(ns["capped"](dict(lists, unreadable={})))
        self.assertEqual(self.b3_unclean(dict(sent, **clean)), {}, sent)
        self.assertEqual(set(self.b3_unclean(dict(sent, started=1, no_children=1))), {"started", "no_children"}, sent)
        for value in (None, "x"):
            sent = json.loads(ns["capped"](dict(lists, unreadable=value)))
            self.assertEqual(self.b3_unclean(dict(sent, started=True, no_children=True)), {"unreadable": value}, sent)

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_b3_reaper_keeps_its_children_whatever_sigchld_it_inherits(self):
        # B3's reaper, started by a runner that ignores SIGCHLD (a launcher's SIG_IGN survives exec) and by one that
        # does not: it sets SIGCHLD to its default first, so its children stay its own until it reaps them. A stand-in
        # case leaves a sleeper in a session of its own, then ends by SIGSYS, as a trap ends B3's case: the reaper
        # reports -31 and reaps the sleeper (the break test of 1a06ad7, H1: with SIGCHLD ignored, the case's status
        # read 0, and the kernel released each child at its exit, so a teardown kill could reach a process that took
        # its pid)
        stand_in = ("import os, signal, subprocess\n"
                    "p = subprocess.Popen(['sleep', '20'], start_new_session=True)\n"
                    "print(p.pid, flush=True)\n"
                    "signal.signal(signal.SIGSYS, signal.SIG_DFL)  # whatever its launcher left (the class audit of\n"
                    "signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGSYS})  # GPT's fifty-second review, F3)\n"
                    "os.kill(os.getpid(), signal.SIGSYS)\n")
        original = signal.getsignal(signal.SIGCHLD)
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())
        try:
            for disposition in (signal.SIG_IGN, signal.SIG_DFL):
                signal.signal(signal.SIGCHLD, disposition)
                # and SIGSYS blocked, as a launcher may leave it: the stand-in must make it deliverable itself
                signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGSYS})
                try:
                    reaper, output = self.b3_reap([sys.executable, "-c", stand_in], limit=30)
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
                signal.signal(signal.SIGCHLD, original)
                self.b3_skip_unavailable(reaper)
                sleeper = int(output.split()[0])
                self.assertEqual((reaper["case"], reaper["sigchld_ignored"]),
                                 (-int(signal.SIGSYS), disposition == signal.SIG_IGN), reaper)
                self.assertIn(sleeper, reaper["reaped"], reaper)
                self.assertEqual((reaper["no_children"], reaper["unresolved"]), (True, None), reaper)
                why = self.b3_verdict({}, None, reaper, output)[1]
                self.assertTrue(why.startswith("B3's case ended with -31, not 0"), why)
        finally:
            signal.signal(signal.SIGCHLD, original)

    @unittest.skipUnless(LINUX, "/proc is Linux")
    def test_b3_reaper_reads_its_own_status_under_any_name(self):
        # B3's reaper's own_view, run for real in a process that renames itself to a name that is not UTF-8 (its
        # /proc/self/status shows the name as it is): it answers as it did before the rename, whatever that answer is
        # (None in its own PID view, a reason in another's), and the rename is shown done before it counts (GPT's
        # fifty-second review, F4: the check expected None on any Linux, and did not see that the name changed)
        code = (B3_REAPER.split('\nif __name__ == "__main__":')[0]
                + "\nbefore = own_view()\n"
                  "rc = ctypes.CDLL(None, use_errno=True).prctl(15, b'\\xffx', 0, 0, 0)\n"
                  "name = [line for line in open('/proc/self/status', 'rb').read().splitlines()\n"
                  "        if line.startswith(b'Name:')]\n"
                  "print('RENAMED', json.dumps({'before': before, 'rc': rc, 'errno': ctypes.get_errno(),\n"
                  "                  'renamed': name == [b'Name:\\t\\xffx'], 'after': own_view()}))\n")
        ran = run_bounded([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60,
                             check=False)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        answer = re.fullmatch(r"RENAMED (\{.*\})\n", ran.stdout)  # its whole stdout, one line (GPT's fifty-fifth review)
        if not answer:
            self.fail(f"the renamed process gave no answer it knows: {ran.stdout[-300:]!r}, {ran.stderr[-300:]!r}")
        seen = json.loads(answer.group(1))
        self.renamed_or_skip(seen["rc"], seen["errno"], seen["renamed"], f"this process ({seen})",
                             "own_view's real read of such a name")
        self.assertEqual(seen["after"], seen["before"], seen)

    def renamed_or_skip(self, rc: int, err: int, shown: bool, who: str, what: str) -> None:
        """A rename to a name that is not UTF-8, by prctl's answer (RC, ERRNO) and whether /proc then SHOWN the name:
        done (RC 0, the name shown), the test goes on; refused (RC -1 with an errno), or not done though prctl answered
        0 (/proc, which the test reads, is the check), a skip that says WHAT is not exercised; any other answer, a
        failure (GPT's fifty-fifth review's class audit: any answer but a rename shown done skipped)."""
        if rc == 0 and shown:
            return
        if (rc == -1 and err) or (rc == 0 and not shown):
            self.skipTest(f"{who} could not take a name that is not UTF-8 (prctl {rc}, errno {err}, the name "
                          f"{'shown' if shown else 'not shown'} in /proc): {what} is not exercised here")
        self.fail(f"{who}'s rename gave no answer that prctl gives: {rc}, errno {err}")

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_b3_reaper_reads_any_name_proc_shows(self):
        # A process's name (comm) is any 15 bytes, and /proc/<pid>/stat shows it as they are. A stand-in for B3's case
        # leaves a sleeper in a session of its own whose name is not UTF-8: B3's reaper still reaps it, and ends with
        # no child left (the break test of 1a06ad7, H2: its census read stat as UTF-8 text and raised, so the
        # teardown ended and the sleeper ran on; any process in its PID view with such a name was enough)
        named = ("import ctypes, time\n"  # the sleeper: renamed, and saying what its stat shows (GPT's fifty-second
                 "libc = ctypes.CDLL(None, use_errno=True)\n"  # review, F4's class: a rename refused left it ASCII,
                 "rc = libc.prctl(15, b'\\xffleft', 0, 0, 0)\n"  # and the test passed unexercised)
                 "stat = open('/proc/self/stat', 'rb').read()\n"
                 "print('NAMED', rc, ctypes.get_errno(), stat[stat.index(b'(') + 1:stat.rindex(b')')].hex(), "
                 "flush=True)\n"
                 "time.sleep(20)\n")
        stand_in = ("import subprocess, sys\n"
                    "p = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdout=subprocess.PIPE, "
                    "stdin=subprocess.DEVNULL, start_new_session=True, text=True)\n"
                    "line = p.stdout.readline()\n"
                    "p.stdout.close()\n"
                    "print('SLEEPER', p.pid, line.strip(), flush=True)\n")
        reaper, output = self.b3_reap([sys.executable, "-c", stand_in, named], limit=30)
        self.b3_skip_unavailable(reaper)
        # the run and its teardown first, whatever the rename did: a skip below hides neither (GPT's fifty-third
        # review, P2: with the rename refused, a report that named the sleeper reaped skipped, an unresolved one too)
        self.assertEqual((reaper["error"], reaper["case"], reaper["no_children"], reaper["unresolved"]),
                         (None, 0, True, None), reaper)
        # then its answer, the stand-in's whole output in one line (GPT's fifty-fifth review's class audit)
        answer = re.fullmatch(r"SLEEPER (\d+) NAMED (-?\d+) (\d+) ((?:[0-9a-f]{2})*)\n", output)
        if not answer:
            self.fail(f"the stand-in gave no answer it knows: {output[-300:]!r}")
        sleeper, rc, err, name = (int(answer.group(1)), int(answer.group(2)), int(answer.group(3)),
                                  bytes.fromhex(answer.group(4)))
        self.assertIn(sleeper, reaper["reaped"], reaper)
        self.renamed_or_skip(rc, err, name == b"\xffleft", f"the sleeper (its stat shows {name!r})",
                             "the census's read of such a name")

    @unittest.skipUnless(LINUX, "the report is read by polling its pipe")
    def test_b3_reapers_report_is_read_only_once_its_writer_is_shown_closed(self):
        """GPT's seventy-eighth review, F3: the own-view test closed the report's write end (close_all) and then read
        the report to its end, so a write end whose every close was refused, kept open, held that read for ever, and
        no failure was reached. reaper_report now reads only once the write end is shown closed, and within a deadline
        (read_to_end). Here B3's reaper's main reports an unavailable prerequisite (its subreaper refused) and closes
        its report's write end through a stand-in: refused once (transient: the test's own close of it takes effect,
        and the report is read, the refusal named), and refused every time (persistent: no end of file can come;
        reaper_report must fail at once, naming the refusals, with its read end closed, and the write end kept for the
        run's teardown). Each in a thread of its own, joined within 15 s; the write end the persistent row kept is then
        closed for real, and no descriptor is left."""
        import threading
        ns = {"__name__": "b3_reaper"}
        exec(B3_REAPER, ns)
        ns["own_view"], ns["proc_stat_owner"] = (lambda: None), (lambda: (0, None))

        def call(write_end, read_end):  # its subreaper refused: it reports that, and closes its report descriptor
            return ns["main"](["reaper", str(write_end), "5", "case"], popen=lambda argv: None,
                              prctl=lambda option, *args: (-1, errno.EPERM) if option == 36 else (0, 0))
        for row, refusals in (("refused once", 1), ("refused every time", None)):
            with self.subTest(row=row):
                calls: list[int] = []

                def close(fd: int, calls=calls, refusals=refusals) -> None:  # before close(2), as a filter refuses it
                    calls.append(fd)
                    if refusals is None or len(calls) <= refusals:
                        raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
                    os.close(fd)
                before, fds, done = list(UNCLOSED), len(os.listdir("/proc/self/fd")), []

                def run(done=done, close=close) -> None:
                    try:
                        done.append(self.reaper_report(ns, call, close=close, seconds=5.0))
                    except AssertionError as e:
                        done.append(e)
                worker = threading.Thread(target=run, daemon=True)
                worker.start()
                worker.join(15)
                kept = [fd for fd in UNCLOSED if fd not in before]
                try:
                    self.assertTrue(done, "reaper_report waited for an end of file that could not come")
                    if refusals:
                        _, sent, failures = done[0]
                        self.assertIn("cannot become a subreaper", sent.decode())
                        self.assertEqual(len(failures), 1, failures)
                        self.assertIn("'s close was refused (PermissionError(1, ", failures[0])
                        self.assertEqual(kept, [], "a write end its own retry closed was kept")
                    else:
                        said = str(done[0])
                        self.assertIsInstance(done[0], AssertionError, said)
                        self.assertIn("the report pipe's write end could not be shown closed", said)
                        self.assertEqual(said.count("'s close was refused (PermissionError(1, "), 3, said)
                        self.assertEqual(len(kept), 1, "the write end still open was not kept for the run's teardown")
                finally:  # the write end kept open, closed for real: a read still waiting on it would end with it
                    for fd in kept:
                        UNCLOSED.remove(fd)
                    leftover = close_all(kept)
                    worker.join(10)
                self.assertEqual(leftover, [])
                self.assertEqual(len(os.listdir("/proc/self/fd")), fds, "a descriptor of the report pipe was left open")

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_b3_reaper_tears_down_whatever_ends_its_wait(self):
        # Once B3's reaper has started its case, it ends the case and runs its teardown on every way out: an error or
        # a KeyboardInterrupt in its wait (here its clock, its own), and, run for real, SIGINT (as Ctrl-C sends it to
        # the group) and SIGTERM to the reaper while a stand-in case waits, having left a sleeper in a session of its
        # own: the sleeper is reaped, and nothing is left (the break test of 1a06ad7, H5: either signal ended the
        # reaper with no teardown, and the sleeper ran on)
        import types
        ns = {"__name__": "b3_reaper"}
        exec(B3_REAPER, ns)
        ns["own_view"], ns["proc_stat_owner"] = (lambda: None), (lambda: (0, None))
        refused = "PermissionError(1, 'Operation not permitted')"
        # how the wait ends (interrupted at the clock's third reading, or past the case's limit at it), and what of the
        # case's own cleanup is refused: never the teardown, and the first error stays first (GPT's fifty-second
        # review, F1: a refused kill, poll or wait of the case raised out of the finally before the teardown)
        for ends, refuse, killed, error, cleanup in (
                ("interrupt", None, 1, "KeyboardInterrupt()", []),
                ("interrupt", "kill", 0, "KeyboardInterrupt()", [refused]),
                ("interrupt", "poll", 0, "KeyboardInterrupt()", [refused]),
                ("interrupt", "wait", 1, "KeyboardInterrupt()", [refused]),
                ("limit", "kill", 0, refused, [refused])):
            torn = []
            ns["teardown"] = lambda until, clock, torn=torn: torn.append(until) or {
                "reaped": [7], "pending": [], "refused": {}, "unreadable": {}, "no_children": True}
            case = types.SimpleNamespace(returncode=None, killed=0)
            calls = []

            def poll(case=case, refuse=refuse, calls=calls):
                if refuse == "poll" and len(calls) >= 3:  # once the wait has ended
                    raise PermissionError(errno.EPERM, "Operation not permitted")
                return case.returncode

            def wait(timeout=None, case=case, refuse=refuse):
                if refuse == "wait":
                    raise PermissionError(errno.EPERM, "Operation not permitted")
                return case.returncode

            def kill(case=case, refuse=refuse):
                if refuse == "kill":
                    raise PermissionError(errno.EPERM, "Operation not permitted")
                case.killed += 1
                case.returncode = -int(signal.SIGKILL)
            case.poll, case.wait, case.kill = poll, wait, kill

            def clock(calls=calls, ends=ends):
                calls.append(1)
                if len(calls) == 3 and ends == "interrupt":
                    raise KeyboardInterrupt()
                return 1000.0 if len(calls) >= 3 else 0.0
            saved = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
            read_end, write_end = os.pipe()
            mine, theirs = [read_end], [write_end]  # each in a record from the moment it exists; the write end main's
            # to close (os_closing_through), one it did not close closed here (GPT's seventy-eighth review, F4)
            try:
                ns["os"] = os_closing_through(theirs)
                report = ns["main"](["reaper", str(write_end), "60", "case"], prctl=lambda option, *args: (0, 0),
                                    popen=lambda argv, case=case: case, clock=clock)
            finally:  # each step on its own, each failure collected (the audit of GPT's seventy-sixth review, F1; its
                # seventy-seventh: a refused restore of the first handler skipped the second)
                ns["os"] = os
                unrestored = restore_handlers(saved)  # the reaper ignores both once its wait ends; not this runner
                unrestored += [f"its report pipe: {problem}" for problem in close_all(mine) + close_all(theirs)]
            self.assertEqual(unrestored, [], "this runner's handlers or descriptor were not restored")
            self.assertEqual((case.killed, len(torn), report["error"], report["cleanup_errors"], report["no_children"]),
                             (killed, 1, error, cleanup, True), (ends, refuse, report))
            self.assertIn(f"B3's reaper failed: {error}", self.b3_unresolved(report))
            if cleanup:
                self.assertIn(f"; and its cleanup: {[refused]}", self.b3_unresolved(report))
        # Run for real through this runner's own bounded b3_reap (its deadlines, its bounded wait after a kill, every
        # descriptor closed): the stand-in case signals its parent, the reaper, itself (B3_SIGNALLING_CASE), so that no
        # read waits for it to be ready; and one that never signals, held past the reaper's limit, is ended there (GPT's
        # fifty-second review, F2: this test's own readline, wait and close bypassed those bounds)
        stand_in = self.b3_signalling_case

        def launcher(defaults):  # b3_reap's popen: with DEFAULTS, the reaper gets SIGINT and SIGTERM at their default,
            # unblocked, whatever this runner's launcher left (GPT's fifty-second review, F3: a launcher that ignores
            # SIGINT, as a background shell job's does, made the SIGINT row fail with nothing wrong); otherwise as is
            reset = ("import os, signal, sys\n"  # then the reaper itself, by exec: the same process, its fds kept
                     "for number in (signal.SIGINT, signal.SIGTERM):\n"
                     "    signal.signal(number, signal.SIG_DFL)\n"
                     "signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})\n"
                     "os.execv(sys.argv[1], sys.argv[1:])\n")
            return lambda argv, **kwargs: subprocess.Popen(
                [sys.executable, "-I", "-c", reset, *argv] if defaults else argv, **kwargs)
        # Each row: the signal the case sends, the error it must raise in the reaper, the reaper's limit, the case's
        # wait, and whether the reaper gets the two signals at their default. The last row is the control under a
        # launcher that ignores and blocks both: the reaper keeps that (its ordinary use), so SIGINT does not end it,
        # and the case's own end leads to the teardown
        rows = ((signal.SIGINT, "KeyboardInterrupt", 30, 30, True), (signal.SIGTERM, "SystemExit", 30, 30, True),
                (0, None, 2, 30, True), (signal.SIGINT, None, 30, 3, False))
        both = {signal.SIGINT, signal.SIGTERM}
        for inherited in (False, True):  # this runner as it is, and under a launcher that ignores and blocks both
            saved = {number: signal.getsignal(number) for number in both}
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, both if inherited else set())
            try:
                if inherited:
                    for number in both:
                        signal.signal(number, signal.SIG_IGN)
                for number, error, limit, wait, defaults in rows:
                    if not (defaults or inherited):
                        continue
                    started = time.monotonic()
                    reaper, output = self.b3_reap([sys.executable, "-c", stand_in, str(int(number)), str(wait)],
                                                  limit=limit, popen=launcher(defaults), source=self.b3_reaper_source)
                    self.b3_skip_unavailable(reaper)
                    sleeper = int(output.split()[0])
                    said = [e["result"] for e in self.b3_case_results(output)]
                    # what the case left, and the reaper's teardown, shown first, before anything else is read
                    self.assertIn(sleeper, reaper.get("reaped", []), (inherited, reaper))
                    self.assertIs(reaper.get("no_children"), True, (inherited, reaper))
                    self.assertLess(time.monotonic() - started, limit + 15, (inherited, reaper))
                    refusal = self.b3_case_refusal(said) if number and reaper.get("error") is None else None
                    if refusal is not None:  # its pidfd call missing, or refused here (EPERM, ENOSYS), in one of the
                        # exact transcripts of a refusal (b3_case_refusal), its reaper not signalled: the signal rows'
                        # unmet prerequisite, once the case is shown to have ended with 0 and the teardown clean,
                        # nothing refused: a skip, or a failure with HOLDSHORT_REQUIRE_SECCOMP=1 (GPT's seventy-third
                        # review, F5; its seventy-fourth, F2: a send refused, after "sending", failed the row)
                        self.assertEqual((reaper.get("case"), reaper.get("unresolved"), self.b3_unclean(reaper)),
                                         (0, None, {}), output)
                        self.pidfds_unusable(f"B3's stand-in case could not signal its reaper through a pidfd here: "
                                             f"{refusal}")
                    # Then each row's own outcome, each part on its own, so that each fails with its own reason
                    # (GPT's seventy-fourth review, F3: a refused cleanup kill, recovered, and a refusal said after
                    # "sending", passed): the case's transcript; the reaper's error, that alone; its teardown clean
                    # (every field B3_CLEAN names, b3_unclean, as on the prerequisite's path above: GPT's seventy-fifth
                    # review, F3, a refused wait, recovered, passed; and nothing unresolved but that error: no outer
                    # timeout, no held pipes); and how the case ended
                    allowed = {"none": [["none: no signal asked"]], "error": [["sending"], ["sending", "signalled"]],
                               "control": [["sending", "signalled"]]}["none" if not number else "error" if error
                                                                      else "control"]
                    expected = {"KeyboardInterrupt": "KeyboardInterrupt()",
                                "SystemExit": f"SystemExit('ended by signal {int(signal.SIGTERM)}')"}.get(error)
                    clean = {"unclean": self.b3_unclean(reaper), "unresolved": reaper.get("unresolved")}
                    self.assertIn(said, allowed, f"the stand-in case's transcript is not one this row allows: {output}")
                    self.assertEqual(reaper.get("error"), expected,
                                     f"the reaper's error is not only the one this row expects: {reaper}")
                    self.assertEqual(clean, {"unclean": {},
                                             "unresolved": f"B3's reaper failed: {expected}" if expected else None},
                                     f"the reaper's teardown is not shown clean: {reaper}")
                    if not number:  # no signal asked: the case, past the reaper's limit, ended there by its kill
                        self.assertEqual((reaper.get("case"), reaper.get("stalled")), (-int(signal.SIGKILL), True),
                                         f"the case did not end as this row expects: {reaper}")
                    elif not error:  # the control, a reaper that keeps the signal ignored: its case, having sent it,
                        # ended on its own with 0 (GPT's seventy-third review, F5: a case that sent nothing, or ended
                        # otherwise, passed)
                        self.assertEqual((reaper.get("case"), reaper.get("stalled")), (0, False),
                                         f"the case did not end as this row expects: {reaper}")
            finally:  # each restore on its own, each failure collected (GPT's seventy-seventh review)
                unrestored = restore_handlers(saved)
                try:
                    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
                except (OSError, ValueError) as e:
                    unrestored.append(f"the signal mask: {e!r}")
            self.assertEqual(unrestored, [], "this runner's signal handlers or mask were not restored")

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_b3_tests_skip_only_once_their_reapers_run_is_shown_clean(self):
        # Each B3 test that can skip after a real run of B3's reaper shows that run clean first: a skip hides no
        # teardown, no case status and no error of the reaper's (GPT's fifty-third review, P2: with its sleeper's
        # rename refused, the name test skipped on any report that named the sleeper reaped, an unresolved teardown
        # too; and its class audit: every test skipped on an unavailable prerequisite, a reaper not seen to end too).
        # Each runs here with b3_reap answering a report of the reaper's as b3_reap makes it; only a clean one skips.
        # Whatever each would ask of this runner before its run is answered here too, the same on any runner, and
        # each report and each answer is shown taken (GPT's fifty-fourth review, F1: where a sandbox refused this
        # runner's PR_SET_CHILD_SUBREAPER, the ends-what test skipped before its run, and so took no report: its
        # clean row passed for that, and the others failed)
        import ctypes
        from unittest import mock

        class Libc:  # this runner's own subreaper setting, as the ends-what test reads and sets it, here the test's
            def __init__(self):
                self.calls, self.setting = [], 0

            def prctl(self, option, arg, *rest):
                self.calls.append(option)
                if option == 37:  # PR_GET_CHILD_SUBREAPER, into the int that arg points to
                    arg._obj.value = self.setting
                elif option == 36:  # PR_SET_CHILD_SUBREAPER
                    self.setting = arg
                else:
                    raise AssertionError(f"prctl {option} was not expected here")
                return 0
        base = {"unavailable": None, "error": None, "dumpable": None, "proc_owner": None, "case": None,
                "stalled": False, "reaped": [], "pending": [], "refused": {}, "unreadable": {}, "no_children": False,
                "sigchld_ignored": None, "cleanup_errors": []}

        def report(records, returncode=0, **kwargs):
            return self.b3_reaper_report(b"".join(json.dumps(record).encode() + b"\n" for record in records),
                                         returncode, **kwargs)

        def outcome(name, reaper, output=""):  # how the test NAME ends with b3_reap answering (REAPER, OUTPUT),
            # how many times b3_reap was asked, and the prctl options it asked of this runner
            test, asked, libc = type(self)(name), [], Libc()
            test.b3_reap = lambda *args, **kwargs: asked.append(args) or (json.loads(json.dumps(reaper)), output)
            result = DrivenRows(test)
            with mock.patch.dict(os.environ), mock.patch.object(ctypes, "CDLL", lambda *args, **kwargs: libc):
                os.environ.pop("HOLDSHORT_REQUIRE_SECCOMP", None)  # a skip is a skip here, whatever this run requires
                test.run(result)
            kind = self.driven_outcome(result)  # its one row (GPT's sixty-second and sixty-third reviews)
            if kind not in ("pass", "skip", "fail"):
                reasons = " | ".join(str(entry[1])[-500:] for entry in result.errors + result.failures)
                return f"{kind}: {reasons}", len(asked), libc.calls
            return kind, len(asked), libc.calls
        missing = dict(base, unavailable="B3's reaper cannot become a subreaper: Operation not permitted")
        sleeper = 4242
        torn = dict(base, case=0, dumpable=0, proc_owner=0, reaped=[4241, sleeper], no_children=True)
        left = dict(torn, no_children=False, pending=[4243])  # still the reaper's child at its deadline
        renamed = f"SLEEPER {sleeper} NAMED 0 0 " + b"\xffleft".hex() + "\n"
        refused = f"SLEEPER {sleeper} NAMED -1 1 " + b"python3".hex() + "\n"
        clean, unresolved = report([{"starting": True}, torn]), report([{"starting": True}, left])
        self.assertEqual((clean["unresolved"], bool(unresolved["unresolved"])), (None, True), (clean, unresolved))
        census = "test_b3_reaper_reads_any_name_proc_shows"
        # and only an answer it knows decides (GPT's fifty-fifth review's class audit): its whole output one line, and
        # a refusal with an errno, or a rename /proc does not show
        for reaper, output, expected in ((clean, renamed, "pass"), (clean, refused, "skip"),
                                         (unresolved, renamed, "fail"), (unresolved, refused, "fail"),
                                         (clean, f"SLEEPER {sleeper} NAMED 0 0 " + b"python3".hex() + "\n", "skip"),
                                         (clean, "startup diagnostic\n" + renamed, "fail"),
                                         (clean, renamed.strip(), "fail"), (clean, "unexpected output\n", "fail"),
                                         (clean, f"SLEEPER {sleeper} NAMED -1 0 " + b"python3".hex() + "\n", "fail"),
                                         (clean, f"SLEEPER {sleeper} NAMED 1 0 " + b"python3".hex() + "\n", "fail")):
            self.assertEqual(outcome(census, reaper, output), (expected, 1, []), (reaper, output))
        # an unavailable prerequisite skips only a reaper seen to end, with case()'s pipes released, that started
        # nothing: one not seen to end after its SIGKILL, or with the pipes still held, fails each test
        unended = report([missing], None, hung=32, unended="B3's reaper did not end within 32 s, nor within 10 s of "
                                                         "its SIGKILL: it and what it held may run on")
        held = report([missing], 0, held="case()'s pipes were still held once B3's reaper ended: something the "
                                         "case left runs on")
        # (the ends-what test reads this runner's setting, sets it as it was, and sets it back)
        for name, prctls in (("test_b3_reaper_ends_what_its_case_leaves_and_leaves_the_runner_as_it_was", [37, 36, 36]),
                             ("test_b3_reaper_keeps_its_children_whatever_sigchld_it_inherits", []), (census, []),
                             ("test_b3_reaper_tears_down_whatever_ends_its_wait", [])):
            for reaper, expected in ((report([missing]), "skip"), (unended, "fail"), (held, "fail")):
                self.assertEqual(outcome(name, reaper), (expected, 1, prctls), (name, reaper))
        # and B3 itself, whose skip is b3_verdict's: a report that names an unavailable prerequisite, and a started
        # case, a status, an error or a child reaped, is no skip
        self.assertEqual(self.b3_verdict({}, None, report([missing])), ("skip", missing["unavailable"]))
        for extra in ({"started": True}, {"case": 0}, {"error": "OSError(5, 'Input/output error')"},
                      {"reaped": [41]}, {"pending": [41]}, {"cleanup_errors": ["x"]}, {"stalled": True}):
            self.assertEqual(self.b3_verdict({}, None, dict(report([missing]), **extra))[0], "fail", extra)

    def test_b3_verdict_puts_an_unresolved_teardown_after_what_was_seen(self):
        # B3's verdict with its reaper's report (b3_verdict): a reaper that cannot run skips B3; a case that ended with
        # a status other than 0 fails it; then b3_decision; then an unresolved teardown fails B3, after any failure
        # seen before it, which stays first (GPT's forty-ninth review, F2). What the reaper reaped, B3's own
        # children's leavings in its probes, does not decide B3, and is named in a failure or a skip (8abb248: it
        # failed 20 runs that pass)
        sigsys = -int(signal.SIGSYS)
        trapped = {"trap_works": True, "trap_probe": {"marker": "opened", "returncode": sigsys}}
        went_through = {"trap_works": False, "trap_probe": {"marker": "opened", "returncode": 0}}
        passing = dict(trapped, timeout=["verified", ""], exit=["none-left", ""])
        clean = {"case": 0, "stalled": False, "reaped": [], "pending": [], "refused": {}, "unresolved": None}
        unresolved = dict(clean, pending=[41], unresolved="still B3's reaper's children at its 10 s deadline: [41]")
        self.assertEqual(self.b3_verdict(passing, None, clean), (None, None))
        self.assertEqual(self.b3_verdict(passing, None, dict(clean, reaped=[41])), (None, None))
        for r, stalled, reaper, output, verdict, texts in (
                (dict(trapped, cleanup_unusable="waitid refused"), None, dict(clean, reaped=[41]), "", "skip",
                 ["B3's case cannot run the cleanup B3 checks: waitid refused", "reaped what its case left: [41]"]),
                ({}, None, {"unavailable": "B3's reaper cannot become a subreaper: EPERM"}, "", "skip",
                 ["B3's reaper cannot become a subreaper"]),
                (went_through, None, unresolved, "", "fail",
                 ["the trapping filter is installed, but pidfd_send_signal succeeded under it",
                  "; and B3's teardown is unresolved: still B3's reaper's children"]),
                (passing, None, unresolved, "", "fail", ["B3's teardown is unresolved: still"]),
                (dict(trapped, cleanup_unusable="waitid refused"), None, unresolved, "", "fail",
                 ["B3's teardown is unresolved", "(B3 would have skipped: B3's case cannot run the cleanup"]),
                (trapped, None, dict(clean, case=sigsys), "the output", "fail",
                 [f"B3's case ended with {sigsys}, not 0: the output"]),
                (passing, None, dict(clean, case=None), "", "fail", ["B3's reaper reported no status for its case"]),
                (went_through, None, dict(unresolved, case=None), "", "fail",  # no status: what was seen first
                 ["the trapping filter is installed, but pidfd_send_signal succeeded under it",
                  "; and B3's teardown is unresolved"]),
                (trapped, None, dict(unresolved, case=sigsys), "", "fail",
                 [f"B3's case ended with {sigsys}, not 0", "; and B3's teardown is unresolved"]),
                (trapped, "its case did not finish within its reaper's 120 s", dict(clean, case=-9, stalled=True), "",
                 "fail", ["B3 is inconclusive: its case did not finish"])):
            decided, why = self.b3_verdict(r, stalled, reaper, output)
            self.assertEqual(decided, verdict, (r, reaper, why))
            for text in texts:
                self.assertIn(text, why)
            # what came first stays first, in every row: a skip's too (the coordinator's audit after GPT's sixty-second
            # review: skips were exempt, as one row's first text was not its reason's start)
            self.assertTrue(why.startswith(texts[0]), why)

    def test_b3_decision_keeps_what_was_seen_and_fails_an_inconclusive_preflight(self):
        # B3's verdict on its case's report (b3_decision), in its order (the owner's decision of 2026-12-09, after a
        # brainstorm with GPT): an observed trap-control failure, then an observed cleanup failure, fail B3 whatever
        # came after either; a stall (case()'s timeout) or an inconclusive preflight fails it next, saying what was
        # seen; only an identified unavailable prerequisite skips it. A missing acknowledgement skipped B3 since GPT's
        # forty-seventh review. And a stalled case's last whole report is read from its output (b3_last_report)
        sigsys = -int(signal.SIGSYS)
        trapped = {"trap_works": True, "trap_probe": {"marker": "opened", "returncode": sigsys}}
        went_through = {"trap_works": False, "trap_probe": {"marker": "opened", "returncode": 0}}
        early = {"trap_works": False, "trap_probe": {"marker": "", "returncode": sigsys}}
        passing = dict(trapped, timeout=["verified", ""], exit=["none-left", ""])
        stall = "its case did not finish within case()'s 120 s"
        self.assertEqual(self.b3_decision(passing), (None, None))
        for seen, stalled, verdict, text in (
                (went_through, stall, "fail", "succeeded under it"),  # seen, then a stall: still the failure seen
                (dict(went_through, preflight_inconclusive="x"), None, "fail", "succeeded under it"),
                (dict(went_through, cleanup_unusable="x"), None, "fail", "succeeded under it"),
                (early, stall, "fail", "traps another call"),
                (dict(trapped, timeout=["failed", "left"]), stall, "fail",
                 "timeout cleanup reported ['failed', 'left']"),
                (dict(passing, exit=["failed", "left"]), None, "fail", "exit cleanup reported ['failed', 'left']"),
                (dict(trapped, timeout=["verified", ""]), stall, "fail", "B3 is inconclusive: its case did not finish"),
                (trapped, stall, "fail", "B3 is inconclusive: its case did not finish"),
                ({}, stall, "fail", "what it reported before: nothing"),
                (dict(trapped, preflight_inconclusive="no acknowledgement"), None, "fail",
                 "preflight is inconclusive, not an unmet prerequisite: no acknowledgement"),
                (dict(trapped, cleanup_unusable="waitid refused"), None, "skip",
                 "cannot run the cleanup B3 checks: waitid refused"),
                ({"unusable": "no pidfds"}, None, "skip", "no pidfds"),
                # past the control and the filter, the probe's answer: a stall, an output cut before its marker, an end
                # B3 does not know, or no probe, is inconclusive, and fails (GPT's fifty-fifth review's class audit:
                # each was a skip); a trapping probe whose group is not shown empty still skips
                ({"probe_stalled": "its probe child did not end within 30 s"}, None, "fail",
                 ("preflight is inconclusive, not an unmet prerequisite: the trapping filter cannot be shown in force "
                  "here: its probe child did not end")),
                ({"trap_works": False, "trap_probe": {"marker": "unclear", "returncode": sigsys}}, None, "fail",
                 ("preflight is inconclusive, not an unmet prerequisite: the trapping filter cannot be shown in force "
                  "here: its probe child's output was cut")),
                ({"trap_works": False, "trap_probe": {"marker": "opened", "returncode": 1, "output": "x"}}, None,
                 "fail", ("preflight is inconclusive, not an unmet prerequisite: the trapping filter cannot be shown "
                          "in force here: its probe child printed 'x' and ended with 1")),
                ({"trap_works": False, "trap_probe": {"marker": "", "returncode": 1}}, None, "fail",
                 "preflight is inconclusive"),
                ({}, None, "fail", "preflight is inconclusive"),
                (dict(trapped, probe_cleanup_refused="its kill was refused"), None, "skip",
                 "B3 cannot clean up after its probe child here: its kill was refused"),
                # and one whose end is that refusal's doing: killed before its marker, its exit unseen as waitid was
                # refused, skips as the refusal it is (the verification of 42a296f, k-w2pid)
                ({"trap_works": False, "trap_probe": {"marker": "", "returncode": -9},
                  "probe_cleanup_refused": ("its probe child ended with -9, but its exit could not be seen without "
                                            "reaping it (waitid was refused: PermissionError(1))")}, None, "skip",
                 "B3 cannot clean up after its probe child here: its probe child ended with -9"),
                ({"filter": "PR_SET_SECCOMP: Invalid argument"}, None, "skip", "no seccomp filter here")):
            decided, why = self.b3_decision(seen, stalled)
            self.assertEqual(decided, verdict, (seen, stalled, why))
            self.assertIn(text, why, (seen, stalled))
        # the last whole report: from bytes (as TimeoutExpired holds a run's output) or text, or none
        first, second = json.dumps(trapped), json.dumps(dict(trapped, timeout=["verified", ""]))
        self.assertEqual(self.b3_last_report(f'{first}\n{second}\n{{"exit": ['.encode()), json.loads(second))
        self.assertEqual(self.b3_last_report(f"noise\n{first}\n"), trapped)
        self.assertEqual(self.b3_last_report(None), {})
        self.assertEqual(self.b3_last_report(b""), {})

    def test_probes_skip_only_on_an_identified_refusal(self):
        from unittest import mock
        # Each probe a test runs before its cases answers by one protocol (probe_answer): its whole stdout one line,
        # "NAME ok" or "NAME unavailable: <why>", or, under a namespace prefix, unshare's own refusal. Only "ok" goes
        # on, and only an identified refusal goes to the test's CANNOT (a skip, or a failure under its strict flag);
        # anything else fails the test in either mode (GPT's fifty-fifth review: with its subreaper probe printing a
        # startup line before "ok", or "unexpected output", B1 and B2 skipped). Here each probe's run is the test's own
        unshare = "unshare: unshare failed: Operation not permitted\n"
        for need, name, code in ((self.need_namespace, "PIDNS", PIDNS_PROBE), (self.need_chosen_pid, "CHOOSE_PID", CHOOSE_PID),
                                 (self.need_subreaper, "SUBREAPER", SUBREAPER_PROBE)):
            for returncode, stdout, stderr, expected in (
                    (0, f"{name} ok\n", "", "go on"),
                    (0, f"{name} unavailable: refused (Operation not permitted)\n", "", "cannot"),
                    (1, "", unshare, "cannot"),  # unshare's own refusal, the step and an errno's text
                    (0, f"startup diagnostic\n{name} ok\n", "", "fail"),  # GPT's two rows
                    (0, "unexpected output\n", "", "fail"),
                    (0, "ok\n", "", "fail"), (0, f"{name} ok", "", "fail"), (0, "", "", "fail"),
                    (0, f"{name} ok\n{name} unavailable: x\n", "", "fail"), (0, f"{name} unavailable: \n", "", "fail"),
                    (2, f"{name} ok\n", "", "fail"), (1, "", "Traceback (most recent call last):\n", "fail"),
                    (127, "", "unshare: error while loading shared libraries\n", "fail"),
                    (1, "", "unshare: unshare failed: not an errno's text\n", "fail"),
                    (1, "x\n", unshare, "fail"), (1, "", unshare + unshare, "fail"),
                    # refused as probes are run, but "ok" as the cases are run: the refusal is the probe's own
                    (0, f"{name} unavailable: refused (Operation not permitted)\n", "", "fail-again"),
                    (1, "", unshare, "fail-again"),
                    # refused as probes are run, and no answer it knows as the cases are run: a failure, as in a first run
                    (0, f"{name} unavailable: refused (Operation not permitted)\n", "", "fail-garbled"),
                    (1, "", unshare, "fail-garbled")):
                for strict in (False, True):
                    asked = []
                    again = {"fail-again": (0, f"{name} ok\n", ""), "fail-garbled": (0, "unexpected output\n", "")}.get(
                        expected, (returncode, stdout, stderr))

                    def run(argv, asked=asked, answers=((returncode, stdout, stderr), again), **kwargs):
                        asked.append((argv, kwargs))
                        return subprocess.CompletedProcess(argv, *answers[len(asked) - 1])

                    def cannot(why, strict=strict):
                        if strict:
                            self.fail(f"STRICT=1, but {why}")
                        raise unittest.SkipTest(why)
                    try:
                        need(("unshare", "-rpf"), cannot, run=run)
                        got, why = "go on", ""
                    except unittest.SkipTest as e:
                        got, why = "cannot", str(e)
                    except self.failureException as e:
                        got, why = ("cannot" if str(e).startswith("STRICT=1, but") else "fail"), str(e)
                    row = (name, returncode, stdout, stderr, strict, why)
                    self.assertEqual(got, "fail" if expected in ("fail-again", "fail-garbled") else expected, row)
                    if expected == "fail-again":
                        self.assertIn("the refusal is the probe's own", why, row)
                    if expected == "fail-garbled":
                        self.assertIn("gave no answer it knows as the cases are run", why, row)
                    # the probe was run as its code, under the prefix, with its messages in the C locale (c_locale_env);
                    # after an identified refusal, once more, as case() runs the cases (no -I, this run's environment)
                    self.assertEqual(len(asked), 2 if expected in ("cannot", "fail-again", "fail-garbled") else 1, row)
                    env = asked[0][1].get("env") or {}
                    self.assertEqual((env.get("LC_ALL"), "LANGUAGE" in env), ("C", False), row)
                    self.assertEqual(asked[0][0][:2] + asked[0][0][3:5], ["unshare", "-rpf", "-I", "-c"], row)
                    self.assertEqual(asked[0][0][5], code, row)
                    if len(asked) == 2:
                        self.assertEqual(asked[1][0][:2] + asked[1][0][3:4], ["unshare", "-rpf", "-c"], row)
                        self.assertEqual((asked[1][0][2], asked[1][0][4], asked[1][1]["env"].get("OLD_KERNEL"),
                                          asked[1][1]["env"].get("LC_ALL"), "LANGUAGE" in asked[1][1]["env"]),
                                         (sys.executable, code, "0", "C", False), row)
                    if expected == "cannot":
                        self.assertTrue(why.startswith("STRICT=1, but " if strict else ""), row)
                        self.assertIn("unshare failed: Operation not permitted" if returncode else "refused", why, row)
        # And whatever locale this run has: the probes run with their messages in the C locale, and unshare's refusal is
        # matched with the C locale's errno texts (GPT's fifty-sixth review: an inherited locale whose messages are
        # translated made an ordinary refusal unrecognized, which failed the test). The stand-in unshare here prints
        # its refusal translated unless its environment's messages are C, as a translated util-linux does; one that
        # prints no errno's text in the C locale still fails
        texts_asked = []  # asked of a child of this Python, -I -S, with its messages in the C locale

        def run_texts(argv, **kwargs):
            texts_asked.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, json.dumps([str(n) for n in sorted(errno.errorcode)]) + "\n", "")
        with mock.patch.dict(globals(), {"run_bounded": run_texts}):  # its runner (run_bounded: GPT's seventy-fourth
            c_errno_texts.__wrapped__()  # review, F4)
        self.assertEqual(len(texts_asked), 1)
        argv, kwargs = texts_asked[0]
        self.assertEqual((argv[0], argv[1:3], kwargs["env"].get("LC_ALL"), "LANGUAGE" in kwargs["env"]),
                         (sys.executable, ["-I", "-S"], "C", False))
        # And this runner's own messages may be translated too, as where it set LC_MESSAGES to an installed translated
        # locale: here its strerror answers EPERM in German. Nothing in this test compares text formed in this runner
        # with text formed in a C-locale child (GPT's fifty-seventh review: it asserted this runner's strerror(EPERM)
        # among the child's texts). The C spellings of EPERM and EACCES, the two refusals an ordinary sandbox gives,
        # are asked of a second -I -S child under c_locale_env and checked with the C texts glibc, musl and macOS give;
        # those two literals are each found among c_errno_texts (GPT's fifty-eighth review: the EACCES check had been
        # dropped; its fifty-ninth: the literals, not the second child's texts, are what is looked up in the first's)
        real_strerror = os.strerror

        def translated(number):
            return "Vorgang nicht zul\u00e4ssig" if number == errno.EPERM else real_strerror(number)
        with mock.patch.object(os, "strerror", translated), \
                mock.patch.dict(os.environ, {"LC_ALL": "de_DE.UTF-8", "LANGUAGE": "de", "LC_MESSAGES": "de_DE.UTF-8"}):
            texts = c_errno_texts()
            c_refusals = json.loads(run_bounded(
                [sys.executable, "-I", "-S", "-c",
                 "import errno, json, os; print(json.dumps([os.strerror(errno.EPERM), os.strerror(errno.EACCES)]))"],
                capture_output=True, text=True, timeout=60, check=True, env=c_locale_env()).stdout)
            self.assertEqual((c_refusals, len(texts) <= len(errno.errorcode), "Operation not permitted" in texts,
                              "Permission denied" in texts),
                             (["Operation not permitted", "Permission denied"], True, True, True), sorted(texts)[:5])
            for odd, expected in ((False, "cannot"), (True, "fail")):
                for need, name in ((self.need_namespace, "PIDNS"), (self.need_chosen_pid, "CHOOSE_PID"),
                                   (self.need_subreaper, "SUBREAPER")):
                    for strict in (False, True):
                        def unshare(argv, env=None, odd=odd, **kwargs):
                            c = env is not None and env.get("LC_ALL") == "C" and "LANGUAGE" not in env
                            step, text = (("unshare failed", "not an errno's text" if odd else "Operation not permitted")
                                          if c else ("unshare fehlgeschlagen", "Vorgang nicht zul\u00e4ssig"))
                            return subprocess.CompletedProcess(argv, 1, "", f"unshare: {step}: {text}\n")

                        def cannot(why, strict=strict):
                            if strict:
                                self.fail(f"STRICT=1, but {why}")
                            raise unittest.SkipTest(why)
                        try:
                            need(("unshare", "-rpf"), cannot, run=unshare)
                            got = "go on"
                        except unittest.SkipTest:
                            got = "cannot"
                        except self.failureException as e:
                            got = "cannot" if str(e).startswith("STRICT=1, but") else "fail"
                        self.assertEqual(got, expected, (name, odd, strict))
        # B3's control child, by its answer (control_answer): its token's line, "ok" or "unavailable: <why>", or an end
        # by SIGSYS before it answered, or its group not shown empty; a stall, or anything else, is inconclusive
        answer = self.reuse_def("control_answer", {"signal": signal, "ended_with": self.reuse_def("ended_with", {})})
        token, sigsys = "t0ken", -int(signal.SIGSYS)
        for rc, output, timed_out, refused, kind in (
                (0, f"CONTROL {token} ok\n", None, None, None),
                (0, f"a startup hook's line\nCONTROL {token} ok\n", None, None, None),
                (0, f"CONTROL {token} unavailable: pidfd_open: Operation not permitted\n", None, None, "unavailable"),
                (sigsys, "", None, None, "unavailable"),
                (0, f"CONTROL {token} ok\n", None, "its kill was refused", "unavailable"),
                (None, "", 30, None, "inconclusive"), (None, "", 30, "its kill was refused", "inconclusive"),
                (1, "", None, None, "inconclusive"), (0, "", None, None, "inconclusive"),
                (0, "CONTROL other ok\n", None, None, "inconclusive"),
                (0, f"CONTROL {token} ok\nCONTROL {token} unavailable: x\n", None, None, "inconclusive"),
                (0, f"CONTROL {token} unavailable: \n", None, None, "inconclusive"),
                (0, f"CONTROL {token} odd\n", None, None, "inconclusive"),
                (sigsys, f"CONTROL {token} ok\n", None, None, "inconclusive"),
                (1, f"CONTROL {token} ok\n", None, None, "inconclusive")):
            got, why = answer(rc, output, "", timed_out, refused, token)
            self.assertEqual(got, kind, (rc, output, timed_out, refused, why))
            self.assertEqual(why is None, kind is None, why)

    @unittest.skipUnless(LINUX, "B3 is Linux")
    def test_b3_control_answers_a_missing_pidfd_api_as_unavailable(self):
        """B3's control child, its source as its case runs it (B3_CONTROL), run here in a child of this Python with an
        API it needs removed, as a build of Python can lack either pidfd call (their syscalls came in different
        kernels): its answer is an identified unmet prerequisite, and B3, run to its verdict with the report its case
        writes on that answer, skips, or fails with HOLDSHORT_REQUIRE_SECCOMP=1. An error the control does not expect
        is no answer, and fails B3 either way (GPT's fifty-ninth review: os.pidfd_open was not checked, so its absence
        ended the control with 1 and failed B3, where 6dbc5f5 skipped)."""
        import ctypes
        from unittest import mock
        self.assertEqual(REUSE.count(f"B3_CONTROL = {B3_CONTROL!r}\n"), 1)  # the case runs this source, as it is
        answer = self.reuse_def("control_answer", {"signal": signal, "ended_with": self.reuse_def("ended_with", {})})
        token = os.urandom(16).hex()
        torn = {"unavailable": None, "error": None, "dumpable": 0, "proc_owner": 0, "case": 0, "stalled": False,
                "reaped": [], "pending": [], "refused": {}, "unreadable": {}, "no_children": True,
                "sigchld_ignored": None, "cleanup_errors": []}
        reaper = self.b3_reaper_report(b"".join(json.dumps(record).encode() + b"\n"
                                                for record in ({"starting": True}, torn)), 0)

        class Libc:  # this runner's prctl, as B3 asks it before its run: made non-dumpable, and so read back
            def __init__(self):
                self.calls = []

            def prctl(self, option, *rest):
                self.calls.append(option)
                if option not in (3, 4):  # PR_GET_DUMPABLE, PR_SET_DUMPABLE
                    raise AssertionError(f"prctl {option} was not expected here")
                return 0
        b3 = "test_b3_linux_a_policy_that_traps_pidfd_send_signal_is_not_reached_when_nothing_is_left"
        # Each row starts from both APIs present, whatever this Python has: one it lacks is first given a stand-in,
        # which raises if the control reaches it, then the row removes or replaces what it names (GPT's sixtieth
        # review: the rows' removals assumed both, and the test failed on a Python that lacks either, the case it is
        # for). B3_CONTROL itself runs as it is. Each row is also run as on a Python that lacks either API, or both:
        # LACKS deletes it at the child's start, before anything else, so these four cases are run wherever the test
        # is, not only where a Python lacks one
        lacks = {combo: "".join(f"if hasattr({module}, '{name}'):\n    delattr({module}, '{name}')\n"
                                for module, name in combo)
                 for combo in ((), (("os", "pidfd_open"),), (("signal", "pidfd_send_signal"),),
                               (("os", "pidfd_open"), ("signal", "pidfd_send_signal")))}

        def control(prelude):  # B3_CONTROL in a child of this Python, after PRELUDE: control_answer's (kind, why)
            ran = run_bounded([sys.executable, "-I", "-c", f"import os, signal, sys\n{prelude}exec(sys.argv.pop(1))",
                                  B3_CONTROL, token], capture_output=True, text=True, timeout=60, check=False)
            return answer(ran.returncode, ran.stdout, ran.stderr, None, None, token), ran
        normalize = ("def unexpected(*args):\n"
                     "    raise RuntimeError('the control reached a stand-in for an API this Python lacks')\n"
                     "for module, name in ((os, 'pidfd_open'), (signal, 'pidfd_send_signal')):\n"
                     "    if not hasattr(module, name):\n"
                     "        setattr(module, name, unexpected)\n")
        for removed, kind, text in (
                ("del os.pidfd_open", "unavailable", "os.pidfd_open is not available in this Python"),
                ("del signal.pidfd_send_signal", "unavailable", "signal.pidfd_send_signal is not available in this Python"),
                ("del os.pidfd_open, signal.pidfd_send_signal", "unavailable",
                 "signal.pidfd_send_signal is not available in this Python"),
                ("def broken(pid):\n    raise ValueError('not an errno')\nos.pidfd_open = broken", "inconclusive",
                 "ValueError: not an errno")):
            for combo, lacking in lacks.items():
                (got, why), ran = control(f"{lacking}{normalize}{removed}\n")
                self.assertEqual((got, text in (why or "")), (kind, True), (combo, removed, why, ran))
            r = {"unusable" if got == "unavailable" else "preflight_inconclusive": why}  # as the case reports it
            for strict, expected in ((False, "skip" if kind == "unavailable" else "fail"), (True, "fail")):
                test, asked, libc = type(self)(b3), [], Libc()
                result = DrivenRows(test)
                test.b3_run = lambda r=r, asked=asked: asked.append(1) or (dict(r), None, json.loads(json.dumps(reaper)),
                                                                            json.dumps(r) + "\n")
                with mock.patch.dict(os.environ), \
                        mock.patch.object(ctypes, "CDLL", lambda *args, libc=libc, **kwargs: libc), \
                        mock.patch.dict(globals(), {"proc_stat_owner": lambda: (0, None)}):
                    os.environ.pop("HOLDSHORT_REQUIRE_SECCOMP", None)
                    if strict:
                        os.environ["HOLDSHORT_REQUIRE_SECCOMP"] = "1"
                    test.run(result)
                said = (result.skipped or result.failures or result.errors or [(None, "")])[0][1]
                got_outcome = self.driven_outcome(result)  # its one row (GPT's sixty-second and sixty-third reviews)
                self.assertEqual((got_outcome, text in said, len(asked), libc.calls), (expected, True, 1, [4, 3]),
                                 (removed, strict, said[-600:]))
        # and a stand-in is never an answer: the control that reaches one (no row above removes or replaces anything
        # here) raises, which is no answer, as any error it does not expect
        for combo in ((("os", "pidfd_open"),), (("os", "pidfd_open"), ("signal", "pidfd_send_signal"))):
            (got, why), ran = control(f"{lacks[combo]}{normalize}")
            self.assertEqual((got, "the control reached a stand-in for an API this Python lacks" in (why or "")),
                             ("inconclusive", True), (combo, why, ran))

    @unittest.skipUnless(LINUX, "the case's pidfd calls are Linux")
    def test_a_case_runs_whatever_pidfd_apis_this_python_has(self):
        """The case program (REUSE), run by a Python that lacks either pidfd call, or both (each deleted at its start,
        before the case program runs): it reaches its case and reports (the class check of GPT's sixtieth review: with
        pidfd_send_signal missing and pidfd_open present, group_flag() raised AttributeError at every case's start, and
        B2 failed where its prerequisites hold). And a case whose test reads production's kill through a pidfd (R6's
        alive), on an older kernel's stand-in too, reports that this Python has no pidfds before production runs, which
        its test skips on (the class check of GPT's sixty-first review: the stand-in read pidfd_send_signal unchecked)."""
        for combo in ((("os", "pidfd_open"),), (("signal", "pidfd_send_signal"),),
                      (("os", "pidfd_open"), ("signal", "pidfd_send_signal"))):
            lacking = "".join(f"if hasattr({module}, '{name}'):\n    delattr({module}, '{name}')\n"
                              for module, name in combo)
            start = (f"import os, runpy, signal, sys\n{lacking}sys.argv = sys.argv[1:]\n"
                     "runpy.run_path(sys.argv[0], run_name='__main__')")
            for name, old_kernel in (("proc-ours", "0"), ("alive", "0"), ("alive", "1")):
                done = run_bounded([sys.executable, "-c", start, str(self.dir / "reuse.py"), str(ROOT / "tools"),
                                       str(self.dir), str(self.dir / "tree.py"), name],
                                      capture_output=True, text=True, timeout=120, check=False,
                                      env=dict(os.environ, OLD_KERNEL=old_kernel))
                self.assertEqual(done.returncode, 0, (combo, name, done.stdout[-500:], done.stderr[-1500:]))
                r = json.loads(done.stdout.strip().splitlines()[-1])
                if name == "proc-ours":
                    self.assertEqual(("ours" in r, "pidfds_unusable" in r), (True, False), (combo, r))
                else:
                    self.assertEqual((r.get("pidfds_unusable"), r.get("pidfds_refused"), "outcome" in r),
                                     ("this Python has no pidfds", {"call": "python", "errno": None}, False),
                                     (combo, old_kernel, r))

    @unittest.skipUnless(LINUX, "the case's pidfd calls are Linux")
    def test_a_refused_pidfd_send_signal_skips_only_the_flags_readers(self):
        """With pidfd_send_signal refused, as a sandbox refuses it (every call answered with EPERM, or ENOSYS, by a
        stand-in installed in each case's process before the case program runs; production in that process gets the
        same answer): B2, none of whose cases asks the group flag, reaches its cleanup assertions and passes; R6 and R9,
        which read the flag, skip with an identified reason, or fail with HOLDSHORT_REQUIRE_SECCOMP=1 (GPT's sixty-first
        review: every case asked the flag, and the refusal failed B2's six cases at their start). Each of B2, R6 and R9
        is a subtest of its own, so B2's own unmet prerequisites skip only B2's (GPT's sixty-second review, F1).
        GPT's sixty-third review: nothing this test expects is taken from the code it tests. B2's skip is accepted only
        as its own prerequisite handler's (no_pid_namespace, recorded here as B2 calls it), with that handler's reason,
        and never with HOLDSHORT_REQUIRE_PIDNS=1 (F1). Each driven test's complete outcome, its passing subtests and its
        own success included, is compared row by row with a list written here, and each case it asked with the
        parameters it was asked with, older kernel's stand-in included (F2: counts by kind). What each case's calls met
        is read from the record STAND_IN keeps in that case's own process of every pidfd_open there and every call that
        reached the stand-in (GPT's sixty-fourth review: never this runner's context; its sixty-seventh: no probe of
        another process decides it), and the errno the stand-in is given. In B2's cases, in each adopted shape,
        production's own check opens a pidfd of itself at least once, each time followed, where the open worked, by
        signal 0 alone, refused; nowhere else is either call made. R6 asks its two cases, alive and member-after-reap,
        in each kernel's rows, each a subtest of its own (GPT's sixty-eighth review, F2). In each, the case opens a
        pidfd of its command, as the keeper does: refused there, the case reports that call and errno
        (pidfds_refused), its reason starts with the words for it written here (F3 of the sixty-third review), and
        nothing reaches the stand-in; opened, production's own kill reaches it once, SIGKILL with the group flag
        (without it on the older kernel's stand-in, which answers the flag first), and R6 skips with that refusal in
        words written here. R9 asks its case twice in each kernel's rows: with its supervisor as it is, and without its
        pidfd_open (R9's own prelude, run before the stand-in; GPT's sixty-ninth review, F4), and both run production.
        In R9's, the case opens no pidfd but of itself (none at all without pidfd_open), and what its keeper opened is
        read from the keeper's own record (F1 of the sixty-eighth review). Where the keeper opened the command's pidfd,
        production's kill of the command through it reaches the stand-in so, first; every call that reaches it is also
        in the case's own record of its calls (PIDFD_RECORD), in the same order with the same answers. Where the
        keeper's own open of the command was refused, or its Python has no pidfd_open, nothing reaches the stand-in, and
        R9 skips with that.
        Where a case's own /proc is not its PID view, as the case itself reports ("pid-view", at its first read of a pid
        there, which every R6 and R9 case that runs production makes; B2's cases mount their own), case() ends the
        driven test there (own_pid_view), and nothing that case met can be read: each case asked is then its
        subtest's row, skipped with the text case() ended it with (failed, with HOLDSHORT_REQUIRE_PIDNS=1), and this
        subtest ends as own_pid_view ends a test (the round-68 head's own check, in a runner without a /proc of its own:
        the record of such a case was read as if it had run, and the test ended in a KeyError). A case() ended any other
        way (a timeout, an unreadable output) fails this test with the driven test's rows, which show why."""
        import itertools
        from unittest import mock
        b2 = "test_b2_linux_a_child_that_took_the_reaped_commands_pid_is_reaped"
        r6 = "test_r6_linux_the_fallback_kills_through_the_pidfd_and_never_by_group_id"
        r9 = "test_r9_the_supervisor_kills_only_through_the_pidfd_the_keeper_sent"
        b2_cases = ["pid-reused-direct-terminate", "pid-reused-direct-exit", "pid-reused-adopted-terminate",
                    "pid-reused-adopted-exit", "status-kept-reap", "status-kept-killall"]
        b2_rows = ([({"shape": shape, "fn": fn}, "pass", None) for shape in ("direct", "adopted")
                    for fn in ("terminate", "exit")]
                   + [({"keeper": how}, "pass", None) for how in ("reap", "kill_all")] + [("whole", "pass", None)])
        words = {"python": "this Python has no pidfds", "pidfd_open": "pidfd_open was refused here: "}
        serial = itertools.count()
        for err in ("EPERM", "ENOSYS"):
            number = getattr(errno, err)
            check = {"call": "pidfd_send_signal", "signal": 0, "flags": 0, "errno": number}  # production's own check
            for name, strict in ((b2, False), (r6, False), (r6, True), (r9, False), (r9, True)):
                with self.subTest(err=err, test=name[:8], strict=strict):
                    test = type(self)(name)
                    result, calls, handled = DrivenRows(test), [], []

                    def case(case_name, old_kernel=False, prefix=(), prelude="", real_case=test.case, calls=calls,
                             err=err, driven=test):
                        log = self.dir / f"standin-{next(serial)}.log"
                        asked = {"case": case_name, "old_kernel": old_kernel, "prelude": prelude}
                        calls.append(asked)
                        try:  # the driven test's own prelude first (R9's without pidfd_open), then the stand-in
                            r = real_case(case_name, old_kernel, prefix,
                                          prelude=prelude + STAND_IN.format(log=str(log), err=err))
                        except Exception as end:  # case() ended the driven test here: with the case's own report
                            # that its /proc is not its PID view, if it made one, and the text (any other end, a
                            # timeout or an unreadable output, then fails this test with the driven test's rows)
                            view = driven.dir / "pid-view"
                            asked["ended"] = (view.read_text() if view.exists() else None, str(end))
                            raise
                        record = [json.loads(line) for line in (log.read_text().splitlines() if log.exists() else [])]
                        asked.update(refused=r.get("pidfds_refused"), unusable=r.get("pidfds_unusable"),
                                     keeper=(r.get("keeper_record"), r.get("child"), r.get("keeper"),
                                             r.get("python"), r.get("command")),
                                     api=[e["api"] for e in record if "api" in e],
                                     sequence=[e for e in record if "call" in e],
                                     opens=[{k: e[k] for k in ("self", "result")} for e in record
                                            if e.get("call") == "pidfd_open"],
                                     standin=[e for e in record if e.get("call") == "pidfd_send_signal"],
                                     own=[{"call": "pidfd_send_signal", "signal": e["signal"], "flags": e["flags"],
                                           "errno": e["result"]} for e in r.get("pidfd_calls", [])
                                          if e["call"] == "pidfd_send_signal" and not e.get("simulated")])
                        return r
                    test.case = case
                    if name == b2:  # B2's prerequisite handler, as B2 calls it: the one skip B2 may give here

                        def no_pid_namespace(why, real=test.no_pid_namespace, handled=handled):
                            handled.append(why)
                            real(why)
                        test.no_pid_namespace = no_pid_namespace
                    with mock.patch.dict(os.environ):
                        os.environ.pop("HOLDSHORT_REQUIRE_SECCOMP", None)
                        if strict:
                            os.environ["HOLDSHORT_REQUIRE_SECCOMP"] = "1"
                        test.run(result)
                    # the cases each driven test asks, in order (with whether it gave a prelude of its own), and the row
                    # each case's subtest gives: R6 asks both its cases in each kernel's rows, each a subtest of its own
                    # (GPT's sixty-eighth review, F2); R9 its one case twice, with its supervisor as it is and without
                    # its pidfd_open (its own prelude: GPT's sixty-ninth review, F4)
                    cases = ([(c, old, False) for old in (False, True) for c in ("alive", "member-after-reap")]
                             if name == r6 else
                             [("keeper-killed", old, without) for old in (False, True) for without in (False, True)])
                    params = [({"old_kernel": old, "case": c} if name == r6 else
                               {"old_kernel": old, "supervisor": "without pidfd_open" if without else "as is"})
                              for c, old, without in cases]
                    asked_as = [(c["case"], c["old_kernel"], bool(c["prelude"])) for c in calls]
                    ended = [c["ended"] for c in calls if "ended" in c]
                    if ended:  # case() ended the driven test: only where the case reported its own /proc not its PID
                        # view, with that report in the text, and then in every case asked, each R6's or R9's (each
                        # that runs production reads a pid there); any other end fails here, with the driven test's
                        # rows. Nothing that case met can be read: each row is the end case() gave it
                        self.assertEqual((name == b2, len(ended), all(view and view in text for view, text in ended)),
                                         (False, len(calls), True), (err, name, calls, result.rows))
                        self.assertEqual(asked_as, cases, (err, name, strict))
                        self.assertEqual(result.rows, [(row, "fail" if os.environ.get("HOLDSHORT_REQUIRE_PIDNS") == "1"
                                                        else "skip", c["ended"][1]) for row, c in zip(params, calls)],
                                         (err, name, strict))
                        own_pid_view(ended[0][0])  # this subtest skips, or fails with HOLDSHORT_REQUIRE_PIDNS=1
                    if name == b2:
                        if not calls:  # B2's own prerequisites are unmet here: only its handler's skip says so
                            if (os.environ.get("HOLDSHORT_REQUIRE_PIDNS") != "1" and len(handled) == 1
                                    and result.rows == [("whole", "skip", handled[0])]):
                                self.skipTest(f"B2 cannot run here: {handled[0]}")
                            self.fail(f"B2 asked none of its cases; it reported {result.rows}, and its prerequisite "
                                      f"handler was called with {handled}")
                        self.assertEqual(result.rows, b2_rows, err)
                        # and what each case met, from the record its own process kept (STAND_IN, in the case's
                        # context: its PID namespace, whatever refuses calls there), never from the runner's context
                        # (GPT's sixty-fourth review). No B2 case asks the group flag's check (every case did before).
                        # In each adopted shape, where a live process (X) is left for its cleanup to end, production
                        # asks its check once in each sweep that still finds a live process (at least once, a number
                        # timing decides: once here, twice on CI's 3.10 runner): each time a pidfd_open of itself,
                        # then, where that open worked, pidfd_send_signal with signal 0, which the stand-in refuses,
                        # and never a signal through a pidfd. Nowhere else in B2 is either call made
                        for c in calls:
                            self.assertEqual((c["case"], c["old_kernel"], c["refused"], len(c["api"])),
                                             (c["case"], False, None, 1), (err, c))
                            asks = "adopted" in c["case"] and c["api"][0]
                            self.assertEqual((bool(c["opens"]), all(o["self"] for o in c["opens"])), (asks, True),
                                             (err, c))
                            expected = []  # each open of itself, followed by the check's signal 0 where it worked
                            for e in c["sequence"]:
                                if e["call"] == "pidfd_open":
                                    expected += [e] + ([check] if e["result"] == "ok" else [])
                            self.assertEqual(c["sequence"], expected, (err, c))
                        self.assertEqual([c["case"] for c in calls], b2_cases, err)
                        continue
                    self.assertEqual(asked_as, cases, (err, name, strict))
                    reasons = []  # each case's identified reason, as its test must give it
                    for c in calls:  # what this case met, from the record its own process kept (STAND_IN)
                        self.assertEqual(len(c["api"]), 1, (err, name, c))
                        # production's SIGKILL with the group flag, or, on the older kernel's stand-in, which answers
                        # the flag with EINVAL before the stand-in is reached, without it: the stand-in refuses that one
                        kill = {"call": "pidfd_send_signal", "signal": int(signal.SIGKILL),
                                "flags": 0 if c["old_kernel"] else 1 << 2, "errno": number}
                        refused_kill = (("pidfd_send_signal(SIGKILL) was refused here: " if c["old_kernel"] else
                                         "pidfd_send_signal(SIGKILL) with the group flag was refused here: ")
                                        + os.strerror(number))
                        if name == r6 and not c["api"][0]:  # no pidfd_open here: R6's case ends before production runs
                            self.assertEqual((c["refused"], c["opens"], c["standin"]),
                                             ({"call": "python", "errno": None}, [], []), (err, name, c))
                            self.assertEqual(c["unusable"], words["python"], (err, name, c))
                            reasons.append(c["unusable"])
                        elif name == r6:  # the case opens a pidfd of its command, as the keeper does, once
                            self.assertEqual([o["self"] for o in c["opens"]], [False], (err, name, c))
                            opened = c["opens"][0]["result"]
                            if opened != "ok":  # refused there, with that errno: the stand-in is never reached
                                self.assertEqual((c["refused"], c["standin"]),
                                                 ({"call": "pidfd_open", "errno": opened}, []), (err, name, c))
                                self.assertTrue((c["unusable"] or "").startswith(words["pidfd_open"]), (err, name, c))
                                reasons.append(c["unusable"])
                            else:  # opened: production's own kill reaches the stand-in's refusal, once
                                self.assertEqual((c["refused"], c["unusable"], c["standin"]), (None, None, [kill]),
                                                 (err, name, c))
                                reasons.append(refused_kill)
                        else:  # R9: the case opens no pidfd but of itself (production's own check); what its keeper
                            # opened is read from the keeper's own record (GPT's sixty-eighth review, F1). Without
                            # pidfd_open in the supervisor (R9's own prelude, or this Python's), the case runs all the
                            # same, and opens none at all (GPT's sixty-ninth review, F4). Where the keeper's open of the
                            # command was refused, or its Python has no pidfd_open, nothing reaches the stand-in and R9
                            # skips with that; else production's kill of the command through the pidfd the keeper sent
                            # reaches the stand-in first, and all that reaches it is in the case's own record too, in
                            # order, answered alike
                            self.assertEqual([o for o in c["opens"] if not o["self"]], [], (err, name, c))
                            if c["prelude"]:
                                self.assertEqual(c["api"][0], False, (err, name, c))
                            if not c["api"][0]:
                                self.assertEqual(c["opens"], [], (err, name, c))
                            _, opened = keeper_opened(*c["keeper"])
                            if opened != "ok":
                                self.assertEqual((c["refused"], c["unusable"], c["standin"]), (None, None, []),
                                                 (err, name, c))
                                reasons.append("the keeper's Python has no pidfd_open" if opened == "missing" else
                                               f"the keeper's pidfd_open of the command was refused here: "
                                               f"{answered(opened)}")
                            else:
                                self.assertEqual((c["refused"], c["unusable"], c["standin"][:1]), (None, None, [kill]),
                                                 (err, name, c))
                                self.assertEqual(c["own"], c["standin"], (err, name, c))
                                reasons.append(refused_kill)
                    self.assertEqual(result.rows, [(row, "fail" if strict else "skip",
                                                    f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}" if strict else why)
                                                   for row, why in zip(params, reasons)],
                                     (err, name, strict))

    def b3_reap(self, case: list, limit: float = 120.0, env: dict | None = None, source: str = B3_REAPER,
                popen=subprocess.Popen, after_kill: float = 10.0, margin: float = 30.0) -> tuple[dict, str]:
        """CASE run under B3's reaper (SOURCE and POPEN: B3_REAPER and subprocess.Popen, but in its tests): (the
        reaper's report, the case's output as text). The reaper bounds the case at LIMIT seconds and its own teardown
        at 10 s; this runner bounds the reaper, its own direct child, at LIMIT + MARGIN s (30; less for a test's fake
        reaper, which reads as one that never ends), and then its SIGKILL at
        AFTER_KILL s: no wait here is unbounded. A refused SIGKILL, or a reaper not seen to end after it, leaves B3's
        teardown unresolved (GPT's fiftieth review, F2: the wait after the kill had no bound, and a refused kill left
        the timeout's branch). The report pipe is read without waiting for its writer (b3_drain), and every descriptor
        of this runner's is closed. The report is read by b3_reaper_report."""
        report_r, report_w = os.pipe()
        reaper = None
        unclosed: list[str] = []
        try:
            try:
                reaper = popen([sys.executable, "-I", "-c", source, str(report_w), str(limit), *case],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(report_w,), env=env)
            finally:
                unclosed += close_all([report_w])
            out, err, hung, held, unended = end_bounded(
                reaper, limit + margin, after_kill, "B3's reaper",
                "case()'s pipes were still held once B3's reaper ended: something the case left runs on")
            raw = self.b3_drain(report_r)
            text = lambda data: data.decode(errors="replace") if isinstance(data, bytes) else (data or "")
            report = self.b3_reaper_report(raw, reaper.returncode, hung, held, unended)
            output = text(out) + text(err)
        finally:  # each close on its own, so that one refused leaves no other open (the class audit of GPT's
            # fifty-second review, F2), each by close_all, its failure collected; the reaper's pipes by close_pipes,
            # which never waits
            unclosed += close_all([report_r])
            if reaper is not None:
                unclosed += close_pipes(reaper)
        if unclosed:  # a descriptor of the runner's not shown closed: B3's teardown is not shown complete (GPT's
            # seventy-seventh review, F2: each close's failure was ignored)
            report["unresolved"] = "; ".join([*filter(None, [report.get("unresolved")]),
                                              f"B3's runner's descriptors: {'; '.join(unclosed)}"])
        return report, output

    def reaper_report(self, ns: dict, call, close=os.close, seconds: float = 10.0) -> tuple:
        """B3's reaper's main (NS: B3_REAPER exec'd here), run by CALL(write end, read end) with a report pipe of this
        test's: (CALL's answer, what main sent, each close's failure). Each end is in a record from the moment it
        exists: the write end is main's to close, through NS's os (os_closing_through: CLOSE, os.close or a test's
        stand-in), and one main did not close is closed here (close_owned, tried twice); the report is read only once
        the write end is shown closed, and then within SECONDS (read_to_end). Where it is not shown closed, no end of
        file can come: the read end is closed, and an AssertionError names each close's failure, before any read
        (GPT's seventy-eighth review, F3: a writer kept open after refused closes held the read for ever). The write
        end then goes to UNCLOSED, for the run's teardown."""
        report_r, report_w = os.pipe()
        mine, theirs, failures = [report_r], [report_w], []
        try:
            ns["os"] = os_closing_through(theirs, close, failures)
            try:
                answer = call(report_w, report_r)
            finally:  # a write end main did not get to close, closed here
                failures += close_owned(theirs, close)
                if theirs:
                    failures += close_owned(theirs, close)
            if theirs:
                UNCLOSED.extend(theirs)
                theirs.clear()
                raise AssertionError(f"the report pipe's write end could not be shown closed, so no end of file can "
                                     f"come: {failures}")
            sent = read_to_end(report_r, seconds, "B3's reaper's report")
        finally:
            unclosed = close_all(mine)
        if unclosed:
            raise AssertionError(f"the report pipe's read end could not be closed: {unclosed}")
        return answer, sent, failures

    @staticmethod
    def b3_drain(fd: int, cap: int = 1 << 20) -> bytes:
        """What the pipe FD holds now, read without waiting for its writer to end, which may not have been seen to:
        until its end, or until nothing more is there, up to CAP bytes."""
        os.set_blocking(fd, False)
        chunks, size = [], 0
        while size < cap:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:  # its writer has not ended, and has sent nothing more
                break
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b"".join(chunks)

    @classmethod
    def b3_reaper_report(cls, raw: bytes, returncode: int | None, hung: float | None = None,
                         held: str | None = None, unended: str | None = None) -> dict:
        """B3's reaper's report, from what it sent (RAW: its first record, sent before it starts the case, then its
        report), with "started", "unstarted" and "unresolved". A reaper that never sent its first record never started
        the case, so nothing of the case's can be left: B3 did not run, which is inconclusive ("unstarted": why), and
        not a teardown left undone, unless it reported an unavailable prerequisite. Once it sent it, "unresolved" says
        why the teardown cannot be shown complete: something still the reaper's child at its deadline, a kill it was
        refused, a reaper that failed, reported nothing, or did not end within HUNG seconds. UNENDED (a reaper whose
        SIGKILL was refused, or that was not seen to end after it) and HELD (case()'s pipes still held once the reaper
        ended) are unresolved whatever it sent."""
        records = []
        for line in raw.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
        report = next((record for record in reversed(records) if "reaped" in record), {})
        report["started"] = any(record.get("starting") is True for record in records)  # True itself, not 1 (the sweep
        # of GPT's seventy-eighth review, F5)
        report["unstarted"] = report["unresolved"] = None
        if unended or held:
            report["unresolved"] = unended or held
        elif report["started"]:
            report["unresolved"] = (f"B3's reaper did not end within {hung} s: what it held may run on" if hung
                                    else cls.b3_unresolved(report, returncode))
        elif not report.get("unavailable"):
            report["unstarted"] = "B3's reaper never started its case: " + (
                f"it did not end within {hung} s" if hung else f"it failed: {report['error']}" if report.get("error")
                else f"it ended with {returncode} and reported nothing")
        return report

    @staticmethod
    def b3_unclean(report: dict) -> dict:
        """Each field of B3_CLEAN that REPORT does not show clean, with its value, or {} where every one is: a field
        the report lacks is not clean, unless its clean value is None (echild, wait_refused). And "unreadable", which
        must be there, a map, each of its entries an individual /proc entry's (its key a pid), a diagnostic once
        no_children holds (GPT's seventy-sixth review, F3): a report without it, or with it None or of another type
        (its seventy-seventh, F3), or with an entry for a census not taken at all ("census", "/proc") or for anything
        but a pid, is not clean, with what is not; so is one whose reaper found such a key before its cut
        (unreadable_invalid), and one whose value of a field is of another type than its clean one (1 for True: GPT's
        seventy-eighth review, F5)."""
        unclean = {key: report.get(key) for key, clean in B3_CLEAN
                   if not (type(report.get(key)) is type(clean) and report.get(key) == clean)}  # 1 is not True (GPT's
        # seventy-eighth review, F5)
        unreadable = report.get("unreadable")
        if not isinstance(unreadable, dict):
            unclean["unreadable"] = unreadable
        else:
            other = {key: why for key, why in unreadable.items() if not pid_key(key)}
            if other:
                unclean["unreadable"] = other
        return unclean

    @staticmethod
    def b3_unresolved(report: dict, returncode: int | None = None) -> str | None:
        """Why B3's reaper's REPORT, sent after it started its case, does not show its teardown complete, or None. It is
        complete only when the reaper's waitpid answered ECHILD and a census after it named no child (no_children), with
        no kill and no wait refused: a pending list empty is no proof, since /proc names only what it lists and lets the reaper read
        (GPT's fiftieth review, F1), nor is ECHILD that /proc contradicts (the break test of 1a06ad7, H3)."""
        cleanup = report.get("cleanup_errors") or []
        if report.get("error"):
            return f"B3's reaper failed: {report['error']}" + (f"; and its cleanup: {cleanup}" if cleanup else "")
        if "reaped" not in report:
            return f"B3's reaper reported nothing after it started its case (it ended with {returncode})"
        if cleanup:  # a refused kill or wait of its case, or a teardown that raised (GPT's fifty-second review, F1)
            return f"B3's reaper's cleanup was refused: {cleanup}"
        refused = report.get("refused") or {}
        if report.get("no_children") is True:  # none left; but a refused kill or wait is a cleanup refused all the
            # same, recovered or not (GPT's seventy-fifth review, F3: a wait refused once, then ECHILD, was clean)
            refusals = ([f"kills were refused: {refused}"] if refused else []) + (
                [f"its wait was refused: {report['wait_refused']}"] if report.get("wait_refused") else [])
            return ("none of B3's reaper's children is left, but " + "; and ".join(refusals)) if refusals else None
        named, unreadable = report.get("pending") or [], report.get("unreadable") or {}
        if report.get("echild"):  # the kernel's ECHILD, and /proc did not agree (the break test of 1a06ad7, H3)
            return ("B3's reaper's wait answered ECHILD, but /proc did not agree by its 10 s deadline: "
                    + (f"it named {named} as the reaper's children" if named else "its census could not be taken")
                    + (f"; /proc entries it could not read: {unreadable}" if unreadable else "")
                    + f"; kills refused: {refused}")
        return (("B3's reaper's wait was refused (" + report["wait_refused"] + "), so no child of its can be shown "
                 "gone; " if report.get("wait_refused") else "")
                + "still B3's reaper's children at its 10 s deadline (its wait answered no ECHILD): "
                + (f"{named}" if named else "none that /proc named")
                + (f"; /proc entries it could not read: {unreadable}" if unreadable else "")
                + f"; kills refused: {refused}")

    def b3_run(self, prelude: str = "", preflight: float = 60.0) -> tuple[dict, str | None, dict, str]:
        """B3's case run under its reaper: (its last report, why it stalled or None, the reaper's report, its
        output). Its preflight, everything before the cleanup under test, has PREFLIGHT seconds, which its reaper
        keeps: a second or so where nothing stalls, and 50 s at most where one of its children does (30 s, then 10 s
        each for its kill and its session's scan), so that such a stall is still said by the case itself. PRELUDE: as
        case()'s, for this file's test of that bound."""
        for f in ("child.pid", "grandchild.pid", "deep.pid", "unrelated.pid", "keeper.pid"):
            (self.dir / f).unlink(missing_ok=True)
        case = [sys.executable, str(self.dir / "reuse.py"), str(ROOT / "tools"), str(self.dir),
                str(self.dir / "tree.py"), "send-trapped"]
        if prelude:
            case[1:1] = ["-c", f"{prelude}\nimport runpy, sys\nsys.argv = sys.argv[1:]\n"
                               "runpy.run_path(sys.argv[0], run_name='__main__')"]
        over = self.dir / "preflight-over"
        over.unlink(missing_ok=True)
        reaper, output = self.b3_reap(case, env=dict(os.environ, OLD_KERNEL="0", B3_PREFLIGHT=f"{preflight} {over}"))
        stalled = (None if not reaper.get("stalled") else
                   f"its preflight did not finish within its reaper's {preflight:g} s" if reaper.get("preflight_stalled")
                   else "its case did not finish within its reaper's 120 s")
        return self.b3_last_report(output), stalled, reaper, output

    @classmethod
    def b3_verdict(cls, r: dict, stalled: str | None, reaper: dict, output: str = "") -> tuple[str | None, str | None]:
        """B3's verdict with its reaper's report: a reaper that cannot run skips B3 (an unavailable prerequisite); one
        that never started its case fails it, inconclusive; a case that ended with a status other than 0 fails it;
        then b3_decision (also for a status the reaper did not report); then an unresolved teardown fails B3, after
        any failure before it, which stays first. What the reaper reaped does not decide B3 and is named in a failure
        or a skip: it was what B3's own children left in its probes, running or ended (8abb248)."""
        if reaper.get("unavailable"):
            if reaper.get("unresolved"):  # a reaper not seen to end, or pipes held: not a skip
                return "fail", (f"B3's teardown is unresolved: {reaper['unresolved']} (B3 would have skipped: "
                                f"{reaper['unavailable']})")
            # nor one that started its case, or says what a case or a teardown did: a skip hides none of it (GPT's
            # fifty-third review, the class audit of its P2)
            did = {key: reaper[key] for key in ("started", "stalled", "error", "reaped", "pending", "cleanup_errors")
                   if reaper.get(key)}
            if reaper.get("case") is not None:
                did["case"] = reaper["case"]
            if did:
                return "fail", (f"B3's reaper reported an unavailable prerequisite ({reaper['unavailable']}), and "
                                f"also what only a run reports: {did}")
            return "skip", reaper["unavailable"]
        if reaper.get("unstarted"):  # nothing of the case's ran, nor can be left
            return "fail", f"B3 is inconclusive: {reaper['unstarted']}"
        # as case() required: -31 where a trap ended the case. A status the reaper did not report (None) is no
        # observation: what was seen comes first, and the teardown it leaves unresolved fails B3 after it; without
        # one, B3 fails on the status alone, which it cannot show was 0
        if not stalled and reaper.get("case") is None and not reaper.get("unresolved"):
            return "fail", f"B3's reaper reported no status for its case: {output}"
        if not stalled and reaper.get("case") not in (0, None):
            verdict, why = "fail", f"B3's case ended with {reaper.get('case')}, not 0: {output}"
        else:
            verdict, why = cls.b3_decision(r, stalled)
        if reaper.get("unresolved"):
            if verdict == "fail":
                return "fail", f"{why}; and B3's teardown is unresolved: {reaper['unresolved']}"
            return "fail", (f"B3's teardown is unresolved: {reaper['unresolved']}"
                            + (f" (B3 would have skipped: {why})" if verdict == "skip" else ""))
        if verdict and reaper.get("reaped"):
            why = f"{why} (B3's reaper ended and reaped what its case left: {reaper['reaped']})"
        return verdict, why

    def b3_skip_unavailable(self, reaper: dict, cannot=None) -> None:
        """Where B3's reaper, run by a test, reported an unavailable prerequisite: a skip (CANNOT(why), or skipTest) as
        B3's own, which b3_verdict gives only for a reaper seen to end, with case()'s pipes released, that started
        nothing; otherwise a failure, so that the skip hides no teardown (GPT's fifty-third review, the class audit of
        its P2: each such test skipped on the prerequisite alone)."""
        if reaper.get("unavailable"):
            verdict, why = self.b3_verdict({}, None, reaper)
            if verdict != "skip":
                self.fail(why)
            (cannot or self.skipTest)(why)

    def stand_in_prefix(self) -> tuple[str, ...]:
        """The prefix under which the keeper-killer test's stand-in trees run: a pid namespace of their own that ends
        with its launcher (CASE_NS, as B1 and B2 use it), where need_namespace shows one can be made here. Where it
        answers with unshare's own refusal, or unshare is not installed, they run without it, B3's bounded teardown
        still theirs (stand_in_adopter); any other answer fails the test (GPT's seventy-third review, F6)."""
        if not shutil.which("unshare"):
            return ()
        refused: list[str] = []
        self.need_namespace(CASE_NS, refused.append)
        return () if refused else CASE_NS

    def stand_in_adopter(self, case: list, prefix: tuple[str, ...], env: dict,
                         limit: float = 40.0, source: str = B3_ADOPTER) -> tuple[dict, str]:
        """CASE run under the stand-in adopter (B3_ADOPTER), under PREFIX, through B3's runner (b3_reap: its outer
        bound, its bounded wait after a SIGKILL, its pipes never read to their end): (the adopter's report, the
        output). The adopter reaps what it is given until none is left or LIMIT s, then ends and reaps what is left,
        bounded (B3's teardown). A run whose teardown is unresolved, that never started, or that left a child fails;
        an adopter that cannot become a subreaper, or tell its children apart, is the test's unmet prerequisite
        (pidfds_unusable: a skip, or a failure with HOLDSHORT_REQUIRE_SECCOMP=1), once its run is shown clean
        (b3_skip_unavailable) (GPT's seventy-third review, F6). A run is clean only where every field B3_CLEAN names is
        (b3_unclean): a refused wait, recovered, too (GPT's seventy-fifth review, F3). SOURCE: B3_ADOPTER, or it with a
        prelude of a test's."""
        popen = (lambda argv, **kwargs: subprocess.Popen([*prefix, *argv], **kwargs)) if prefix else subprocess.Popen
        report, output = self.b3_reap(case, limit=limit, env=env, source=source, popen=popen)
        self.b3_skip_unavailable(report, cannot=self.pidfds_unusable)
        self.assertEqual((report.get("unresolved"), self.b3_unclean(report)), (None, {}),
                         f"the stand-in adopter's run is not shown clean: {report} {output}")
        return report, output

    @staticmethod
    def b3_case_results(output: str) -> list[dict]:
        """What B3's stand-in case (B3_SIGNALLING_CASE) said, in order: each JSON line of OUTPUT with a "result"."""
        said = []
        for line in output.splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and "result" in entry:
                said.append(entry)
        return said

    @staticmethod
    def b3_case_refusal(said: list[str]) -> str | None:
        """The refusal that B3's stand-in case's whole transcript SAID (b3_case_results) is, or None: exactly
        ["refused: os.pidfd_open of its parent (EPERM)"] (or ENOSYS), ["sending", "refused: signal.pidfd_send_signal to
        its parent (EPERM)"] (or ENOSYS), or ["refused: this Python lacks a pidfd call"]: an ordinary sandbox's refusal,
        or a missing call, at each step where the case can meet one. Any other transcript is none (GPT's seventy-fourth
        review, F2: a send refused, after "sending", was not taken for one)."""
        if len(said) == 1 and (re.fullmatch(r"refused: os\.pidfd_open of its parent \((?:EPERM|ENOSYS)\)", said[0])
                               or said[0] == "refused: this Python lacks a pidfd call"):
            return said[0]
        if len(said) == 2 and said[0] == "sending" and re.fullmatch(
                r"refused: signal\.pidfd_send_signal to its parent \((?:EPERM|ENOSYS)\)", said[1]):
            return said[1]
        return None

    def b3_case_adopted(self, variant: str = "", prefix: tuple[str, ...] = ()) -> None:
        """B3's teardown test's stand-in case (B3_SIGNALLING_CASE), its reaper (a stand-in started as B3's is: `python
        -I -c SOURCE REPORT LIMIT CASE...`) gone at once, under the stand-in adopter (stand_in_adopter, under PREFIX),
        the recorder (SIGNAL_RECORDER) holding it until it is adopted. It must signal nothing, by number or through a
        pidfd, say that it pinned its parent and rejected it, and end with 0 (the class audit of GPT's seventy-second
        review, F1; its seventy-third, F5: the row passed on no signal alone, so a case that ended before its check,
        its open refused or failed, or anything raised, passed too). Where its open is refused with EPERM or ENOSYS, as
        a sandbox may refuse it, that is this row's unmet prerequisite (pidfds_unusable: a skip, or a failure with
        HOLDSHORT_REQUIRE_SECCOMP=1), once its end (0) and the adopter's clean teardown are shown; any other answer
        fails. VARIANT, added to the row's name, is what this file's test of this row has the recorder stand in for."""
        row = "B3's case, its reaper gone before its first sample" + variant
        d = Path(tempfile.mkdtemp(prefix="b3-case-adopted-", dir=self.dir))
        reaper = ("import os, subprocess, sys\n"
                  "subprocess.Popen(sys.argv[3:], env=dict(os.environ, HELD_PARENT=str(os.getpid())))\n"
                  "os._exit(0)\n")
        case = [sys.executable, "-c", SIGNAL_RECORDER.replace("ROW", repr(row)) + B3_SIGNALLING_CASE,
                str(int(signal.SIGINT)), "0"]
        # its wait 10 s: the case's sleeper (20 s), adopted once the case has ended, is ended then
        adopter, output = self.stand_in_adopter([sys.executable, "-I", "-c", reaper, "0", "30", *case], prefix,
                                                dict(os.environ, SIGNAL_LOG=str(d / "signals.jsonl")), limit=10.0)
        signals = [json.loads(line) for line in (d / "signals.jsonl").read_text().splitlines()] \
            if (d / "signals.jsonl").exists() else []
        adopted = [e for e in signals if e["call"] == "adopted"]
        self.assertEqual([e["pid"] for e in adopted], [adopter["self"]], f"B3's case did not run, adopted: {signals}")
        self.assertEqual([e for e in signals if not e["own_child"]], [],
                         f"B3's case signalled its reaper's adopter: {signals}")
        said = [e["result"] for e in self.b3_case_results(output) if e.get("case") == adopted[0]["self"]]
        ended = adopter["statuses"].get(str(adopted[0]["self"]))
        if self.b3_case_refusal(said) is not None and ended == 0:  # its end and the teardown, shown
            self.pidfds_unusable(f"B3's stand-in case could not pin its parent here: {said[0]}")
        rejected = f"rejected: its parent ({adopter['self']}) is not shown to be the reaper that started it"
        self.assertEqual((said, ended), ([rejected], 0),
                         f"B3's adopted case did not say it rejected its parent and end with 0: {output}")

    @staticmethod
    def b3_last_report(stdout) -> dict:
        """The last whole JSON line B3's case printed before case()'s timeout (its partial stdout, bytes or text), or
        {}: the case prints what it has seen after the trap probe and after the timeout's cleanup, flushed."""
        if isinstance(stdout, bytes):
            stdout = stdout.decode(errors="replace")
        for line in reversed((stdout or "").splitlines()):
            try:
                report = json.loads(line)
            except ValueError:
                continue
            if isinstance(report, dict):
                return report
        return {}

    @staticmethod
    def b3_decision(r: dict, stalled: str | None = None) -> tuple[str | None, str | None]:
        """B3's verdict on what its case reported (R): ("fail", why), ("skip", why), which fails with
        HOLDSHORT_REQUIRE_SECCOMP=1, or (None, None) for the asserts after it. STALLED says the case did not finish
        (case()'s timeout), and R is then its last report before that. In this order (the owner's decision of
        2026-12-09, after a brainstorm with GPT): an observed trap-control failure fails B3, then an observed cleanup
        failure, whatever came after either; then a stall, or an inconclusive preflight, fails it, saying what was
        seen; only then does an identified unavailable prerequisite skip it."""
        probe = r.get("trap_probe") or {}
        went_through = (probe.get("marker"), probe.get("returncode")) == ("opened", 0)
        trapped_early = (probe.get("marker"), probe.get("returncode")) == ("", -int(signal.SIGSYS))
        if went_through and not (r.get("unusable") or r.get("filter")):
            return "fail", f"the trapping filter is installed, but pidfd_send_signal succeeded under it: {r}"
        if trapped_early and not (r.get("unusable") or r.get("filter")):
            return "fail", ("the trapping filter ended the probe by SIGSYS before its marker, though pidfd_open "
                            f"worked in the control without it: the filter traps another call: {r}")
        for key, want in (("timeout", ["verified", ""]), ("exit", ["none-left", ""])):
            if key in r and r[key] != want:  # seen before anything that came after it
                return "fail", f"B3's {key} cleanup reported {r[key]}, not {want}: {r}"
        if stalled:
            return "fail", f"B3 is inconclusive: {stalled} (what it reported before: {r or 'nothing'})"
        if r.get("preflight_inconclusive"):
            return "fail", ("B3's preflight is inconclusive, not an unmet prerequisite: "
                            f"{r['preflight_inconclusive']}: {r}")
        # Past the control and the filter, what the trapping filter's probe showed: its one answer B3 knows is the
        # marker, then an end by SIGSYS (trap_works; the other two it knows failed B3 above). A stall, an output cut
        # before the marker could be seen, any other end, or no probe at all, is no identified unmet prerequisite: B3's
        # preflight is inconclusive, which fails it (GPT's fifty-fifth review's class audit: each skipped B3). Not so
        # where the probe's cleanup was refused, an identified unmet prerequisite (its kill refused, its exit unseen as
        # waitid was refused, or a process left): how the probe ended may be that refusal's doing, as when a refused
        # waitid had it killed before its marker, and B3 skips below (the verification of 42a296f, k-w2pid)
        if not (r.get("unusable") or r.get("filter") or r.get("probe_cleanup_refused")):
            inconclusive = "B3's preflight is inconclusive, not an unmet prerequisite: the trapping filter cannot be shown "
            if r.get("probe_stalled"):
                return "fail", f"{inconclusive}in force here: {r['probe_stalled']}: {r}"
            # a cut output without the marker says only that the marker cannot be seen, whatever the probe's end (the
            # break test of 71dbfc5, H3)
            if r.get("trap_works") is not True and probe.get("marker") == "unclear":  # True itself (the sweep of
                # GPT's seventy-eighth review, F5)
                return "fail", (f"{inconclusive}in force here: its probe child's output was cut (it exceeded 64 KiB, "
                                "changed while it was read, or could not be read completely: the break test of 1cd1d18, "
                                "H4; GPT's thirtieth review), and what was read holds no marker ('opened' with this "
                                "run's token), so whether the call after the marker was reached cannot be seen (the "
                                f"probe ended with {probe.get('returncode')}): {r}")
            if r.get("trap_works") is not True:
                return "fail", (f"{inconclusive}in force here: its probe child printed {probe.get('output')!r} and "
                                f"ended with {probe.get('returncode')} (the marker 'opened' with this run's token, and "
                                f"SIGSYS, -{int(signal.SIGSYS)}, expected): {r}")
        why = (r.get("unusable") or (r.get("filter") and f"no seccomp filter here: {r['filter']}")
               or (r.get("probe_cleanup_refused")
                   and f"B3 cannot clean up after its probe child here: {r['probe_cleanup_refused']}: {r}")
               # and the cleanup's own prerequisites: a subreaper, and the kernel's answer on the case's children (the
               # break tests of 652c581, H1 and H3, and of 29e724b, H2)
               or (r.get("cleanup_unusable")
                   and f"B3's case cannot run the cleanup B3 checks: {r['cleanup_unusable']}: {r}"))
        return ("skip", why) if why else (None, None)

    @staticmethod
    def reuse_def(name: str, ns: dict):
        """The REUSE program's nested function NAME, dedented and defined in NS, so that B3's own /proc readers are
        tested here without the case around them (GPT's thirty-eighth review: their fixes had no focused test)."""
        import textwrap
        lines = REUSE.splitlines()
        i = next(n for n, line in enumerate(lines) if line.lstrip().startswith(f"def {name}("))
        indent = len(lines[i]) - len(lines[i].lstrip())
        j = next((n for n in range(i + 1, len(lines))
                  if lines[n].strip() and len(lines[n]) - len(lines[n].lstrip()) <= indent), len(lines))
        exec(textwrap.dedent("\n".join(lines[i:j])), ns)
        return ns[name]

    @unittest.skipUnless(LINUX, "B3's case reads /proc on Linux")
    def test_b3_reads_each_proc_file_to_its_end(self):
        # B3's case reads a /proc file to a read of 0 bytes: what a read that would block left is not the whole of it
        # (GPT's thirty-seventh review), and the bound is in bytes, not in reads, as /proc gives a page or so per read
        # (the break test of 652c581, H2: 1,024 reads stopped a mount table of 2.3 MB short). Every descriptor here is
        # an ordinary pipe's, given to read_all as a file of the test's (its number and a name), and closed by
        # close_all, each failure named (GPT's seventy-seventh review, F2)
        import select
        import threading
        import types
        read_all = self.reuse_def("read_all", {"os": os, "errno": errno})

        def unended(set_blocking=os.set_blocking) -> None:  # its writer open: no end of file yet. Both ends in the
            # test's record from the moment they exist, and every step of the setup inside the region that closes them
            # (GPT's seventy-eighth review, F4: a refused set_blocking or write left both open)
            ends: list[int] = []
            try:
                ends.extend(os.pipe())
                set_blocking(ends[0], False)
                os.write(ends[1], b"0123456789")
                with self.assertRaises(BlockingIOError):
                    read_all(types.SimpleNamespace(fileno=lambda: ends[0], name="the test's pipe"))
            finally:
                unclosed = close_all(ends)
            self.assertEqual(unclosed, [], "the test's pipe could not be closed")
        unended()

        def refused(fd: int, blocking: bool) -> None:  # the setup's set_blocking refused, as a policy on fcntl refuses it
            raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
        before = len(os.listdir("/proc/self/fd"))
        with self.assertRaises(PermissionError):
            unended(refused)
        self.assertEqual(len(os.listdir("/proc/self/fd")), before, "a refused setup left a descriptor open")
        # one record a read, as a seq_file gives them: a stand-in for read_all's own os.read (reuse_def), each of its
        # reads answered with one record, then an end of file; no pipe in packet mode (GPT's seventy-seventh review,
        # F5: pipe2(O_DIRECT) was a prerequisite a sandbox can refuse, as the AF_UNIX socketpair before it was)
        records = [(b"%04d" % i) * 25 for i in range(3000)]  # 3,000 reads of 100 bytes
        reads: list[int] = []

        def one_record(fd: int, n: int) -> bytes:
            reads.append(fd)
            return records[len(reads) - 1] if len(reads) <= len(records) else b""
        read_records = self.reuse_def("read_all", {"os": types.SimpleNamespace(read=one_record), "errno": errno})
        self.assertEqual(read_records(types.SimpleNamespace(fileno=lambda: 7, name="records")), b"".join(records))
        self.assertEqual(reads, [7] * (len(records) + 1), "read_all did not read each record, then its end of file")
        # The bound itself, read from an ordinary pipe whose write end its feeder holds until read_all has answered,
        # with each read watched for an end of file (a read of 0 bytes): 64 MiB and then the end of file are read whole,
        # and one byte more is EFBIG with no end of file read. A bound in reads, none, a larger one (the break test of
        # 29e724b, H3; GPT's thirty-ninth review), one applied only at the end of file (the break test of 360fb6d,
        # H2) and one a byte too large all fail it. The feeder's thread's life showed neither the exact bound nor
        # that EFBIG came before the end of file (GPT's forty-first review). Each read is bounded on its own, by the
        # test's deadline (a poll of the time left), and the read end is closed only once the reader has answered;
        # the write end is the feeder's alone, closed by it (close_owned), and by the test only once the feeder has
        # ended (GPT's forty-second review: a feeder still writing must reach no number the test has released; its
        # seventy-seventh, F2: a reader that waited for an end of file a refused close never gave had no bound)

        def read_through(size: int, close_after_feed: bool, close=os.close, seconds: float = 60.0):
            # (what read_all gave or raised, whether it read an end of file, the feeder's close's failures)
            r, w = os.pipe()
            ours, theirs = [r], [w]  # the read end the test's, the write end the feeder's, each in its record from the
            # moment it exists; everything after inside the region that closes them (GPT's seventy-eighth review, F4)
            try:
                return read_on(r, w, ours, theirs, size, close_after_feed, close, seconds)
            finally:
                unclosed = close_all(ours) + close_all(theirs)
                self.assertEqual(unclosed, [], "the test's pipe could not be closed")

        def read_on(r, w, ours, theirs, size, close_after_feed, close, seconds):
            eof, outcome, answered, refused = [], {}, threading.Event(), []
            deadline = time.monotonic() + seconds

            def watched_read(fd, n):
                ready = select.poll()
                ready.register(fd, select.POLLIN)
                if not ready.poll(max(0.0, deadline - time.monotonic()) * 1000):
                    raise TimeoutError(f"no byte and no end of file within the test's {seconds} s")
                data = os.read(fd, n)
                if not data:
                    eof.append(fd)
                return data
            read_all = self.reuse_def("read_all", {"os": types.SimpleNamespace(read=watched_read), "errno": errno})

            def read():
                try:
                    outcome["read"] = len(read_all(types.SimpleNamespace(fileno=lambda: r, name="the test's pipe")))
                except TimeoutError as e:
                    outcome["timeout"] = str(e)
                except OSError as e:
                    outcome["errno"] = e.errno
                finally:
                    answered.set()

            def feed():
                block, left = bytes(65536), size
                try:
                    while left:
                        left -= os.write(w, block[:min(left, len(block))])
                except BrokenPipeError:  # read_all answered, and its end was closed
                    pass
                if not close_after_feed:
                    answered.wait(seconds)  # no end of file before read_all has answered
                refused.extend(close_owned(theirs, close))  # kept in THEIRS while a refusal leaves it open
            reader = threading.Thread(target=read, daemon=True)
            feeder = threading.Thread(target=feed, daemon=True)
            reader.start()
            feeder.start()
            try:
                answered.wait(seconds + 10)  # the reader's own deadline ends it first
            finally:  # each step on its own: the reader joined, its end closed (a feeder still writing ends with
                # EPIPE), the feeder joined, and only then what it left open closed
                reader.join(10)
                unclosed = close_all(ours)
                feeder.join(10)
                if not feeder.is_alive():
                    unclosed += close_all(theirs)
            self.assertFalse(reader.is_alive() or feeder.is_alive(), "a thread of the test did not end")
            self.assertEqual(unclosed, [], "the test's pipe could not be closed")
            return outcome, bool(eof), refused
        self.assertEqual(read_through(64 << 20, True), ({"read": 64 << 20}, True, []))
        self.assertEqual(read_through((64 << 20) + 1, False), ({"errno": errno.EFBIG}, False, []))

        # and the feeder's last close refused before close(2) ran (GPT's seventy-seventh review, F2): its write end,
        # still open, gives no end of file, so the reader ends by its deadline, and the refusal is named; the write end
        # is closed by the test once the feeder has ended
        def refused_close(fd: int) -> None:
            raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
        outcome, eof, refused = read_through(10, True, refused_close, seconds=2.0)
        self.assertEqual((sorted(outcome), eof), (["timeout"], False), outcome)
        self.assertEqual(len(refused), 1, refused)
        self.assertIn("'s close was refused (PermissionError(1, ", refused[0])

    @unittest.skipUnless(LINUX, "B3's case reads /proc on Linux")
    def test_b3_record_retries_stop_at_the_scans_deadline(self):
        # A record whose open keeps failing while /proc still lists its pid is opened again after a fresh listing;
        # past the scans' deadline it is unreadable, with no retry or listing more: a slow listing held one scan until
        # case()'s 120 s timeout, and B3 ended with an error instead of skipping (GPT's thirty-seventh review).
        # The clock is the test's own, moved 2 by each listing and by nothing else, so no pause of this process changes
        # what is checked: with real sleeps and a real clock, a test process stopped for a second during the first
        # listing took the right path past the deadline and failed (14 of 50 runs stopped so; the break test of
        # 360fb6d; GPT's fortieth review)
        import types
        now, listings = [0], []

        def listdir(path):  # a slow listing (very many processes) that still holds pid 7
            listings.append(now[0])
            now[0] += 2
            return ["7"]

        def refused(path, *args, **kwargs):  # its record's open fails, as one racing an exec can
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", path)
        clock = types.SimpleNamespace(monotonic=lambda: now[0])
        ns = {"os": types.SimpleNamespace(listdir=listdir), "time": clock, "open": refused}
        ns["read_all"] = self.reuse_def("read_all", {"os": os, "errno": errno})
        live_members = self.reuse_def("live_members", ns)
        # The deadline at 10: the scan's listing at 0, then one after each failed open at 2, 4, 6 and 8; at 10 no retry
        found, why = live_members(7, set(), 10)
        self.assertEqual(listings, [0, 2, 4, 6, 8], why)
        self.assertEqual(found, [])
        self.assertIn("/proc could not show processes [7]", why or "")
        self.assertIn("though /proc still lists it, and the scan's 10 s ran out", why or "")
        # A record whose first open fails after the deadline makes no listing to tell whether it is gone, and is
        # unreadable: here the first listing ends past a deadline at 1. Without that branch the record was listed
        # again; made to take the record as gone, the session read as empty with pid 7 unseen (the break test of
        # 29e724b, H1; GPT's thirty-ninth review)
        now[0], listings[:] = 0, []
        found, why = live_members(7, set(), 1)
        self.assertEqual(listings, [0], why)
        self.assertEqual(found, [])
        self.assertIn("/proc could not show processes [7] (the first: /proc/7/status could not be opened", why or "")
        self.assertIn("and the scan's 10 s ran out", why or "")
        self.assertNotIn("still lists it", why or "")

    @unittest.skipUnless(LINUX, "B3's case asks waitid on Linux")
    def test_b3_preflight_child_is_bounded_and_its_kill_may_fail(self):
        # B3's case asks waitid with P_ALL first in a child (ask_in_child). Here its fork, waits and kill are the
        # test's own, and its clock is moved by its sleeps: no process is made. Every outcome ends within the limit
        # and the limit after SIGKILL, no wait blocks, and a refused kill or a child not seen to end is reported, not
        # raised (GPT's forty-first review: a refused kill ended the case, and the wait after SIGKILL had no bound).
        # Nor does it end early: the child is given the whole limit, and the limit after SIGKILL, before it is killed
        # or reported; deadlines taken as already past passed upper bounds alone (GPT's forty-second review). A refused
        # fork, or a refused wait for the child, is reported too: either ended the case (the break test of e9c2101, H1);
        # and a wait that answers ECHILD sends no signal, as the pid may no longer be the child's (GPT's forty-fifth
        # review)
        # And the limit is this process's own polling time: a stop of it is not counted, and a child that ends normally
        # before the kill reaches it is not taken as killed (the break test of e9c2101, H3: a 6 s stop as the child
        # started made B3 skip)
        # Only exit 0 shows the child asked, and a signal it ended by before the kill is said to be one: an exit with 1
        # was taken as an ask, and nothing tested a status after the kill other than SIGKILL's, 0 and 3 (the break
        # test of e1f3223, H1)
        # A child that did not end in time is not said to have made its call: "waitid ... did not return" was said of
        # one held at its fstat, which never reached it (the break test of e1f3223, H2)
        # Exit 0 counts only with the child's acknowledgement, a byte it sets in a page shared with the case (an
        # anonymous shared mapping made before the fork), which the case reads from memory only once it has reaped the
        # child with 0, and unmaps on every way out: an at-fork hook that ended the child with 0 before it asked was
        # taken as an ask (GPT's forty-seventh review), and a pipe's read, which CPython retries on EINTR, held the
        # case to case()'s 120 s timeout under a made-up EINTR (GPT's forty-eighth review). ORDER records the
        # allocation, the fork, each reap and the read
        # Each reason is of one kind (KINDS): "unavailable" (an identified prerequisite: a refusal with an errno from a
        # named call, or SIGSYS, a seccomp trap's) skips B3; "inconclusive" (no acknowledgement, the budget spent, an
        # unexpected exit, signal or answer) fails it (the owner's decision of 2026-12-09, after a brainstorm with GPT;
        # a missing acknowledgement skipped B3 since GPT's forty-seventh review)
        import types
        kinds = []

        def ask(answer, kill_refused=False, dies=True, answer_at=0, fork_error=None, wait_error=None, stall=0,
                after_kill=None, slow=0, ack=1, alloc_error=None):  # (why, the clock at the end, the kills sent)
            now, kills, polls, order = [0.0], [], [], []

            class Page:  # the shared page as the child left it: ACK at [0]
                def __getitem__(self, i):
                    reaps = [entry for entry in order if entry[0] == "reap"]
                    self.test.assertEqual((i, reaps[-1:], [entry for entry in order if entry[0] == "read"]),
                                          (0, [("reap", 0)], []), "not one read, after a reap of a clean exit")
                    order.append(("read",))
                    return ack

                def close(self):
                    order.append(("unmap",))
            Page.test = self

            def alloc(fileno, length):
                order.append(("alloc", fileno, length))
                if alloc_error:
                    raise alloc_error
                return Page()

            def fork():
                order.append(("fork",))
                if fork_error:
                    raise fork_error
                return 42

            def waitpid(pid, flags):
                self.assertEqual((pid, flags), (42, os.WNOHANG), "a wait that blocks, or not the asker's")
                if wait_error:
                    raise wait_error
                if not polls:  # STALL s pass before the first poll: this process was stopped with the child
                    now[0] += stall
                now[0] += slow  # each poll SLOW s late
                polls.append(now[0])
                if kills:
                    if isinstance(after_kill, OSError):  # each wait after SIGKILL answers it
                        raise after_kill
                    reaped = after_kill or ((42, signal.SIGKILL) if dies else (0, 0))
                else:
                    reaped = answer if now[0] >= answer_at else (0, 0)
                if reaped[0]:
                    order.append(("reap", reaped[1]))
                return reaped

            def kill(pid, sig):
                if kill_refused:
                    raise PermissionError(errno.EPERM, "Operation not permitted")
                kills.append((pid, sig))
            fake_os = types.SimpleNamespace(fork=fork, getpid=lambda: 7, waitpid=waitpid, kill=kill, WNOHANG=os.WNOHANG,
                                            WIFSIGNALED=os.WIFSIGNALED, WTERMSIG=os.WTERMSIG,
                                            WIFEXITED=os.WIFEXITED, WEXITSTATUS=os.WEXITSTATUS)
            clock = types.SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
            found = self.reuse_def("ask_in_child", {"os": fake_os, "time": clock, "signal": signal,
                                                    "mmap": types.SimpleNamespace(mmap=alloc)})()
            self.assertTrue(found is None or (len(found) == 2 and found[0] in ("unavailable", "inconclusive")), found)
            kinds.append(found and found[0])
            why = found and found[1]
            self.assertEqual(order[:2], [("alloc", -1, 1)] + ([] if alloc_error else [("fork",)]), "not allocated "
                             "(anonymous, one byte) before the fork")
            self.assertEqual(order.count(("unmap",)), 0 if alloc_error else 1, "not unmapped once on its way out")
            if not alloc_error:
                self.assertEqual(order[-1], ("unmap",), "used after it was unmapped")
            return why, now[0], kills
        self.assertEqual(ask((42, 0)), (None, 0.0, []))  # returned at once, as a real kernel's answer does
        # The same clean exit (status 0): with the acknowledgement it asked; without it (the page as made, 0, as when an
        # at-fork hook ended the child with 0), it did not (GPT's forty-seventh review). The read is of memory: no
        # call is made there, so none can be held (GPT's forty-eighth review)
        why, at, kills = ask((42, 0), ack=0)
        self.assertIn("ended with 0 without acknowledging that it asked", why or "")
        self.assertEqual(kinds[-1], "inconclusive")  # not a skip: a missing acknowledgement establishes nothing
        self.assertEqual((at, kills), (0.0, []))
        why, _, kills = ask((0, 0), after_kill=(42, 0), ack=0)  # and so when it ended before SIGKILL reached it
        self.assertIn("ended with 0 without acknowledging that it asked", why or "")
        self.assertEqual(kinds[-1], "inconclusive")
        self.assertEqual(kills, [(42, signal.SIGKILL)])
        why, _, _ = ask((42, 0), alloc_error=OSError(errno.ENOMEM, "Cannot allocate memory"))
        self.assertIn("could not be started (its acknowledgement page: OSError(12", why or "")
        self.assertEqual(kinds[-1], "unavailable")
        why, at, kills = ask((42, 0), answer_at=3)  # returned after 3 s: within the limit, so not killed
        self.assertEqual((kinds[-1], why, kills), (None, None, []))
        self.assertTrue(3 <= at < 3.1, at)
        why, _, _ = ask((42, int(signal.SIGSYS)))  # ended by SIGSYS (a policy that traps the call)
        self.assertIn(f"was ended by signal {int(signal.SIGSYS)} during the preflight", why)
        self.assertEqual(kinds[-1], "unavailable")
        why, _, _ = ask((42, int(signal.SIGSEGV)))  # ended by another signal: a crash, not an identified policy
        self.assertIn(f"was ended by signal {int(signal.SIGSEGV)} during the preflight", why)
        self.assertEqual(kinds[-1], "inconclusive")
        why, _, kills = ask((42, 3 << 8))  # its stdout or stderr not shown closed, so it did not ask (status 3)
        self.assertIn("was not shown to have closed its copies of case()'s stdout and stderr", why or "")
        self.assertEqual(kinds[-1], "inconclusive")  # as a crash before its closes ends it
        self.assertEqual(kills, [])
        why, at, kills = ask((0, 0))  # never returns; SIGKILL ends it
        self.assertIn("the child that was to ask waitid with P_ALL, whose answer the cleanup rests on, did not end "
                      "within 5 s, with no acknowledgement before that deadline (as when a made-up EINTR, which "
                      "CPython retries, holds its fstat or that call)", why)
        self.assertEqual(kinds[-1], "inconclusive")
        self.assertNotIn("did not return", why)  # the call is not known to have been reached
        self.assertNotIn("may run on", why)
        self.assertEqual(kills, [(42, signal.SIGKILL)])
        self.assertTrue(5 <= at < 5.1, at)  # killed at the limit, and seen to end at once
        why, at, kills = ask((0, 0), kill_refused=True)
        self.assertIn("and the kill of that child was refused (PermissionError", why)
        self.assertIn("it may run on until B3's reaper, a subreaper for this case, ends it", why)
        self.assertEqual(kinds[-1], "inconclusive")
        self.assertTrue(5 <= at < 5.1, at)
        why, at, kills = ask((0, 0), dies=False)  # SIGKILL sent, the child not seen to end
        self.assertIn("not seen to end within 5 s of SIGKILL: it may run on until B3's reaper", why)
        self.assertEqual(kinds[-1], "inconclusive")
        self.assertTrue(10 <= at < 10.1, at)
        for error in (PermissionError(errno.EPERM, "Operation not permitted"), OSError(errno.ENOMEM, "No memory")):
            why, at, kills = ask((42, 0), fork_error=error)  # refused, or no memory for a copy (strict overcommit)
            self.assertIn(f"the child that was to ask waitid with P_ALL could not be started ({error!r})", why or "")
            self.assertEqual(kinds[-1], "unavailable")
            self.assertEqual((at, kills), (0.0, []))
        why, at, kills = ask((42, 0), stall=6, answer_at=6.5)  # 6 s stopped, then it answers: not killed
        self.assertEqual((kinds[-1], why, kills), (None, None, []))
        self.assertTrue(6.5 <= at < 6.6, at)
        why, at, kills = ask((0, 0), slow=0.3)  # every poll 0.3 s late: 0.1 s each counted, so about 16 s of wall time
        self.assertIn("did not end within 5 s", why)
        self.assertEqual(kinds[-1], "inconclusive")
        self.assertEqual(kills, [(42, signal.SIGKILL)])
        self.assertTrue(15 <= at < 17, at)  # a heuristic, not a bound in wall time; case()'s 120 s timeout is that
        why, at, kills = ask((0, 0), after_kill=(42, 0))  # it ended normally before SIGKILL reached it
        self.assertEqual((kinds[-1], why, kills), (None, None, [(42, signal.SIGKILL)]))
        why, _, _ = ask((0, 0), after_kill=(42, 3 << 8))  # it ended with status 3 before SIGKILL reached it
        self.assertIn("was not shown to have closed its copies of case()'s stdout and stderr", why or "")
        self.assertEqual(kinds[-1], "inconclusive")
        why, _, _ = ask((0, 0), after_kill=(42, int(signal.SIGSYS)))  # ended by SIGSYS before SIGKILL reached it
        self.assertIn(f"was ended by signal {int(signal.SIGSYS)} during the preflight", why or "")
        self.assertEqual(kinds[-1], "unavailable")
        why, _, kills = ask((42, 1 << 8))  # ended with 1, which it does not set (an at-fork hook's exit, say)
        self.assertIn("did not end as one that asked (wait status 0x0100)", why or "")
        self.assertEqual(kinds[-1], "inconclusive")
        self.assertEqual(kills, [])
        why, _, _ = ask((0, 0), after_kill=(42, 1 << 8))  # and so before SIGKILL reached it
        self.assertIn("did not end as one that asked (wait status 0x0100)", why or "")
        self.assertEqual(kinds[-1], "inconclusive")
        why, at, kills = ask((42, 0), wait_error=PermissionError(errno.EPERM, "Operation not permitted"))
        self.assertIn("ended could not be seen (its wait was refused: PermissionError", why or "")
        self.assertEqual(kinds[-1], "unavailable")
        self.assertEqual(kills, [(42, signal.SIGKILL)])
        why, at, kills = ask((42, 0), wait_error=ChildProcessError(errno.ECHILD, "No child processes"))
        self.assertEqual(kills, [])  # no longer its child: its pid is not signalled
        self.assertIn("its wait answered ChildProcessError", why or "")
        self.assertIn("if that answer was made up, it may run on until B3's reaper", why or "")  # as under a policy
        # that makes it up (the break test of e1f3223, H4)
        self.assertEqual(kinds[-1], "inconclusive")  # the case reaps nothing else: an answer it cannot explain
        why, at, kills = ask((0, 0), after_kill=ChildProcessError(errno.ECHILD, "No child processes"))
        self.assertEqual(kills, [(42, signal.SIGKILL)])  # the one SIGKILL at the limit, and none after ECHILD
        self.assertIn("its wait answered ChildProcessError", why or "")  # (GPT's forty-sixth review, a minor)
        self.assertEqual(kinds[-1], "inconclusive")
        self.assertTrue(5 <= at < 5.1, at)

    @unittest.skipUnless(LINUX, "B3's case asks waitid on Linux")
    def test_b3_preflight_child_asks_only_once_its_output_is_shown_closed(self):
        # The asking child itself (ask_in_child, where fork returns 0): it asks waitid with P_ALL only once stdout and
        # stderr, case()'s pipes, are closed and shown closed, and ends with status 3 without asking otherwise; a
        # stdin it cannot close does not stop it. Here its closes, fstat, waitid and exit are the test's own, and a
        # close can be refused, answered with a made-up EBADF, or answered as made while the descriptor stays open
        # (GPT's forty-third review: the fake fork returned the parent's answer only, so the child's side was untested),
        # and fstat can be refused with an error other than EBADF, which does not show the descriptor closed (GPT's
        # forty-fourth review: a child that took any error of fstat for EBADF passed)
        # It sets its acknowledgement, a byte in a page shared with the case, only once waitid has returned or raised an
        # OSError, which is an answer too (GPT's forty-seventh and forty-eighth reviews)
        import types

        class Exited(Exception):
            pass

        def child(how, answer=ChildProcessError(errno.ECHILD, "No child processes")):  # (exit status, the descriptors
            # open at each waitid); HOW: fd -> how its close is answered; ANSWER: what waitid raises
            open_fds, asked, fstat_refused, pid = {0, 1, 2}, [], set(), [7]
            order.clear()

            def fork():
                order.append(("fork",))
                pid[0] = 8  # the child's own pid
                return 0

            class Page:
                def __setitem__(self, i, value):
                    order.append(("set", i, value))

            def alloc(fileno, length):
                order.append(("alloc", fileno, length))
                return Page()

            def close(fd):
                order.append(("close", fd))
                answer = how.get(fd, "closed")
                if answer in ("closed", "closed, fstat refused"):
                    open_fds.discard(fd)
                    if answer != "closed":
                        fstat_refused.add(fd)
                elif answer != "left open":  # an errno, the descriptor left open
                    raise OSError(answer, os.strerror(answer))

            def fstat(fd):
                order.append(("fstat", fd))
                if fd in fstat_refused:
                    raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
                if fd not in open_fds:
                    raise OSError(errno.EBADF, os.strerror(errno.EBADF))
                return None  # open; what fstat says of it is not read

            def waitid(idtype, ident, options):  # recorded, not asserted: the child swallows what its call raises
                order.append(("waitid",))
                asked.append((idtype, options, sorted(open_fds)))
                raise answer

            def _exit(code):
                raise Exited(code)
            fake_os = types.SimpleNamespace(fork=fork, getpid=lambda: pid[0], close=close, fstat=fstat, waitid=waitid,
                                            _exit=_exit,
                                            P_ALL=os.P_ALL, WEXITED=os.WEXITED, WNOHANG=os.WNOHANG, WNOWAIT=os.WNOWAIT)
            with self.assertRaises(Exited) as ended:
                self.reuse_def("ask_in_child", {"os": fake_os, "errno": errno, "time": time, "signal": signal,
                                                "mmap": types.SimpleNamespace(mmap=alloc)})()
            return ended.exception.args[0], asked
        flags, order = os.WEXITED | os.WNOHANG | os.WNOWAIT, []
        self.assertEqual(child({}), (0, [(os.P_ALL, flags, [])]))  # all three closed: it asks, and ends 0
        # Both of case()'s pipes are closed before any call that can be held (fstat and waitid, which CPython retries
        # on EINTR): held at fstat(1), the child kept stderr, and with its wait answered ECHILD (made up), it was not
        # killed and held case() to its 120 s timeout (the break test of e1f3223, H4)
        self.assertEqual(order, [("alloc", -1, 1), ("fork",), ("close", 0), ("close", 1), ("close", 2), ("fstat", 1),
                                 ("fstat", 2), ("waitid",), ("set", 0, 1)])
        self.assertEqual(child({0: errno.EPERM}), (0, [(os.P_ALL, flags, [0])]))  # stdin held: it still asks
        self.assertEqual(order[-2:], [("waitid",), ("set", 0, 1)])
        self.assertEqual(child({}, PermissionError(errno.EPERM, "Operation not permitted"))[0], 0)  # refused: an
        self.assertEqual(order[-2:], [("waitid",), ("set", 0, 1)])  # answer too, which the case asks for again
        self.assertEqual(child({}, KeyboardInterrupt())[0], 0)  # neither returned nor answered: no acknowledgement
        self.assertEqual(order[-1], ("waitid",))
        for fd in (1, 2):
            for answer in (errno.EPERM, errno.EBADF, "left open", "closed, fstat refused"):  # refused, a made-up
                # EBADF, a made-up success, or closed and then fstat refused (EPERM)
                self.assertEqual(child({fd: answer}), (3, []), (fd, answer))
                self.assertNotIn("set", [call[0] for call in order], (fd, answer))
        # A fork answered 0 that started no child (this process's pid unchanged) is reported, and the child's branch is
        # not run here: the case ran it itself, closed case()'s pipes and ended with 0 and no result (the break test of
        # e1f3223, H3)
        calls = []

        def record(name):
            return lambda *args: calls.append((name, *args))

        def no_exit(code):
            raise Exited(code)
        fake_os = types.SimpleNamespace(fork=lambda: 0, getpid=lambda: 7, close=record("close"), fstat=record("fstat"),
                                        waitid=record("waitid"), _exit=no_exit, P_ALL=os.P_ALL, WEXITED=os.WEXITED,
                                        WNOHANG=os.WNOHANG, WNOWAIT=os.WNOWAIT)
        page = types.SimpleNamespace(close=record("unmap"), __setitem__=record("set"))
        try:
            why = self.reuse_def("ask_in_child", {"os": fake_os, "errno": errno, "time": time, "signal": signal,
                                                  "mmap": types.SimpleNamespace(mmap=lambda fileno, length: page)})()
        except Exited as e:
            why = f"the child's branch ran here, and ended with {e.args[0]}"
        self.assertEqual(why, ("inconclusive", "the fork of the child that was to ask waitid with P_ALL answered 0 but "
                                               "started no child (this process's pid is unchanged)"))  # made up
        self.assertEqual(calls, [("unmap",)])  # only its acknowledgement page, unmapped

    @unittest.skipUnless(LINUX, "B3's case asks waitid on Linux")
    def test_b3_preflight_reaps_up_to_100_ended_children(self):
        # B3's case reaps its own ended children (a startup hook's, say) before it requires "no child" (no_child_left),
        # up to 100, and reads the answer after the last reap: exactly 100 such children leave no child, and 101 are
        # reported (GPT's forty-first review: the 100th reap was taken for a 101st child). Here waitid and waitpid are
        # the test's own
        import types

        def check(answers):  # (why, the pids reaped); ANSWERS are waitid's, in order: a pid (ended), "live", ECHILD
            answers, reaped = list(answers), []

            def waitid(idtype, ident, options):
                self.assertEqual((idtype, options), (os.P_ALL, os.WEXITED | os.WNOHANG | os.WNOWAIT))
                answer = answers.pop(0)
                if answer == "echild":
                    raise ChildProcessError(errno.ECHILD, "No child processes")
                if answer == "refused":
                    raise PermissionError(errno.EPERM, "Operation not permitted")
                return None if answer == "live" else types.SimpleNamespace(si_pid=answer)

            def waitpid(pid, flags):
                reaped.append(pid)
                return pid, 0
            fake_os = types.SimpleNamespace(waitid=waitid, waitpid=waitpid, P_ALL=os.P_ALL, WEXITED=os.WEXITED,
                                            WNOHANG=os.WNOHANG, WNOWAIT=os.WNOWAIT)
            return self.reuse_def("no_child_left", {"os": fake_os})(), reaped
        self.assertEqual(check(["echild"]), (None, []))
        self.assertEqual(check([*range(1000, 1100), "echild"]), (None, list(range(1000, 1100))))
        why, reaped = check([*range(1000, 1101), "echild"])
        self.assertEqual(reaped, list(range(1000, 1100)))
        self.assertIn("still answered that it has an ended child after 100 were reaped", why or "")
        self.assertIn("has a child that has not ended", check([1000, "live"])[0] or "")
        self.assertIn("was refused (PermissionError", check(["refused"])[0] or "")

    @unittest.skipUnless(LINUX, "/proc is Linux")
    def test_alive_takes_no_unreadable_proc_entry_for_an_end(self):
        """The class check of GPT's sixty-ninth review, F3: whether a process ended is read from /proc by this runner
        (alive(), gone_within()) and by the case program (its alive()), and each took any error reading
        /proc/<pid>/stat for an end, so a test that a process ended could pass while it ran. Asked of a live sleeper
        whose stat cannot be read (EACCES: this test's stand-in), or does not parse, each now fails or raises with
        that observation; with the real read, each finds it running. "Does not parse" is a garbage string, and each
        structured damage of its real record (GPT's seventieth review, F5: a record cut right after a zombie's state
        read as an end, one cut short, or cut in its state, as a running process): parse_stat(), the one parser
        every reader here uses, refuses each, and accepts the real record."""
        from unittest import mock
        own_pid_view()
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            target, real = Path(f"/proc/{sleeper.pid}/stat"), Path.read_text

            def unreadable(path, *args, **kwargs):
                if path == target:
                    raise PermissionError(errno.EACCES, "Permission denied (this test's stand-in)", str(path))
                return real(path, *args, **kwargs)
            def malformed(path, *args, **kwargs):
                if path == target:
                    return "this test's stand-in: not a stat"
                return real(path, *args, **kwargs)
            record = real(target)
            self.assertEqual(parse_stat(record, sleeper.pid)[1], os.getpid(), record)
            damage = stat_malformations(record)
            self.assertEqual(sorted(damage), ["another pid", "negative parent", "negative start time",
                                              "no space after the name", "nonnumeric field", "nonnumeric start time",
                                              "too few fields", "truncated after Z", "truncated state",
                                              "unknown state"])
            stand_ins = [(unreadable.__name__, unreadable, "this test's stand-in"),
                         (malformed.__name__, malformed, "this test's stand-in")]
            for kind, text in damage.items():
                with self.assertRaises(ValueError, msg=kind):
                    parse_stat(text, sleeper.pid)

                def damaged(path, *args, text=text, **kwargs):
                    if path == target:
                        return text
                    return real(path, *args, **kwargs)
                stand_ins.append((kind, damaged, "does not parse"))
            for kind, stand_in, said_here in stand_ins:
                with mock.patch.object(Path, "read_text", stand_in):
                    for name, ask in (("alive", lambda: alive(sleeper.pid)),
                                      ("gone_within", lambda: gone_within(sleeper.pid, 0.2))):
                        with self.assertRaises(AssertionError, msg=(name, kind)) as said:
                            ask()
                        self.assertIn(said_here, str(said.exception), (name, kind))
            self.assertTrue(alive(sleeper.pid))
            self.assertFalse(gone_within(sleeper.pid, 0.2))
        finally:  # this test's own child, each step on its own (end_child: the audit of GPT's seventy-sixth review, F1)
            _, ended = end_child(sleeper)
        self.assertEqual(ended, [], "the sleeper was not ended as it must be")
        r = self.case("alive-unreadable")
        self.assertEqual((r["unreadable"], r["malformed"], r["readable"]), ("PermissionError", "ValueError", True), r)
        self.assertEqual(r["damaged"], {kind: "ValueError" for kind in damage}, r)

    @unittest.skipUnless(LINUX, "pid namespaces and pidfds are Linux")
    def test_b4_linux_a_case_namespace_ends_when_its_launcher_is_killed(self):
        own_pid_view()  # it finds the launcher's children in /proc by this runner's pids
        # prerequisites, each shown at run time: a pid namespace, and the pidfd calls this test makes, made on the
        # processes it makes them on (GPT's sixty-seventh review: they were asked of an ordinary child of this runner,
        # which a policy can refuse while the namespace's pid 1 is allowed, and the other way): a pidfd of the
        # namespace's pid 1 (and of its descendant), then signal 0 through it, as production's _unreaped() asks of it.
        # Those are asked once the namespace runs and its teardown is armed; a refusal of either is an identified unmet
        # prerequisite, which skips, or fails with HOLDSHORT_REQUIRE_PIDNS=1 (CI's Linux watchdog job), once the
        # namespace is shown ended. A Python without the calls skips before
        if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            self.no_pid_namespace("this Python has no pidfds")
        self.need_unshare()
        self.need_namespace(CASE_NS, self.no_pid_namespace)
        self.b4_namespace_ends(CASE_NS)

    @unittest.skipUnless(LINUX, "pid namespaces and pidfds are Linux")
    def test_b4b_linux_b4_fails_where_the_refused_process_cannot_be_observed(self):
        """B4's refusal path, isolated (GPT's sixty-ninth review, F3): B4's namespace outlives its killed launcher (no
        --kill-child: a cleanup that fails), B4's pidfd_open of the namespace's pid 1 is refused, and that process's
        /proc/<pid>/stat cannot be read from then on (EACCES), or does not parse. Nothing shows that the namespace
        ended, so B4 must fail, with that observation; on the round-69 head it skipped here, as if the namespace had
        ended. The stand-ins are this test's own, given to B4's run (b4_namespace_ends), and each is shown used: the
        refused open once, of the process B4's scan identified, and the read after it at least once. A third row has
        every /proc/<pid>/stat unreadable from the start, so B4's scan finds nothing and B4 fails before any open.
        In each row the namespace is shown still running after B4's failure (nothing else shows that the failure was
        needed), and then ended through its Lifeline, which this test made before B4 launched it (GPT's seventieth
        review, F3 and F4: the namespace was owned only through the pids the refused open recorded, which a failure
        before that open left empty, and its cleanup signal, by pidfd or else by pid number, could be refused or reach
        another process). That teardown runs with this runner's os.kill, os.killpg, os.pidfd_open and
        signal.pidfd_send_signal refused, as stand-ins: it must make none of those calls, and every process of the
        namespace must be shown ended within 10 s."""
        if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            self.no_pid_namespace("this Python has no pidfds")
        from unittest import mock
        own_pid_view()  # B4 finds the launcher's children in /proc by this runner's pids
        prefix = ("unshare", "-rpf", "--mount-proc")  # without --kill-child: the namespace outlives its launcher
        self.need_unshare()
        self.need_namespace(prefix, self.no_pid_namespace)
        damaged = ("truncated after Z", "truncated state", "unknown state", "nonnumeric start time",  # F5
                   "nonnumeric field", "too few fields", "another pid",
                   "negative start time", "negative parent", "no space after the name")  # GPT's seventy-first, F6
        for kind, said in (("unreadable", "Permission denied (B4b's stand-in)"), ("malformed", "does not parse"),
                           *((kind, "does not parse") for kind in damaged),
                           ("unreadable from the start", "no child of"),
                           ("send refused", "refused")):  # pidfd_open allowed (GPT's seventieth review, supplement)
            with self.subTest(stat=kind):
                refused: list[int] = []
                unread: list[int] = []
                identity: dict[int, int] = {}

                def refuse(pid: int, flags: int = 0, refused=refused) -> int:
                    refused.append(pid)
                    raise PermissionError(errno.EPERM, "pidfd_open refused (B4b's stand-in for a sandbox)")

                def read_stat(pid: int, kind=kind, refused=refused, unread=unread) -> str:
                    if kind == "unreadable from the start" or pid in refused:
                        unread.append(pid)
                        if kind == "malformed":
                            return "B4b's stand-in: not a stat"
                        if kind in damaged:  # made from the real record, after the refused open
                            return stat_malformations(Path(f"/proc/{pid}/stat").read_text())[kind]
                        raise PermissionError(errno.EACCES, "Permission denied (B4b's stand-in)", f"/proc/{pid}/stat")
                    return Path(f"/proc/{pid}/stat").read_text()

                lifeline = Lifeline()
                calls: list[tuple] = []

                def refused_call(name: str, calls=calls):
                    def call(*args, **kwargs):
                        calls.append((name, args))
                        raise PermissionError(errno.EPERM, f"{name} refused (B4b's teardown stand-in)")
                    return call

                sends: list[tuple] = []

                def refused_send(fd: int, sig: int, *args, sends=sends, **kwargs) -> None:
                    sends.append((fd, sig))
                    raise PermissionError(errno.EPERM, "pidfd_send_signal refused (B4b's send stand-in)")

                opens: list[tuple] = []  # the send row's real pidfd_open calls: (pid, errno or None)

                def watched_open(pid: int, flags: int = 0, opens=opens, real=os.pidfd_open) -> int:
                    try:
                        fd = real(pid, flags)
                    except OSError as e:
                        opens.append((pid, e.errno))
                        raise
                    opens.append((pid, None))
                    return fd

                try:
                    try:
                        if kind == "send refused":  # B4's own pidfd_open (watched) and stat reads; every send refused
                            with mock.patch.object(signal, "pidfd_send_signal", refused_send), \
                                    mock.patch.object(os, "pidfd_open", watched_open):
                                self.b4_namespace_ends(prefix, seen=identity, lifeline=lifeline)
                        else:
                            self.b4_namespace_ends(prefix, pidfd_open=refuse, read_stat=read_stat, seen=identity,
                                                   lifeline=lifeline)
                        outcome: object = "B4 passed"
                    except unittest.SkipTest as e:
                        outcome = f"B4 skipped: {e}"
                    except AssertionError as e:
                        outcome = e
                    except PermissionError as e:  # B4's own cleanup's refused SIGKILL, chained to its failure
                        outcome = e if kind == "send refused" else f"B4 raised {e!r}"
                    refusal = next((number for _, number in opens if number is not None), None)
                    if kind == "send refused" and refusal in PIDFD_REFUSALS and not sends:  # this runner's own
                        # pidfd_open of the namespace's process refused here (EPERM, ENOSYS), as a sandbox may: no send
                        # could be asked, and this row alone is an unmet prerequisite, once its teardown is shown
                        # (below; GPT's seventy-first review, F3: it failed on a missing send). Any other answer, ESRCH
                        # included, is no refusal, and the row fails (its seventy-second, F5). The rows that stand in
                        # for the refusal still run
                        self.assertTrue(lifeline.runs(), "the namespace whose open was refused had ended by itself")
                        self.no_pid_namespace(f"pidfd_open of a process of the namespace was refused here: "
                                              f"{os.strerror(refusal)}")
                    if kind == "send refused":
                        self.assertIsInstance(outcome, (AssertionError, PermissionError), f"B4 should have failed: "
                                                                                          f"{outcome}")
                        self.assertIn(said, f"{outcome} {outcome.__context__}")
                        self.assertTrue(sends, "B4 made no pidfd_send_signal through this test's stand-in")
                        self.assertEqual(refused, [], f"B4b's open stand-in was used in its send row: {refused}")
                        self.assertTrue(lifeline.runs(), "the namespace whose signals were refused had ended by "
                                                         "itself: nothing here shows that its teardown was needed")
                    else:
                        self.assertIsInstance(outcome, AssertionError, f"B4 should have failed: {outcome}")
                        self.assertIn(said, str(outcome))
                        self.assertTrue(unread, "B4 did not read a /proc/<pid>/stat through this test's stand-in")
                        if kind == "unreadable from the start":
                            self.assertEqual(refused, [],
                                             f"B4 opened a process it could not have identified: {refused}")
                        else:
                            self.assertIn("cannot be established", str(outcome))
                            self.assertEqual(len(refused), 1, f"B4's refused open was not made once: {refused}")
                            self.assertIn(refused[0], identity,
                                          f"B4's scan did not identify the process it opened: {identity}")
                            self.assertIn(refused[0], unread,
                                          "B4 did not read the refused process's /proc/<pid>/stat after the refusal")
                        self.assertTrue(lifeline.runs(), "the namespace B4 could not observe had ended by itself: "
                                                         "nothing here shows that B4's failure was needed")
                finally:  # the namespace, left running by its killed launcher: ended through its lifeline alone.
                    # Checked here, in the cleanup path: a failure of the teardown is raised, chained to a row's own
                    # failure already on its way (GPT's seventy-first review, F4: it was checked after this block,
                    # so a row that failed lost it)
                    with mock.patch.object(os, "kill", refused_call("os.kill")), \
                            mock.patch.object(os, "killpg", refused_call("os.killpg")), \
                            mock.patch.object(os, "pidfd_open", refused_call("os.pidfd_open")), \
                            mock.patch.object(signal, "pidfd_send_signal", refused_call("signal.pidfd_send_signal")):
                        left = lifeline.end(10)
                    self.assertEqual(calls, [], "B4b's teardown named a process by its pid, or asked for a pidfd")
                    self.assertEqual(left, [], "a process of the namespace B4b made outlived its teardown")

    @unittest.skipUnless(LINUX, "the Lifeline is B4's, which is Linux")
    def test_a_lifeline_that_cannot_be_made_leaves_no_descriptor_open(self):
        """GPT's seventy-first review, F5: Lifeline() made its three pipes one after another, and a pipe refused (EMFILE)
        left the ones before it open, with no Lifeline to end them. Here os.pipe() is refused on its second call, then
        on its third: Lifeline() must raise that refusal, and every descriptor it was given must be closed."""
        from unittest import mock
        real_pipe = os.pipe
        for refused_at in (2, 3):
            with self.subTest(refused_at=refused_at):
                made: list[int] = []

                def pipe(made=made, refused_at=refused_at) -> tuple[int, int]:
                    if len(made) // 2 + 1 == refused_at:
                        raise OSError(errno.EMFILE, "Too many open files (this test's stand-in)")
                    ends = real_pipe()
                    made.extend(ends)
                    return ends
                with mock.patch.object(os, "pipe", pipe), self.assertRaises(OSError) as said:
                    Lifeline()
                self.assertEqual(said.exception.errno, errno.EMFILE)
                self.assertEqual(len(made), 2 * (refused_at - 1), made)
                still_open = []
                for fd in made:
                    try:
                        os.fstat(fd)
                    except OSError as e:
                        self.assertEqual(e.errno, errno.EBADF, fd)
                    else:
                        still_open.append(fd)
                self.assertEqual(still_open, [], f"Lifeline() left these descriptors open: {still_open}")

    @unittest.skipUnless(LINUX, "pid namespaces are Linux")
    def test_b4_ends_its_launcher_when_its_lifeline_fails_after_the_launch(self):
        """GPT's seventy-first review, F5: B4 registered its launcher's cleanup only after the Lifeline's launched(), so
        a failure there left the launcher running and unreaped. Here launched() fails once, right after the launch: B4
        must raise that failure, and its launcher (this runner's own child, captured as Popen makes it) must have been
        ended and reaped by then."""
        from unittest import mock

        import host_execution  # noqa: F401  (imported before Popen is wrapped below: it subclasses Popen)
        if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            self.no_pid_namespace("this Python has no pidfds")
        self.need_unshare()
        self.need_namespace(CASE_NS, self.no_pid_namespace)

        class FailingOnce(Lifeline):
            failed = False

            def launched(self) -> None:
                if not self.failed:
                    self.failed = True
                    raise RuntimeError("the launched() of this test's stand-in failed")
                super().launched()
        lifeline = FailingOnce()
        launchers: list[subprocess.Popen] = []
        real_popen = subprocess.Popen

        def popen(*args, **kwargs):
            p = real_popen(*args, **kwargs)
            launchers.append(p)
            return p
        try:
            with mock.patch.object(subprocess, "Popen", popen), self.assertRaises(RuntimeError):
                self.b4_namespace_ends(CASE_NS, lifeline=lifeline)
            self.assertEqual(len(launchers), 1, launchers)
            self.assertIsNotNone(launchers[0].returncode, "B4's launcher was left running, unreaped")
        finally:  # this runner's own children, should B4 have left one, each ended on its own (end_child: the audit of
            # GPT's seventy-sixth review, F1), then the namespace's lifeline
            ended = [problem for p in launchers for problem in end_child(p)[1]]
            self.assertEqual(lifeline.end(10), [], "a process of the namespace outlived its lifeline")
        self.assertEqual(ended, [], "B4's launcher was not ended as it must be")

    @unittest.skipUnless(LINUX, "pid namespaces and pidfds are Linux")
    def test_b4b_reports_its_teardowns_failure_with_a_rows_own(self):
        """GPT's seventy-first review, F4: B4b checked its teardown after its cleanup block, so where a row had failed
        already, the teardown's own failure (a process of the namespace that outlived it) was not reported. Here B4b
        runs with two stand-ins: B4 fails every row ("this test's stand-in for B4's own failure"), and the Lifeline it
        makes launches nothing and reports a process that outlived its end. Each row must fail with the teardown's
        failure, raised with the row's own failure as its context, and every stand-in Lifeline must have been ended."""
        from unittest import mock
        made: list = []

        class StandInLifeline:
            given = ()

            def __init__(self) -> None:
                self.ended = 0
                made.append(self)

            def runs(self) -> bool:
                return True

            def end(self, seconds: float = 10.0) -> list[str]:
                self.ended += 1
                return ["this test's stand-in process"]

        def failing_b4(*args, **kwargs) -> None:
            raise AssertionError("this test's stand-in for B4's own failure")
        result = unittest.TestResult()
        test = type(self)("test_b4b_linux_b4_fails_where_the_refused_process_cannot_be_observed")
        with mock.patch.dict(globals(), {"Lifeline": StandInLifeline}), \
                mock.patch.object(type(self), "b4_namespace_ends", failing_b4):
            test.run(result)
        if result.skipped and not result.failures:
            self.no_pid_namespace(f"B4b did not run: {result.skipped[0][1]}")
        self.assertEqual(result.errors, [], result.errors)
        self.assertTrue(made and len(result.failures) == len(made), (len(made), result.failures))
        for row, said in result.failures:
            self.assertIn("a process of the namespace B4b made outlived its teardown", said, row)
            self.assertIn("this test's stand-in for B4's own failure", said, row)
            self.assertIn("During handling of the above exception, another exception occurred", said, row)
        self.assertTrue(all(lifeline.ended == 1 for lifeline in made), [lifeline.ended for lifeline in made])

    @unittest.skipUnless(LINUX, "the recording hook records on Linux")
    def test_the_recording_hook_records_only_what_it_is_asked_to(self):
        """GPT's seventy-first review, F2: the processes production starts were recorded under a second interpreter (a
        virtual environment of this one), whose difference from this runner's a probe could not fully establish. They
        now run this runner's own interpreter, through a hook in its own site-packages (recording_hook). Here, a script
        of this test's, started with this interpreter in each launch role (the keeper's -E -s, the watchdog's no
        flags), is recorded only where its environment has this run's variable and HOLDSHORT_RECORD names it: then its
        record starts with its own command line, naming this interpreter, and the sitecustomize this interpreter loads
        in that role. Without the variable, with another run's, or with HOLDSHORT_RECORD naming another script, nothing
        is recorded, and the script runs as it would."""
        hook = record_env(self)
        self.assertRegex(Path(RECORDING["pth"]).name, r"\Azzzz_holdshort_record_[0-9a-f]{16}\.pth\Z")
        self.assertTrue(Path(RECORDING["pth"]).is_file(), RECORDING)
        where = self.dir / "recording-hook"
        where.mkdir()
        script, other = where / "script.py", where / "other.py"
        for f in (script, other):
            f.write_text("print('ran')\n")
        another_run = {f"HOLDSHORT_RECORD_HOOK_{'0' * 16}": next(iter(hook.values()))}
        for role, flags in LAUNCH_ROLES.items():
            for row, extra, named in (("asked", hook, script), ("no variable", {}, script),
                                      ("another run's variable", another_run, script),
                                      ("another script named", hook, other)):
                with self.subTest(role=role, row=row):
                    log = where / f"{role}-{row.replace(' ', '-')}.jsonl"
                    env = {k: v for k, v in os.environ.items() if not k.startswith("HOLDSHORT_RECORD")}
                    env.update(extra, HOLDSHORT_RECORD=json.dumps({os.path.realpath(named): {"calls": str(log)}}))
                    done = run_bounded([sys.executable, *flags, str(script)], capture_output=True, text=True,
                                          timeout=60, env=env, check=False)
                    self.assertEqual((done.returncode, done.stdout), (0, "ran\n"), done.stderr)
                    if row == "asked":
                        head = json.loads(log.read_text().splitlines()[0])
                        self.assertEqual(as_here(head["argv"]), [sys.executable, *flags, str(script)], head)
                        self.assertEqual(head["sitecustomize"], startup_sitecustomize(sys.executable, role), head)
                    else:
                        self.assertFalse(log.exists(), f"the hook recorded a process it was not asked to: {row}")

    @unittest.skipUnless(LINUX, "the recording hook records on Linux")
    def test_a_recording_hook_that_fails_its_probe_fails_the_recorded_tests(self):
        """GPT's seventy-second review, F4: once the recording hook was installed, whatever its probe answered (a
        failure, no record, a damaged one, or another process's) was taken for an unmet prerequisite, and the recorded
        tests skipped: a defect of the recorder turned their coverage into skips. Only an identified inability to make
        the hook's files here (EROFS, EACCES or EPERM) is that prerequisite now. Here, in an interpreter of this test's own
        (a virtual environment of this runner's, its site-packages writable), the hook is installed as it is but for
        what it does in the probe (RECORD_HOOK stood in for): it records nothing, a line that is not JSON, another
        command line, another process's pid, or fails the probe. A test of this test's own that records under that
        interpreter (record_env) must then fail, with HOLDSHORT_REQUIRE_SECCOMP=1 and without it. A record naming the
        Python.app a macOS framework build's python execs into, with this runner's platform answered as macOS, is
        accepted (the probe's own pid and arguments: C8 had skipped on macOS since fb214b4 on the command line alone). And where the hook's lock cannot be made
        (claim_hook stood in for, refused with EROFS), it skips, or fails with the flag: the one unmet prerequisite.
        But a refusal after which the hook's files cannot all be removed fails, whatever the flag, and the run's
        teardown fails on any hook it cannot remove (GPT's seventy-third review, F2)."""
        from unittest import mock
        where = self.dir / "probe-defects"
        made_venv = run_bounded([sys.executable, "-m", "venv", "--without-pip", str(where / "venv")],
                                   capture_output=True, text=True, timeout=120, check=False, env=VENV_ENV)
        self.assertEqual(made_venv.returncode, 0, made_venv.stderr)
        python = str(where / "venv" / "bin" / "python")
        site_dir = recording_site(python)
        at_run = ("import json, os, sys\n"  # RECORD_HOOK's stand-in, run where it runs: at the script's start
                  "ACT\n")
        write = ("for _e in json.loads(os.environ.get('HOLDSHORT_RECORD') or '{}').values():\n"
                 "    open(_e['calls'], 'a').write(LINE + '\\n')")
        rows = {"no record": "",
                "a line that is not JSON": at_run.replace("ACT", write.replace("LINE", repr("{not json"))),
                "another command line": at_run.replace("ACT", write.replace("LINE", repr(json.dumps(
                    {"argv": ["another"], "pid": 0, "sitecustomize": None})))),
                "the probe fails": at_run.replace("ACT", "raise RuntimeError('a defect of the recorder')"),
                "another process's pid": at_run.replace("ACT", write.replace("LINE", (
                    "json.dumps({'argv': [sys.executable, *sys.orig_argv[1:]], 'pid': os.getpid() + 1, "
                    "'sitecustomize': None})")))}
        # and, accepted: a macOS framework build's record, its command line naming the Python.app its python execs into,
        # with this runner's platform answered as macOS (the record otherwise the probe's own: its pid and arguments)
        mac_head = at_run.replace("ACT", write.replace("LINE", (
            f"json.dumps({{'argv': ['/Library/Frameworks/Python.framework/Versions/3.12/Resources{MAC_FRAMEWORK_APP}', "
            f"*sys.orig_argv[1:]], 'pid': os.getpid(), 'sitecustomize': None, 'api': {{}}}})")))

        class Records(unittest.TestCase):
            def runTest(inner):
                record_env(inner, python)

        def refused_lock(site: str):
            raise OSError(errno.EROFS, "Read-only file system (a stand-in)")
        with self.subTest(row="a macOS framework build's command line"):
            RECORDINGS.pop(python, None)
            with mock.patch.dict(globals(), {"RECORD_HOOK": mac_head}), mock.patch.object(sys, "platform", "darwin"):
                hook = recording_hook(python)
            remove_recording_hook(hook)
            RECORDINGS.pop(python, None)
            self.assertNotIn("failed", hook, hook)
            self.assertNotIn("unavailable", hook, hook)
        for strict in (False, True):
            env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_SECCOMP"}
            if strict:
                env["HOLDSHORT_REQUIRE_SECCOMP"] = "1"
            for row, stand_in in [*rows.items(), ("its lock refused (EROFS)", None)]:
                with self.subTest(row=row, strict=strict):
                    RECORDINGS.pop(python, None)
                    patches = ({"RECORD_HOOK": stand_in} if stand_in is not None else {"claim_hook": refused_lock})
                    result = unittest.TestResult()
                    with mock.patch.dict(globals(), patches), mock.patch.dict(os.environ, env, clear=True):
                        Records().run(result)
                    hook = RECORDINGS.pop(python, {})
                    remove_recording_hook(hook)  # where it was installed after all: each row on its own
                    self.assertEqual(result.errors, [], result.errors)
                    if stand_in is None and not strict:
                        self.assertEqual((len(result.skipped), result.failures), (1, []), hook)
                        self.assertIn("cannot be made", result.skipped[0][1], hook)
                    else:
                        self.assertEqual((len(result.failures), result.skipped), (1, []), hook)
                        if stand_in is not None:
                            self.assertIn("was not shown working", result.failures[0][1], hook)
                    self.assertEqual([n for n in os.listdir(site_dir) if n.startswith("zzzz_holdshort_record_")], [],
                                     "the hook's files were left after it failed")
        # GPT's seventy-third review, F2: a refusal whose cleanup then fails. The hook's lock is claimed and its hook
        # file written; its .pth is refused (EROFS), and so is the removal of its hook file. That is a failure in both
        # modes, never a skip: the lock's descriptor is closed, and the files left stay named, so that they can be
        # removed once removing them works again
        import builtins
        real_unlink, real_claim = Path.unlink, claim_hook

        def refused_pth(path, mode="r", *args, **kwargs):
            if str(path).endswith(".pth"):
                raise OSError(errno.EROFS, "Read-only file system (a stand-in)")
            return builtins.open(path, mode, *args, **kwargs)

        def refused_unlink(path, missing_ok=False):
            if str(path).endswith(".hook"):
                raise OSError(errno.EROFS, "Read-only file system (a stand-in)")
            return real_unlink(path, missing_ok=missing_ok)
        self.maxDiff = None  # each row's whole observation, shown
        for strict in (False, True):
            with self.subTest(row="its .pth refused, then its hook file's removal", strict=strict):
                RECORDINGS.pop(python, None)
                claimed: list = []

                def claim(site: str, claimed=claimed):
                    claimed.append(real_claim(site))
                    return claimed[-1]
                env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_SECCOMP"}
                if strict:
                    env["HOLDSHORT_REQUIRE_SECCOMP"] = "1"
                result = unittest.TestResult()
                with mock.patch.dict(globals(), {"open": refused_pth, "claim_hook": claim}), \
                        mock.patch.object(Path, "unlink", refused_unlink), mock.patch.dict(os.environ, env, clear=True):
                    Records().run(result)
                hook = RECORDINGS.pop(python, {})
                self.assertEqual(len(claimed), 1, claimed)
                (files, fd), = claimed
                try:
                    held = os.readlink(f"/proc/self/fd/{fd}")
                except OSError:  # closed
                    held = None
                seen = {"failed": len(result.failures), "skipped": len(result.skipped), "errors": len(result.errors),
                        "said why": any("could not all be removed" in text for _, text in result.failures),
                        "descriptor still open": held == files["lock"], "descriptor kept": "lock" in hook,
                        "still named": {k: hook.get(k) for k in HOOK_FILES},
                        "left": [os.path.exists(files[k]) for k in ("pth", "hook", "lock")]}
                self.assertEqual(seen, {"failed": 1, "skipped": 0, "errors": 0, "said why": True,
                                        "descriptor still open": False, "descriptor kept": False,
                                        "still named": {"part": None, "pth": None, "hook": files["hook"],
                                                        "lock_path": files["lock"]},
                                        "left": [False, True, True]}, (hook, result.failures, result.skipped))
                remove_recording_hook(hook)  # what it names, removed now that removing works
                self.assertEqual([n for n in os.listdir(site_dir) if n.startswith("zzzz_holdshort_record_")], [])
        # GPT's seventy-fourth review, F1: a claim refused at its rename (EPERM), whose rollback is refused too (the
        # temporary lock file's removal, EROFS), fails in both modes: its descriptor closed, the temporary file named
        # (for the removal and the run's teardown) and left. A claim refused at its rename whose rollback works is the
        # unmet prerequisite: a skip, or a failure with the flag; its descriptor closed, nothing named or left
        import contextlib
        real_rename, real_os_open = os.rename, os.open

        def refused_rename(src, dst, *args, **kwargs):
            if str(src).endswith(".part"):
                raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
            return real_rename(src, dst, *args, **kwargs)

        def refused_part_unlink(path, missing_ok=False):
            if str(path).endswith(".part"):
                raise OSError(errno.EROFS, "Read-only file system (a stand-in)")
            return real_unlink(path, missing_ok=missing_ok)
        for row, unlink in (("its rename refused, then its temporary file's removal", refused_part_unlink),
                            ("its rename refused, its temporary file removed", None)):
            for strict in (False, True):
                with self.subTest(row=row, strict=strict):
                    RECORDINGS.pop(python, None)
                    opened: list = []

                    def recording_open(path, flags, *args, opened=opened, **kwargs):
                        fd = real_os_open(path, flags, *args, **kwargs)
                        if str(path).endswith(".part"):
                            opened.append((str(path), fd))
                        return fd
                    env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_SECCOMP"}
                    if strict:
                        env["HOLDSHORT_REQUIRE_SECCOMP"] = "1"
                    result = unittest.TestResult()
                    with contextlib.ExitStack() as stack:
                        stack.enter_context(mock.patch.object(os, "rename", refused_rename))
                        stack.enter_context(mock.patch.object(os, "open", recording_open))
                        if unlink is not None:
                            stack.enter_context(mock.patch.object(Path, "unlink", unlink))
                        stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
                        Records().run(result)
                    hook = RECORDINGS.pop(python, {})
                    self.assertEqual(len(opened), 1, opened)
                    (part, fd), = opened
                    try:
                        held = os.readlink(f"/proc/self/fd/{fd}")
                    except OSError:  # closed
                        held = None
                    texts = [text for _, text in (*result.failures, *result.skipped)]
                    seen = {"failed": len(result.failures), "skipped": len(result.skipped), "errors": len(result.errors),
                            "descriptor still open": held == part, "named": hook.get("part"), "left": os.path.exists(part),
                            "said why": any(("its rollback failed" if unlink else "cannot be made") in t for t in texts)}
                    if unlink is not None:
                        wanted = {"failed": 1, "skipped": 0, "named": part, "left": True}
                    else:
                        wanted = {"failed": int(strict), "skipped": int(not strict), "named": None, "left": False}
                    self.assertEqual(seen, {**wanted, "errors": 0, "descriptor still open": False, "said why": True},
                                     (hook, result.failures, result.skipped, result.errors))
                    remove_recording_hook(hook)  # what it names, removed now that removing works
                    self.assertEqual([n for n in os.listdir(site_dir) if "holdshort_record_" in n], [])
        # and a sweep of another run's that locked the new temporary file first (remove_left_hooks took it for a dead
        # claim's): the claim starts again under a new name, the first temporary file gone; taken three times, the
        # claim fails with that answer (BlockingIOError: no refusal, so "failed")
        import fcntl
        real_flock = fcntl.flock
        for taken, outcome in ((1, "claimed"), (3, "BlockingIOError")):
            with self.subTest(row=f"its temporary file locked first by a sweep, {taken} time(s)"):
                claims = self.dir / f"claims-{taken}"
                claims.mkdir()
                count: list = []

                def swept_first(fd, operation, count=count, taken=taken):
                    if len(count) < taken:
                        count.append(fd)
                        raise BlockingIOError(errno.EWOULDBLOCK, "Resource temporarily unavailable (a stand-in)")
                    return real_flock(fd, operation)
                unclosed: list[str] = []
                with mock.patch.object(fcntl, "flock", swept_first):
                    try:
                        files, fd = claim_hook(str(claims))
                    except BlockingIOError as e:
                        said = type(e).__name__
                    else:
                        said = "claimed"
                        unclosed = close_all([fd])
                        Path(files["lock"]).unlink()
                self.assertEqual((said, len(count), os.listdir(claims), unclosed), (outcome, taken, [], []))
        # and the run's own teardown (tearDownModule), which every hook goes through before the run's result is final:
        # a hook it cannot remove (its .pth a directory here, which unlink refuses, EISDIR) fails it, naming what is
        # left, with the lock's descriptor closed; every hook is tried. This runner's own hooks are not touched
        with self.subTest(row="a hook whose removal and whose lock's close both fail"):  # both said (GPT's
            # seventy-eighth review: the first hid the second)
            stuck = self.dir / "both.pth"
            stuck.mkdir()
            hook = {"pth": str(stuck), "lock": None}
            hook["lock"] = os.open(self.dir / "both.lock", os.O_WRONLY | os.O_CREAT, 0o644)
            lock = hook["lock"]
            try:
                def refused(fd: int) -> None:
                    raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
                with self.assertRaises(OSError) as raised:
                    remove_recording_hook(hook, close=refused)
                said = str(raised.exception)
                self.assertIn("IsADirectoryError", said)
                self.assertIn(f"descriptor {lock}'s close was refused (PermissionError(1, ", said)
                self.assertEqual((hook.get("lock"), hook.get("pth")), (lock, str(stuck)), hook)
            finally:
                unclosed = close_all([hook.pop("lock")]) if hook.get("lock") is not None else []
                stuck.rmdir()
            self.assertEqual(unclosed, [])
        with self.subTest(row="the run's teardown, with a hook it cannot remove"):
            stuck, lock = self.dir / "stuck.pth", self.dir / "stuck.lock"
            stuck.mkdir()
            hooks = {"stuck": {"pth": str(stuck), "hook": str(self.dir / "stuck.hook"), "lock_path": str(lock),
                               "lock": None},
                     "removable": {"pth": str(self.dir / "gone.pth"), "lock_path": str(self.dir / "gone.lock")}}
            # the lock in the hooks' record from the moment it exists (GPT's seventy-eighth review, F4)
            hooks["stuck"]["lock"] = fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o644)
            try:
                for f in ("gone.pth", "gone.lock"):
                    (self.dir / f).write_text("")
                with mock.patch.dict(RECORDINGS, hooks, clear=True), self.assertRaises(AssertionError) as raised:
                    tearDownModule()
            finally:  # a lock the teardown did not close, closed here
                if hooks["stuck"].get("lock") is not None:
                    self.assertEqual(close_all([hooks["stuck"].pop("lock")]), [])
            self.assertIn("stuck", str(raised.exception))
            self.assertIn(repr(str(stuck))[1:-1], str(raised.exception).replace("\\\\", "\\"))  # a repr's repr
            self.assertNotIn("removable", str(raised.exception))
            try:
                held = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:  # closed
                held = None
            self.assertNotEqual(held, str(lock), "the teardown left the lock's descriptor open")
            self.assertFalse((self.dir / "gone.pth").exists() or (self.dir / "gone.lock").exists())
            self.assertEqual(hooks["stuck"].get("pth"), str(stuck), hooks)

    @unittest.skipUnless(LINUX, "the recording hook records on Linux")
    def test_a_recording_hook_is_removed_only_once_its_owner_has_ended(self):
        """GPT's seventy-second review, F3: a hook a run left was removed once its pid and start time, read in the
        sweeping run's own /proc, named no such process; but a run of another PID namespace, sharing this interpreter,
        is not in that /proc, or its pid is another process's there, and its live hook was removed. A hook is now owned
        by a lock its run holds for its whole life (claim_hook), and a sweep (remove_left_hooks) removes only the files
        of a lock it can take at once. Here two runners share a site-packages directory of this test's: an owner, a
        disposable process of this test's, claims a hook there (its lock, .pth and hook files) and holds it; a second
        runner, another, sweeps it: as it is; with the owner hidden by a stand-in in the sweeper's own process
        (hide_from_proc), once with every read of /proc refused and once with the owner alone outside its PID view (the
        stand-in had replaced own_start, which no sweep has read since a lock owns a hook: the break test of 77f09aa, H7;
        it then missed pathlib's reads, and answered EACCES only: the break test of f92b645, H1 and H2; its second row
        then hid all of /proc, the sweeper's own view included: the break test of 5b74ae4, H1 and H2); and from a PID
        namespace of its own (unshare, where one can be made), the real case. The owner's files must all be left, each
        as the owner wrote it (the break test of e40e7c2, H4: only their existence was asked, so a sweep that rewrote
        them passed every row), and so must the files it does not own (the break test of 5768d51, H5: they were
        empty, and asked only to exist), while dead files on both sides of the owner's held ones are removed in
        every row (the fresh tester of 3670367, F3: the only dead file beside them sorted first, so a sweep that
        stopped at the first held lock passed). The hidden rows rest on this runner's /proc. The stand-in reads a
        descriptor's file, and walks a name, there (/proc/self/fd and its links), so each hidden row asks first that
        /proc/self/fd shows a descriptor's file (fd_links_problem; the break tests of 5768d51, H3, and of 722941b, H7:
        the "hidden" row had asked own_pid_view, and skipped with another namespace's /proc, where it works; the
        outside row had not asked it). Outside the PID view the stand-in also hides the owner's pid there, so that row
        asks too that /proc is this runner's own PID view (own_pid_view), as each test that reads its pids there does
        (the break test of e40e7c2, H3: with no /proc it failed without a cause, and with another view's it hid
        another process and passed). The owner's second thread, whose /proc/<tid> the outside row's stand-in hides
        (H12), is asked for there only once that is shown (the fresh tester of 3670367, F1: asked first, it failed
        the test with another namespace's /proc, or none).
        That row asks too that /proc has its locks file, which the preflight reads (F2: a /proc mounted subset=pid
        has none). Once the owner has ended (killed: this test's own unreaped child), a sweep
        removes them all, and only them: another .pth and a .pth without a lock are left, as they were written; and so
        does a sweep of each row after the first, of a hook claimed by a process that has then ended, and of a dead
        claim's .part beside it (F3: a dead .lock alone, so a sweep that never removed a dead .part there passed;
        the break test of
        3779ba3, H1: only a sweep as it is was asked to remove anything, so a sweep that gave up where /proc could not
        be read, or in a PID namespace of its own, passed every row). A
        claim's temporary lock file goes by the same rule (GPT's seventy-fourth review, F1): one nobody holds (a dead
        claim's) is removed by the first sweep; one the owner holds (a claim under way) is left by every sweep while
        the owner runs, and removed once it has ended."""
        import shutil as _shutil
        site_dir = self.dir / "shared-site-packages"
        site_dir.mkdir()
        others = ("zzzz_another.pth", "zzzz_holdshort_record_123_456_00.pth")
        dead_claim = PART_NAME.format(token="1" * 16)
        theirs = {name: f"# {name}, not the owner's\n".encode() for name in others}

        def left_alone() -> dict:  # each file the owner does not own, as it is now (None: gone)
            return {name: (site_dir / name).read_bytes() if (site_dir / name).exists() else None for name in others}
        for name in (*others, dead_claim):
            (site_dir / name).write_bytes(theirs.get(name, b""))
        load = ("import importlib.util, json, sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "spec = importlib.util.spec_from_file_location('holdshort_hooks', sys.argv[2])\n"
                "m = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(m)\n")
        owner_code = load + ("import fcntl, os, threading\n"
                             "threading.Thread(target=threading.Event().wait, daemon=True).start()  # a thread\n"
                             "files, fd = m.claim_hook(sys.argv[3])\n"
                             "for kind in ('pth', 'hook'):\n"
                             "    with open(files[kind], 'x') as f:\n"
                             "        f.write(f'# the owner\\'s {kind}\\n')\n"
                             "files['part'] = os.path.join(sys.argv[3], m.PART_NAME.format(token='2' * 16))\n"
                             "held = os.open(files['part'], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)\n"
                             "fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a claim of its own under way\n"
                             "for kind, at in (('lock', fd), ('part', held)):  # each file the owner's own line\n"
                             "    os.write(at, f'# the owner\\'s {kind}\\n'.encode())\n"
                             "print(json.dumps(files), flush=True)\n"
                             "sys.stdin.read()\n")
        sweeper = load + ("if sys.argv[4].startswith('hidden'):  # the owner in no process this sweep can see\n"
                          "    m.hide_from_proc(sys.argv[4], int(sys.argv[5]))\n"
                          "print(json.dumps(m.remove_left_hooks(sys.argv[3])))\n")
        args = [str(ROOT / "tools"), str(Path(__file__).resolve()), str(site_dir)]
        owner = subprocess.Popen([sys.executable, "-c", owner_code, *args], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE)
        try:  # its first line read with a deadline (GPT's seventy-third review, F3: a readline with no bound)
            files = json.loads(ready_line(owner.stdout, LOCK_OWNER_READY, "the hook's owner"))
            self.assertEqual(sorted(files), ["hook", "lock", "part", "pth"], files)
            written = {kind: f"# the owner's {kind}\n".encode() for kind in files}

            def as_written() -> dict:  # each of the owner's files as it is now (None: gone)
                return {kind: Path(f).read_bytes() if os.path.exists(f) else None for kind, f in files.items()}
            self.assertEqual(as_written(), written, "the owner did not write its files")

            def sweep(how: str, prefix: tuple[str, ...] = ()) -> tuple[list, dict]:
                done = run_bounded([*prefix, sys.executable, "-c", sweeper, *args, how, str(owner.pid)],
                                   capture_output=True, text=True, timeout=60, check=False,
                                   env={**os.environ, "TMPDIR": str(self.dir)})  # the stand-in's links in this
                # test's own directory, which its teardown removes, however the sweeper ends (the break test of
                # 15e763d, H5: one killed at its bound left them in the system's TMPDIR)
                self.assertEqual(done.returncode, 0, (how, done.stderr))
                removed, failed = json.loads(done.stdout.strip().splitlines()[-1])
                return removed, failed
            def ready(how: str, prefix: tuple[str, ...]) -> None:  # each row's prerequisites, as each row asks them
                if prefix:  # by the probe protocol every namespace test keeps (need_namespace): only an identified
                    # refusal, asked twice, is no namespace here; any other answer fails (GPT's seventy-third review,
                    # F4: any exit but 0 of `unshare ... true` skipped this row)
                    self.need_namespace(prefix, self.no_pid_namespace)
                if how == "hidden, outside the PID view":  # it hides the owner's pid in this runner's /proc
                    own_pid_view()
                    if not os.path.exists("/proc/locks"):  # which its preflight reads (H8): a /proc mounted
                        # subset=pid has none (the fresh tester of 3670367, F2: both outside rows failed there)
                        why = "/proc has no locks file (mounted subset=pid?), which the stand-in's preflight reads"
                        if os.environ.get("HOLDSHORT_REQUIRE_PIDNS") == "1":
                            self.fail(f"HOLDSHORT_REQUIRE_PIDNS=1, but {why}")
                        self.skipTest(why)
                if how.startswith("hidden"):  # the stand-in reads a descriptor's file, and walks a name, there
                    why = fd_links_problem()
                    if why and os.environ.get("HOLDSHORT_REQUIRE_PIDNS") == "1":
                        self.fail(f"HOLDSHORT_REQUIRE_PIDNS=1, but {why}")
                    if why:
                        self.skipTest(f"the stand-in reads descriptors' files in /proc: {why}")
                    try:  # its fixture's names, of 200 bytes or what TMPDIR's file system takes (eCryptfs: 143; the
                        # break test of 3779ba3, H5): one that takes fewer than 64 is an identified refusal
                        most = os.pathconf(self.dir, "PC_NAME_MAX")
                    except (OSError, ValueError):  # not said: a name of 200 bytes tried instead (the low-cost GPT's
                        # review of c1c32136: one refused there failed the row without a cause)
                        most = None
                        try:
                            (self.dir / ("n" * 200)).mkdir()
                            (self.dir / ("n" * 200)).rmdir()
                        except OSError as e:
                            if e.errno != errno.ENAMETOOLONG:
                                raise
                            most = "fewer than 200"
                    if most is not None and (isinstance(most, str) or 0 <= most < 64):  # -1: no limit stated
                        # (ChatGPT's review of c1c32136, P2-02: it was taken for a limit under 200; the rows skipped)
                        why = f"names in {self.dir} are of at most {most} bytes, too short for the stand-in's fixture"
                        if os.environ.get("HOLDSHORT_REQUIRE_PIDNS") == "1":
                            self.fail(f"HOLDSHORT_REQUIRE_PIDNS=1, but {why}")
                        self.skipTest(why)
            rows = [("as it is", ())]
            if _shutil.which("unshare"):
                rows.append(("in a PID namespace of its own", ("unshare", "-rpf", "--mount-proc")))
            rows += [("hidden", ()), ("hidden, outside the PID view", ())]

            def dead_beside(number: int) -> tuple[list, list]:  # dead files on both sides of the held ones, as the
                # sweep meets them (sorted): a dead claim's .part before the owner's held one, and another after it; and
                # a dead hook (its lock, .pth and hook) after the owner's held lock (the fresh tester of 3670367, F3:
                # the only dead file beside the live owner sorted before it, so a sweep that stopped at the first held
                # lock passed every row). Returns what the sweep must remove and every path it must leave gone
                before, after = PART_NAME.format(token=f"1{number:015x}"), PART_NAME.format(token=f"f{number:015x}")
                hook = hook_files(str(site_dir), f"ffffffffffffff{number:02x}")
                self.assertLess(os.path.basename(files["lock"]), os.path.basename(hook["lock"]), "no dead hook after "
                                "the owner's lock")
                for path in (*(str(site_dir / name) for name in (before, after)), *hook.values()):
                    Path(path).write_bytes(b"# dead\n")
                return ([before, after, os.path.basename(hook["lock"])],
                        [str(site_dir / before), str(site_dir / after), *hook.values()])
            for number, (how, prefix) in enumerate(rows):
                with self.subTest(sweeper=how):
                    ready(how, prefix)
                    if how == "hidden, outside the PID view":  # the owner's second thread, whose /proc/<tid> this
                        # row's stand-in must hide (H12), asked only here, once own_pid_view has shown that /proc is
                        # this runner's own (the fresh tester of 3670367, F1: asked before any row's prerequisite, it
                        # failed the whole test with another PID namespace's /proc, or none)
                        try:
                            tasks = os.listdir(f"/proc/{owner.pid}/task")
                        except OSError as e:
                            tasks = None
                            why = f"/proc does not answer for the owner's threads: {e!r}"
                            if os.environ.get("HOLDSHORT_REQUIRE_PIDNS") == "1":
                                self.fail(f"HOLDSHORT_REQUIRE_PIDNS=1, but {why}")
                            self.skipTest(why)
                        self.assertEqual(len(tasks), 2, "the owner runs no second thread, whose /proc/<tid> this "
                                         "row's stand-in must hide (the break test of 3779ba3, H12)")
                    # the dead files beside the owner's removed, and the dead claim's temporary file by the first
                    # sweep (the first row), nothing else
                    expected, dead = dead_beside(number)
                    self.assertEqual(sweep(how, prefix), (sorted([*expected, *[dead_claim][:number == 0]]), {}), how)
                    self.assertEqual([path for path in dead if os.path.exists(path)], [],
                                     f"a sweep {how} left a dead file")
                    self.assertEqual(as_written(), written,
                                     f"a live owner's hook was removed or changed by a sweep {how}: {os.listdir(site_dir)}")
                    self.assertEqual(left_alone(), theirs, f"a sweep {how} changed a file the owner does not own")
            if not _shutil.which("unshare"):
                with self.subTest(sweeper="in a PID namespace of its own"):
                    self.no_pid_namespace("unshare is missing")
        finally:  # this test's own child: SIGKILL, a bounded reap, and its pipes closed, each step on its own (end_child:
            # the audit of GPT's seventy-sixth review, F1)
            _, ended = end_child(owner)
        self.assertEqual(ended, [], "the hook's owner was not ended as it must be")
        # removed once the owner has ended by a sweep of each row (the break test of 3779ba3, H1: only a sweep as it is
        # was asked to remove them, so a sweep that gave up where it could not read /proc, or in a PID namespace of its
        # own, passed every row): the owner's files by the first; for each row after it, a hook claimed by a process of
        # this test's that has then ended (its lock released with it), and nothing else
        claimer = load + ("files, fd = m.claim_hook(sys.argv[3])\n"
                          "for kind in ('pth', 'hook'):\n"
                          "    with open(files[kind], 'x') as f:\n"
                          "        f.write(f'# a claim whose process has ended: its {kind}\\n')\n"
                          "print(json.dumps(files), flush=True)\n")
        for number, (how, prefix) in enumerate(rows):
            label = "once the owner has ended" + (f", {how}" if number else "")
            with self.subTest(sweeper=label):
                ready(how, prefix)
                if number:
                    done = run_bounded([sys.executable, "-c", claimer, *args], capture_output=True, text=True,
                                       timeout=60, check=False)
                    self.assertEqual(done.returncode, 0, ("the claim of a process that ends", done.stderr))
                    part = PART_NAME.format(token=f"e{number:015x}")  # and a dead claim's .part beside it (the fresh
                    # tester of 3670367, F3: these rows held a dead .lock alone, so a sweep that never removed a dead
                    # .part where /proc could not be read, or in a PID namespace of its own, passed them)
                    (site_dir / part).write_bytes(b"# dead\n")
                    expected = [part, os.path.basename(json.loads(done.stdout.strip().splitlines()[-1])["lock"])]
                else:
                    expected = [os.path.basename(files["part"]), os.path.basename(files["lock"])]
                self.assertEqual(sweep(how, prefix), (expected, {}), label)
                self.assertEqual(sorted(os.listdir(site_dir)), sorted(others), f"a sweep {label} left or removed "
                                 "what it should not")
                self.assertEqual(left_alone(), theirs, f"a sweep {label} changed a file the owner does not own")

    @unittest.skipUnless(LINUX, "the recording hook records on Linux")
    def test_the_hook_probe_and_the_hook_owner_are_waited_for_only_within_their_bounds(self):
        """GPT's seventy-third review, F3: two waits added with the lock-owned hook defeated their bounds. The hook's
        probe, past its bound, was killed and then waited for with no bound until its pipes ended, which a descendant
        holding them could put off indefinitely; and the lock-owner test read its owner's first line with no bound.
        Both now use the bounds this file already has: the probe is ended within HOOK_PROBE_BOUNDS by B3's runner's
        end_bounded (its pipes closed, never read to their end), and the owner's line is read with a deadline, as B4b
        reads its launcher's (ready_line). Here, with those bounds made short, each must end within them, failing: the
        probe of a hook (RECORD_HOOK stood in for, in an interpreter of this test's own) whose pipes are held past its
        bounds, once where the probe then ends and once where it hangs; and the lock-owner test, run here, whose owner
        (stood in for) never says it is ready. The probe's pipes are held by this test itself: a duplicate of each of
        its write ends, kept at the probe's launch (holding_pipes) and closed only in the row's finally (release_pipes)
        (GPT's seventy-fourth review, F5: a descendant of the probe's, released by a file, could run on; its
        seventy-sixth, F1 and F4: a holder process given them over a socket could be refused that passing, and a
        refused wait skipped its ending). Each worker must have ended by its last bounded join; the owner stood in for
        is ended by end_child, each step on its own."""
        import threading
        from unittest import mock
        where = self.dir / "bounds"
        made_venv = run_bounded([sys.executable, "-m", "venv", "--without-pip", str(where / "venv")],
                                   capture_output=True, text=True, timeout=120, check=False, env=VENV_ENV)
        self.assertEqual(made_venv.returncode, 0, made_venv.stderr)
        python = str(where / "venv" / "bin" / "python")
        record = ("import json, os, sys\n"  # the probe's own record, as the recorder writes it: it is otherwise sound
                  "for _e in json.loads(os.environ.get('HOLDSHORT_RECORD') or '{}').values():\n"
                  "    open(_e['calls'], 'a').write(json.dumps({'argv': [sys.executable, *sys.orig_argv[1:]],\n"
                  "                                            'pid': os.getpid(), 'sitecustomize': None}) + '\\n')\n")
        bounds = (2.0, 2.0)

        def probe_launch(args):  # the hook's probe, as install_recording_hook launches it: its script, probe.py
            return os.path.basename(str(args[-1])) == "probe.py" and "holdshort-record-probe-" in str(args[-1])
        rows = {"the probe ends; its pipes held past its bounds": (record, "still held once it ended"),
                "the probe hangs; its pipes held past its bounds": ("import time\ntime.sleep(60)\n",
                                                                     "it did not end within 2.0 s")}
        for row, (stand_in, said) in rows.items():
            with self.subTest(row=row):
                hook: dict = {}
                done: list = []
                pipes: list = []
                worker = None
                try:
                    def install(hook=hook, done=done):
                        try:
                            install_recording_hook(python, hook)
                            done.append("it passed")
                        except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as e:
                            done.append(repr(e))
                    with mock.patch.dict(globals(), {"RECORD_HOOK": stand_in, "HOOK_PROBE_BOUNDS": bounds}), \
                            mock.patch.object(subprocess.Popen, "_execute_child", holding_pipes(pipes, probe_launch)):
                        worker = threading.Thread(target=install, daemon=True)
                        started = time.monotonic()
                        worker.start()
                        worker.join(sum(bounds) + 10)
                    took = time.monotonic() - started
                    held = len(pipes)  # the probe's stdout and stderr held here: the row ran
                finally:  # the duplicates closed, each on its own (release_pipes); the worker given its last bounded
                    # join
                    problems = release_pipes(pipes)
                    if worker is not None:
                        worker.join(120)
                self.assertEqual(problems, [], "the probe's held pipes were not all closed")
                self.assertFalse(worker.is_alive(), "the install was still running after its last bounded wait")
                remove_recording_hook(hook)  # only once nothing else can touch it
                self.assertEqual(held, 2, "the probe's stdout and stderr were not both held")
                self.assertLess(took, sum(bounds) + 10, f"the probe was waited for past its bounds: {done}")
                self.assertEqual(len(done), 1, done)
                self.assertIn(said, done[0], done)
        with self.subTest(row="the hook's owner never says it is ready"):
            real_popen, silent = subprocess.Popen, []

            def popen(argv, *args, **kwargs):  # the owner stood in for: it never prints its line
                if isinstance(argv, list) and len(argv) > 2 and "claim_hook" in str(argv[2]):
                    silent.append(real_popen([sys.executable, "-c", "import time; time.sleep(60)"], *args, **kwargs))
                    return silent[-1]
                return real_popen(argv, *args, **kwargs)
            result, done = unittest.TestResult(), []
            test = GroupIdReuse("test_a_recording_hook_is_removed_only_once_its_owner_has_ended")
            with mock.patch.object(subprocess, "Popen", popen), mock.patch.dict(globals(), {"LOCK_OWNER_READY": 2.0}):
                worker = threading.Thread(target=lambda: done.append(test.run(result)), daemon=True)
                started = time.monotonic()
                worker.start()
                worker.join(2.0 + 40)
            took = time.monotonic() - started
            # this test's own children, ended whatever the run did, each step on its own (end_child), and shown reaped
            problems = [problem for proc in silent for problem in end_child(proc)[1]]
            worker.join(120)
            self.assertEqual(problems, [], "the stand-in owner was not ended as it must be")
            self.assertFalse(worker.is_alive(), "the lock-owner test was still running after its last bounded wait")
            self.assertTrue(all(proc.returncode is not None for proc in silent), silent)
            self.assertLess(took, 2.0 + 40, "the owner's first line was waited for past its bound")
            self.assertEqual((len(silent), len(result.failures), len(result.errors), len(result.skipped)), (1, 1, 0, 0),
                             (result.failures, result.errors))
            self.assertIn("the hook's owner did not say ready within 2.0 s", result.failures[0][1])

    @unittest.skipUnless(LINUX, "SIGSTOP and /proc's process states are this test's, on Linux")
    def test_end_child_ends_a_stopped_child_whose_wait_is_refused_once(self):
        """GPT's seventy-sixth review, F1: a cleanup whose first wait raised PermissionError (it caught only the
        timeout) skipped its kill, its bounded reap and every close after it, and left a stopped child of the test's
        running. end_child, which ends this file's tests' own children, runs each step on its own. Here a real child of
        this test's stops itself (SIGSTOP) once it has said so, and its wait raises PermissionError (EPERM) once (an
        instance stand-in), then waits as it does: after its SIGKILL, or while end_child waits for its release. It must
        be killed and reaped (-SIGKILL), its pipes closed, and that refused wait named in what end_child returns, so
        that the row calling it fails naming it. GPT's seventy-ninth review, F1's sweep: a wait that raises an error
        other than an OSError (RuntimeError, an instance stand-in) once, after the SIGKILL or for the release, must be
        named and followed by the same kill and reap: it used to raise out of end_child."""
        stops = "import os, signal\nprint('stopping', flush=True)\nos.kill(os.getpid(), signal.SIGSTOP)\n"
        eperm = lambda: PermissionError(errno.EPERM, "Operation not permitted (once: a stand-in)")
        other = lambda: RuntimeError("not an OSError (once: a stand-in)")
        for row, release, said, error, shown in (
                ("its wait after its SIGKILL refused once", 0.0, "its wait after its SIGKILL failed (", eperm,
                 "PermissionError(1, "),
                ("its wait for its release refused once", 1.0, "its wait for its release failed (", eperm,
                 "PermissionError(1, "),
                ("its wait after its SIGKILL raises a non-OSError once", 0.0, "its wait after its SIGKILL failed (",
                 other, "RuntimeError("),
                ("its wait for its release raises a non-OSError once", 1.0, "its wait for its release failed (", other,
                 "RuntimeError(")):
            with self.subTest(row=row):
                child = subprocess.Popen([sys.executable, "-c", stops], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                real_wait, refused = child.wait, []

                def wait(timeout=None, real_wait=real_wait, refused=refused, error=error):
                    if not refused:
                        refused.append(timeout)
                        raise error()
                    return real_wait(timeout=timeout)
                child.wait = wait
                released, problems = False, ["end_child was not reached"]
                try:
                    self.assertEqual(ready_line(child.stdout, 30, "the child"), b"stopping")
                    deadline = time.monotonic() + 10
                    while Path(f"/proc/{child.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "T":
                        self.assertLess(time.monotonic(), deadline, "the child was not seen stopped")
                        time.sleep(0.01)
                    released, problems = end_child(child, release)
                finally:  # should end_child have left it: this test's own child, ended here as it must be
                    if child.returncode is None:
                        child.wait = real_wait
                        end_child(child)
                self.assertEqual((child.returncode, released, child.stdin.closed, child.stdout.closed),
                                 (-int(signal.SIGKILL), False, True, True))
                self.assertEqual(refused, [release or 10], "the refused wait was not the one this row refuses")
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(problems[0].startswith(said) and shown in problems[0], problems)

    @unittest.skipUnless(LINUX, "the recording hook records on Linux")
    def test_the_lock_test_skips_its_namespace_row_only_on_an_identified_refusal(self):
        """GPT's seventy-third review, F4: the lock-owner test took any exit but 0 of `unshare -rpf --mount-proc true`
        for no PID namespace here, and skipped its namespace row: a broken unshare, or a namespace whose child failed,
        hid that row. It now asks need_namespace, the probe every namespace test asks (probe_answer: "PIDNS ok", or
        unshare's own refusal, ended 1 with one line naming an errno's text; a refusal asked again as the cases run).
        Here that test is run with the namespace probe's answer stood in for (unshare taken as installed): an answer
        that is neither, and a namespace whose child fails, must fail that row; unshare's refusal must skip it, or fail
        it with HOLDSHORT_REQUIRE_PIDNS=1. So must the row that sweeps there once the owner has ended (the break test of
        3779ba3, H1), which asks the same. The rest of the test runs as it is."""
        from unittest import mock
        prefix = ["unshare", "-rpf", "--mount-proc"]
        real_run = run_bounded
        refusal = "unshare: unshare failed: Operation not permitted\n"  # EPERM's text in the C locale, as need_probe asks
        rows = {"unshare answers with something else": (2, "something else\n", "", "fail"),
                "the namespace's child fails": (1, "", "Traceback (most recent call last):\nRuntimeError: no\n", "fail"),
                "unshare's own refusal": (1, "", refusal, "skip")}
        for row, (code, out, err, outcome) in rows.items():
            for strict in (False, True):
                with self.subTest(row=row, strict=strict):
                    asked = []

                    def run(argv, *args, asked=asked, answer=(code, out, err), **kwargs):
                        if list(argv[:3]) == prefix and (PIDNS_PROBE in argv or list(argv[3:]) == ["true"]):
                            asked.append(argv)
                            return subprocess.CompletedProcess(argv, answer[0], answer[1], answer[2])
                        return real_run(argv, *args, **kwargs)
                    env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_PIDNS"}
                    if strict:
                        env["HOLDSHORT_REQUIRE_PIDNS"] = "1"
                    result = unittest.TestResult()
                    test = GroupIdReuse("test_a_recording_hook_is_removed_only_once_its_owner_has_ended")
                    # the probe's own runner (need_namespace's RUN, as this file's tests of the probes give it), and
                    # subprocess.run, by which b50f933 and earlier asked unshare itself
                    test.need_namespace = lambda p, cannot, test=test, run=run: GroupIdReuse.need_namespace(
                        test, p, cannot, run)
                    with mock.patch.object(subprocess, "run", run), mock.patch.object(shutil, "which", lambda name: name), \
                            mock.patch.dict(os.environ, env, clear=True):
                        test.run(result)
                    expected = "fail" if strict else outcome
                    every = [(str(t), why) for t, why in [*result.failures, *result.errors, *result.skipped]]
                    self.assertTrue(asked, f"the namespace probe was not asked: {every}")

                    def ours(outcomes) -> list:  # the namespace rows' (the live row's, and the one once the owner has
                        # ended): another row's is left to the environment, which may lack its prerequisite (the
                        # fresh tester of 3670367, F2: under a /proc mounted subset=pid the outside rows skipped, and
                        # this test counted them)
                        return [(str(t), why) for t, why in outcomes if "in a PID namespace of its own" in str(t)]
                    namespace_row = ours([*result.failures, *result.errors, *result.skipped])
                    self.assertEqual((len(ours(result.failures)), len(ours(result.errors)), len(ours(result.skipped))),
                                     (2, 0, 0) if expected == "fail" else (0, 0, 2), every)
                    self.assertEqual(sorted(t.rsplit("(sweeper=", 1)[-1] for t, _ in namespace_row),
                                     ["'in a PID namespace of its own')",
                                      "'once the owner has ended, in a PID namespace of its own')"], namespace_row)
                    others = [(str(t), why) for t, why in [*result.failures, *result.errors]
                              if (str(t), why) not in namespace_row
                              and not (strict and "HOLDSHORT_REQUIRE_PIDNS=1, but " in why)]  # strict: only an
                    self.assertEqual(others, [], "another row failed")  # identified unmet prerequisite may fail

    @unittest.skipUnless(LINUX, "the recording hook records on Linux")
    def test_the_outside_stand_in_takes_a_thread_of_the_owner_with_its_digits_for_the_owner(self):
        """ChatGPT's review of c1c32136, P2-03: outside the PID view, the stand-in's preflight asked that /proc/<owner>0
        be not hidden, as a pid that only begins with the owner's digits; but a thread of the owner's can have that tid
        (owner 123, thread 1230), which is the owner's own and hidden, so a right stand-in was refused. Here, in a PID
        namespace of its own, the owner's second thread is given the tid <owner>0 (ns_last_pid, written by the owner
        before it starts the thread), and the stand-in is made outside the PID view for that owner: it must take that
        thread for the owner's, and be made."""
        import shutil as _shutil
        prefix = ("unshare", "-rpf", "--mount-proc", "--kill-child")
        if not _shutil.which("unshare"):
            self.no_pid_namespace("unshare is missing")
        self.need_namespace(prefix[:3], self.no_pid_namespace)
        owner_code = ("import os, sys, threading\n"
                      "try:\n"
                      "    with open('/proc/sys/kernel/ns_last_pid', 'w') as f:  # the next tid: <owner>0\n"
                      "        f.write(str(os.getpid() * 10 - 1))\n"
                      "except OSError as e:\n"
                      "    print('NO_LAST_PID', os.strerror(e.errno), flush=True)\n"
                      "    sys.exit(0)\n"
                      "thread = threading.Thread(target=sys.stdin.read, daemon=True)\n"
                      "thread.start()\n"
                      "print(thread.native_id, flush=True)\n"
                      "thread.join()\n")
        maker = ("import importlib.util, json, os, subprocess, sys\n"
                 "sys.path.insert(0, sys.argv[1])\n"
                 "spec = importlib.util.spec_from_file_location('holdshort_hooks', sys.argv[2])\n"
                 "m = importlib.util.module_from_spec(spec)\n"
                 "spec.loader.exec_module(m)\n"
                 "owner = subprocess.Popen([sys.executable, '-c', sys.argv[3]], stdin=subprocess.PIPE, "
                 "stdout=subprocess.PIPE, text=True)\n"
                 "said = owner.stdout.readline().split()\n"
                 "print(json.dumps([owner.pid, said]), flush=True)\n"
                 "if said and said[0] != 'NO_LAST_PID':\n"
                 "    m.hide_from_proc('hidden, outside the PID view', owner.pid)\n"
                 "    print('made', flush=True)\n"
                 "owner.stdin.close()  # its end (os.kill of its pid is the stand-in's ESRCH now)\n"
                 "owner.wait(timeout=30)\n")
        done = run_bounded([*prefix, sys.executable, "-c", maker, str(ROOT / "tools"), str(Path(__file__).resolve()),
                            owner_code], capture_output=True, text=True, timeout=60, check=False,
                           env={**os.environ, "TMPDIR": str(self.dir)})
        lines = done.stdout.splitlines()
        self.assertTrue(lines, ("the namespace said nothing", done.returncode, done.stderr))
        pid, said = json.loads(lines[0])
        if said[:1] == ["NO_LAST_PID"]:
            self.no_pid_namespace(f"the next pid cannot be chosen there: {' '.join(said[1:])}")
        self.assertEqual(said, [f"{pid}0"], f"the owner's thread was not given the tid {pid}0: {said}")
        self.assertEqual((done.returncode, lines[1:]), (0, ["made"]), done.stderr)

    @unittest.skipIf(WINDOWS, "the stand-in's pipe is polled as it is elsewhere than on Windows")
    def test_run_bounded_names_a_pipe_whose_close_was_refused(self):
        """GPT's seventy-seventh review, F2: close_pipes ignored every close's error, so run_bounded's caller never saw
        a pipe left open. Here run_bounded's child has its stdout's close refused before close(2) runs (a file object
        that then forgets its descriptor, as FileIO does), on a pipe of the test's own: run_bounded must fail naming
        that refusal, with the descriptor closed by close_all's retry, nothing kept for the run's teardown, and the
        child ended and reaped. Two rows: the child past its timeout, the pipe's write end held; and (GPT's
        seventy-eighth review, F2) a child that ends at once, its output ("ran") then its end of file read: there,
        Popen.communicate closed the pipe itself at its end, and its refused close left the descriptor open, out of
        close_pipes's reach; run_bounded now reads it itself (read_pipes), and close_pipes closes it."""
        from unittest import mock
        real_popen, children = subprocess.Popen, []

        class Refusing:  # the child's stdout as run_bounded reads it: a pipe of the test's, whose close is refused
            def __init__(self, fd: int) -> None:
                self.fd, self.closed = fd, False

            def fileno(self) -> int:
                return self.fd

            def close(self) -> None:
                self.closed = True
                raise PermissionError(errno.EPERM, "Operation not permitted (a stand-in)")
        for row, argv, timeout, said, status in (
                ("past its timeout, its pipe's write end held", [sys.executable, "-c", "import time; time.sleep(30)"],
                 1.0, "did not end within 1.0 s (killed)", -int(signal.SIGKILL)),
                ("it ends at once, its output read to its end", [sys.executable, "-c", "pass"], 10.0, None, 0)):
            with self.subTest(row=row):
                children.clear()
                ours: list[int] = []  # the test's pipe's ends, each until it is shown closed
                refused: list[int] = []  # the descriptor its stand-in stdout has

                def popen(*args, ours=ours, refused=refused, said=said, **kwargs):
                    proc = real_popen(*args, **kwargs)
                    children.append(proc)
                    self.assertEqual(close_all([proc.stdout]), [])  # its own stdout pipe, never read: it writes nothing
                    ours.extend(os.pipe())  # in the test's record from the moment they exist
                    if said is None:  # its output, then its end of file: the write end closed
                        os.write(ours[1], b"ran\n")
                        self.assertEqual(close_all([ours.pop()]), [])
                    refused.append(ours[0])
                    proc.stdout = Refusing(ours[0])
                    return proc
                before = list(UNCLOSED)
                try:
                    with mock.patch.object(subprocess, "Popen", popen), self.assertRaises(AssertionError) as raised:
                        run_bounded(argv, timeout=timeout, after_kill=10.0)
                    try:
                        os.fstat(refused[0])
                        closed = False
                    except OSError as e:
                        closed = e.errno == errno.EBADF
                    if closed:
                        ours.remove(refused[0])
                    text = str(raised.exception)
                    if said:
                        self.assertIn(said, text)
                    else:  # nothing but the refused close: it ended, its output read
                        self.assertEqual(text.count("; "), 0, text)
                    self.assertIn(f"'s pipe: descriptor {refused[0]}'s close was refused (PermissionError(1, ", text)
                    self.assertEqual((closed, UNCLOSED, [c.returncode for c in children]), (True, before, [status]),
                                     text)
                finally:  # each step on its own: the test's child ended (end_child), what is left of its pipe closed
                    ended = [problem for child in children for problem in end_child(child)[1]]
                    ended += close_all(ours)
                self.assertEqual(ended, [], "the test's child or pipe was not ended as it must be")

    @unittest.skipUnless(LINUX, "this test's stand-ins for a held pipe and a refused wait are tried on Linux")
    def test_run_bounded_ends_within_its_bounds_whatever_its_child_does(self):
        """GPT's seventy-fourth review, F4: the runner's own subprocess.run calls in this PR's code were taken for
        bounded, but past its timeout subprocess.run kills its child and then waits for it with no bound, so a child
        its kill does not end (an uninterruptible one) holds the runner for ever. They now go through run_bounded,
        end_bounded's bounds (its timeout, then a kill and a wait of AFTER_KILL s, its pipes never read to their end).
        Here, with a timeout and an AFTER_KILL of 1 s, every row must return within those 2 s and a margin of 3 s:
        a child that ends at once (its CompletedProcess, its output decoded; CalledProcessError where checked and it
        ended with 3); a child past its timeout, which its kill ends (named, and killed); a child its kill does not end
        (Popen.kill stood in for, doing nothing, for an uninterruptible process), named as not seen to end; a child
        that ends at once, its pipes held past the deadline (named); and that child read in threads, as on Windows
        (READ_IN_THREADS: a thread of read_pipes's own per pipe, reading it to its end, never closing it), where a
        close of a pipe its thread still reads could wait for that end (close_pipes leaves it to the thread, named, and
        end_child closes it once the pipe is released and the thread has ended). Each row runs in a thread
        of its own, joined within those bounds and 5 s more, so a run that never returns fails its row. GPT's
        seventy-fifth review, F2 and F4, and its seventy-sixth, F1 and F4: what held the child's pipes was first its
        own descendant, pinned by a pidfd, then a holder process given them over a socket, each a mechanism a sandbox
        can refuse, and a refused wait skipped the holder's ending. The child's pipes are now held by this test itself:
        a duplicate of each write end, kept at its launch (holding_pipes) and closed only in the row's finally
        (release_pipes), so they are held past run_bounded's deadline and are never released on their own; no other
        process, no descriptor passing, no pidfd. A new row: its wait refused once (Popen.wait stood in for: EPERM, then
        the real wait), which run_bounded must still follow with a kill and a bounded reap, naming the refused wait.
        GPT's seventy-seventh review, F1: past its deadline, a refused kill, or a first refused wait after it, ended
        run_bounded's teardown at once and left a live child unreaped; it now goes through kill_and_reap. Two rows of a
        still-running child: its first SIGKILL refused once (Popen.kill stood in for), and its first wait after its
        SIGKILL refused once (Popen.wait): each must be ended by run_bounded's SIGKILL and reaped, the refusal named.
        GPT's seventy-eighth review, F1: past its deadline, end_bounded's status check (Popen.poll) raised out of it
        before kill_and_reap, and left the child running. A row of a still-running child whose status check is refused
        once (Popen.poll stood in for): it must be killed and reaped by run_bounded, the refusal named. And its F2:
        end_bounded no longer reads through Popen.communicate (read_pipes); the Windows row reads in read_pipes's own
        threads (READ_IN_THREADS), on Linux too.
        GPT's seventy-ninth review, F1: a failure of the reading itself raised out of read_pipes before end_bounded's
        kill_and_reap, and left the child running. Rows of a short-lived child (it sleeps 15 s), each of which
        run_bounded must kill and reap (-SIGKILL, well before its own end, and before this row's cleanup), naming the
        failure: its pipes' poll refused once (select.poll stood in for: a real poller whose first poll raises ENOMEM),
        and, read in threads as on Windows, its second reader thread's start refused (threading.Thread.start stood in
        for, for read_pipes's readers only: RuntimeError, as when no thread can be started), the first reader reading
        on. And the sweep's: an error other than an OSError (RuntimeError) once from its status check (Popen.poll), and
        from its first SIGKILL (Popen.kill), each named and followed by the bounded kill and reap.
        After each row, each step on its own: the held write ends closed; the row's thread and the reader threads
        each joined within 10 s; each child of run_bounded's (each Popen recorded) ended (end_child). Then nothing
        collected, the thread ended, every child reaped, and in the threads' row both reader threads present and ended
        and both pipes closed."""
        import contextlib
        import select
        import threading
        from unittest import mock
        real_popen, children = subprocess.Popen, []

        def recording_popen(*args, **kwargs):
            children.append(real_popen(*args, **kwargs))
            return children[-1]

        def run(argv, **kwargs):  # (its answer, or the exception it raised; the seconds it took)
            started = time.monotonic()
            try:
                with mock.patch.object(subprocess, "Popen", recording_popen):
                    answer = run_bounded(argv, timeout=1.0, after_kill=1.0, **kwargs)
            except (AssertionError, subprocess.SubprocessError) as e:
                answer = e
            return answer, time.monotonic() - started

        def into(result, argv, kwargs):  # run's answer, from a thread of its own
            result.append(run(argv, **kwargs))

        def eperm():
            return PermissionError(errno.EPERM, "Operation not permitted (once: a stand-in)")

        def refused_kill_once(refused: list, error=eperm):  # Popen.kill stood in for: ERROR once, then the real kill
            real_kill = real_popen.kill

            def kill(proc):
                if not refused:
                    refused.append(proc.pid)
                    raise error()
                return real_kill(proc)
            return kill

        def refused_poll_once(refused: list, error=eperm):  # Popen.poll stood in for: ERROR once, then the real poll
            real_poll = real_popen.poll

            def poll(proc):
                if not refused:
                    refused.append(proc.pid)
                    raise error()
                return real_poll(proc)
            return poll

        def other_error():
            return RuntimeError("not an OSError (once: a stand-in)")

        def poller_refused_once(refused: list):  # select.poll stood in for: a real poller whose first poll raises
            real = select.poll  # ENOMEM, then polls as it does

            class Poller:
                def __init__(self):
                    self.real = real()

                def register(self, *args):
                    return self.real.register(*args)

                def unregister(self, *args):
                    return self.real.unregister(*args)

                def poll(self, *args):
                    if not refused:
                        refused.append("poll")
                        raise OSError(errno.ENOMEM, "Cannot allocate memory (once: a stand-in)")
                    return self.real.poll(*args)
            return Poller

        def second_reader_refused(refused: list):  # threading.Thread.start stood in for: read_pipes's second reader
            real_start = threading.Thread.start  # thread refused (RuntimeError); every other thread started as it is
            readers: list = []

            def start(thread):
                if getattr(getattr(thread, "_target", None), "__name__", None) == "reader":
                    readers.append(thread)
                    if len(readers) == 2:
                        refused.append(thread.name)
                        raise RuntimeError("can't start new thread (a stand-in)")
                return real_start(thread)
            return start

        def refused_once(refused: list):  # Popen.wait stood in for: PermissionError once, then the real wait
            real_wait = real_popen.wait

            def wait(proc, timeout=None):
                if not refused:
                    refused.append(proc.pid)
                    raise PermissionError(errno.EPERM, "Operation not permitted (once: a stand-in)")
                return real_wait(proc, timeout=timeout)
            return wait
        held = ("AssertionError", "ended, but its pipes were still held")
        ends = [sys.executable, "-c", "pass"]
        short = [sys.executable, "-c", "import time; time.sleep(15)"]  # ends on its own, well after the rows' bounds
        unread = "'s pipes could not be read (its pipes' reading failed ("
        second = "its second reader thread's start refused (read in threads, as on Windows)"
        # (the row, the child, run_bounded's arguments, its failure or None, whether this test holds its pipes)
        rows = (("it ends at once", [sys.executable, "-c", "print('ran')"], {"text": True}, None, False),
                ("checked, it ends with 3", [sys.executable, "-c", "raise SystemExit(3)"], {"check": True},
                 ("CalledProcessError", "returned non-zero exit status 3"), False),
                ("past its timeout", [sys.executable, "-c", "import time; time.sleep(30)"], {},
                 ("AssertionError", "did not end within 1.0 s (killed)"), False),
                ("its kill does nothing", [sys.executable, "-c", "import time; time.sleep(30)"], {},
                 ("AssertionError", "not seen to end within 1.0 s of its SIGKILL"), False),
                ("its first SIGKILL refused once", [sys.executable, "-c", "import time; time.sleep(30)"], {},
                 ("AssertionError", "its SIGKILL was refused (PermissionError(1, "), False),
                ("its first wait after its SIGKILL refused once", [sys.executable, "-c", "import time; time.sleep(30)"],
                 {}, ("AssertionError", "its wait after its SIGKILL failed (PermissionError(1, "), False),
                ("its wait refused once", ends, {}, ("AssertionError", "'s wait failed (PermissionError(1, "), False),
                ("its status check refused once", [sys.executable, "-c", "import time; time.sleep(30)"], {},
                 ("AssertionError", "'s status check failed (PermissionError(1, "), False),
                ("its pipes held past its deadline", ends, {}, held, True),
                ("read in threads (as on Windows), its pipes held past its deadline", ends, {}, held, True),
                ("its pipes' poll refused once", short, {}, ("AssertionError", unread + "OSError(12, "), False),
                (second, short, {}, ("AssertionError", unread + "RuntimeError("), False),
                ("its status check raises a non-OSError once", short, {},
                 ("AssertionError", "'s status check failed (RuntimeError("), False),
                ("its first SIGKILL raises a non-OSError once", short, {},
                 ("AssertionError", "its SIGKILL was refused (RuntimeError("), False))
        stood_in = ("its pipes' poll refused once", second, "its status check raises a non-OSError once",
                    "its first SIGKILL raises a non-OSError once")
        for row, argv, kwargs, failure, holding in rows:
            with self.subTest(row=row):
                children.clear()
                pipes: list = []
                problems: list[str] = []
                readers: list = []
                worker = None
                refused: list = []
                try:
                    with contextlib.ExitStack() as stack:
                        if row == "its kill does nothing":
                            stack.enter_context(mock.patch.object(real_popen, "kill", lambda proc: None))
                        if row == "its first SIGKILL refused once":
                            stack.enter_context(mock.patch.object(real_popen, "kill", refused_kill_once(refused)))
                        if row in ("its wait refused once", "its first wait after its SIGKILL refused once"):
                            stack.enter_context(mock.patch.object(real_popen, "wait", refused_once(refused)))
                        if row == "its status check refused once":
                            stack.enter_context(mock.patch.object(real_popen, "poll", refused_poll_once(refused)))
                        if row == "its status check raises a non-OSError once":
                            stack.enter_context(mock.patch.object(real_popen, "poll",
                                                                  refused_poll_once(refused, other_error)))
                        if row == "its first SIGKILL raises a non-OSError once":
                            stack.enter_context(mock.patch.object(real_popen, "kill",
                                                                  refused_kill_once(refused, other_error)))
                        if row == "its pipes' poll refused once":
                            stack.enter_context(mock.patch.object(select, "poll", poller_refused_once(refused)))
                        if row == second:
                            stack.enter_context(mock.patch.object(threading.Thread, "start",
                                                                  second_reader_refused(refused)))
                        if "read in threads" in row:
                            stack.enter_context(mock.patch.object(sys.modules[__name__], "READ_IN_THREADS", True))
                        if holding:  # held by this test, past the deadline, until this row's finally
                            stack.enter_context(mock.patch.object(real_popen, "_execute_child", holding_pipes(
                                pipes, lambda args, argv=argv: list(args) == argv)))
                        result: list = []
                        worker = threading.Thread(target=into, args=(result, argv, kwargs), daemon=True)
                        worker.start()
                        worker.join(2.0 + 3.0 + 5.0)
                        answer, took = result[0] if result else ("it had not returned", float("inf"))
                        left_by_it = [c.returncode for c in children]  # before this row's own cleanup
                    if holding:
                        self.assertEqual(len(pipes), 2, "the child's stdout and stderr were not both held")
                    if "refused once" in row or row in stood_in:
                        self.assertEqual(len(refused), 1, "the stand-in was not reached")
                    self.assertLess(took, 2.0 + 3.0, f"run_bounded took {took:.1f} s: {answer!r}")
                    if failure is None:
                        self.assertEqual((type(answer).__name__, answer.returncode, answer.stdout), ("CompletedProcess", 0, "ran\n"))
                    else:
                        self.assertEqual(type(answer).__name__, failure[0], repr(answer))
                        self.assertIn(failure[1], str(answer))
                finally:  # each step on its own (GPT's seventy-sixth review, F1): the held write ends closed; the
                    # row's thread and the reader threads each joined within a bound; each child of run_bounded's, this
                    # test's own, ended (end_child)
                    problems += release_pipes(pipes)
                    readers = [(c, name, getattr(c, name, None)) for c in children
                               for name in ("stdout_thread", "stderr_thread")]
                    for thread in [worker, *(r[2] for r in readers)]:
                        if thread is not None and thread.ident is not None:  # a thread never started (its start
                            # refused) has nothing to join
                            thread.join(10)
                    for child in children:
                        problems += end_child(child)[1]
                self.assertEqual(problems, [], "this row's processes and pipes were not all ended as they must be")
                self.assertFalse(worker.is_alive(), "run_bounded had not returned 10 s after its child's pipes' release")
                self.assertTrue(children and all(c.returncode is not None for c in children), children)
                if row.startswith("read in threads"):  # both readers there, ended, each pipe closed after its end
                    self.assertEqual([(name, thread is not None and not thread.is_alive()) for _, name, thread in readers],
                                     [("stdout_thread", True), ("stderr_thread", True)], readers)
                    self.assertTrue(all(c.stdout.closed and c.stderr.closed for c in children), children)
                if row in ("past its timeout", "its first SIGKILL refused once",
                           "its first wait after its SIGKILL refused once",
                           "its status check refused once", *stood_in):  # killed and reaped by run_bounded itself
                    # (for a short-lived child, well before its own end at 15 s: run_bounded returned within 5 s)
                    self.assertEqual(left_by_it, [-int(signal.SIGKILL)], "run_bounded left its child unreaped")
                if row == second:  # the first reader started, and ended
                    # once its child was killed; the second never started; both pipes closed
                    self.assertEqual([(name, thread is not None and thread.is_alive()) for _, name, thread in readers],
                                     [("stdout_thread", False), ("stderr_thread", False)], readers)
                    self.assertEqual([r[2].ident is not None for r in readers], [True, False], readers)
                    self.assertTrue(all(c.stdout.closed and c.stderr.closed for c in children), children)
                if row == "its kill does nothing":  # its kill stood in for: ended by this row's own cleanup
                    self.assertEqual(children[0].returncode, -int(signal.SIGKILL))

    @unittest.skipUnless(LINUX, "the recording hook records on Linux")
    def test_the_recording_hook_starts_after_the_whole_startup(self):
        """GPT's seventy-second review, F2: the recording hook ran sitecustomize itself from its .pth, while site was
        still reading its site directories, so a sitecustomize deciding once from a later directory decided otherwise
        when recorded. Here an interpreter of this test's own (a virtual environment of this runner's interpreter, with
        the system site-packages, so that site reads its own site-packages, then the base's) holds, in its own
        site-packages, this test's own recording hook (install_recording_hook), a sitecustomize that decides once, at its
        import, whether a module of a later directory can be imported, and, sorted after the hook's .pth, a .pth naming
        that later directory and one that keeps the names of the modules loaded when site reads it. A script of this
        test's prints the startup state it finds (that decision, the sitecustomize's file, sys.path, whether
        usercustomize was imported, and the modules loaded when that later .pth was read and when the sitecustomize was
        imported) and then opens a pidfd of itself. Started in each launch role (the keeper's -E -s, the watchdog's no
        flags), recorded (the hook's variable, and HOLDSHORT_RECORD naming it) and not, both must print the same state,
        the later module seen, and the recorded one's record must hold the script's own pidfd_open: the recorder is
        still in place when the script runs (GPT's seventy-third review, F1: the hook's file, json and signal with it,
        was run from its .pth, so the later .pth and the sitecustomize found modules loaded that an unrecorded startup
        had not)."""
        if not hasattr(os, "pidfd_open"):
            self.pidfds_unusable("this Python has no pidfd_open, by which the recorder is shown in place")
        where = self.dir / "startup"
        later, script = where / "later", where / "script.py"
        later.mkdir(parents=True)
        made = run_bounded([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages",
                               str(where / "venv")], capture_output=True, text=True, timeout=120, check=False,
                           env=VENV_ENV)
        self.assertEqual(made.returncode, 0, made.stderr)
        python = str(where / "venv" / "bin" / "python")
        site_dir = Path(recording_site(python))
        self.assertTrue(str(site_dir).startswith(os.path.realpath(where / "venv")), site_dir)
        (later / "holdshort_later_marker.py").write_text("")
        (site_dir / "sitecustomize.py").write_text("import sys\n"
                                                   "MODULES = sorted(sys.modules)\n"
                                                   "try:\n"
                                                   "    import holdshort_later_marker\n"
                                                   "    DECISION = 'the later module was seen'\n"
                                                   "except ImportError:\n"
                                                   "    DECISION = 'the later module was missing'\n")
        (site_dir / "zzzzzz_later.pth").write_text(f"{os.path.relpath(later, site_dir)}\n")  # read after the hook's zzzz_ .pth
        (site_dir / "zzzzzz_modules.pth").write_text("import sys; sys.holdshort_later_pth = sorted(sys.modules)\n")
        script.write_text("import json, os, sys\n"
                          "custom = sys.modules.get('sitecustomize')\n"
                          "state = {'decision': getattr(custom, 'DECISION', None),\n"
                          "         'sitecustomize': getattr(custom, '__file__', None), 'path': sys.path,\n"
                          "         'usercustomize': 'usercustomize' in sys.modules,\n"
                          "         'later_pth_modules': getattr(sys, 'holdshort_later_pth', None),\n"
                          "         'sitecustomize_modules': getattr(custom, 'MODULES', None)}\n"
                          "print(json.dumps(state), flush=True)\n"
                          "try:\n"
                          "    os.close(os.pidfd_open(os.getpid()))\n"
                          "except OSError:\n"
                          "    pass\n")
        base = {k: v for k, v in os.environ.items() if not k.startswith("HOLDSHORT_RECORD")}
        # where this interpreter's standard library has a sitecustomize of its own, it is found first, and the venv's
        # is never imported: the order cannot be shown through it here, and the test says so (an identified reason)
        for role, flags in LAUNCH_ROLES.items():
            done = run_bounded([python, *flags, str(script)], capture_output=True, text=True, timeout=60, env=base,
                                  check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            found = as_here(json.loads(done.stdout.strip().splitlines()[-1])["sitecustomize"])
            if found is None or os.path.realpath(found) != os.path.realpath(site_dir / "sitecustomize.py"):
                why = (f"{python} imports another sitecustomize ({found}) ahead of its site-packages' in the {role}'s "
                       f"launch, so the startup order cannot be shown through it")
                if os.environ.get("HOLDSHORT_REQUIRE_SECCOMP") == "1":
                    self.fail(f"HOLDSHORT_REQUIRE_SECCOMP=1, but {why}")
                self.skipTest(why)
        hook: dict = {}
        self.addCleanup(remove_recording_hook, hook)
        install_recording_hook(python, hook)
        self.assertTrue(Path(hook["pth"]).parent == site_dir, hook)
        for role, flags in LAUNCH_ROLES.items():
            with self.subTest(role=role):
                log = where / f"{role}.jsonl"
                states = {}
                for how, env in (("unrecorded", base),
                                 ("recorded", dict(base, HOLDSHORT_RECORD=json.dumps({os.path.realpath(script): {
                                     "calls": str(log)}}), **{hook["variable"]: hook["value"]}))):
                    done = run_bounded([python, *flags, str(script)], capture_output=True, text=True, timeout=60,
                                          env=env, check=False)
                    self.assertEqual(done.returncode, 0, (how, done.stderr))
                    states[how] = json.loads(done.stdout.strip().splitlines()[-1])
                for key in ("later_pth_modules", "sitecustomize_modules"):  # named, before the whole state
                    differ = sorted(set(states["recorded"][key] or ()) ^ set(states["unrecorded"][key] or ()))
                    self.assertEqual(differ, [], f"{key}: the modules loaded differed when recorded: {differ}")
                self.assertEqual(states["recorded"], states["unrecorded"], "the recorded launch's startup differed")
                self.assertEqual(states["unrecorded"]["decision"], "the later module was seen", states)
                self.assertTrue(states["unrecorded"]["later_pth_modules"] and states["unrecorded"]["sitecustomize_modules"],
                                f"the later .pth or the sitecustomize did not keep the modules it found: {states}")
                record = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
                self.assertTrue(record, f"the recorded launch was not recorded: {states}")
                self.assertEqual(as_here(record[0]["sitecustomize"]), os.path.realpath(site_dir / "sitecustomize.py"), record)
                self.assertEqual([e["call"] for e in record[1:]], ["pidfd_open"], record)
                self.assertEqual(record[1]["pid"], record[0]["pid"], record)

    @unittest.skipIf(WINDOWS, "the keeper is POSIX")
    def test_r9_and_r12_fail_where_their_command_saw_no_mark_by_its_deadline(self):
        """GPT's seventieth review, F2: R9 and R12 showed only that the supervisor's mark existed after the run, so a
        mark written after the command had given up waiting (its deadline) passed as one it had seen (the command now
        kills nothing without the mark: GPT's seventy-second review, F1). Here the mark is late: this test's stand-in in the case's own process (a prelude) holds the mark's rename
        for 2 s, past the command's deadline of 1 s (CASE_ACK_DEADLINE). The supervisor has taken the report then, and
        the mark is written all the same: it exists after the run, but the command's own record says it saw none, and
        R9's and R12's check of that record (assert_command_saw_the_mark) must fail."""
        prelude = ("import os, time\n"
                   "os.environ['CASE_ACK_DEADLINE'] = '1'\n"
                   "_rename = os.rename\n"
                   "def rename(src, dst, *args, **kwargs):\n"
                   "    if str(dst).endswith('report-taken'):\n"
                   "        time.sleep(2)\n"
                   "    return _rename(src, dst, *args, **kwargs)\n"
                   "os.rename = rename\n")
        for name in ("keeper-killed", "keeper-autoreaped"):
            with self.subTest(case=name):
                r = self.case(name, prelude=prelude)
                if r.get("pidfds_unusable"):  # R9's case ended before its command ran: nothing here to check
                    self.pidfds_unusable(r["pidfds_unusable"])
                self.assertTrue(r["report_taken"], f"the supervisor's mark was not written at all: {r}")
                self.assertIsNotNone(r["command_saw"], f"the command left no record: {r}")
                self.assertIsNone(r["command_saw"]["seen"], f"the command saw a mark written after its deadline: {r}")
                with self.assertRaises(AssertionError, msg=r):
                    self.assert_command_saw_the_mark(r)
                # and a mark naming another process than this command fails it too
                other = dict(r, command_saw=dict(r["command_saw"], seen=r["child"] + 1))
                with self.assertRaises(AssertionError, msg=other):
                    self.assert_command_saw_the_mark(other)

    @unittest.skipUnless(LINUX, "pidfds are Linux")
    def test_the_keeper_killer_signals_no_pid_number(self):
        """GPT's seventy-first review, F1: R9's and R12's command (KEEPER_KILLER) re-read getppid() after its wait and,
        where its Python lacked or refused a pidfd call, killed that number with os.kill; by then the keeper could have
        ended, and the number be another process's. GPT's seventy-second review, F1: it pinned whatever getppid() named
        at its start, which is the keeper's adopter where the keeper ended before that, and killed it after its wait
        whether or not the supervisor's mark had come. Here the command runs as it is, but under a stand-in keeper (a
        disposable process of this test's, started as production starts its keeper: `python -E -s .../host_keeper.py
        REPORT CONTROL LC_CTYPE -- COMMAND`, which writes the supervisor's mark of the command's pid unless the row
        says not) and with a recorder installed before it (its prelude): every os.kill and os.killpg, and every
        pidfd_send_signal with the pid its pidfd names (/proc/self/fdinfo), is written down; a pidfd send to anything
        but the command's own children is recorded and not sent (or refused, EPERM, in the send-refused row), and
        os.kill reaches only its own unreaped children. Its stuck sleep ends it, once its own children are ended. In
        each row the command must never signal a pid number but its own children's, and its only pidfd send must go to
        the keeper it pinned and confirmed at its start:
        - as it is: one SIGKILL through the pidfd of its keeper; its record says "pidfd";
        - its parent lost before the pin (getppid() names another process when the open is checked): nothing is sent;
        - its parent lost during its wait (getppid() names another process after the pin): the SIGKILL still goes to
          the keeper it pinned, never to the one getppid() names then;
        - the keeper ended before the command's first getppid(): the stand-in keeper starts the command and exits at
          once, and the command, held by its prelude until it is adopted (by the stand-in adopter, below), starts only
          then: its parent is the adopter, which is not its keeper's launch of it, and nothing is sent;
        - no mark: its keeper is pinned and confirmed, but the supervisor's mark never comes: nothing is sent;
        - the open refused (EPERM), the send refused (EPERM), and a Python without pidfd_open: nothing reaches any pid
          but its own children, and its record says why ("none: ...");
        - B3's teardown test's stand-in case (B3_SIGNALLING_CASE), which signals its parent, B3's reaper: its reaper
          ended before its first getppid(), it signals nothing (the class audit of F1).
        The rows that do not stand in for the open make the real one, of the stand-in keeper: where it is refused here
        (EPERM, ENOSYS), as a sandbox may refuse it, that row is an unmet prerequisite (skipped, or failed with
        HOLDSHORT_REQUIRE_SECCOMP=1), once no number and nothing through a pidfd is shown signalled. Every row runs
        under a stand-in adopter (stand_in_adopter: B3_ADOPTER, a subreaper of its own, never this runner), bounded by
        B3's runner and torn down by B3's own teardown, in a pid namespace of its own where one can be made; the
        stand-in keeper is its child, and the stand-in keeper and the command must each end with 0 (GPT's seventy-third
        review, F6: the adopter's own teardown waited for its children with no bound)."""
        if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            self.pidfds_unusable("this Python lacks a pidfd call the command's pin needs")
        own_pid_view()  # the command identifies its keeper by its pid in /proc
        recorder = SIGNAL_RECORDER
        # the stand-in keeper, named as production's: it starts the command (what follows "--"), writes the
        # supervisor's mark of its pid (by rename, as ACK_REPORT does) unless told not, and, told to leave, exits at
        # once; else it ends as its command ends. Its wait for the command is bounded by the stand-in adopter's: its
        # bound, then B3's teardown, which ends both (the class sweep of GPT's seventy-third review: the SIGTERM path
        # it had, with a wait after its SIGKILL that had no bound, is gone with the test's SIGTERM)
        stand_in_keeper = ("import os, subprocess, sys\n"
                           "how, cmd = os.environ['STAND_IN_KEEPER'], sys.argv[sys.argv.index('--') + 1:]\n"
                           "p = subprocess.Popen(cmd, env=dict(os.environ, HELD_PARENT=str(os.getpid())))\n"
                           "if how != 'no mark':\n"
                           "    mark = os.path.join(cmd[3], 'report-taken')\n"
                           "    open(mark + '.part', 'w').write(str(p.pid))\n"
                           "    os.rename(mark + '.part', mark)\n"
                           "if how == 'leave':\n"
                           "    os._exit(0)\n"
                           "sys.exit(p.wait())\n")
        # Every row's tree runs under the stand-in adopter (stand_in_adopter: B3_ADOPTER, a subreaper of its own, this
        # runner's setting never touched), bounded by B3's runner and torn down by B3's own teardown, in a pid namespace
        # of its own where one can be made (GPT's seventy-third review, F6: the adopter's own teardown waited for its
        # children with no bound). Its direct child is the stand-in keeper; in the adoption rows, the command is adopted
        prefix = self.stand_in_prefix()
        keeper_dir = self.dir / "stand-in"
        keeper_dir.mkdir()
        (keeper_dir / "host_keeper.py").write_text(stand_in_keeper)
        rows = {"as it is": "pidfd", "parent lost before the pin": "none: its parent changed before its pidfd was pinned",
                "parent lost during the wait": "pidfd",
                "keeper gone before its first sample": "none: its parent ({adopter}) is not confirmed as its keeper: "
                                                       "its command line is not the keeper's launch of this command (",
                "no mark": "none: the supervisor's mark of its report did not come by its deadline",
                "open refused": "none: os.pidfd_open of its parent refused (EPERM)",
                "send refused": "none: signal.pidfd_send_signal to its parent refused (EPERM)",
                "no pidfd_open": "none: this Python lacks pidfd_open"}
        for row, said in rows.items():
            with self.subTest(row=row):
                d = self.dir / ("killer-" + row.replace(" ", "-"))
                d.mkdir()
                code = recorder.replace("ROW", repr(row)) + KEEPER_KILLER
                launch = [sys.executable, "-E", "-s", str(keeper_dir / "host_keeper.py"), "0", "0", "null", "--",
                          sys.executable, "-c", code, str(d), "1"]
                adopted = row == "keeper gone before its first sample"
                how = "leave" if adopted else "no mark" if row == "no mark" else "stay"
                adopter, _ = self.stand_in_adopter(launch, prefix, dict(os.environ, STAND_IN_KEEPER=how,
                                                                       SIGNAL_LOG=str(d / "signals.jsonl")))
                signals = [json.loads(line) for line in (d / "signals.jsonl").read_text().splitlines()] \
                    if (d / "signals.jsonl").exists() else []
                # the stand-in keeper ended with 0, and so did the command: the keeper's own child, whose end it ends
                # with, or, adopted, the adopter's
                commands = [e["self"] for e in signals if e["call"] == "adopted"]
                self.assertEqual([adopter["statuses"].get(str(pid)) for pid in [adopter["child"], *commands]],
                                 [0] * (1 + len(commands)), adopter)
                keeper = int((d / "keeper.pid").read_text())
                # what it pinned: the stand-in keeper, the adopter's child; in the adoption row, the adopter
                pinned = adopter["self"] if adopted else adopter["child"]
                self.assertEqual(keeper, pinned, f"the command did not pin its parent: {signals}")
                numbers = [e for e in signals if e["call"] in ("kill", "killpg") and not e["own_child"]]
                self.assertEqual(numbers, [], f"the command signalled a pid number but its own children's: {signals}")
                sends = [e for e in signals if e["call"] == "pidfd_send_signal" and not e["own_child"]]
                kill = json.loads((d / "command-kill").read_text())
                if (row not in ("open refused", "no pidfd_open") and kill.startswith("none: os.pidfd_open of its ")
                        and killer_refused(kill, {"pidfd_open": True, "pidfd_send_signal": True})):  # the real open,
                    # refused here (EPERM, ENOSYS) as a sandbox may refuse it, where this row did not: its unmet
                    # prerequisite, once the command is shown to have signalled no number (above) and nothing through a
                    # pidfd. Any other errno fails below (GPT's seventy-second review, F5)
                    self.assertEqual(sends, [], signals)
                    self.pidfds_unusable(f"the command's pidfd_open of its parent was refused here: {kill}")
                said = said.format(adopter=adopter["self"])
                if adopted:
                    self.assertEqual([e["pid"] for e in signals if e["call"] == "adopted"], [adopter["self"]], signals)
                    self.assertTrue(kill.startswith(said), f"{kill!r} {signals}")
                else:
                    self.assertEqual(kill, said, signals)
                expected = ([] if said.startswith("none: ") and row != "send refused" else
                            [{"call": "pidfd_send_signal", "pid": pinned, "sig": int(signal.SIGKILL),
                              "own_child": False}])
                self.assertEqual(sends, expected, f"the command's pidfd sends did not go to the keeper it pinned and "
                                                  f"confirmed, once: {signals}")
        # the class audit of GPT's seventy-second review, F1: B3's teardown test's stand-in case (B3_SIGNALLING_CASE)
        # signalled getppid(), its reaper, by number. Here its reaper (a stand-in started as B3's is: `python -I -c
        # SOURCE REPORT LIMIT CASE...`) starts it and exits at once, under this test's stand-in subreaper: the case,
        # held by the recorder until it is adopted, must signal nothing, by number or through a pidfd
        with self.subTest(row="B3's case, its reaper gone before its first sample"):
            self.b3_case_adopted(prefix=prefix)

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_the_stand_in_adopter_ends_what_it_is_given_late_within_its_bounds(self):
        """GPT's seventy-third review, F6: the keeper-killer test's stand-in adopter took one census of its children at
        its deadline, killed them, then waited with no bound for each child: a descendant adopted only after that
        census (its parent killed by it), held alive, held the adopter past the test's outer wait, which then raised
        while both ran on. The adopter is now B3's reaper's own code with its own main (B3_ADOPTER), run by B3's
        runner (stand_in_adopter, through b3_reap, which bounds it): its teardown takes a census again and again until
        none is left, each kill's answer kept, bounded at 10 s. Here, run as it is (no namespace: its own teardown
        alone), it is given a chain of three processes, each the child of the one before, each outliving the
        adopter's 2 s wait and the runner's outer bound: the second and the third are adopted only once the one above
        them has been killed. Each must be killed and reaped (SIGKILL, in its statuses), none left, within the bounds."""
        level = ("import os, subprocess, sys, time\n"
                 "if int(sys.argv[1]):\n"
                 "    subprocess.Popen([sys.executable, '-c', sys.argv[2], str(int(sys.argv[1]) - 1), sys.argv[2]])\n"
                 "print('level', sys.argv[1], os.getpid(), flush=True)\n"
                 "time.sleep(60)\n")
        started = time.monotonic()
        adopter, output = self.stand_in_adopter([sys.executable, "-c", level, "2", level], (), dict(os.environ),
                                                limit=2.0)
        took = time.monotonic() - started
        levels = {int(n): pid for n, pid in re.findall(r"^level (\d) (\d+)$", output, re.MULTILINE)}
        self.assertEqual(sorted(levels), [0, 1, 2], output)
        self.assertEqual({n: adopter["statuses"].get(pid) for n, pid in levels.items()},
                         {n: -int(signal.SIGKILL) for n in levels}, adopter)
        self.assertLess(took, 2.0 + 10 + 15, adopter)

    @unittest.skipUnless(LINUX, "the subreaper is Linux")
    def test_the_stand_in_adopter_shows_a_refused_wait_in_either_of_its_phases(self):
        """GPT's seventy-fifth review, F3, its class: B3's teardown test passed with its reaper's wait refused once and
        then recovered; and the stand-in adopter (B3_ADOPTER) kept nothing of its waiting phase but what it reaped,
        while stand_in_adopter checked only that its run was resolved, started, and left no child. The adopter now
        keeps its waiting's refused wait and unreadable entries too, and stand_in_adopter requires every field B3_CLEAN
        names clean (b3_unclean). Here the adopter, given a child that ends after 0.5 s, has its waitpid(-1) refused
        once (a prelude in it): while it waits (its first such call), or in its teardown (the first after one answered
        ECHILD, which ends its wait). Each must fail stand_in_adopter, the adopter's report naming that refused wait
        and nothing else unclean; with nothing refused, it passes, the child's end (0) kept. GPT's seventy-sixth review,
        F3: an individual /proc entry the census cannot read is a diagnostic once no child is left; a row whose census
        cannot read one entry (the adopter's own) must pass, the entry kept in its report. Each row runs under
        stand_in_prefix (a pid namespace of its own, CASE_NS, where one can be made), not beside the host's processes.
        GPT's seventy-seventh review, F4: that row asserted the count of every unreadable entry, so an unrelated one
        failed it, as a capped report could. It now asserts its own entry (report["self"]) with its EACCES, or its cut
        from a capped report, the refusal itself shown by a file the stand-in leaves, and allows any other entry; and a
        row with no namespace of its own (prefix (), the fallback), its own entry and pid 1's unreadable, must pass.
        GPT's seventy-eighth review, F6: a cut entry was taken for kept, so an adopter that dropped its own entry
        passed; and F7: the fallback row needed host pid 1 listed. The entries a row names are now kept first by the
        report's cut (UNREADABLE_FIRST), and asserted exactly, beside eleven unrelated synthetic entries that force the
        cut; and the fallback row's second entry is a synthetic number its listing shows, its listing leaving out
        pid 1."""
        refused_once = ("import errno, os\n"
                        "_waitpid, _calls = os.waitpid, []\n"
                        "def _refused_once(pid, flags):\n"
                        "    if pid == -1 and WHEN and 'refused' not in _calls:\n"
                        "        _calls.append('refused')\n"
                        "        raise PermissionError(errno.EPERM, 'Operation not permitted (once: a stand-in)')\n"
                        "    try:\n"
                        "        return _waitpid(pid, flags)\n"
                        "    except ChildProcessError:\n"
                        "        _calls.append('echild')\n"
                        "        raise\n"
                        "os.waitpid = _refused_once\n")
        case = [sys.executable, "-c", "import time; time.sleep(0.5)"]
        prefix = self.stand_in_prefix()
        marks = Path(tempfile.mkdtemp(prefix="holdshort-unreadable-"))
        self.addCleanup(remove_dir, str(marks))

        synthetic = 4194305  # above any pid Linux gives (PID_MAX_LIMIT, 4194304): never a process's

        def unreadable(pids: str, key: str, filler: int = 0, hide: tuple = ()) -> str:  # a prelude for the adopter:
            # its census cannot read /proc/<pid>/stat of each of PIDS (a tuple expression in the adopter: os.getpid(),
            # its own; or SYNTHETIC, a number its /proc listing shows, as one more entry, though no process has it),
            # EACCES, each refusal leaving a file named for its pid in a directory of the row's own (KEY); nor FILLER
            # more synthetic entries, unrelated, so that the report is cut (capped keeps ten). PIDS are the entries
            # the test names (UNREADABLE_FIRST), which the report keeps first (GPT's seventy-eighth review, F6); HIDE,
            # numbers its /proc listing leaves out, as hidepid=2 leaves out others' (its F7)
            (marks / key).mkdir()
            return ("import builtins, errno, os\n"
                    f"_open, _listdir, _marks, _hide = builtins.open, os.listdir, {str(marks / key)!r}, {hide!r}\n"
                    f"UNREADABLE_FIRST = [str(pid) for pid in {pids}]\n"
                    f"_refused = UNREADABLE_FIRST + [str({synthetic} + 1 + i) for i in range({filler})]\n"
                    "def _listed(path='.'):\n"
                    "    names = _listdir(path)\n"
                    "    if path == '/proc':\n"
                    "        names = [n for n in names if n not in _hide] + [p for p in _refused if p not in names]\n"
                    "    return names\n"
                    "def _opened(path, *args, **kwargs):\n"
                    "    for pid in _refused:\n"
                    "        if path == f'/proc/{pid}/stat':\n"
                    "            if pid in UNREADABLE_FIRST:\n"
                    "                _open(os.path.join(_marks, pid), 'a').close()\n"
                    "            raise PermissionError(errno.EACCES, 'Permission denied (a stand-in)', path)\n"
                    "    return _open(path, *args, **kwargs)\n"
                    "os.listdir, builtins.open = _listed, _opened\n")

        def kept_as_refused(report: dict, key: str, named: list[str]) -> None:  # the entries the test named, and only
            # those, were refused (the files KEY's directory holds), each kept in the report with exactly its EACCES,
            # however many unrelated entries the cut left out (GPT's seventy-eighth review, F6: a cut entry was taken
            # for kept, so an adopter that dropped its own entry passed); any other entry is allowed, a diagnostic
            self.assertEqual(sorted(os.listdir(marks / key)), sorted(named), report)
            for pid in named:
                self.assertEqual(report["unreadable"].get(pid), "PermissionError(13, 'Permission denied (a stand-in)')",
                                 (pid, report))
        for row, prelude, said in (("nothing refused", "", None),
                                   ("its census cannot read its own entry, among more than the report keeps",
                                    unreadable("(os.getpid(),)", "own", filler=11), None),
                                   ("refused while it waits", refused_once.replace("WHEN", "True"),
                                    "while it waited: PermissionError"),
                                   ("refused in its teardown", refused_once.replace("WHEN", "'echild' in _calls"),
                                    "PermissionError")):
            with self.subTest(row=row):
                seen, real = [], self.b3_reap

                def reap(*args, seen=seen, real=real, **kwargs):  # the adopter's report, as b3_reap reads it
                    seen.append(real(*args, **kwargs))
                    return seen[-1]
                self.b3_reap = reap
                try:
                    if said is None:
                        report, _ = self.stand_in_adopter(case, prefix, dict(os.environ), limit=10.0,
                                                          source=prelude + B3_ADOPTER)
                        self.assertEqual(report["statuses"].get(str(report["child"])), 0, report)
                        if prelude:  # its own entry refused, and kept as said, though the report was cut
                            self.assertGreater(report.get("unreadable_count", 0), len(report["unreadable"]), report)
                            kept_as_refused(report, "own", [str(report["self"])])
                        else:
                            self.assertNotIn(str(report["self"]), report["unreadable"], report)
                        continue
                    with self.assertRaises(AssertionError) as raised:
                        self.stand_in_adopter(case, prefix, dict(os.environ), limit=10.0, source=prelude + B3_ADOPTER)
                finally:
                    del self.b3_reap
                report = seen[0][0]
                self.assertIn("the stand-in adopter's run is not shown clean", str(raised.exception))
                self.assertTrue(str(report.get("wait_refused")).startswith(said), report)
                self.assertEqual(self.b3_unclean(report), {"wait_refused": report["wait_refused"]}, report)
        # and with no namespace of its own (prefix (), stand_in_prefix's fallback), beside this host's processes: its
        # census cannot read its own entry, nor a synthetic one its listing shows, nor more unrelated ones than the cut
        # keeps; and its listing leaves out pid 1, as hidepid=2 does (GPT's seventy-eighth review, F7: the row needed
        # host pid 1 listed and read). The run must pass, both named entries kept as said
        with self.subTest(row="no namespace of its own: its own entry and a synthetic one unreadable, pid 1 unlisted"):
            report, _ = self.stand_in_adopter(case, (), dict(os.environ), limit=10.0, source=unreadable(
                f"(os.getpid(), {synthetic})", "fallback", filler=11, hide=("1",)) + B3_ADOPTER)
            self.assertEqual(report["statuses"].get(str(report["child"])), 0, report)
            kept_as_refused(report, "fallback", [str(report["self"]), str(synthetic)])

    @unittest.skipUnless(LINUX, "pidfds and the subreaper are Linux")
    def test_b3s_stand_in_case_passes_only_on_what_it_says_it_did(self):
        """GPT's seventy-third review, F5: B3's stand-in case (B3_SIGNALLING_CASE) ended silently on every way out but
        a send, so its adopted row (the keeper-killer test's) passed on no signal seen, whatever ended it: its open
        refused (EPERM), failed (EBADF), or anything raised once adopted, in strict mode too; and B3's teardown test,
        which it made depend on pidfds, failed where they are refused, while its control row passed on a case that sent
        nothing or ended otherwise. The case now says what it did, and each test reads that, with the case's end and
        the teardown, before any skip. Here each is run as this file runs it, its outcome read: B3's case adopted
        (b3_case_adopted, its recorder standing in) as it is must pass; its open refused, skip (fail with
        HOLDSHORT_REQUIRE_SECCOMP=1); its open answering EBADF, or raising once adopted, fail. B3's teardown test with
        its stand-in case's open refused (EPERM, a prelude in the case) must skip (fail with the flag); answering EBADF,
        fail; and, in its control row alone, a case that sends nothing, or ends with 3 after its send, fail. GPT's
        seventy-fourth review, F2: a send refused (after "sending") failed B3's teardown test, and the adopted row as it
        is was required to pass where this runner's own pidfd calls are refused. B3's teardown test with its case's send
        refused (EPERM, ENOSYS: a prelude) must now skip (fail with the flag), naming that refusal; and the rows whose
        outcome rests on this runner's real pidfd calls (the adopted row as it is, the send refusals, the control row's
        defects) take it from a probe of those calls here (a pidfd_open, then a pidfd_send_signal of signal 0, of a
        disposable child of this test's): where they are refused (EPERM, ENOSYS), those rows must skip, or fail with the
        flag; the rows whose stand-in decides their outcome keep it. GPT's seventy-fourth review, F3: B3's teardown
        test passed with a cleanup kill refused and then recovered, with a refusal said after "sending", and with an
        error other than the one its row expects; it now checks, each on its own and with its own message, the case's
        transcript, the reaper's error (that alone), its teardown clean, and how the case ended. Each failing row here
        must now fail for its own reason (its message): B3's reaper's own stand-ins (a prelude in the reaper) refuse
        its first kill of its case once, refuse its teardown's first kill once in the no-signal row, or raise another
        error for SIGINT; the case's say a refusal, or an error, before its real send. GPT's seventy-fifth review, F1:
        one answer for both of this runner's pidfd calls took a refused send for a refused open, so where only the send
        was refused the adopted row as it is (which pins its parent, rejects it and never sends) was expected to skip,
        and the rows whose case says a line before its send, to which the real refusal then adds another, were expected
        to skip, though both fail or pass as they must. Each call is now asked on its own (the send only where the open
        worked), and each row names what of this runner's it needs: nothing (its stand-in decides it), the open (the
        adopted row as it is; the send refusals, whose stand-in refuses the send only once the real open has worked),
        or the open and the send (every row that B3's teardown test reaches only past its SIGINT row, its first, whose
        case sends: the control row's defects, the reaper's stand-ins). Where what a row needs is refused here, it
        must skip (fail with the flag), naming that refusal; otherwise its own outcome. The rows whose case says a line
        before its send now also say it before a refused open, so that they fail whatever is refused here. GPT's
        seventy-fifth review, F3: B3's teardown test passed with its reaper's wait refused once in its teardown, then
        ECHILD: a refused cleanup, recovered, that nothing checked. A row of the reaper's own (its first waitpid(-1)
        refused once, in the no-signal row) must now fail, "the reaper's teardown is not shown clean". GPT's
        seventy-sixth review, F2: the send was asked with signal 0, which no row sends, so a policy that refuses SIGINT
        (or SIGTERM) alone, and allows signal 0, was not seen, and the rows past it were expected to fail where they
        skip. The probe now sends what the rows send, SIGINT and SIGTERM, each on its own, to a disposable child that
        ignores both (set before it says it is ready, so that no probe ends it); and each row names the signals its
        nested case sends: the open alone (the adopted row, the send-refusal stand-ins, whose stand-in answers the
        first send); the open and SIGINT (the reaper's stand-ins met in the first row, the SIGINT row: its case kill
        refused once, another error for SIGINT); or the open, SIGINT and SIGTERM (every row met only past the SIGTERM
        row: the control row's defects, the no-signal row's teardown stand-ins). GPT's seventy-sixth review, F3: the
        clean contract took an individual /proc entry the census could not read for a cleanup refused, though a
        genuine ECHILD and a census naming none show no child left. A row of the reaper's (its census unable to read
        one entry, its own) must now pass, on every row of B3's teardown test, and skip on its prerequisite's path."""
        from unittest import mock
        if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            self.pidfds_unusable("this Python lacks a pidfd call B3's stand-in case needs")
        own_pid_view()  # the case identifies its parent by its pid in /proc
        subreaper_needed()  # B3's reaper and the stand-in adopter are subreapers
        prefix = self.stand_in_prefix()
        # this runner's own pidfd calls as the nested rows make them, each asked on its own of a disposable child of
        # this test's that ignores SIGINT and SIGTERM (both set before it says it is ready, so that no probe ends it):
        # pidfd_open, and, where it worked, pidfd_send_signal of SIGINT and of SIGTERM, each on its own (GPT's
        # seventy-sixth review, F2: signal 0, which no row sends, answered for both). Each is None where it works, or
        # its refusal's errno (EPERM, ENOSYS); any other errno raises, a failure. A send not asked (the open refused)
        # is never needed without the open
        here: dict[str, str | None] = {"open": None, "SIGINT": None, "SIGTERM": None}
        ignores = ("import signal, time\n"
                   "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                   "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                   "print('ready', flush=True)\n"
                   "time.sleep(30)\n")
        probe = subprocess.Popen([sys.executable, "-c", ignores], stdout=subprocess.PIPE)
        unclosed: list[str] = []
        try:
            self.assertEqual(ready_line(probe.stdout, 30, "the capability probe's child"), b"ready")
            try:
                fd = os.pidfd_open(probe.pid)
            except OSError as e:
                if e.errno not in PIDFD_REFUSALS:
                    raise
                here["open"] = errno.errorcode[e.errno]
            else:
                try:
                    for name in ("SIGINT", "SIGTERM"):
                        try:
                            signal.pidfd_send_signal(fd, getattr(signal, name))
                        except OSError as e:
                            if e.errno not in PIDFD_REFUSALS:
                                raise
                            here[name] = errno.errorcode[e.errno]
                finally:
                    unclosed = close_all([fd])  # each failure named (GPT's seventy-seventh review, F2)
        finally:  # this test's own child: killed, and reaped within a bound, each step on its own (end_child)
            _, ended = end_child(probe)
        self.assertEqual(ended + unclosed, [], "the capability probe's child or its pidfd was not ended as it must be")
        open_answers = ("import errno, os\n"
                        "def _open(pid, flags=0):\n"
                        "    raise OSError(errno.ERRNO, os.strerror(errno.ERRNO) + ' (a stand-in)')\n"
                        "os.pidfd_open = _open\n")
        send_answers = ("import errno, os, signal\n"
                        "def _send(fd, sig, *args, **kwargs):\n"
                        "    raise OSError(errno.ERRNO, os.strerror(errno.ERRNO) + ' (a stand-in)')\n"
                        "signal.pidfd_send_signal = _send\n")
        # a line said before the real send, which then goes through or is refused; and, where the real open is
        # refused (the case then reaches no send), before that refusal: a transcript no row allows, whatever is
        # refused here
        said_first = ("import json, os, signal\n"
                      "_send, _open = signal.pidfd_send_signal, os.pidfd_open\n"
                      "def _say():\n"
                      "    print(json.dumps({'case': os.getpid(), 'result': SAID}), flush=True)\n"
                      "def _said_then_sent(fd, sig, *args, **kwargs):\n"
                      "    _say()\n"
                      "    return _send(fd, sig, *args, **kwargs)\n"
                      "def _said_if_refused(pid, *args, **kwargs):\n"
                      "    try:\n"
                      "        return _open(pid, *args, **kwargs)\n"
                      "    except OSError:\n"
                      "        _say()\n"
                      "        raise\n"
                      "signal.pidfd_send_signal, os.pidfd_open = _said_then_sent, _said_if_refused\n")
        control_only = "import sys\nif sys.argv[2:] == ['3']:  # the control row's case: it waits 3 s\n    ACT\n"
        # B3's reaper's own stand-ins (a prelude in the reaper): its first kill of its case refused, once (the
        # cleanup after an interrupt); in the no-signal row only (its limit, 2 s), its teardown's first kill refused,
        # once (its second os.kill: the first ends the case at the limit); SIGINT raising another error
        kill_refused_once = ("import errno, subprocess\n"
                             "_kill, _once = subprocess.Popen.kill, []\n"
                             "def _refused_once(proc):\n"
                             "    if not _once:\n"
                             "        _once.append(1)\n"
                             "        raise PermissionError(errno.EPERM, 'Operation not permitted (once: a stand-in)')\n"
                             "    return _kill(proc)\n"
                             "subprocess.Popen.kill = _refused_once\n")
        teardown_kill_refused_once = ("import errno, os, sys\n"
                                      "if sys.argv[2] == '2':\n"
                                      "    _oskill, _kills = os.kill, []\n"
                                      "    def _second_refused(pid, number):\n"
                                      "        _kills.append(pid)\n"
                                      "        if len(_kills) == 2:\n"
                                      "            raise PermissionError(errno.EPERM, 'Operation not permitted (once)')\n"
                                      "        return _oskill(pid, number)\n"
                                      "    os.kill = _second_refused\n")
        wait_refused_once = ("import errno, os, sys\n"  # the no-signal row's teardown: its first waitpid(-1) refused
                             "if sys.argv[2] == '2':\n"
                             "    _waitpid, _once = os.waitpid, []\n"
                             "    def _refused_once(pid, flags):\n"
                             "        if pid == -1 and not _once:\n"
                             "            _once.append(1)\n"
                             "            raise PermissionError(errno.EPERM, 'Operation not permitted (once: a stand-in)')\n"
                             "        return _waitpid(pid, flags)\n"
                             "    os.waitpid = _refused_once\n")
        own_entry_unreadable = ("import builtins, errno, os\n"  # its census cannot read one /proc entry: its own
                               "_open, _own = builtins.open, f'/proc/{os.getpid()}/stat'\n"
                               "def _refused(path, *args, **kwargs):\n"
                               "    if path == _own:\n"
                               "        raise PermissionError(errno.EACCES, 'Permission denied (a stand-in)', path)\n"
                               "    return _open(path, *args, **kwargs)\n"
                               "builtins.open = _refused\n")
        other_error = ("import signal\n"
                       "def _other(number, frame):\n"
                       "    raise RuntimeError('raised in place of KeyboardInterrupt (a stand-in)')\n"
                       "signal.signal(signal.SIGINT, _other)\n")
        opened, sent = "refused: os.pidfd_open of its parent ({})", "refused: signal.pidfd_send_signal to its parent ({})"
        transcript, error_only = "the stand-in case's transcript is not one this row allows", \
            "the reaper's error is not only the one this row expects"
        teardown, ended = "the reaper's teardown is not shown clean", "the case did not end as this row expects"
        adopted_said = "B3's adopted case did not say it rejected its parent and end with 0"
        # (the test, what is given it, its outcome, what its skip or failure must say, what of this runner's own
        # pidfd calls it needs, in the order its nested run meets them: the open, then SIGINT, then SIGTERM);
        # "teardown-reaper" gives B3's teardown test a prelude in its reaper, not its case
        opens, first, past = ("open",), ("open", "SIGINT"), ("open", "SIGINT", "SIGTERM")
        rows = [("adopted", "", "pass", None, opens),
                ("adopted", "; its open refused (EPERM)", "skip", opened.format("EPERM"), ()),
                ("adopted", "; its open answers EBADF", "fail", adopted_said, ()),
                ("adopted", "; it raises once adopted", "fail", adopted_said, ()),
                ("teardown", open_answers.replace("ERRNO", "EPERM"), "skip", opened.format("EPERM"), ()),
                ("teardown", open_answers.replace("ERRNO", "EBADF"), "fail", transcript, ()),
                ("teardown", send_answers.replace("ERRNO", "EPERM"), "skip", sent.format("EPERM"), opens),
                ("teardown", send_answers.replace("ERRNO", "ENOSYS"), "skip", sent.format("ENOSYS"), opens),
                ("teardown", control_only.replace("ACT", "sys.argv[1] = '0'  # it sends nothing"), "fail", transcript,
                 past),
                ("teardown", control_only.replace("ACT", "import time\n    time.sleep = lambda seconds: sys.exit(3)"),
                 "fail", ended, past),
                ("teardown", said_first.replace("SAID", repr(sent.format("EPERM"))), "fail", transcript, ()),
                ("teardown", said_first.replace("SAID", repr("error: OSError(9, 'Bad file descriptor') (a stand-in)")),
                 "fail", transcript, ()),
                ("teardown-reaper", kill_refused_once, "fail", teardown, first),
                ("teardown-reaper", teardown_kill_refused_once, "fail", teardown, past),
                ("teardown-reaper", wait_refused_once, "fail", teardown, past),
                ("teardown-reaper", own_entry_unreadable, "pass", None, past),
                ("teardown-reaper", other_error, "fail", error_only, first)]
        for test, given, outcome, reason, needs in rows:
            unmet = next((call for call in needs if here[call]), None)  # the first, as the nested run meets it
            if unmet == "open":  # what the row needs of this runner's, refused here: its unmet prerequisite
                outcome, reason = "skip", opened.format(here["open"])
            elif unmet:  # a signal its nested case sends, refused here
                outcome, reason = "skip", sent.format(here[unmet])
            for strict in ((False, True) if outcome == "skip" else (False,)):
                with self.subTest(test=test, given=given, strict=strict):
                    if test == "adopted":
                        class Run(GroupIdReuse):
                            def runTest(inner, variant=given):
                                inner.b3_case_adopted(variant, prefix)
                        run = Run()
                    elif test == "teardown":
                        class Run(GroupIdReuse):
                            b3_signalling_case = given + B3_SIGNALLING_CASE
                        run = Run("test_b3_reaper_tears_down_whatever_ends_its_wait")
                    else:
                        class Run(GroupIdReuse):
                            b3_reaper_source = given + B3_REAPER
                        run = Run("test_b3_reaper_tears_down_whatever_ends_its_wait")
                    env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_SECCOMP"}
                    if strict:
                        env["HOLDSHORT_REQUIRE_SECCOMP"] = "1"
                    result = unittest.TestResult()
                    with mock.patch.dict(os.environ, env, clear=True):
                        run.run(result)
                    seen = (len(result.failures), len(result.errors), len(result.skipped))
                    wanted = {"pass": (0, 0, 0), "skip": (1, 0, 0) if strict else (0, 0, 1), "fail": (1, 0, 0)}[outcome]
                    self.assertEqual(seen, wanted, (result.failures, result.errors, result.skipped))
                    if outcome != "pass":  # each skip or failure for its own reason
                        self.assertIn(reason, (result.failures or result.skipped)[0][1])

    @unittest.skipUnless(LINUX, "pid namespaces and pidfds are Linux")
    def test_b4b_fails_where_its_real_open_answers_esrch(self):
        """GPT's seventy-second review, F5: B4b's send row took the first errno of any of its real pidfd_open calls, with
        no send made and the namespace still running, for a refused open, an unmet prerequisite; but ESRCH says the
        process is gone, not that the open is refused, and any other errno establishes nothing either. Here B4b runs
        whole, its real pidfd_open answering ESRCH (this test's stand-in, raised without a call) while every process
        of its namespace runs, held by B4b's own Lifeline, and HOLDSHORT_REQUIRE_PIDNS unset (with it, a skip is a
        failure too): its send row must fail, not skip, and its other rows, which stand in for their own open, pass as
        before."""
        from unittest import mock
        if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            self.no_pid_namespace("this Python has no pidfds")
        own_pid_view()
        self.need_unshare()
        self.need_namespace(("unshare", "-rpf", "--mount-proc"), self.no_pid_namespace)
        answered_esrch: list[int] = []

        def gone(pid: int, flags: int = 0) -> int:
            answered_esrch.append(pid)
            raise ProcessLookupError(errno.ESRCH, "No such process (this test's stand-in)")
        result = unittest.TestResult()
        test = type(self)("test_b4b_linux_b4_fails_where_the_refused_process_cannot_be_observed")
        env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_PIDNS"}  # a skip stays a skip
        with mock.patch.object(os, "pidfd_open", gone), mock.patch.dict(os.environ, env, clear=True):
            test.run(result)
        self.assertTrue(answered_esrch, "B4b's send row made no pidfd_open through this test's stand-in")
        self.assertEqual((result.errors, result.skipped), ([], []), (result.errors, result.skipped))
        self.assertEqual([str(row) for row, _ in result.failures if "send refused" in str(row)],
                         [str(row) for row, _ in result.failures], result.failures)
        self.assertEqual(len(result.failures), 1, f"B4b's send row did not fail on an open answered ESRCH: "
                                                  f"{result.failures}")

    @unittest.skipIf(WINDOWS, "pidfds and the keeper are POSIX")
    def test_only_an_identified_refusal_is_a_pidfd_prerequisite(self):
        """GPT's seventy-second review, F5: a pidfd call that failed was taken for one refused, an unmet prerequisite,
        whatever its errno. Only EPERM and ENOSYS (PIDFD_REFUSALS), and a Python without the call, are that now. Here
        each check that skips on such a refusal is given every kind of answer, with HOLDSHORT_REQUIRE_SECCOMP unset and
        set: R9's and R12's check of their command's record (assert_command_saw_the_mark, through killer_refused),
        production's kill of the command (command_kill_expected, then refused_kill), and the keeper's own opens
        (keeper_opened). An identified refusal skips (fails with the flag); ESRCH and any other errno fail."""
        from unittest import mock
        both, lacking = {"pidfd_open": True, "pidfd_send_signal": True}, {"pidfd_open": False, "pidfd_send_signal": True}
        killer = [("pidfd", both, "pass"), ("none: this Python lacks pidfd_open", lacking, "skip"),
                  ("none: this Python lacks pidfd_open", both, "fail")]
        for call in ("os.pidfd_open of its parent", "signal.pidfd_send_signal to its parent"):
            killer += [(f"none: {call} refused ({name})", api, outcome)
                       for name, api, outcome in (("EPERM", both, "skip"), ("ENOSYS", both, "skip"),
                                                  ("EPERM", lacking, "fail"), ("ESRCH", both, "fail"),
                                                  ("EBADF", both, "fail"), ("EMFILE", both, "fail"))]
        killer.append(("none: its parent (7) is not confirmed as its keeper: it ended while it was identified", both,
                       "fail"))

        def outcome_of(check) -> str:
            try:
                check()
            except unittest.SkipTest:
                return "skip"
            except AssertionError:
                return "fail"
            return "pass"
        for strict in (False, True):
            env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_REQUIRE_SECCOMP"}
            if strict:
                env["HOLDSHORT_REQUIRE_SECCOMP"] = "1"
            with mock.patch.dict(os.environ, env, clear=True):
                for kill, api, expected in killer:
                    with self.subTest(command=kill, api=api, strict=strict):
                        r = {"child": 100, "command_saw": {"seen": 100, "own": 100, "api": api, "kill": kill}}
                        self.assertEqual(outcome_of(lambda r=r: self.assert_command_saw_the_mark(r)),
                                         "fail" if strict and expected == "skip" else expected)
                for result, expected in (("ok", "pass"), (errno.EPERM, "skip"), (errno.ENOSYS, "skip"),
                                         (errno.ESRCH, "pass"), (errno.EBADF, "fail"), (errno.EINVAL, "fail")):
                    with self.subTest(production_kill=result, strict=strict):
                        record = {"fd": 5, "calls": [{"call": "pidfd_send_signal", "fd": 5, "target": 100,
                                                      "signal": int(signal.SIGKILL), "flags": GROUP_FLAG,
                                                      "result": result}]}

                        def check(record=record) -> None:
                            word, why = command_kill_expected(record, pid=100)
                            if word in REFUSED_KILL_WORDS:
                                self.refused_kill(why, record)
                        if result == errno.EINVAL:  # the flag refused for real: no such answer from an older kernel
                            expected = "fail"
                        self.assertEqual(outcome_of(check), "fail" if strict and expected == "skip" else expected)
            python, command = sys.executable, ["true"]
            for result, expected in (("ok", "pass"), (errno.EPERM, "pass"), (errno.ENOSYS, "pass"),
                                     (errno.ESRCH, "fail"), (errno.EBADF, "fail")):
                with self.subTest(keeper_open=result, strict=strict):
                    record = [{"api": {"pidfd_open": True, "pidfd_send_signal": True}, "pid": 7,
                               "argv": [python, "-E", "-s", PRODUCTION_KEEPER, "3", "4", "null", "--", *command],
                               "sitecustomize": startup_sitecustomize(python, "keeper")},
                              {"call": "pidfd_open", "pid": 7, "self": True, "result": "ok"},
                              {"call": "pidfd_open", "pid": 8, "self": False, "result": result}]
                    self.assertEqual(outcome_of(lambda record=record, python=python, command=command:
                                                keeper_opened(record, 8, 7, python, command)), expected)

    def assert_command_saw_the_mark(self, r: dict) -> None:
        """R9's and R12's end-to-end case: its command (KEEPER_KILLER) saw, before it killed its keeper, the supervisor's
        mark that it took the keeper's report of this command, naming this command's own pid (GPT's seventieth review,
        F2: the mark was shown to exist after the run, which a mark written after the command's deadline passed too);
        and it killed its keeper through the pidfd it pinned at its start. Where it could not, its Python lacking a
        pidfd call or refusing one (killer_refused), it killed nothing, and the test skips with that refusal (fails
        with HOLDSHORT_REQUIRE_SECCOMP=1); no kill by a pid number stands in (GPT's seventy-first review, F1)."""
        saw = r.get("command_saw")
        self.assertIsNotNone(saw, f"the command left no record of what it saw before it killed its keeper: {r}")
        self.assertEqual((saw["seen"], saw["own"]), (r["child"], r["child"]),
                         f"the command did not see the supervisor's mark of its own report before it killed its keeper "
                         f"(seen: the pid the mark named, or None by its deadline): {r}")
        kill = saw["kill"] or ""
        if kill == "pidfd":
            return
        # it killed nothing: an identified refusal (killer_refused: its Python lacks a pidfd call, or the open or the
        # send of its parent was refused with EPERM or ENOSYS) skips as R9 and R12 do (GPT's seventy-first review, F1:
        # no kill by a pid number instead); anything else, ESRCH and any other errno, a parent changed before the pin
        # or not confirmed as its keeper included (its seventy-second, F1 and F5), fails
        why = killer_refused(kill, saw["api"])
        if why is not None:
            self.pidfds_unusable(f"the command could not kill its keeper through a pidfd: {why}")
        self.fail(f"the command did not kill its keeper through the pidfd it pinned: {r}")

    def end_lifeline(self, lifeline: Lifeline) -> None:
        """A namespace's Lifeline ended (its pid 1's pipe closed), and every process of it shown ended within 10 s."""
        left = lifeline.end(10)
        if left:
            self.fail(f"the namespace's lifeline did not end as it must (by 10 s): {' and '.join(left)}")

    def b4_namespace_ends(self, prefix: tuple[str, ...], pidfd_open=None, read_stat=None,
                          seen: dict | None = None, lifeline: Lifeline | None = None) -> None:
        """B4's run: a namespace made with PREFIX, whose pid 1 starts a descendant and hangs, as a stuck case would; its
        launcher is killed, and the namespace must end with it. PIDFD_OPEN and READ_STAT (os.pidfd_open, and a read of
        /proc/<pid>/stat) are this test's calls, given here by B4b; SEEN, if given, receives what the scan identified
        (pid: start time). The namespace is owned from before its launch by a Lifeline: LIFELINE, B4b's, which B4b
        ends itself, or else one of this run's own, ended last here, every process of the namespace shown ended then
        (by the pipes they held, not by a pid), or the test fails."""
        import contextlib
        import select
        import host_execution as he
        pidfd_open = pidfd_open or os.pidfd_open
        read_stat = read_stat or (lambda pid: Path(f"/proc/{pid}/stat").read_text())
        identity: dict[int, int] = seen if seen is not None else {}  # each process the scan identified: its start time
        # the namespace's pid 1 starts a descendant, says so, and hangs, as a stuck case would: until its lifeline ends
        # (its pipe's end of file: the runner's write end closed, by the runner or by the kernel as the runner ends)
        code = ("import os, subprocess, sys\n"
                "life, init, every = (int(fd) for fd in sys.argv[1:4])\n"
                "subprocess.Popen(['sleep', '300'], pass_fds=[every])\n"
                "print('ready', flush=True)\n"
                "os.read(life, 1)\n")

        class Refused(Exception):
            """A pidfd call of this test's, on the namespace's own processes, refused here: (why, the pid it named)."""

        class Unobservable(Exception):
            """/proc/<pid>/stat could not be read, other than as gone, or did not parse: whether it runs is unknown."""

        def observe(pid: int) -> tuple[str, int, int] | None:
            """/proc/<pid>/stat's (state, parent, start time), from one read; None only where its entry is shown gone
            (ENOENT; ESRCH, for a process that ended during the read). Any other error, and a record parse_stat()
            refuses, raise Unobservable: never taken for an end (GPT's sixty-ninth review, F3: they were read as gone),
            nor for another process (its seventieth, F5: a start time that was not a number was another one's)."""
            try:
                text = read_stat(pid)
            except (FileNotFoundError, ProcessLookupError):
                return None
            except OSError as e:
                raise Unobservable(f"/proc/{pid}/stat could not be read: {e!r}") from e
            try:
                return parse_stat(text, pid)
            except ValueError as e:
                raise Unobservable(f"/proc/{pid}/stat does not parse: {text!r}") from e

        def end_by_pidfd(fd: int) -> None:
            ended = select.poll()  # a pidfd is readable once its process has ended: nothing is sent then
            ended.register(fd, select.POLLIN)
            if ended.poll(0):
                return
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass  # ended meanwhile (ESRCH); any other error is raised, chained to whatever ended the test: after a
                # refusal, a skip comes only once every held pidfd is shown ended, so no kill is asked then, and a
                # refused kill on a failing run is shown with that failure (a fresh reader's audit of the round-67
                # fix: it was dropped there)

        def end_launcher(launcher: subprocess.Popen) -> None:  # this process's own child: ended (kill_and_reap), its
            # pipe closed, each step on its own (end_child: GPT's seventy-seventh review, F1), and shown so
            _, problems = end_child(launcher)
            if problems:
                raise AssertionError(f"B4's launcher was not ended as it must be: {problems}")

        held: list[int] = []  # pidfds: the namespace's pid 1, then its descendant
        # Every cleanup step is an ExitStack callback, registered as soon as its resource exists; the steps run in
        # reverse order, each one even if a step after it raised, and every error raised stays visible (chained):
        # each pidfd is signalled, then closed; then the launcher is ended (end_child: killed, reaped within its
        # bounds, its pipe closed, each step on its own);
        # last, the namespace's own lifeline ends, here where it is this run's own
        with contextlib.ExitStack() as cleanup:
            if lifeline is None:
                lifeline = Lifeline()
                cleanup.callback(self.end_lifeline, lifeline)
            launcher = subprocess.Popen([*prefix, sys.executable, "-c", code, *map(str, lifeline.given)],
                                        stdout=subprocess.PIPE, pass_fds=lifeline.given)
            # its cleanup registered at once, before anything else can fail (GPT's seventy-first review, F5)
            cleanup.callback(end_launcher, launcher)
            lifeline.launched()
            # the marker, read with a deadline: never a blocking read
            self.assertEqual(ready_line(launcher.stdout, 30, "the namespace's pid 1"), b"ready")

            def child_of(parent: int, parent_fd: int | None) -> int:
                """A pidfd for the one child of `parent`, shown to be its child while `parent` is unreaped: the scan
                proposes the pid, with its start time, from one read, kept before the open (its identity: GPT's
                sixty-ninth review, F3); the pidfd binds it; the parent link and the start time are read again after
                the open. An entry the scan cannot read is not proposed, and then no child is found: a failure."""
                for name in os.listdir("/proc"):
                    if not name.isdigit():
                        continue
                    pid = int(name)
                    try:
                        found = observe(pid)
                    except Unobservable:
                        continue
                    if found is None or found[1] != parent:
                        continue
                    identity[pid] = found[2]
                    try:
                        fd = pidfd_open(pid)
                    except ProcessLookupError:
                        continue  # gone already
                    except OSError as e:  # refused here (PIDFD_REFUSALS): an identified unmet prerequisite (above);
                        if e.errno not in PIDFD_REFUSALS:  # any other errno fails (GPT's seventy-second review, F5)
                            raise
                        raise Refused(f"pidfd_open of a process of the namespace was refused here: "
                                      f"{os.strerror(e.errno)}", pid) from e
                    try:
                        unreaped = launcher.poll() is None if parent_fd is None else he._unreaped(parent_fd)
                        try:
                            after = observe(pid)
                        except Unobservable as unknown:
                            self.fail(f"the child {pid} of {parent} could not be shown its child after its open: "
                                      f"{unknown}")
                        if after is not None and after[1:] == (parent, found[2]) and unreaped:
                            # from here on the ExitStack closes it (close_or_fail: GPT's seventy-seventh review, F2)
                            cleanup.callback(close_or_fail, [fd], "a pidfd of the namespace's")
                            return fd
                    except BaseException:
                        close_or_fail([fd], "a pidfd of the namespace's")
                        raise
                    close_or_fail([fd], "a pidfd of the namespace's")
                self.fail(f"no child of {parent} found")

            def hold(fd: int) -> None:
                cleanup.callback(end_by_pidfd, fd)  # runs before the close registered in child_of
                held.append(fd)

            def ended_after_launcher() -> set[int]:
                """The launcher killed (this process's own child, unreaped: the launcher dies, as when case() times
                out) and waited for; then the held pidfds whose processes ended within 10 s (a pidfd is readable once
                its process has ended)."""
                self.assertEqual(kill_and_reap(launcher, 30.0), [], "B4's launcher was not killed and reaped")
                ended = select.poll()
                for fd in held:
                    ended.register(fd, select.POLLIN)
                gone: set[int] = set()
                deadline = time.monotonic() + 10
                while len(gone) < len(held) and time.monotonic() < deadline:
                    for fd, _ in ended.poll(200):
                        gone.add(fd)
                        ended.unregister(fd)  # an ended pidfd stays readable: polled again, it would spin
                return gone

            try:
                deadline = time.monotonic() + 10
                while True:  # the descendant may not be listed the moment pid 1 says ready
                    try:
                        hold(child_of(launcher.pid, None))
                        break
                    except AssertionError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.05)
                ns_init = int(Path(f"/proc/self/fdinfo/{held[0]}").read_text().split("Pid:")[1].split()[0])
                # signal 0 through the namespace's pid 1's own pidfd, as production's _unreaped() asks it: answered (or
                # EPERM, which finds it too), production must find pid 1 unreaped; anything else, an identified refusal
                try:
                    signal.pidfd_send_signal(held[0], 0)
                except PermissionError:
                    pass
                except OSError as e:  # ESRCH (pid 1 ended before its launcher was killed), and anything but ENOSYS
                    if e.errno not in PIDFD_REFUSALS:  # (EPERM is taken above): raised (GPT's seventy-second, F5)
                        raise
                    raise Refused(f"signal 0 through the namespace's pid 1's pidfd was refused here: "
                                  f"{os.strerror(e.errno)}", ns_init) from e
                self.assertTrue(he._unreaped(held[0]), "production's _unreaped() did not find the namespace's live pid 1")
                hold(child_of(ns_init, held[0]))
            except Refused as e:  # the namespace is shown ended with its launcher before the skip: through the pidfds
                why, pid = e.args  # held, and the process the refused call named, by the identity the scan kept for it
                # before its open: its /proc entry shown gone (ENOENT, ESRCH), a zombie, or another start time (its pid
                # another process's). A read that shows none of these, an error or a stat that does not parse,
                # establishes nothing, and the test fails with it (GPT's sixty-ninth review, F3: it was taken for an
                # end, before and after the launcher's kill, and the test skipped while the namespace ran)
                start = identity.get(pid)
                if start is None:
                    self.fail(f"{why}, and process {pid} was not one the scan identified")
                gone = ended_after_launcher()
                deadline = time.monotonic() + 10
                while True:
                    try:
                        now = observe(pid)
                    except Unobservable as unknown:
                        self.fail(f"{why}, and whether process {pid} of the namespace ended cannot be established: "
                                  f"{unknown}")
                    if now is None or now[0] == "Z" or now[2] != start:
                        break
                    if time.monotonic() > deadline:
                        self.fail(f"{why}, and process {pid} of the namespace outlived its killed launcher")
                    time.sleep(0.05)
                self.assertEqual(gone, set(held), f"{why}, and the namespace outlived its killed launcher")
                self.no_pid_namespace(why)
            gone = ended_after_launcher()
            self.assertEqual(gone, set(held), "the namespace's pid 1 or its descendant outlived the killed launcher")
            # its lifeline says so too: INIT no longer held, its pid 1 ended (the launcher reaped above)
            self.assertFalse(lifeline.runs(), "the namespace's pid 1, shown ended, still holds its lifeline's INIT")

    @unittest.skipUnless(LINUX, "pid namespaces are Linux")
    def test_b2_linux_a_child_that_took_the_reaped_commands_pid_is_reaped(self):
        prefix = CASE_NS
        self.need_chosen_pids(prefix)
        self.need_subreaper(prefix, self.no_pid_namespace)  # its cases' "verified" needs the keeper a subreaper
        for shape in ("direct", "adopted"):
            for fn in ("terminate", "exit"):
                with self.subTest(shape=shape, fn=fn):
                    r = self.case(f"pid-reused-{shape}-{fn}", prefix=prefix)
                    self.assertTrue(r["reused"], f"the kernel did not give the old id again, though it gave a chosen pid: {r}")
                    self.assertEqual(r["cleanup"], "none-left" if (shape, fn) == ("direct", "exit") else "verified", r)
                    self.assertFalse(r["pid_left"], f"the child that took the command's pid was never reaped: {r}")
                    self.assertFalse(r["has_children"], r)
        for how in ("reap", "kill_all"):  # the keeper's own reaper: the command's status is not overwritten
            with self.subTest(keeper=how):
                r = self.case(f"status-kept-{how.replace('_', '')}", prefix=prefix)
                self.assertTrue(r["reused"], f"the kernel did not give the old id again, though it gave a chosen pid: {r}")
                self.assertEqual((r["first"], r["returncode"], r["poll"]), (42, 42, 42), r)
                self.assertFalse(r["pid_left"], f"the child that took the command's pid was never reaped: {r}")
                self.assertFalse(r["has_children"], r)


# What each CleanupFixes probe runs first, in a child process of its own: host_execution imported from the tree's tools
# (sys.argv[1]), and its helpers. A probe's own children are this probe's: each is registered as soon as it exists (a
# reader right before its probe's try, a zombie in its probe's list before anything is asked of it), then collected in
# that try's finally by teardown(). Any cleanup call (closing a pipe, a signal, waitpid, waitid) may fail at any call,
# so each step of each child is tried whatever another met, none needs a signal, and errors are raised only after every
# child was tried (dispose(), reap(), release()). A child is collected by waitpid, or by waitid where waitpid fails, so
# it is collected before the probe exits wherever either is allowed. Where neither is (no collection call allowed), it
# cannot be: the probe then fails within its bound (10 s a child, inside the test's 120 s), and its children are left
# to whoever reaps its orphans (the runner's subreaper, or init)
CLEANUP_PROBE = '''
#@SETTLE_IMPORTS@
settle_imports()  # first: every import below is made where it is written (SETTLE_IMPORTS)
import errno, fcntl, json, os, signal, subprocess, sys, time, types
sys.path.insert(0, sys.argv[1])
import host_execution as he


def listed(pid):  # whether the scan (/proc) shows PID as a live descendant of this process, within 10 s
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if pid in he._descendants(he._proc_table(), os.getpid(), set()):
            return True
        time.sleep(0.01)
    return False


def reader():  # a live child of this process's own, which ends at the end of its stdin, a pipe of this process's
    return subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)


def ended(child):  # CHILD's exit status within 10 s, or None: observed only (its probe's teardown collects it)
    try:
        return child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        return None


def dispose(child):  # CHILD, a reader of this process's own, collected (release()) unless its Popen collected it,
    closing = None   # its stdin closed first (it ends at that end), whatever that met; the status given to its Popen,
    try:             # which then never waits on that pid again. An error, after both, if it is not collected
        child.stdin.close()
    except Exception as e:
        closing = e
    if child.returncode is None:
        try:
            status = release(child.pid)
        except Exception as e:
            raise RuntimeError(f"the reader: {e} (closing its stdin: {closing!r})") from e
        child.returncode = 0 if status is None else status  # as its Popen records a status it cannot know (ECHILD)


def is_open(fd):  # whether FD is an open descriptor of this process
    try:
        fcntl.fcntl(fd, fcntl.F_GETFD)
    except OSError as e:
        if e.errno == errno.EBADF:
            return False
        raise
    return True


def zombie(pids):  # a child of this process that has ended, unreaped (a zombie): shown so by waitid and by /proc,
    pid = os.fork()  # within 10 s, or this process fails; its pid is put in PIDS, for reap(), before anything is asked
    if pid == 0:
        os._exit(0)
    pids.append(pid)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if (os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None
                and he._proc_table().get(pid, ("?",))[0] == "Z"):
            return pid
        time.sleep(0.01)
    raise RuntimeError(f"the child {pid} was not shown ended and unreaped within 10 s")


def left(pid):  # whether PID was still an ended, unreaped child of this process (it is reaped here, then); a child
    try:        # that has not ended fails this process
        got = os.waitpid(pid, os.WNOHANG)[0]
    except ChildProcessError:
        return False  # reaped already
    if got != pid:
        raise RuntimeError(f"the child {pid} has not ended")
    return True


def collect(pid, met):  # one try at collecting PID, a child of this process's own: (True, its exit status) where it
    try:                   # is collected now ((True, None) where it was before, elsewhere: ECHILD), (False, None) where
        got, status = os.waitpid(pid, os.WNOHANG)  # it has not ended. waitpid is tried, then waitid where waitpid
        return (True, os.waitstatus_to_exitcode(status)) if got == pid else (False, None)  # fails other than with
    except ChildProcessError:  # ECHILD, as a policy may refuse one call and allow the other. Each failure is put in
        return True, None      # MET; where both fail, the answer is not known: (None, None)
    except Exception as e:
        met.append(e)
    try:
        info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG)
    except ChildProcessError:
        return True, None
    except Exception as e:
        met.append(e)
        return None, None
    if info is None:
        return False, None
    return True, info.si_status if info.si_code == os.CLD_EXITED else -info.si_status


def release(pid):  # PID, a child of this process's own, collected within 10 s where a collection call allows it,
    met, signalled = [], False  # whatever any call meets: collect() polled, and SIGKILL sent once, by pid, only right
    deadline = time.monotonic() + 10  # after collect() answered that it has not ended (unreaped: its pid names it)
    while True:                       # and only while no call for it has failed (after one, its state is not known).
        done, status = collect(pid, met)  # Its exit status (None where it was collected before, elsewhere); an
        if done:                          # error, after 10 s, if it is not collected
            return status
        if done is False and not met and not signalled:
            signalled = True
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception as e:
                met.append(e)
        if time.monotonic() >= deadline:
            raise RuntimeError(f"the child {pid} was not collected within 10 s; {len(met)} call(s) failed: "
                               f"{sorted({repr(e) for e in met})}")
        time.sleep(0.01)


def reap(pids):  # each of this process's forked children collected (release()), whatever happened to the others:
    left_over = []  # an error, once all are tried, naming each not collected
    for pid in pids:
        try:
            release(pid)
        except Exception as e:
            left_over.append(str(e))
    if left_over:
        raise RuntimeError(f"children not collected: {left_over}")


def teardown(failed, *steps):  # each cleanup STEP run whatever the others met. With the probe's body FAILED, their
    errors = []                # errors are printed and the body's own error goes on; else, after every step, an
    for step in steps:         # error carrying each is raised
        try:
            step()
        except Exception as e:
            errors.append(e)
            print("teardown:", repr(e), file=sys.stderr)
    if errors and not failed:
        raise RuntimeError(f"teardown: {[repr(e) for e in errors]}") from errors[0]
'''
CLEANUP_PROBE = CLEANUP_PROBE.replace("#@SETTLE_IMPORTS@\n", SETTLE_IMPORTS.lstrip("\n"))


class CleanupFixes(unittest.TestCase):
    """The two Linux cleanup fixes of #179, and the probe's change from its break test, each shown on host_execution's
    own functions, in a child process of the test's own (CLEANUP_PROBE), whose children are its own and end with it.
    Written red first against main at b094c7a, where host_execution has none of the three:

      B1. _pidfds() tries pidfd_send_signal (signal 0) as well as pidfd_open, on the pidfd it opened of this process:
          the real pidfd_open is recorded (its target, the descriptor it returned), and each send is checked to be of
          that descriptor, still open, with signal 0, and the descriptor closed after. Where the send is refused
          (EPERM or ENOSYS: a stand-in for the call, as a sandbox refuses it), it answers False, and a sweep, which
          reaches that probe, signals this process's live children by pid: the child ends. Where the real send is
          allowed, it answers as the real pair does, True where this kernel lets it (an allowed-send control). Before,
          the probe tried only pidfd_open, the sweep went through pidfds, every signal was refused, and the child ran
          on. The test skips only where the real pidfd_open of this process is refused before any stand-in is reached
          (no pidfd in this kernel or Python, or a sandbox's refusal), and production's own opens met the same.
      B2. _reap_children leaves the command's pid alone only while its Popen has not collected its status
          (_left_to_popen). A zombie child of this process that has the pid of a command whose status was collected
          (another process, which took that pid) is reaped by a sweep, and the cleanup after a normal exit finds
          nothing left (none-left). Before, the pid stayed excluded once the command was reaped, the zombie was never
          reaped, the kernel kept answering that a child was left, and the cleanup went on as if a tree were left.
      B3. A sweep whose scan finds no live descendant makes no pidfd call at all (pidfd_open and pidfd_send_signal
          stood in for, each call recorded): with no child, and with a zombie child only (reaped, or left to the
          command's Popen while its status is not collected), so the test tells "no live descendant" from "no
          descendant". With a live child, the probe runs, and the child is ended (by pid, the stand-in pidfd_open
          refusing). Before, every sweep probed, so a policy that traps the call (SIGSYS) ended the keeper where
          nothing was left to signal."""

    def probe(self, script: str) -> dict:
        """SCRIPT run after CLEANUP_PROBE in a child process of its own, its standard descriptors open (stdin /dev/null,
        whatever the runner's is), so no pidfd it opens is 0, 1 or 2: the JSON object it prints last."""
        done = subprocess.run([sys.executable, "-c", CLEANUP_PROBE + script, str(ROOT / "tools")],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    @unittest.skipUnless(LINUX, "pidfds, and the keeper's sweep by /proc, are Linux")
    def test_b1_a_refused_pidfd_send_signal_leaves_the_sweep_to_signals_by_pid(self):
        r = self.probe('''
me, out = os.getpid(), {"me": os.getpid(), "standard descriptors open": [is_open(0), is_open(1), is_open(2)]}


def answer(call):  # CALL's outcome ("ok", the errno's name, or "no API") and its value
    try:
        return "ok", call()
    except AttributeError:
        return "no API", None
    except OSError as e:
        return errno.errorcode.get(e.errno, str(e.errno)), None


# the preflight, before any stand-in: what this kernel and Python answer to the real pair, on this process's pidfd
opened, fd = answer(lambda: os.pidfd_open(me))
out["preflight"] = [opened]
if fd is not None:
    out["preflight"].append(answer(lambda: signal.pidfd_send_signal(fd, 0))[0])
    os.close(fd)
real_open = getattr(os, "pidfd_open", None)
real_send = getattr(signal, "pidfd_send_signal", None)
opens, sends = [], []


def record_open(pid, *args, **kwargs):  # the real pidfd_open: its target and the descriptor it returned recorded
    fd = real_open(pid, *args, **kwargs)
    opens.append([pid, fd])
    return fd


def refusing(err):  # pidfd_send_signal as a sandbox refuses every call of it: each call's descriptor, whether that
    def send(fd, sig, *args, **kwargs):  # was open then, and its signal recorded
        sends.append([fd, sig, is_open(fd)])
        raise OSError(err, os.strerror(err) + " (a stand-in)")
    return send


def passing(fd, sig, *args, **kwargs):  # the real pidfd_send_signal, each call recorded as above, with its answer
    sends.append([fd, sig, is_open(fd)])
    outcome = answer(lambda: real_send(fd, sig, *args, **kwargs))[0]
    sends[-1].append(outcome)
    if outcome != "ok":
        raise OSError(getattr(errno, outcome, 0), outcome)


def calls(probe):  # PROBE's answer, the pidfd calls made during it, and whether each opened descriptor is open after
    opens.clear()
    sends.clear()
    got = probe()
    return [got, [list(o) for o in opens], [list(s) for s in sends], [is_open(fd) for _, fd in opens]]


if real_open is not None:
    os.pidfd_open = record_open
for name in ("EPERM", "ENOSYS"):
    signal.pidfd_send_signal = refusing(getattr(errno, name))
    out[name] = calls(he._pidfds)
if real_send is not None:
    signal.pidfd_send_signal = passing
    out["allowed"] = calls(he._pidfds)
signal.pidfd_send_signal = refusing(errno.EPERM)


def sweep(child):  # a sweep with the command reaped: whether it found the live CHILD
    return child.pid in he._signal_descendants(signal.SIGKILL, types.SimpleNamespace(pid=-1, returncode=0))


child, failed = reader(), True
try:
    out["listed"] = listed(child.pid)
    out["sweep"] = calls(lambda: sweep(child))
    out["ended"] = ended(child)  # the sweep's effect, as observed before the teardown
    failed = False
finally:
    teardown(failed, lambda: dispose(child))
print(json.dumps(out))
''')
        self.assertEqual(r["standard descriptors open"], [True, True, True], r)
        rows = [r[row] for row in ("EPERM", "ENOSYS", "allowed", "sweep") if row in r]
        if r["preflight"][0] != "ok":
            # a skip only where the real open of this process's pidfd is refused before any stand-in is reached, as a
            # kernel or Python without pidfds, or a sandbox, refuses it, and production's own opens met the same
            self.assertIn(r["preflight"][0], ("no API", "ENOSYS", "EPERM", "EINVAL"),
                          f"the preflight's pidfd_open met an unexpected error: {r}")
            self.assertFalse(any(row[1] or row[2] for row in rows),
                             f"the preflight's pidfd_open was refused, yet a later one opened or a send was reached: {r}")
            self.skipTest(f"this kernel or Python gives no pidfd, so _pidfds() never reaches its send: {r['preflight']}")
        me = r["me"]
        # the probe opens this process's pidfd, sends signal 0 through that descriptor while it is open, is refused,
        # answers False, and closes the descriptor
        for name in ("EPERM", "ENOSYS"):
            got, opens, sends, still_open = r[name]
            fd = opens[0][1] if len(opens) == 1 else None
            self.assertEqual([got, opens, sends, still_open], [False, [[me, fd]], [[fd, 0, True]], [False]],
                             f"{name}: the probe did not send signal 0 through its own open pidfd, refused: {r}")
            self.assertGreater(fd, 2, f"{name}: the probe's pidfd is a standard descriptor: {r}")
        # the allowed-send control: the real pair, as the preflight met it (True where this kernel allows it)
        got, opens, sends, still_open = r["allowed"]
        fd = opens[0][1] if len(opens) == 1 else None
        allowed = r["preflight"][1]
        self.assertEqual([got, opens, sends, still_open], [allowed == "ok", [[me, fd]], [[fd, 0, True, allowed]], [False]],
                         f"the probe's real send was not signal 0 through its own open pidfd, answered as the preflight was: {r}")
        self.assertGreater(fd, 2, f"the probe's pidfd is a standard descriptor: {r}")
        # and the sweep reaches the probe, then, by pid, ends the live child
        self.assertTrue(r["listed"], r)
        got, opens, sends, still_open = r["sweep"]
        fd = opens[0][1] if len(opens) == 1 else None
        self.assertEqual([got, opens, sends, still_open], [True, [[me, fd]], [[fd, 0, True]], [False]],
                         f"the sweep did not find the live child through the probe: {r}")
        self.assertGreater(fd, 2, f"the probe's pidfd is a standard descriptor: {r}")
        self.assertEqual(r["ended"], -int(signal.SIGKILL), f"the live child was not ended by the sweep: {r}")

    @unittest.skipUnless(LINUX, "the keeper reaps its zombie children by /proc on Linux")
    def test_b2_a_child_that_took_the_reaped_commands_pid_is_reaped(self):
        r = self.probe('''
he._subreaper = True  # the keeper's state: _cleanup_after_exit's path on Linux
out, zombies, failed = {}, [], True
try:
    # a sweep, the command's status not yet collected: the zombie with its pid is the command's, left to its Popen
    zombie(zombies)
    command = types.SimpleNamespace(pid=zombies[-1], returncode=None)
    out["uncollected"] = [he._signal_descendants(signal.SIGTERM, command), left(zombies[-1])]
    # its status collected: a zombie with that pid is another process, which took it, reaped as any other
    zombie(zombies)
    command = types.SimpleNamespace(pid=zombies[-1], returncode=0)
    out["collected"] = [he._signal_descendants(signal.SIGTERM, command), left(zombies[-1])]
    # the cleanup after a normal exit, the command collected, a zombie with its pid: nothing is left
    zombie(zombies)
    try:
        command = types.SimpleNamespace(pid=zombies[-1], returncode=0, poll=lambda: 0)
        cleanup = list(he._cleanup_after_exit(command, 1.0))
    except Exception as e:  # said, as the answer: the row fails on it
        cleanup = repr(e)
    out["cleanup"] = [cleanup, left(zombies[-1])]
    failed = False
finally:
    teardown(failed, lambda: reap(zombies))
print(json.dumps(out))
''')
        self.assertEqual(r["uncollected"], [[], True], f"the command's own zombie was reaped before its Popen: {r}")
        self.assertEqual(r["collected"], [[], False], f"the zombie that took the command's pid was not reaped: {r}")
        self.assertEqual(r["cleanup"], [["none-left", ""], False], r)

    @unittest.skipUnless(LINUX, "pidfds, and the keeper's sweep by /proc, are Linux")
    def test_b3_a_sweep_with_nothing_live_makes_no_pidfd_call(self):
        r = self.probe('''
calls, zombies = [], []


def opened(pid, *args, **kwargs):  # each pidfd call recorded, and refused: a sweep then signals by pid
    calls.append("pidfd_open")
    raise OSError(errno.ENOSYS, "Function not implemented (a stand-in)")


def sent(fd, sig, *args, **kwargs):
    calls.append("pidfd_send_signal")
    raise OSError(errno.ENOSYS, "Function not implemented (a stand-in)")


def sweep(sig, command):  # the sweep's answer, and the pidfd calls made during it
    calls.clear()
    return [he._signal_descendants(sig, command), list(calls)]
os.pidfd_open, signal.pidfd_send_signal = opened, sent
reaped = types.SimpleNamespace(pid=-1, returncode=0)  # the command reaped
out, child, failed = {}, None, True
try:
    out["no child"] = sweep(signal.SIGTERM, reaped)
    # a zombie child only, not the command's: nothing live, so no pidfd call; the sweep reaps it
    zombie(zombies)
    out["a zombie"] = [*sweep(signal.SIGTERM, reaped), left(zombies[-1])]
    # the command's zombie only, its status not collected: no pidfd call; it is left to its Popen
    zombie(zombies)
    out["the command's zombie"] = [*sweep(signal.SIGTERM, types.SimpleNamespace(pid=zombies[-1], returncode=None)),
                                   left(zombies[-1])]
    child = reader()
    out["listed"] = listed(child.pid)
    live, made = sweep(signal.SIGKILL, reaped)
    out["a live child"] = [child.pid in live, made, ended(child)]
    failed = False
finally:
    teardown(failed, lambda: reap(zombies), lambda: child is not None and dispose(child))
print(json.dumps(out))
''')
        self.assertEqual(r["no child"], [[], []], f"a sweep with no child made a pidfd call: {r}")
        self.assertEqual(r["a zombie"], [[], [], False], f"a sweep with a zombie child only made a pidfd call, or left it: {r}")
        self.assertEqual(r["the command's zombie"], [[], [], True],
                         f"a sweep with the command's zombie only made a pidfd call, or reaped it before its Popen: {r}")
        self.assertTrue(r["listed"], r)
        self.assertEqual(r["a live child"], [True, ["pidfd_open"], -int(signal.SIGKILL)], r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
