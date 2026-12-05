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
Exit 0 only when every check ran and exited 0.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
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


def main() -> int:
    if sys.argv[1:2] == ["--child"]:
        return child(sys.argv[2:])
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--timeout", type=int, default=120)
    a = ap.parse_args()
    spec = importlib.util.spec_from_file_location("grok_route", HERE / "route.py")
    route = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(route)
    brief = json.loads(a.brief.read_text(encoding="utf-8"))
    a.state_dir = a.state_dir.resolve()
    a.state_dir.mkdir(parents=True, exist_ok=True)
    os.chdir(brief["workspace"])
    ready, why = _sandbox().sandbox_status()
    ok = True
    for i, c in enumerate(brief["acceptanceChecks"], 1):
        if not ready:
            print(f"check {i}: NOT RUN (no sandbox: {why}): {c['command']}")
            ok = False
            continue
        argv = shlex.split(c["command"])
        if argv[:1] != ["python3"]:
            print(f"check {i}: NOT RUN (only python3 commands are run): {c['command']}")
            ok = False
            continue
        log = a.state_dir / f"check-{i}.log"
        rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--child", str(log), "--", sys.executable, *argv[1:]],
                             f"grok-check-{brief['taskId']}-{i}", a.state_dir / f"check-{i}-watchdog.json", a.timeout)
        if rc == NO_SANDBOX:
            print(f"check {i}: NOT RUN (no sandbox) {c['command']}  log: {log}")
            ok = False
            continue
        print(f"check {i}: {'PASS' if rc == 0 else 'FAIL'} (rc {rc}) {c['command']}  [expect: {c['expect']}]  log: {log}")
        ok = ok and rc == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
