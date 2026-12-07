# Grok / xAI host adapter (template)

Skeleton for integrating Holdshort into a Grok / xAI coding-agent host
(e.g. Grok in the xAI app, a local Grok Code agent, or a custom host that
calls the xAI API).

This is a starting point only. The policy and tools live in `skills/` and
`tools/`; this adapter shows where to wire model calls, billing, and
supervision. It does not call the xAI API and does not perform live routing.

## Responsibilities

1. Load `skills/holdshort/SKILL.md` and the host contract (`spec-v2.md`).
2. Provide authorized data/actions, model profiles (e.g. `grok-3`, `grok-4`),
   qualification evidence, acceptance checks, price bounds, and remaining
   allowances.
3. Supervise bounded commands via `tools/host_watchdog.py`.
4. Use an approved dispatch path (or `tools/dispatch_adapter.py` style) for
   xAI API calls. Never send credentials or private data until Gate 1 passes.
5. Record decisions/outcomes per `spec-v2.md`.

## Files

- `route.py` — wiring skeleton. It validates the canonical skill, loads
  `host-policy.json`, and prints a fail-closed decision. Replace the
  model-call section with the xAI API / Grok agent integration.
- `host-policy.json` — example policy fragment (copy and adapt from
  `hosts/claude-code/host-policy.json`).

## Local checks

- `python3 hosts/grok/route.py` — skill validation plus a fail-closed read of
  `host-policy.json`. The shipped file is a template: it has no authorization,
  capability fingerprints, prices, or remaining allowances, so the route is
  `blocked`, the result is advisory-only, and no profile is eligible. Nothing
  is dispatched. A `FirstFailingGate` reason line reports the first failing
  gate where a presence check can place it (this skeleton still does not
  apply Gates 1–5). A missing or unusable policy, or one with no
  authorization, fails Gate 1, which is first. Otherwise the first failing
  gate is reported as `not determined`: a present authorization or
  fingerprint is not shown to be valid, so Gates 1–2 are not established.
  The line still says which gate certainly fails (Gate 2 with no
  fingerprints; otherwise Gate 3, because without a task brief no
  acceptance contract or verification check is defined before start); the
  missing inputs are listed under `Host policy:`. `HumanGate` is
  always `none` in this skeleton (it has no user-request provenance).
  `Isolation` is `none` because there is no task brief; a valid
  `isolation_lower_bound` is printed separately as `host isolation floor`.
  Exit 0 means the skeleton ran and refused honestly, not that a profile is
  usable.
- `python3 hosts/grok/route.py --supervise-demo` — the same check, then a
  harmless local command (`print('ok')` in the Python running the route) under
  `tools/host_watchdog.py --cleanup-on-exit`. That is not a model call and
  does not make a profile eligible. `supervise rc=0` means the command
  completed; host_watchdog returns 0 whatever its exit cleanup could verify,
  and its own `after the command exited` line on stderr says which. A demo
  that cannot create its temporary directory, start the supervisor or clean
  up prints `supervise demo could not run or clean up: ...` and counts as a
  supervise failure (exit 1), ranked after a validation or policy failure.
- A missing, not-a-regular-file (a directory, a device), invalid, non-UTF-8,
  oversized (over 1 MiB), or too-deeply-nested
  (over 32 levels) `--policy` file is also `blocked` / advisory-only, and the
  process exits non-zero. So is one with a duplicate key, an integer over 4300
  digits (on every Python, including 3.10.0-3.10.6, which have no built-in
  limit; from 3.10.7, a lower limit set with `PYTHONINTMAXSTRDIGITS` or
  `-X int_max_str_digits` refuses shorter integers too), or a lone surrogate
  escape such as `"\ud800"`. At most 1 MiB + 1 byte is ever read from the
  file (the descriptor is read directly, with no read-ahead buffer), whatever
  its size was a moment earlier. The file is opened non-blocking, so a FIFO
  swapped in after the check cannot make the open wait; a path that is not a
  regular file when it is opened is refused, and an open or read that would
  have to wait is reported as unreadable. (A hung network or FUSE mount can
  still block inside the open.)
- Policy text that is printed (host, profile ids, notes, reasons) is shown with
  every non-printable character escaped (`\n`, `\x1b`, `\u2028`, ...) and the
  backslash itself doubled, so a policy cannot start an output line of its
  own or forge a decision field, and a literal `\n` in policy text never reads
  like an escaped newline.
- A bare boolean or number, or a blank string, counts as a missing input (an
  `"authorization": false` is no authorization: Gate 1). So does an object or
  list with no content inside it: only `null`, booleans, `NaN` or
  `Infinity`, blank strings, or empty objects and lists (`{"x": null}`,
  `[[], {}]`). Inside an object or list, a finite number or a non-blank
  string is content (`{"limit": 5}` is provided).
- Profile ids are printed in double quotes (a `"` inside one is escaped), so
  an id cannot reword the line it appears in.

## Notes

- Live routing remains experimental (see README current-status note). This
  adapter does not implement it.
- Start with the local checks (`validate_skills`, `host_watchdog`, dry-run
  dispatch) before any real model calls.
- Keep project-specific credentials and consumer code outside this repository.
