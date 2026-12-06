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
evidence). Each check's evidence is only what this run observed: the exit code the child recorded
in a log it wrote for this run (an older or planted log is deleted first), and for a unittest
invocation the "Ran N tests" count with N >= 1 and a final OK. Python 3.12+ exits 5 when no test
ran and older versions exit 0, so zero tests is judged on the count, never on the exit code.
Per check: passed, failed (non-zero exit or a failing run), no-tests, not-run (not python3, or no
sandbox) or no-log. --outcome-out writes a spec-v2 §10.3 outcome record: "accepted" when every
check passed, "verification-failed" when any failed, otherwise "partial" (§10.3 has no
"unverified"; the additive "verification" field says "verified", "failed" or "unverified").
--decision binds it to the dispatched decision (decision-sha256, brief-fingerprint, owner profile).
Exit 0 only when every check passed.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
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


def child(argv) -> int:
    log, cmd = Path(argv[0]), argv[2:]  # argv[1] == "--"; cmd[0] is the interpreter
    SG = _sandbox()
    try:
        r = SG.run_sandboxed(["PYTHON", *cmd[1:]], Path(os.getcwd()), timeout=CHECK_TIMEOUT_S)
    except SG.SandboxUnavailable as exc:
        log.write_text(f"$ {shlex.join(cmd)}\nNOT RUN: no sandbox ({exc})\n", encoding="utf-8")
        return NO_SANDBOX
    rc = 124 if r["timed_out"] else r["rc"]
    log.write_text(f"$ {shlex.join(cmd)}  (sandboxed; /work is the workspace)\nexit {rc}\n"
                   f"--- stdout\n{r['stdout']}\n--- stderr\n{r['stderr']}", encoding="utf-8")
    return rc


RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)


def judge(argv: list[str], log: Path) -> dict:
    """What this run observed for one check, from the log the child wrote for it."""
    try:
        text = log.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {"exit-code": None, "tests-ran": None, "status": "no-log", "output-sha256": None}
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if re.match(r"\$ [^\n]*\nNOT RUN: no sandbox", text):
        return {"exit-code": None, "tests-ran": None, "status": "not-run", "output-sha256": sha}
    m = re.match(r"\$ [^\n]*\nexit (-?\d+)\n", text)
    code = int(m.group(1)) if m else None
    ev = {"exit-code": code, "tests-ran": None, "output-sha256": sha}
    if code is None:
        return {**ev, "status": "no-log"}
    if argv[1:3] == ["-m", "unittest"]:
        stderr = text.split("\n--- stderr\n", 1)[1] if "\n--- stderr\n" in text else ""
        counts = RAN.findall(stderr)
        ran = int(counts[-1]) if counts else None
        ev["tests-ran"] = ran
        if ran == 0:
            return {**ev, "status": "no-tests"}  # exit 5 on Python 3.12+, 0 before: judged on the count
        if code != 0:
            return {**ev, "status": "failed"}
        if ran is None or not re.search(r"^OK(?: \(.*\))?$", stderr, re.M):
            return {**ev, "status": "no-log"}  # exit 0 without unittest's own summary: indeterminate
        return {**ev, "status": "passed"}
    return {**ev, "status": "passed" if code == 0 else "failed"}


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
    a = ap.parse_args()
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
        rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--child", str(log), "--", sys.executable, *argv[1:]],
                             f"grok-check-{brief['taskId']}-{i}", a.state_dir / f"check-{i}-watchdog.json", a.timeout)
        ev = judge(argv, log)
        if rc == NO_SANDBOX or ev["status"] == "not-run":
            print(f"check {i}: NOT RUN (no sandbox) {c['command']}  log: {log}")
            checks.append({"command": c["command"], "output-ref": str(log), **ev, "status": "not-run"})
            continue
        word = {"passed": "PASS", "failed": "FAIL", "no-tests": "NO TESTS RAN", "no-log": "NO EVIDENCE"}[ev["status"]]
        ran = f", {ev['tests-ran']} tests" if ev["tests-ran"] is not None else ""
        print(f"check {i}: {word} (rc {rc}, exit {ev['exit-code']}{ran}) {c['command']}  [expect: {c['expect']}]  log: {log}")
        checks.append({"command": c["command"], "output-ref": str(log), **ev})
    outcome, verification = outcome_of([c["status"] for c in checks])
    print(f"outcome: {outcome} ({verification})")
    if out is not None:
        record = {"task-id": brief.get("taskId"), "outcome": outcome, "verification": verification,
                  "evidence": {"checks": checks, "actual-spend": None,
                               "actual-spend-basis": "not known to run_checks.py; the spend ledger holds it",
                               "files-touched": [],
                               "notes": "observed by hosts/grok/run_checks.py; no worker claim is evidence"},
                  "original-brief-fingerprint": dec.get("brief-fingerprint"), "owner-profile": dec.get("profile"),
                  "decision-sha256": dec.get("decision-sha256")}
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return 0 if outcome == "accepted" else 1


if __name__ == "__main__":
    sys.exit(main())
