#!/usr/bin/env python3
"""Run a brief's acceptance checks in its workspace, each under supervise() (host_watchdog).

Each check's command is split with shlex (no shell) and run by a small child that writes its
output to <state-dir>/check-N.log, because the watchdog captures the command's own output.
The checks run model-written code, so each runs inside the grader's bubblewrap sandbox
(hosts/grok/sandbox_grade.py run_sandboxed): the workspace is the only writable directory
(/work), the system is read-only, there is no network, no /proc and no host home or key
folder, the environment is cleared (no API keys or proxies), and rlimits apply. Without a
working sandbox no check runs (each is reported NOT RUN and the exit is 1); there is no
unsandboxed fallback (review of PR #186, finding 2).
Only commands starting with python3 are run; anything else is reported as not run.

Post-run verification (gates.md Gate 3: after execution, missing or indeterminate evidence is
unverified, an observed violation is failed; fixture S10: a worker's "tests passed" is never
evidence). Each check's verdict is read only from a header the host writes for this run (exit code,
timed-out, and for unittest the runner's record); the run's own output is kept in the log but never
judged. A python3 -m unittest check runs through a host-supplied runner (RUNNER, given to the
sandboxed interpreter with -c): it receives a per-run nonce on stdin before any test module loads,
reports testsRun and wasSuccessful on a private duplicate of stdout framed with that nonce, and
leaves with os._exit, so atexit handlers or printed "Ran 5 tests ... OK" lines cannot forge a pass.
Residual: tested code that deliberately digs the nonce out of the runner's frame could still forge
one; in-process evidence cannot be made proof against that. Zero tests is no-tests; a timeout is
timed-out (indeterminate, not failed). Per check: passed, failed, no-tests, timed-out, not-run (not
python3, or no sandbox) or no-log. Logs are created O_EXCL|O_NOFOLLOW (an older or planted log is
deleted first), and the state directory and outcome file must be outside the workspace (exit 2).
--outcome-out writes a spec-v2 §10.3 outcome record: "accepted" when every check passed,
"verification-failed" when any failed, otherwise "partial" (§10.3 has no "unverified"; the
additive "verification" field says "verified", "failed" or "unverified"). It needs --actual-spend,
the dispatch's settled cost (§10.3 allows a null spend only with an estimate-only basis).
--decision binds it to the dispatched decision (decision-sha256, brief-fingerprint, owner profile).
Exit 0 only when every check passed.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import secrets
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECK_TIMEOUT_S = 110      # wall clock per check inside the sandbox (the watchdog's own timeout is the outer bound)
NO_SANDBOX = 97            # the child's exit when the sandbox cannot start: reported as NOT RUN, never as a result


def _sandbox():
    spec = importlib.util.spec_from_file_location("grok_sandbox_grade_checks", HERE / "sandbox_grade.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The unittest runner the host hands to the sandboxed interpreter with -c (trusted source, not the workspace's).
# It reads a per-run nonce from stdin before any test module is imported, keeps a private duplicate of stdout,
# runs unittest exactly as `python3 -m unittest <args>`, writes one framed result line carrying the nonce to that
# duplicate, and leaves with os._exit: atexit handlers and anything else registered by the tested code never run
# afterwards. A line the tested code prints cannot carry the nonce unless that code deliberately digs it out of
# the runner's frame (residual risk; see the README).
RUNNER = """
def _holdshort_run():
    import json, os, sys, unittest
    nonce = sys.stdin.readline().strip()
    sys.stdin = open(os.devnull)
    out = os.dup(1)
    try:
        prog = unittest.main(module=None, argv=["python3 -m unittest", *sys.argv[1:]], exit=False)
        r = prog.result
        rec = {"tests-run": r.testsRun, "failures": len(r.failures), "errors": len(r.errors),
               "skipped": len(r.skipped), "expected-failures": len(r.expectedFailures),
               "unexpected-successes": len(r.unexpectedSuccesses), "successful": bool(r.wasSuccessful())}
    except BaseException as exc:
        rec = {"error": type(exc).__name__}
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except BaseException:
            pass
    os.write(out, ("\\nHOLDSHORT-UNITTEST " + nonce + " " + json.dumps(rec) + "\\n").encode())
    os._exit(0 if rec.get("successful") else 1)
