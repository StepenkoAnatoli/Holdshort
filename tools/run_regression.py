#!/usr/bin/env python3
"""One-command regression gate — run every repo check in order, stop on first failure.

Checks (in order):
  0. tools/check_hook_wiring.py          — pre-commit gate is wired (Layer-1 self-check)
  1. tools/validate_skills.py            — packaging/authority validator
  2. tools/test_live_dispatcher.py       — §5 caps + Gate-4 suite (26 checks)
  3. tools/test_clone_freshness.py       — clone-parity contract (temp-repo fixture)
  4. tools/test_pilot_report.py          — ledger aggregation suite (10 tests)
  ...
  N. tools/check_secrets.py              — credential-shaped strings in tracked files
  N+1. tools/test_credential_hygiene.py  — orphaned gh keyring tokens / stale stored
                                           credentials (baseline-triaged)
  N+2. tools/test_custody_acl.py         — the credential custody tree's ACL stays
                                           locked to the user alone (N/A off-machine)
  N+3. tools/test_app_db_secrets.py      — token-shaped strings in the Freebuff
                                           Desktop app stores (desktop-v2.db*),
                                           baseline-allowlisted after triage
  N+4. tools/test_redact_text.py           — the pre-write redaction filter reuses the
                                             app-DB pattern set; its hermetic test joins
                                             the gate so prevention cannot drift from
                                             detection.
  N+5. tools/test_host_watchdog.py         — the host loop-prevention enforcer (wall-clock
                                             timeout, one-repair-total cap per R01-R03,
                                             no-progress escalation, needs-human package);
                                             its hermetic test joins the gate so the HITL
                                             contract cannot rot unseen.
  N+5a. tools/test_watchdog_containment.py — what a watchdog timeout leaves running (the whole
                                             command tree, setsid escapes on Linux), its memory on
                                             large output, and a command that cannot launch.
  N+5b. tools/test_host_execution_failures.py — host_execution's failure paths by injection: an
                                             empty /proc scan is never "verified", and a Windows
                                             setup failure is terminated within a bounded wait.
  N+5c. tools/test_watchdog_crash.py        — a killed supervisor leaves no command running and the
                                             task stopped, not launched again; two supervisors on one
                                             task cannot both run it (ADR-0005).
  N+6. tools/test_task_ids.py               — task-id mint/format/entropy/uniqueness
                                             semantics + live-scope collision checks.
  N+7. tools/test_host_dry_run.py            — two-parallel-worker lifecycle proof
                                             (throwaway repo, real git worktrees).
  N+8. tools/test_class_breaker.py           — breaker split: facts per task, class rates
                                             only under eval-prep authorization.
  N+9. tools/test_outcome_ledger.py          — canonical §10.3 Outcome store (record/get/
                                             list/verify, fail-closed schema).
  N+10. tools/test_check_provenance.py       — diff-vs-branch provenance for review
                                             (scope, naming, base, worktree binding).
  N+11. tools/test_spawn_worker.py           — host spawn primitive (worktree+branch,
                                             verbatim Brief, registry, merge-gated cleanup).
  N+12. tools/test_guard_launch.py           — pre-launch refusal outside the dedicated
                                             worktree (main checkout, bare dirs, wrong task).
  N+13. tools/test_docs_drift.py             — background-docs-to-spec-v2 pin (blocks,
                                             enums, branch naming, Brief filename note).
  N+14b. tools/test_skill_adherence.py        — G2 skill-text pin (normative sentences
                                             survive verbatim) + sample/score harness.
  N+15. tools/test_model_comparison.py      — the frozen model comparison harness (issues #57-#61):
                                             sealed key, scoring dimensions, manifest freeze,
                                             live refusals, recording, attribution, private raw
                                             storage, report; mock transports only. Followed by
                                             `comparison_manifest.py check` on each shipped manifest
                                             (manifest-v1.json, manifest-v2.json, manifest-v3.json, manifest-v4.json,
                                             and the router exhibit manifest-router-1.json; the held-out
                                             manifest-heldout-v1.json with --structure-only, its cases
                                             being private). Then tools/test_openrouter_comparison.py:
                                             the OpenRouter provider (first-party route, pinned
                                             request, gateway identity, price sheet, manifest-v4).
  N+14. tools/test_conform_spec.py           — §10 object conformance (Brief, SpeculativeSet,
                                             Outcome, NestedBrief bounds, LedgerRecord) with
                                             §12 violations failing the gate.
  N+9. tools/test_watch_app_db_secrets.py— the watcher that scans those stores on
                                             change runs OUTSIDE the gate (it is a
                                             long-lived process, started by the
                                             operator); its hermetic test joins the
                                             gate so the watcher cannot rot unseen.
                                             Last because it is the slowest suite
                                             here (~11s: it starts real watchers).

Each subprocess's exit status is preserved (no output filtering that can mask
failure). Exit 0 only when ALL pass; nonzero reports which check failed first.
Extra checks can be added to CHECKS; keep order cheap→expensive for fast
feedback.

Local state: the pre-commit hook runs the gate in a temporary worktree checked out from the
content being committed, and names the user's checkout in HOLDSHORT_LOCAL_STATE_ROOT. The
checks in LOCAL_STATE_ARGS audit local state git does not track (the live-fill sheet, the
messages store), which that worktree does not hold, so they are pointed at the user's
checkout. Unset, each check reads the checkout the gate runs in, as before.

Note: tools/check_clone_freshness.py itself is deliberately NOT a gate step —
it can only answer with the remote reachable, and this gate must run offline
(on every commit). Its hermetic test above is what joins this list; the
checker itself is the operator's runbook §0 precondition.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO_ROOT = TOOLS.parent

CHECKS = [
    ("hook_wiring", [sys.executable, "tools/check_hook_wiring.py"]),
    ("validate_skills", [sys.executable, "tools/validate_skills.py"]),
    ("decision_fixtures", [sys.executable, "tests/holdshort_decisions.py"]),
    ("test_reservation_fixtures", [sys.executable, "tools/test_reservation_fixtures.py"]),
    ("test_live_dispatcher", [sys.executable, "tools/test_live_dispatcher.py"]),
    ("test_shadow_mode", [sys.executable, "tools/test_shadow_mode.py"]),
    ("test_dispatch_budget", [sys.executable, "tools/test_dispatch_budget.py"]),
    ("test_dispatch_adapter", [sys.executable, "tools/test_dispatch_adapter.py"]),
    ("test_adapter_config", [sys.executable, "tools/test_adapter_config.py"]),
    ("test_gemini_adapter", [sys.executable, "tools/test_gemini_adapter.py"]),
    ("test_billing_qualification", [sys.executable, "tools/test_billing_qualification.py"]),
    ("test_offline_deepseek_adapter", [sys.executable, "tools/test_offline_deepseek_adapter.py"]),
    ("test_eval_pool", [sys.executable, "tools/test_eval_pool.py"]),
    ("test_pricing", [sys.executable, "tools/test_pricing.py"]),
    ("test_pilot_close", [sys.executable, "tools/test_pilot_close.py"]),
    ("test_task_persistence", [sys.executable, "tools/test_task_persistence.py"]),
    ("test_task_state_owner", [sys.executable, "tools/test_task_state_owner.py"]),
    ("test_task_crosscheck", [sys.executable, "tools/test_task_crosscheck.py"]),
    ("test_claude_code_host_artifacts", [sys.executable, "tools/test_claude_code_host_artifacts.py"]),
    ("test_calibration_kit", [sys.executable, "tools/test_calibration_kit.py"]),
    ("test_check_calibration_evidence", [sys.executable, "tools/test_check_calibration_evidence.py"]),
    ("check_calibration_evidence", [sys.executable, "tools/check_calibration_evidence.py"]),
    ("test_qualification_table", [sys.executable, "tools/test_qualification_table.py"]),
    ("qualification_table", [sys.executable, "tools/qualification_table.py", "--check"]),
    ("test_run_regression", [sys.executable, "tools/test_run_regression.py"]),
    ("test_install_hooks", [sys.executable, "tools/test_install_hooks.py"]),
    ("test_hook_wiring", [sys.executable, "tools/test_hook_wiring.py"]),
    ("test_pre_commit_hook", [sys.executable, "tools/test_pre_commit_hook.py"]),
    ("test_strict_canary", [sys.executable, "tools/test_strict_canary.py"]),
    ("test_clone_freshness", [sys.executable, "tools/test_clone_freshness.py"]),
    ("live_fill_sheet_integrity", [sys.executable, "tools/live_fill_tally.py", "--mode", "gate"]),
    ("test_pilot_report", [sys.executable, "tools/test_pilot_report.py"]),
    ("test_live_fill_tally", [sys.executable, "tools/test_live_fill_tally.py"]),
    ("test_arm_matrix", [sys.executable, "tools/test_arm_matrix.py"]),
    ("test_secrets_env_guard", [sys.executable, "tools/test_secrets_env_guard.py"]),
    ("test_fixture_key_hygiene", [sys.executable, "tools/test_fixture_key_hygiene.py"]),
    ("test_redact_text", [sys.executable, "tools/test_redact_text.py"]),
    ("test_redaction", [sys.executable, "tools/test_redaction.py"]),
    ("test_message_schema", [sys.executable, "tools/test_message_schema.py"]),
    ("message_schema", [sys.executable, "tools/check_message_schema.py"]),
    ("check_secrets", [sys.executable, "tools/check_secrets.py"]),
    ("test_credential_hygiene", [sys.executable, "tools/test_credential_hygiene.py"]),
    ("credential_hygiene", [sys.executable, "tools/check_credential_hygiene.py"]),
    ("test_custody_acl", [sys.executable, "tools/test_custody_acl.py"]),
    ("custody_acl", [sys.executable, "tools/check_custody_acl.py"]),
    ("test_app_db_secrets", [sys.executable, "tools/test_app_db_secrets.py"]),
    ("app_db_secrets", [sys.executable, "tools/check_app_db_secrets.py"]),
    ("test_redact_text", [sys.executable, "tools/test_redact_text.py"]),
    ("test_host_watchdog", [sys.executable, "tools/test_host_watchdog.py"]),
    ("test_watchdog_containment", [sys.executable, "tools/test_watchdog_containment.py"]),
    ("test_host_execution_failures", [sys.executable, "tools/test_host_execution_failures.py"]),
    ("test_watchdog_crash", [sys.executable, "tools/test_watchdog_crash.py"]),
    ("test_usage_snapshot", [sys.executable, "tools/test_usage_snapshot.py"]),
    ("test_usage_attribution", [sys.executable, "tools/test_usage_attribution.py"]),
    ("test_model_comparison", [sys.executable, "tools/test_model_comparison.py"]),
    ("test_openrouter_comparison", [sys.executable, "tools/test_openrouter_comparison.py"]),
    ("model_comparison_manifest", [sys.executable, "tools/comparison_manifest.py", "check"]),
    ("model_comparison_manifest_v2", [sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                                      "tools/comparison/manifest-v2.json"]),
    ("model_comparison_manifest_v3", [sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                                      "tools/comparison/manifest-v3.json"]),
    ("model_comparison_manifest_v4", [sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                                      "tools/comparison/manifest-v4.json"]),
    ("model_comparison_manifest_router_1", [sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                                            "tools/comparison/manifest-router-1.json"]),
    # private held-out set: CI has no private files, so everything but the cases is checked
    ("model_comparison_manifest_heldout_v1", [sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                                              "tools/comparison/manifest-heldout-v1.json", "--structure-only"]),
    ("test_project_scope", [sys.executable, "tools/test_project_scope.py"]),
    ("test_task_ids", [sys.executable, "tools/test_task_ids.py"]),
    ("test_host_dry_run", [sys.executable, "tools/test_host_dry_run.py"]),
    ("test_class_breaker", [sys.executable, "tools/test_class_breaker.py"]),
    ("test_outcome_ledger", [sys.executable, "tools/test_outcome_ledger.py"]),
    ("test_check_provenance", [sys.executable, "tools/test_check_provenance.py"]),
    ("test_spawn_worker", [sys.executable, "tools/test_spawn_worker.py"]),
    ("test_guard_launch", [sys.executable, "tools/test_guard_launch.py"]),
    ("test_docs_drift", [sys.executable, "tools/test_docs_drift.py"]),
    ("test_skill_adherence", [sys.executable, "tools/test_skill_adherence.py"]),
    ("test_conform_spec", [sys.executable, "tools/test_conform_spec.py"]),
    ("test_watch_app_db_secrets", [sys.executable, "tools/test_watch_app_db_secrets.py"]),
    ("test_generic_host", [sys.executable, "tools/test_generic_host.py"]),
    ("test_package_cli", [sys.executable, "tools/test_package_cli.py"]),
]


# The checks that audit local state git does not track, and the arguments that point each at
# the checkout named in LOCAL_STATE_ENV (set by .githooks/pre-commit).
LOCAL_STATE_ENV = "HOLDSHORT_LOCAL_STATE_ROOT"
LOCAL_STATE_ARGS = {
    "live_fill_sheet_integrity": lambda root: ["--sheet", str(root / "tools" / "live_fill_sheet.json")],
    "message_schema": lambda root: ["--store", str(root / ".local" / "messages.db")],
}


def local_state_root(environ=None) -> Path | None:
    """The checkout named in LOCAL_STATE_ENV, or None when it is unset or empty.

    Raises ValueError when it names no absolute directory: the gate must not audit nothing."""
    value = (os.environ if environ is None else environ).get(LOCAL_STATE_ENV, "")
    if not value:
        return None
    root = Path(value)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError(f"{LOCAL_STATE_ENV}={value!r} is not an absolute path to a directory")
    return root


def commands(environ=None) -> list:
    """CHECKS, with the local-state checks pointed at LOCAL_STATE_ENV's checkout when it is set."""
    root = local_state_root(environ)
    if root is None:
        return list(CHECKS)
    return [(name, cmd + LOCAL_STATE_ARGS[name](root) if name in LOCAL_STATE_ARGS else cmd)
            for name, cmd in CHECKS]


# Each check runs without config given on a git command line; see tools/git_env.py.
_spec = importlib.util.spec_from_file_location("git_env", TOOLS / "git_env.py")
git_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(git_env)


def check_env(environ=None) -> dict:
    """The environment each check runs in: the caller's, minus command-line git config."""
    return git_env.without_command_line_config(environ)


def main() -> int:
    failures = []
    env = check_env()
    try:
        checks = commands()
    except ValueError as e:
        print(f"REGRESSION GATE: {e} — no check run")
        return 1
    root = local_state_root()
    if root is not None:
        print(f"(local state audited in {root})")
    for name, cmd in checks:
        print(f"== {name} ==")
        proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env)
        if proc.returncode == 0:
            print(f"   PASS (exit 0)")
        else:
            print(f"   FAIL (exit {proc.returncode})")
            failures.append((name, proc.returncode))
            break  # fail-fast: report the first failure, don't cascade noise

    if failures:
        print(f"\nREGRESSION GATE: {len(failures)} failure(s): {failures}")
        return 1
    print("\nREGRESSION GATE: all checks PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
