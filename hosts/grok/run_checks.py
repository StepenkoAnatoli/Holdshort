#!/usr/bin/env python3
"""Run a brief's acceptance checks in its workspace, each under supervise() (host_watchdog).

Each check's command is split with shlex (no shell) and run by a small child that writes its
output to <state-dir>/check-N.log, because the watchdog captures the command's own output.
The check runs with a scrubbed environment (no API keys or proxies are inherited).
Only commands starting with python3 are run; anything else is reported as not run.
Exit 0 only when every check ran and exited 0.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def child(argv) -> int:
    log, cmd = Path(argv[0]), argv[2:]  # argv[1] == "--"
    # model-written code runs with a scrubbed environment: no keys, no proxies, no user config
    env = {"PATH": "/usr/bin:/bin", "HOME": os.getcwd(), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
    log.write_text(f"$ {shlex.join(cmd)}\nexit {p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}", encoding="utf-8")
    return p.returncode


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
    ok = True
    for i, c in enumerate(brief["acceptanceChecks"], 1):
        argv = shlex.split(c["command"])
        if argv[:1] != ["python3"]:
            print(f"check {i}: NOT RUN (only python3 commands are run): {c['command']}")
            ok = False
            continue
        log = a.state_dir / f"check-{i}.log"
        rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--child", str(log), "--", sys.executable, *argv[1:]],
                             f"grok-check-{brief['taskId']}-{i}", a.state_dir / f"check-{i}-watchdog.json", a.timeout)
        print(f"check {i}: {'PASS' if rc == 0 else 'FAIL'} (rc {rc}) {c['command']}  [expect: {c['expect']}]  log: {log}")
        ok = ok and rc == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