_holdshort_run()
"""


def _write_new(path: Path, text: str) -> None:
    """Create path for this run only: never through a symlink, never over an existing file (O_EXCL)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def _is_unittest(argv: list[str]) -> bool:
    return argv[1:3] == ["-m", "unittest"]


def child(argv) -> int:
    log, timeout, cmd = Path(argv[0]), float(argv[1]), argv[3:]  # argv[2] == "--"; cmd[0] is the interpreter
    SG = _sandbox()
    unit = _is_unittest(cmd)
    nonce = secrets.token_hex(16)
    run_argv = ["PYTHON", "-c", RUNNER, *cmd[3:]] if unit else ["PYTHON", *cmd[1:]]
    try:
        r = SG.run_sandboxed(run_argv, Path(os.getcwd()), stdin=(nonce + "\n").encode() if unit else b"",
                             timeout=timeout)
    except SG.SandboxUnavailable as exc:
        _write_new(log, f"$ {shlex.join(cmd)}\nNOT RUN: no sandbox ({exc})\n")
        return NO_SANDBOX
    rc = 124 if r["timed_out"] else r["rc"]
    result = "not-applicable"
    if unit:  # the verdict comes from the runner's framed line, never from text the tested code printed
        tag = f"HOLDSHORT-UNITTEST {nonce} "
        found = [line[len(tag):] for line in r["stdout"].splitlines() if line.startswith(tag)]
        result = "none" if not found else "ambiguous" if len(found) > 1 else found[0]
    # the header is written by the host from what it observed; the run's own output comes after "--- stdout"
    _write_new(log, f"$ {shlex.join(cmd)}  (sandboxed; /work is the workspace)\nexit {rc}\n"
                    f"timed-out: {'yes' if r['timed_out'] else 'no'}\nunittest: {result}\n"
                    f"--- stdout\n{r['stdout']}\n--- stderr\n{r['stderr']}")
    return rc


def judge(argv: list[str], log: Path) -> dict:
    """What this run observed for one check, read only from the header the host wrote (never the run's output)."""
    try:
        text = log.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {"exit-code": None, "tests-ran": None, "status": "no-log", "output-sha256": None}
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    header = text.split("\n--- stdout\n", 1)[0]
    if re.fullmatch(r"\$ [^\n]*\nNOT RUN: no sandbox[^\n]*\n?", header):
        return {"exit-code": None, "tests-ran": None, "status": "not-run", "output-sha256": sha}
    m = re.fullmatch(r"\$ [^\n]*\nexit (-?\d+)\ntimed-out: (yes|no)\nunittest: ([^\n]*)", header)
    if not m:
        return {"exit-code": None, "tests-ran": None, "status": "no-log", "output-sha256": sha}
    code, timed_out, unit = int(m.group(1)), m.group(2) == "yes", m.group(3)
    ev = {"exit-code": code, "tests-ran": None, "output-sha256": sha}
    if timed_out:
        return {**ev, "status": "timed-out"}  # no observed violation: indeterminate, not failed
    if not _is_unittest(argv):
        return {**ev, "status": "passed" if code == 0 else "failed"}
    try:
        rec = json.loads(unit)
    except ValueError:
        rec = None
    if not isinstance(rec, dict) or "error" in rec or not isinstance(rec.get("tests-run"), int):
        return {**ev, "status": "no-log"}  # the runner reported nothing, twice, or broke: indeterminate
    ev["tests-ran"] = rec["tests-run"]
    if rec["tests-run"] == 0:
        return {**ev, "status": "no-tests"}
    if rec.get("successful") is not True:
        return {**ev, "status": "failed"}
    return {**ev, "status": "passed" if code == 0 else "no-log"}


def outcome_of(statuses: list[str]) -> tuple[str, str]:
    if statuses and all(s == "passed" for s in statuses):
        return "accepted", "verified"
    if any(s == "failed" for s in statuses):
        return "verification-failed", "failed"
    return "partial", "unverified"


def _not_run(c: dict) -> dict:
    return {"command": c["command"], "exit-code": None, "output-ref": None, "output-sha256": None,
            "tests-ran": None, "status": "not-run"}


