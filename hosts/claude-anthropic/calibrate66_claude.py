#!/usr/bin/env python3
"""Trusted launcher of the Claude smoke calibration (PROTOCOL-66-CLAUDE): the only way to start any part of it.

It reads PROTOCOL-66-CLAUDE.json and every file its execution-path-sha256 names ONCE, refuses unless each has the pinned
sha256, and runs no other code of this repository (compiled from memory, never from a second read of the disk; the
folders of the repository are taken off the import path before anything is imported). What is read from it after that is
data: MANIFEST.json, the task files, the prices and the adapter's profile, each checked against its hash or the verified
bytes when it is used, and, for `policy`, dispatch.py, which is parsed and never run. The launcher cannot pin itself:
whoever can edit it can do anything a local user can, which is out of scope (as for hosts/grok/calibrate66.py).

  calibrate66_claude.py plan     offline, no key: calls, max_tokens, worst case, realistic range, and whether a run can
                                 finish under the stop-at and the hard cap
  calibrate66_claude.py run      PAID calls to Anthropic's API: only on the owner's explicit "run" for that run
  calibrate66_claude.py policy   offline: a run policy from a finished run
Each takes --help. See README.md, "Claude smoke calibration".
"""
import sys

if __name__ == "__main__":
    # Before any other import, `from __future__` included: Python looks in this script's folder first, so a json.py there
    # would run unverified. sys is built in, and os is the module Python itself has loaded at its start. An entry inside the
    # repository goes, by its real path, and so does "" or a relative one, which means the current folder.
    os = sys.modules.get("os")
    if os is None:
        raise SystemExit("refusing: start this without -S, which leaves out what the launcher needs to guard its imports")
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    sys.path[:] = [p for p in sys.path if os.path.isabs(p) and not (os.path.realpath(p) + os.sep).startswith(_root + os.sep)]

import hashlib
import json
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = "hosts/grok/calibration-tasks/PROTOCOL-66-CLAUDE.json"
PROTOCOL_SHA256 = "68f75db648cbb011f2d6605404c8daeda094a41af38862cd72f5b07b5debe692"
RUNNER, POLICY = "hosts/claude-anthropic/calibrate_claude.py", "hosts/claude-anthropic/claude_run_policy.py"
EXECUTION_PATH = (RUNNER, POLICY, "hosts/claude-anthropic/claude_anthropic.py",
                  "hosts/grok/openrouter.py", "hosts/grok/openrouter_calibrate.py", "hosts/grok/openrouter_run_policy.py",
                  "hosts/grok/sandbox_grade.py", "hosts/grok/calibration_store.py",
                  "tools/dispatch_adapter.py", "tools/dispatch_core.py", "tools/billing_qualification.py", "tools/pricing.py",
                  "tools/adapter_config.py", "tools/profiles/anthropic.json", "tools/prices-2.json")
COMMANDS = {"plan": RUNNER, "run": RUNNER, "policy": POLICY}


def verified(rel: str, want, root: Path) -> bytes:
    try:
        data = (root / rel).read_bytes()
    except OSError as exc:
        raise SystemExit(f"refusing: {rel} unreadable ({exc.strerror})")
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise SystemExit(f"refusing: {rel} has sha256 {got}, not the pinned {want} (a change needs a new protocol version "
                         "and pin)")
    return data


def verify(root: Path = ROOT) -> dict:
    """What the parts are started with: the protocol, its bytes and sha256, and the verified bytes of each file."""
    raw = verified(PROTOCOL, PROTOCOL_SHA256, root)
    protocol = json.loads(raw)
    pins = protocol["execution-path-sha256"]
    if set(pins) != set(EXECUTION_PATH):
        raise SystemExit("refusing: PROTOCOL-66-CLAUDE does not pin the complete execution path")
    return {"protocol": protocol, "protocol-bytes": raw, "protocol-sha256": PROTOCOL_SHA256,
            "sources": {rel: verified(rel, pins[rel], root) for rel in EXECUTION_PATH}}


def load(rel: str, launch: dict, root: Path = ROOT):
    mod = types.ModuleType(Path(rel).stem + "_verified")
    mod.__file__ = str(root / rel)
    mod.HOLDSHORT_VERIFIED_SOURCES = launch["sources"]
    exec(compile(launch["sources"][rel], mod.__file__, "exec"), mod.__dict__)
    return mod


def main(argv=None, root: Path = ROOT) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in COMMANDS:
        print(__doc__)
        return 0 if argv and argv[0] in ("-h", "--help") else 2
    launch = verify(root)
    return load(COMMANDS[argv[0]], launch, root).main(argv, launch)


if __name__ == "__main__":
    raise SystemExit(main())
