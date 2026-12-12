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
content being committed, with HOME set to that worktree, and passes the user's checkout with
--local-state-root. The option must name the top of a checkout of the same repository as the
gate's own, or the gate fails before any check runs. With it:
  * the checks in LOCAL_STATE_ARGS audit local state git does not track (the live-fill sheet,
    the messages store), which that worktree does not hold. Each runs twice: as always, on
    the checkout the gate runs in (where a tracked copy of that state is the committed one),
    and again on the named checkout;
  * the checks in HOME_CHECKS audit the user's machine through a home directory (USERPROFILE,
    else HOME): credentials and their git config, the custody tree, the app stores. The
    stash-based hook ran them in the user's checkout with HOME set to it, so on POSIX they
    read the files there that git does not track (.git-credentials, .secrets/, .config/),
    and credential_hygiene read the git config that applies to the user's checkout (its
    branch for includeIf "onbranch:", its paths for "gitdir:" and a relative
    GIT_CONFIG_GLOBAL). In the worktree, on a detached HEAD at another path, that config can
    differ either way. So each runs there again, in place of its run in the worktree: the
    gate's own checker (by absolute path, never the user's unstaged copy), with the named
    checkout as its working directory and HOME, and no bytecode written there.
Without the option, every check runs in the checkout the gate runs in, as before.
Of the gate's other checks, none reads a home directory or the working directory's untracked
files, and tools/check_hook_wiring.py reads only the repository's own config file
(`git config --local`, no includes), which is the same in every checkout.

Note: tools/check_clone_freshness.py itself is deliberately NOT a gate step —
it can only answer with the remote reachable, and this gate must run offline
(on every commit). Its hermetic test above is what joins this list; the
checker itself is the operator's runbook §0 precondition.
"""
from __future__ import annotations

import argparse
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


# The checks that audit local state git does not track, and the arguments that point a copy
# of each at the checkout named by LOCAL_STATE_OPTION (passed by .githooks/pre-commit).
LOCAL_STATE_OPTION = "--local-state-root"
LOCAL_STATE_ARGS = {
    "live_fill_sheet_integrity": lambda root: ["--sheet", str(root / "tools" / "live_fill_sheet.json")],
    "message_schema": lambda root: ["--store", str(root / ".local" / "messages.db")],
}


def _git_path(cwd: Path, *args: str) -> Path | None:
    """The absolute path `git rev-parse` prints in `cwd`, or None when git fails there.

    Git finds the repository from `cwd` alone (check_env() drops the caller's GIT_DIR and the
    rest): a GIT_DIR from the caller would name the same repository for any directory. The
    output is read as bytes, and only git's own line ending comes off: a path may end in
    spaces, a newline or a carriage return, which text mode would turn into a newline."""
    try:
        done = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", *args],
                              capture_output=True, env=check_env(), timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    out = done.stdout[:-1] if done.stdout.endswith(b"\n") else done.stdout
    if sys.platform == "win32" and out.endswith(b"\r"):
        out = out[:-1]  # no Windows path ends in a carriage return
    return Path(os.fsdecode(out)).resolve() if done.returncode == 0 and out else None


def local_state_root(value: str, gate_checkout: Path = REPO_ROOT) -> Path:
    """The checkout named by LOCAL_STATE_OPTION, checked.

    Raises ValueError unless `value` is an absolute path to the top of a checkout of the same
    repository as `gate_checkout`: an unrelated directory holds no local state, and both
    redirected checks would pass on it."""
    root = Path(value)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError(f"{LOCAL_STATE_OPTION} {value!r} is not an absolute path to a directory")
    top = _git_path(root, "--show-toplevel")
    if top is None or top != root.resolve():
        raise ValueError(f"{LOCAL_STATE_OPTION} {value!r} is not the top of a git checkout")
    theirs = _git_path(root, "--git-common-dir")
    mine = _git_path(gate_checkout, "--git-common-dir")
    if mine is None or theirs != mine:
        raise ValueError(f"{LOCAL_STATE_OPTION} {value!r} is not a checkout of the repository "
                         f"the gate runs in ({gate_checkout})")
    return root


# The checks that audit the user's machine through a home directory, and, for
# credential_hygiene, the git config that applies to the user's checkout. With
# LOCAL_STATE_OPTION each runs in that checkout with HOME set to it (see the top of this file).
HOME_CHECKS = ("credential_hygiene", "custody_acl", "app_db_secrets")


def commands(root: Path | None = None) -> list:
    """(name, command, home) for each check, in order. `home` is None for a check that runs in
    the checkout the gate runs in; with a local-state checkout, each local-state check also
    runs on it, right after the same check on the gate's checkout, and each home check runs
    in it (home = the checkout) in place of its run in the gate's checkout."""
    if root is None:
        return [(name, cmd, None) for name, cmd in CHECKS]
    out = []
    for name, cmd in CHECKS:
        if name in HOME_CHECKS:
            # the gate's own checker, whatever the working directory
            out.append((f"{name} (home and git config of {root})",
                        [cmd[0], str(REPO_ROOT / cmd[1]), *cmd[2:]], root))
            continue
        out.append((name, cmd, None))
        if name in LOCAL_STATE_ARGS:
            out.append((f"{name} (local state in {root})", cmd + LOCAL_STATE_ARGS[name](root), None))
    return out


def placement(home: Path | None, env: dict) -> tuple[Path, dict]:
    """(working directory, environment) for a check: the gate's checkout and `env`, or, for a
    home check, the user's checkout as both working directory and HOME. Python then loads
    nothing from that checkout: no user site directory (HOME/.local/lib/...), and a relative
    PYTHONPATH entry (an empty one is the working directory) still names a directory of the
    gate's checkout, as for every other check. Nor does it write there: no bytecode (macOS's
    own python3 keeps it under ~/Library/Caches)."""
    if home is None:
        return REPO_ROOT, env
    placed = {**env, "HOME": str(home), "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    if env.get("PYTHONPATH"):  # an empty value adds nothing; an empty entry is the working directory
        placed["PYTHONPATH"] = os.pathsep.join(
            entry if os.path.isabs(entry) else str(REPO_ROOT / entry)
            for entry in env["PYTHONPATH"].split(os.pathsep))
    return home, placed


# Each check runs without config given on a git command line, and finds its repository
# itself; see tools/git_env.py.
_spec = importlib.util.spec_from_file_location("git_env", TOOLS / "git_env.py")
git_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(git_env)


def check_env(environ=None) -> dict:
    """The environment each check runs in: the caller's, minus command-line git config and
    the variables that point git at a repository (see tools/git_env.py)."""
    return git_env.isolated_env(environ)


def main(argv=()) -> int:
    parser = argparse.ArgumentParser(description="Run every repository check in order.")
    parser.add_argument(LOCAL_STATE_OPTION, dest="local_state_root", metavar="CHECKOUT",
                        help="also audit the local state git does not track in this checkout "
                             "(passed by .githooks/pre-commit)")
    args = parser.parse_args(list(argv))
    failures = []
    env = check_env()
    root = None
    if args.local_state_root is not None:
        try:
            root = local_state_root(args.local_state_root)
        except ValueError as e:
            print(f"REGRESSION GATE: {e} — no check run")
            return 1
        print(f"(local state also audited in {root})")
    for name, cmd, home in commands(root):
        print(f"== {name} ==")
        cwd, check_environment = placement(home, env)
        proc = subprocess.run(cmd, cwd=cwd, env=check_environment)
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
    sys.exit(main(sys.argv[1:]))
