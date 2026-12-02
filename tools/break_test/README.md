# The break test before a merge

The owner's rule (2026-12-01, `docs/HANDOFF.md`, "Rules learned"): the break test runs on a pull request's exact head,
after GPT's fixes and before it merges. `run.sh` is that run for this repository: what the lead ran by hand from
#165 to #175, written down so that it does not live only in one session's scratch space. It follows the break-test
skill's probes where they apply here (clean checkout, toolchain versions, platform, line endings). It does not
replace the skill's full run, its fixes or its report.

```
setsid -w tools/break_test/run.sh PR_NUMBER [WORK_DIR]
```

It needs `gh` (authenticated) and network access to GitHub, and writes only under `WORK_DIR` (default
`$TMPDIR/holdshort-break-test`). Each line it prints is also in `WORK_DIR/pr<N>-<sha>/results.txt`, and each gate
check's log is beside it.

## What it runs, and why

| step | what it shows | learned from |
|---|---|---|
| the head and base are read from the pull request in one response at the start and again at the end, and the fetched ref is checked against the head before the checkout; Git's location overrides (`GIT_DIR` and the like) are cleared first; the run is VOID if the head moved, UNVERIFIED if it could not be read again, and a moved base is noted | a result belongs to one commit: a fix or a merge from main needs a new run; a result is for the head, not for its merge with a newer base | 2026-12-02: a run was queued with a typed commit id that did not exist, and main moved three times under open pull requests |
| a full clone, checked out detached at that head | nothing depends on local files, caches or history the clone lacks | break-test probe 1 |
| every gate check, no fail-fast, on CI's main Python (`PY_MAIN`, 3.12) and on the oldest Python a CI job runs the gate on (`PY_OLDEST`, 3.10; install one with `UV_PYTHON_INSTALL_DIR=<dir>/py UV_CACHE_DIR=<dir>/uv-cache uv python install 3.10`, so neither the install nor uv's cache lands outside the work directory) | the set of failing checks; only `00-hook_wiring` is expected (it fails on every unwired clone by design) | break-test probe 4; finding F4 (2026-12-01): the package declared 3.12 while CI ran 3.10 |
| the Claude Code adapter's route suite | the Node suite CI runs in a separate job | |
| files left behind | the runs clean up after themselves | |
| macOS-like: the watchdog suites with `os.waitid`, `os.pidfd_open` and `signal.pidfd_send_signal` removed (`no_waitid/sitecustomize.py`, first on `PYTHONPATH`, the existing path kept). Each process that loads the shim logs it, and a suite counts only if its own process did (NOT PERFORMED otherwise). A suite that fails is run again with `neutral/` (the same start-up change, nothing removed). A failure only without the APIs is then read in its log: one in a Linux-only test or branch is a probe defect, since Linux always has these APIs; only one in a branch macOS takes is a finding | the fallback paths that only another platform's CI would take | 2026-12-02: macOS CI failed F6 on #175 because Python on macOS has no `os.waitid`; F6's scenario on Linux with it removed failed on the head before the fix and passed after it. The first version of this step then labelled a failure of R1, a Linux-only test that calls `os.waitid`, a finding: a probe defect the neutral control cannot separate |
| a `core.autocrlf=true` clone: the route suite and the calibration kit's packet and caller-input classes | a Windows checkout's line endings do not change what is hashed or compared | finding F1 (2026-12-01), fixed in #166 |

## What it cannot show

- **macOS and Windows themselves.** The macOS-like step removes three APIs and nothing else; the watchdog's keeper
  (started with `python -E`) keeps them, and the shim shadows any other `sitecustomize` on the path (the neutral control
  separates that). Only CI's macOS and Windows jobs test those platforms.
- **Flakiness.** Each step runs once. Repeated runs, random order and load are the skill's probes 6 and 7, not run
  here.
- **Correctness of the change.** A clean break test says the build and the suites hold on that head, not that the change
  is right. GPT's review is the merge gate for that.

Run one at a time: a second run on the same machine is a timing probe nobody asked for. Start a run with `setsid -w`
(Linux), so that it and what it starts form one process group; stop it with `kill -- -<pgid>` and check that nothing of
that group is left before the next run starts. A descendant that starts its own session leaves the group; only a
cgroup or a container would hold it. Never stop a run with a pattern that can match another run.
