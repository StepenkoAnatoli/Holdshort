#!/usr/bin/env python3
"""Grok / xAI host adapter skeleton — wiring example, not a production router.

Replace the model-call and billing sections with the xAI API or Grok agent
integration. Keep the fail-closed posture: refuse on missing qualification,
unknown usage, or an exhausted budget.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"
DEFAULT_POLICY = Path(__file__).resolve().parent / "host-policy.json"

# Inputs the skill requires before any candidate can be eligible. This
# skeleton never invents them, and never treats a profile as eligible.
_AUTH_KEYS = ("authorization",)
_PRICE_KEYS = ("prices", "price-list", "price_list")
_ALLOWANCE_KEYS = (
    "usage-windows",
    "usage_windows",
    "remaining-allowances",
    "remaining_allowances",
    "allowances",
)
_FINGERPRINT_KEYS = (
    "evidence",
    "capability-fingerprints",
    "capability_fingerprints",
    "fingerprints",
)
_QUALIFIED_KEYS = (
    "qualified-for",
    "qualified_for",
    "qualified-at",
    "qualified_at",
)
_ISOLATION = frozenset({"none", "directory", "worktree+branch", "ephemeral-container"})
_HUMAN_GATES = frozenset({
    "none",
    "review-before-dispatch",
    "review-before-merge",
    "approval-required",
})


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


def _present(value: object) -> bool:
    if value is None or value == "":
        return False
    if isinstance(value, (dict, list, tuple)) and len(value) == 0:
        return False
    return True


def _has_any(obj: object, keys: tuple[str, ...]) -> bool:
    if not isinstance(obj, dict):
        return False
    return any(key in obj and _present(obj[key]) for key in keys)


def load_host_policy(path: Path) -> tuple[dict | None, str | None]:
    """Return (policy, None) on success, or (None, error) if unusable."""
    if not path.is_file():
        return None, f"host policy missing: {path}"
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, f"host policy unreadable: {path}: {exc}"
    except json.JSONDecodeError as exc:
        return None, f"host policy is not valid JSON: {path}: {exc}"
    if not isinstance(policy, dict):
        return None, f"host policy must be a JSON object: {path}"
    return policy, None


def missing_host_inputs(policy: dict) -> list[str]:
    """List required skill inputs this policy does not actually provide."""
    missing: list[str] = []
    if not _has_any(policy, _AUTH_KEYS):
        missing.append("authorization")
    if not _has_any(policy, _PRICE_KEYS):
        missing.append("prices")
    if not _has_any(policy, _ALLOWANCE_KEYS):
        missing.append("remaining allowances")
    profiles = policy.get("profiles")
    has_fingerprint = False
    if isinstance(profiles, list):
        for profile in profiles:
            if isinstance(profile, dict) and _has_any(profile, _FINGERPRINT_KEYS) and _has_any(profile, _QUALIFIED_KEYS):
                has_fingerprint = True
                break
    if not has_fingerprint:
        missing.append("capability fingerprints")
    return missing


def assess_policy(policy: dict) -> dict:
    """Fail-closed assessment. No profile is eligible in this skeleton."""
    missing = missing_host_inputs(policy)
    candidates = []
    profiles = policy.get("profiles") if isinstance(policy.get("profiles"), list) else []
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        reasons = []
        if missing:
            reasons.append("missing required host inputs: " + ", ".join(missing))
        else:
            reasons.append(
                "this skeleton does not apply Gates 1-5 or authorize a dispatch"
            )
        notes = profile.get("notes")
        if _present(notes):
            reasons.append("profile notes: " + str(notes))
        candidates.append({
            "id": str(profile["id"]) if _present(profile.get("id")) else "unknown",
            "eligible": False,
            "reason": "; ".join(reasons),
        })
    notes = policy.get("notes")
    isolation = policy.get("isolation_lower_bound")
    human_gate = policy.get("human_gate")
    return {
        "host": policy.get("host"),
        "missing": missing,
        "template": isinstance(notes, str) and "template" in notes.lower(),
        "notes": notes,
        "human_gate": human_gate if isinstance(human_gate, str) and human_gate in _HUMAN_GATES else "none",
        "isolation_lower_bound": isolation if isinstance(isolation, str) and isolation in _ISOLATION else "none",
        "candidates": candidates,
        "route": "blocked",
        "advisory": True,
    }


def print_assessment(assessment: dict | None, policy_error: str | None) -> None:
    print("Host policy:")
    if policy_error:
        print(f"  error: {policy_error}")
        print("Difficulty:        high-or-ambiguous")
        print("Route:             blocked")
        print("Profile:           none — blocked")
        print("Isolation:         none")
        print("IsolationReason:   host policy is missing or invalid; isolation is unused")
        print("Owner:             none")
        print("HumanGate:         none")
        print("NestedAllowed:     no")
        print("MaxNestingDepth:   0")
        print("Reservations:      unknown/blocked")
        print("Calls:             unknown / unknown")
        print("Deadline:          unknown")
        print("Uncertainty:       host policy is missing or invalid; no task brief provided")
        print("Advisory: recommendation only — no dispatch performed or claimed")
        print("No dispatch. grok-3 and grok-4 are not eligible.")
        print("Execution blocker: host policy is missing or invalid.")
        return

    assert assessment is not None
    print(f"  host: {assessment.get('host')!r}")
    if _present(assessment.get("notes")):
        print(f"  notes: {assessment['notes']}")
    missing = list(assessment["missing"])
    if missing:
        print("  missing required host inputs: " + ", ".join(missing))
    if assessment.get("template"):
        print("  this file is a template only")
    for candidate in assessment["candidates"]:
        print(f"  candidate {candidate['id']}: not eligible — {candidate['reason']}")
    if not assessment["candidates"]:
        print("  no profiles listed; none are eligible")

    isolation = assessment["isolation_lower_bound"]
    print("Difficulty:        high-or-ambiguous")
    print("Route:             blocked")
    print("Profile:           none — blocked")
    print(f"Isolation:         {isolation}")
    print("IsolationReason:   no eligible candidate; isolation is unused")
    print("Owner:             none")
    print(f"HumanGate:         {assessment['human_gate']}")
    print("NestedAllowed:     no")
    print("MaxNestingDepth:   0")
    print("Reservations:      unknown/blocked")
    print("Calls:             unknown / unknown")
    print("Deadline:          unknown")
    uncertainty = list(missing) if missing else [
        "this skeleton does not apply Gates 1-5 or authorize a dispatch"
    ]
    uncertainty.append("no task brief provided")
    print("Uncertainty:       " + "; ".join(uncertainty))
    print("Advisory: recommendation only — no dispatch performed or claimed")
    print("No dispatch. grok-3 and grok-4 are not eligible.")


def run_supervise_demo() -> int:
    print("Supervise demo (local host_watchdog only; not a model dispatch):")
    with tempfile.TemporaryDirectory(prefix="grok-supervise-demo-") as directory:
        state = Path(directory) / "state.json"
        rc = supervise(
            [sys.executable, "-c", "print('ok')"],
            "grok-supervise-demo",
            state,
            timeout=30,
        )
        print(f"  supervise rc={rc}")
        return rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Grok / xAI host adapter skeleton (no model calls)."
    )
    parser.add_argument(
        "--policy",
        type=Path,
        default=DEFAULT_POLICY,
        help="path to host-policy.json (default: this adapter's host-policy.json)",
    )
    parser.add_argument(
        "--supervise-demo",
        action="store_true",
        help="run a harmless local command under tools/host_watchdog.py (no model call)",
    )
    args = parser.parse_args(argv)

    print("Grok / xAI host adapter skeleton.", flush=True)
    print("Implement model calls via the xAI API or Grok agent here.", flush=True)
    print("Policy check:", flush=True)
    check_rc = run_policy_check()

    policy, error = load_host_policy(args.policy)
    if policy is not None:
        print_assessment(assess_policy(policy), None)
        policy_rc = 0
    else:
        print_assessment(None, error)
        policy_rc = 1

    supervise_rc = 0
    if args.supervise_demo:
        supervise_rc = run_supervise_demo()

    if check_rc != 0:
        return check_rc
    if policy_rc != 0:
        return policy_rc
    if supervise_rc != 0:
        return supervise_rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
