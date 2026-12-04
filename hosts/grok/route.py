#!/usr/bin/env python3
"""Grok / xAI host adapter skeleton — wiring example, not a production router.

Replace the model-call and billing sections with the xAI API or Grok agent
integration. Keep the fail-closed posture: refuse on missing qualification,
unknown usage, or an exhausted budget.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"


def run_policy_check() -> int:
    """Validate the canonical skill before any routing decision."""
    return subprocess.call([sys.executable, str(TOOLS / "validate_skills.py"), "--strict"])


def supervise(command: list[str], task_id: str, state: Path, timeout: int = 30) -> int:
    """Run a bounded command under the local supervisor (no model call)."""
    return subprocess.call(
        [
            sys.executable,
            str(TOOLS / "host_watchdog.py"),
            "--task-id",
            task_id,
            "--state",
            str(state),
            "--timeout",
            str(timeout),
            "--",
            *command,
        ]
    )


def main() -> int:
    print("Grok / xAI host adapter skeleton.")
    print("Implement model calls via the xAI API or Grok agent here.")
    print("Policy check:")
    return run_policy_check()


if __name__ == "__main__":
    raise SystemExit(main())