def main() -> int:
    if sys.argv[1:2] == ["--child"]:
        return child(sys.argv[2:])
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--outcome-out", type=Path, help="write the spec-v2 §10.3 outcome record (JSON) here")
    ap.add_argument("--decision", type=Path, help="the dispatched decision JSON, to bind the outcome record to it")
    ap.add_argument("--actual-spend", type=float,
                    help="with --outcome-out (required there): the dispatch's settled cost in USD, as dispatch.py "
                         "reported it (0 for the mock)")
    a = ap.parse_args()
    if a.outcome_out is not None and not (a.actual_spend is not None and math.isfinite(a.actual_spend)
                                          and a.actual_spend >= 0):
        print("refusing: --outcome-out needs --actual-spend, the settled cost in USD (a finite number >= 0)",
              file=sys.stderr)
        return 2
    dec = {}
    if a.decision is not None:
        dec = json.loads(a.decision.read_text(encoding="utf-8"))
        dec = dec if isinstance(dec, dict) else {}
    out = a.outcome_out.resolve() if a.outcome_out is not None else None
    spec = importlib.util.spec_from_file_location("grok_route", HERE / "route.py")
    route = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(route)
    brief = json.loads(a.brief.read_text(encoding="utf-8"))
    a.state_dir = a.state_dir.resolve()
    # the checks run workspace code with /work writable: evidence the host writes (logs, watchdog state, the outcome)
    # must live outside it, or that code could plant a symlink the host then writes through (GPT P1)
    ws = Path(brief["workspace"]).resolve()
    for what, path in (("--state-dir", a.state_dir), ("--outcome-out", out)):
        if path is not None and (path == ws or path.is_relative_to(ws)):
            print(f"refusing: {what} {path} is inside the workspace {ws}; keep evidence outside it", file=sys.stderr)
            return 2
    a.state_dir.mkdir(parents=True, exist_ok=True)
    os.chdir(brief["workspace"])
    ready, why = _sandbox().sandbox_status()
    checks = []
    for i, c in enumerate(brief["acceptanceChecks"], 1):
        if not ready:
            print(f"check {i}: NOT RUN (no sandbox: {why}): {c['command']}")
            checks.append(_not_run(c))
            continue
        try:
            argv = shlex.split(c["command"])
        except ValueError:
            argv = []
        if argv[:1] != ["python3"]:
            print(f"check {i}: NOT RUN (only python3 commands are run): {c['command']}")
            checks.append(_not_run(c))
            continue
        log = a.state_dir / f"check-{i}.log"
        log.unlink(missing_ok=True)  # only a log this run writes is evidence (never an older or planted one)
        check_timeout = min(CHECK_TIMEOUT_S, max(1, a.timeout - 10))  # inside the watchdog's own bound
        rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--child", str(log), str(check_timeout), "--",
                              sys.executable, *argv[1:]],
                             f"grok-check-{brief['taskId']}-{i}", a.state_dir / f"check-{i}-watchdog.json", a.timeout)
        ev = judge(argv, log)
        if rc == NO_SANDBOX or ev["status"] == "not-run":
            print(f"check {i}: NOT RUN (no sandbox) {c['command']}  log: {log}")
            checks.append({"command": c["command"], "output-ref": str(log), **ev, "status": "not-run"})
            continue
        word = {"passed": "PASS", "failed": "FAIL", "no-tests": "NO TESTS RAN", "no-log": "NO EVIDENCE",
                "timed-out": "TIMED OUT"}[ev["status"]]
        ran = f", {ev['tests-ran']} tests" if ev["tests-ran"] is not None else ""
        print(f"check {i}: {word} (rc {rc}, exit {ev['exit-code']}{ran}) {c['command']}  [expect: {c['expect']}]  log: {log}")
        checks.append({"command": c["command"], "output-ref": str(log), **ev})
    outcome, verification = outcome_of([c["status"] for c in checks])
    print(f"outcome: {outcome} ({verification})")
    if out is not None:
        record = {"task-id": brief.get("taskId"), "outcome": outcome, "verification": verification,
                  "evidence": {"checks": checks, "actual-spend": a.actual_spend,
                               "files-touched": [],
                               "notes": "observed by hosts/grok/run_checks.py; no worker claim is evidence"},
                  "original-brief-fingerprint": dec.get("brief-fingerprint"), "owner-profile": dec.get("profile"),
                  "decision-sha256": dec.get("decision-sha256")}
        out.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)  # never via a symlink
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(record, indent=2) + "\n")
    return 0 if outcome == "accepted" else 1


if __name__ == "__main__":
    sys.exit(main())
