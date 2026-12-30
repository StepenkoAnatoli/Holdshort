#!/usr/bin/env python3
"""Trusted launcher for a real (paid) PROTOCOL-66 smoke run (review 4 F-06). It is the only way to start one.

1. Reads calibration-tasks/PROTOCOL-66.json and refuses unless its sha256 is PROTOCOL_66_SHA256 below.
2. Reads every file of the paid-run execution path listed in the protocol's execution-path-sha256
   (openrouter_calibrate.py, openrouter.py, sandbox_grade.py, calibration_store.py) ONCE, and refuses unless
   each sha256 matches the pin.
3. Executes exactly those verified bytes (compile from memory, never a second read from disk), so the code that
   checks the pins, grades and spends is the code that was hashed. openrouter_calibrate.main refuses a real run
   unless it was started this way.

All checks happen before the task store, the sandbox probe, the price fetch or any model request. This file is
the trust root: it cannot pin itself (its sha256 is recorded in the evidence README and PR); an operator who
can edit it can do anything a local user can, which is out of scope.

Usage: calibrate66.py --models x-ai/... --out DIR --request-log requests.jsonl --budget-usd 5
(the spend ledger is this user's one ledger, openrouter.spend_ledger_path(); --ledger may name only it)
"""
import sys

if __name__ == "__main__":
    # Before any other import, `from __future__` included: Python looks in this script's folder first, so a json.py there
    # would run before any pin is checked. As in hosts/claude-anthropic/calibrate66_claude.py: sys is built in, os is the
    # module Python itself has loaded at its start, and an entry inside the repository, "" or a relative one goes.
    os = sys.modules.get("os")
    if os is None:
        raise SystemExit("refusing: start this without -S, which leaves out what the launcher needs to guard its imports")
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    sys.path[:] = [p for p in sys.path if os.path.isabs(p) and not (os.path.realpath(p) + os.sep).startswith(_root + os.sep)]

import hashlib
import json
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROTOCOL_66_SHA256 = "713f1c5cd17121ef4d34cadd8e5525c4554e4eeedb6972979f86635f61507936"
EXECUTION_PATH = ("openrouter_calibrate.py", "openrouter.py", "sandbox_grade.py", "calibration_store.py",
                  "openrouter_run_policy.py")


def verify(base: Path = HERE) -> tuple[dict, dict]:
    """(protocol, {file name: verified bytes}) or SystemExit("refusing a real run: ...")."""
    base = Path(base)
    try:
        raw = (base / "calibration-tasks" / "PROTOCOL-66.json").read_bytes()
    except OSError as exc:
        raise SystemExit(f"refusing a real run: PROTOCOL-66.json unreadable ({exc.strerror})")
    got = hashlib.sha256(raw).hexdigest()
    if got != PROTOCOL_66_SHA256:
        raise SystemExit(f"refusing a real run: PROTOCOL-66.json sha256 {got} is not the pinned {PROTOCOL_66_SHA256}")
    protocol = json.loads(raw)
    pins = protocol.get("execution-path-sha256")
    if not isinstance(pins, dict) or set(pins) != set(EXECUTION_PATH):
        raise SystemExit("refusing a real run: PROTOCOL-66 does not pin the complete execution path")
    sources = {}
    for name in EXECUTION_PATH:
        try:
            data = (base / name).read_bytes()
        except OSError as exc:
            raise SystemExit(f"refusing a real run: {name} unreadable ({exc.strerror})")
        if hashlib.sha256(data).hexdigest() != pins[name]:
            raise SystemExit(f"refusing a real run: {name} sha256 {hashlib.sha256(data).hexdigest()} differs from "
                             f"PROTOCOL-66 execution-path-sha256 (a change needs a new protocol version and pin)")
        sources[name] = data
    return protocol, sources


def run(argv=None, base: Path = HERE) -> int:
    base = Path(base)
    _protocol, sources = verify(base)
    mod = types.ModuleType("grok_calibrate66_run")
    mod.__file__ = str(base / "openrouter_calibrate.py")
    mod.HOLDSHORT_VERIFIED_SOURCES = dict(sources)
    exec(compile(sources["openrouter_calibrate.py"], mod.__file__, "exec"), mod.__dict__)
    return mod.main(argv, launch={"protocol-sha256": PROTOCOL_66_SHA256, "sources": dict(sources)})


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
