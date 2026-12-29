#!/usr/bin/env python3
"""One-command regression gate — run every repo check, report the first failure in order.

Checks (in order):
  0. tools/check_hook_wiring.py          — pre-commit gate is wired (Layer-1 self-check)
  1. tools/validate_skills.py            — packaging/authority validator, then its own
                                           suite (tools/test_validate_skills.py)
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

Several checks run at a time (--jobs N, or HOLDSHORT_GATE_JOBS; by default one per CPU, at
most MAX_JOBS), but those in ALONE each run with nothing beside them. What is printed and the
verdict follow the order of CHECKS all the same: each check's output comes whole under its
name, and the failure reported is the first in that order, as a serial run reports it. Once a
check fails, those before it still finish; those after it are stopped or not started. A check
still running after CHECK_TIMEOUT seconds is killed and has failed. Each check gets a
temporary directory of its own (TMPDIR, not on Windows), removed at the end. `--jobs 1` runs
them one by one in the caller's TMPDIR, their output shown as they write it.

A signal (INT, TERM, HUP, QUIT) goes to the running checks too. They get STOP_GRACE seconds to
clean up, or until a second signal; then all that is left of them is killed and the gate exits
128+n, also where nobody reads its output any more.

A test file no check runs is named in tools/test_run_regression.py (EveryTestFileRuns), with
where CI runs it.

Local state: the pre-commit hook runs the gate in a temporary worktree checked out from the
content being committed, with HOME set to that worktree, and passes the user's checkout with
--local-state-root. The option must name the top of a checkout of the same repository as the
gate's own, or the gate fails before any check runs. Every check still runs in the checkout
the gate runs in, with the gate's environment (its own files, the programs PATH finds,
Python's setup); the option only adds arguments that name what a check audits. With it:
  * the checks in LOCAL_STATE_ARGS audit local state git does not track (the live-fill sheet,
    the messages store), which that worktree does not hold. Each runs twice: as always, on
    the checkout the gate runs in (where a tracked copy of that state is the committed one),
    and again on the named checkout;
  * the checks in HOME_CHECKS audit the user's machine through a home directory (USERPROFILE,
    else HOME) and paths in their environment: credentials and their git and gh config, the
    app stores. The stash-based hook ran them in the user's checkout with HOME set to it, so
    on POSIX they read the files at home-relative paths there (.git-credentials, .secrets/,
    .config/), and a relative path in their environment from there: the staged tree's files
    (the stash had left the index in the working tree) and the ignored ones; and
    credential_hygiene read the git config that applies to the user's checkout (its branch
    for includeIf "onbranch:", its paths for "gitdir:" and a relative GIT_CONFIG_GLOBAL).
    From the worktree, on a detached HEAD at another path, that config can differ either
    way. So each runs twice, in place of its plain run: with --user-checkout <the named
    checkout> (the machine), which makes that checkout the home inside the check, after
    Python has started, takes relative paths in the environment from it, and reads every
    location where it is (credential_hygiene reads git config as git does there); and with
    --committed-tree <the gate's checkout> as well (the commit), which looks each of those
    locations up, and the default home-relative ones whatever the environment names, as the
    filesystem would in the named checkout with the commit in it (the gate's checkout holds the
    commit), and reads it where the commit changes what is there (credential_hygiene: every
    git config file git reads there, and what they include). See tools/user_checkout.py;
  * check_calibration_evidence takes relative pack roots in HOLDSHORT_CALIBRATION_PACK_ROOTS
    from the working directory, which the stash-based hook made the user's checkout. It runs
    once, with --user-checkout <the named checkout> in place of its plain run: relative
    roots are taken from that checkout, and each manifest under them is also looked up as the
    filesystem would in that checkout with the commit in it, all as candidates for the
    manifest the protocol's hash names.
OUTSIDE_THE_TREE below lists every file a check of the gate runs that reads the environment,
the home directory or the working directory (tools/test_run_regression.py holds it to the
code), and what the gate does about it.
Without the option, every check runs as before.

Note: tools/check_clone_freshness.py itself is deliberately NOT a gate step —
it can only answer with the remote reachable, and this gate must run offline
(on every commit). Its hermetic test above is what joins this list; the
checker itself is the operator's runbook §0 precondition.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO_ROOT = TOOLS.parent

CHECKS = [
    ("hook_wiring", [sys.executable, "tools/check_hook_wiring.py"]),
    ("validate_skills", [sys.executable, "tools/validate_skills.py"]),
    ("test_validate_skills", [sys.executable, "tools/test_validate_skills.py"]),
    ("test_review_evidence", [sys.executable, "tools/test_review_evidence.py"]),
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
    ("test_host_watchdog", [sys.executable, "tools/test_host_watchdog.py"]),
    ("test_watchdog_locale", [sys.executable, "tools/test_watchdog_locale.py"]),
    ("test_watchdog_report", [sys.executable, "tools/test_watchdog_report.py"]),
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
    # every test the grok and watchdog suites define is collected (none nested in a function, none collected nowhere)
    ("check_test_collection", [sys.executable, "tools/check_test_collection.py"]),
    ("test_check_test_collection", [sys.executable, "tools/test_check_test_collection.py"]),
    ("test_grok_host", [sys.executable, "tools/test_grok_host.py"]),
    ("test_grok_kept_inputs", [sys.executable, "tools/test_grok_kept_inputs.py"]),
    ("test_grok_openrouter", [sys.executable, "tools/test_grok_openrouter.py"]),
    ("test_grok_review_fixes", [sys.executable, "tools/test_grok_review_fixes.py"]),
    ("test_grok_run_checks", [sys.executable, "tools/test_grok_run_checks.py"]),
    ("test_claude_anthropic", [sys.executable, "tools/test_claude_anthropic.py"]),
    ("test_claude_calibration", [sys.executable, "tools/test_claude_calibration.py"]),
    ("test_calibration_tasks", [sys.executable, "tools/test_calibration_tasks.py"]),
    ("test_grok_evidence", [sys.executable, "tools/test_grok_evidence.py"]),
    ("test_grading_sandbox", [sys.executable, "tools/test_grading_sandbox.py"]),
    ("test_fault_mutants", [sys.executable, "tools/test_fault_mutants.py"]),
    ("test_package_cli", [sys.executable, "tools/test_package_cli.py"]),
    ("test_pr_overlap", [sys.executable, "tools/test_pr_overlap.py"]),
    ("test_red_proof", [sys.executable, "tools/test_red_proof.py"]),
    ("test_routing_report", [sys.executable, "tools/test_routing_report.py"]),
    ("routing_report", [sys.executable, "tools/routing_report.py",
                        *(f"docs/evidence/claude-anthropic/2026-12-29-v2/{m}.json"
                          for m in ("haiku55", "sonnet55", "opus55", "sonnet56", "opus56", "fable52")),
                        "--check", "docs/evidence/claude-anthropic/2026-12-29-v2/routing-report.md"]),
    ("test_optimized_python", [sys.executable, "tools/test_optimized_python.py"]),
]

# The checks that run with nothing beside them: they judge processes, pids and seconds, and one of them skips a test
# (B3) while other processes keep starting. test_grok_review_fixes holds its deadlines to within a second.
ALONE = ("test_host_watchdog", "test_watchdog_locale", "test_watchdog_report", "test_watchdog_containment",
         "test_host_execution_failures", "test_watchdog_crash", "test_grok_review_fixes")
# Started before the others, longest first, so that none of them is left running at the end; but one job is kept for
# the rest in their order, so that the cheap checks answer first. Only the start: what is printed follows CHECKS.
LONGEST = ("test_fault_mutants", "test_grok_host", "test_claude_anthropic", "test_pre_commit_hook",
           "test_calibration_kit", "test_check_calibration_evidence", "test_fixture_key_hygiene",
           "test_model_comparison", "test_grading_sandbox")
MAX_JOBS = 8
JOBS_VARIABLE = "HOLDSHORT_GATE_JOBS"
CHECK_TIMEOUT = 1800    # seconds; the longest check took 251 s in CI on 2026-12-26
TIMED_OUT = 124         # the status told for a check killed at CHECK_TIMEOUT, as timeout(1) gives it
NOT_STARTED = 127       # and for one whose program cannot be started, as a shell gives it
STOP_GRACE = 3          # seconds the running checks get to clean up after a signal, and
LAST_WORD = 1           # seconds the gate waits then to say that it was stopped


# The checks that audit local state git does not track, and the arguments that point a copy
# of each at the checkout named by LOCAL_STATE_OPTION (passed by .githooks/pre-commit).
LOCAL_STATE_OPTION = "--local-state-root"
LOCAL_STATE_ARGS = {
    "live_fill_sheet_integrity": lambda root: ["--sheet", str(root / "tools" / "live_fill_sheet.json")],
    "message_schema": lambda root: ["--store", str(root / ".local" / "messages.db")],
}


# Git for Windows prints every path as UTF-8 (it converts each to UTF-16 to use it)
GIT_NAMES_ARE_UTF8 = sys.platform == "win32"
# the most of git's words a refusal repeats, the cut between their start and their end counted: git's fatal and
# error lines first
GIT_SAID_MAX = 1000
GIT_SAID_CUT = " … "
# the most of a message git writes, its LF apart (usage.c vreportf(): `char msg[4096]`, its NUL then LF)
GIT_MESSAGE_MAX = 4095


def _git_path(cwd: Path, *args: str, why: list[str] | None = None) -> Path | None:
    """The absolute path `git rev-parse` prints in `cwd`, or None when git fails there; `why`, where given, then gets
    what failed, in git's own words where git said it (break test of a03f4bb, H3): every line git wrote, its fatal lines
    first, then its error lines, then the rest, each in git's order (the line git wrote last apart, as said below), at
    most GIT_SAID_MAX characters, the cut included:
    their start and their end. The first line alone was kept, which a warning before git's fatal line hid (GPT review of
    f536b68, R39-F2); then the cut came on top of GIT_SAID_MAX, and a fatal line with as much after it as the end kept
    fell in the cut (GPT review of 43b032e, R40-F2). git runs untranslated for them (LC_ALL=C, no LANGUAGE), as the
    credential check asks git for its words (check_credential_hygiene.git_words_env()): under another locale git
    translates its `fatal: ` and `error: ` (usage.c; German `Schwerwiegend: `, `Fehler: ` in git 2.43's po/de.po), no
    line was then told for the cause, and with enough lines around it the cause fell in the cut (break test of 4ef0c36,
    H4). The fatal line comes before the error lines: git writes `error: could not expand include path '<path>'` before
    its `fatal: bad config line`, and an error line longer than the start the cut keeps pushed the fatal line into the
    cut (break test of 4ef0c36, H5). Its lines are split where git ends them, at LF: str.splitlines() also ended one
    at U+2028, U+2029 or U+0085, which git writes as they are, so an include path holding one and then `fatal: `
    gave a fragment ranked as git's fatal line, and git's own fell in the cut (break test of c89759a, H5). git also
    writes an LF its message's data holds (usage.c vreportf() keeps LF and TAB; a `\\n` in a quoted config value is
    one), so a line of the data could still begin `fatal: `, be ranked first and push git's own fatal line into the
    cut (break test of 46390f2, H1). git dies with one fatal line, in the last message it writes: where more than one
    line begins `fatal:`, git's own is the last of them where data in an earlier message began the others, and the
    first where data in the message it died with did. The words then begin with those two, and say so; where all of
    git's words do not fit, each of the two is cut in its middle, keeping its start and its end, so that both fit in
    the start the cut keeps. Each was cut at its end, and whether or not git's words fitted: where data in the
    message git died with began a line, that line ends git's message, and the key, file and reason git died on were
    lost (break test of 05fd206, H2). The line git wrote last ends the message git died with, and, where git wrote that
    message whole, holds the key, file and reason it died on: where that line does not begin `fatal:`, it comes last, so
    the end the cut keeps is its end; and where git's words do not fit, the lines that begin `fatal:` and come first are
    cut in their middle, one alone too, so that they fit in the start the cut keeps. Where that line began `error:` and
    another line came after it in the order (since H5, a line of the data that begins with a TAB and then `fatal:` is
    one), or git's one fatal line was longer than the start the cut keeps and another line came after it, the key, file
    and reason git died on fell in the cut (break test of 4171b61, H1). Each of those is cut only by what they exceed
    that start together, the shorter whole where it fits in half of it: each was cut to half, so a line that would have
    fitted beside a short one lost its middle (break test of 4171b61, H4). git writes at most GIT_MESSAGE_MAX bytes of a
    message, and then its LF (usage.c vreportf(); git 2.43 here wrote 4096 bytes for a longer one): where the message
    git died with reached that, git may have cut its end, and the key, file and reason with it, which nothing kept here
    gives back; the words then say so, where they ended in the message's data and did not (break test of 0e2efff, H3).
    They say only that git's stderr is consistent with that: a message of exactly that length, which git did not cut,
    reads the same (GPT review of 6d82ef5, R50-F3).
    Where data on both sides of it began one, git's own may still fall in the cut: git gives no other account of where
    its messages end that reaches this (trace2 reads its settings from the global config before it writes an event, and
    git can die on that config first). git runs with nothing traced, as the credential check asks git for its words
    (every GIT_TRACE* variable dropped, trace2's three targets off): a trace line holds data too (GIT_TRACE2 writes the
    path `-C` names), and trace2 writes after git's last message. The lines are ranked as git wrote them, and the note
    says only what was observed: a data line beginning with a TAB and then `fatal:` was counted, as its blanks came off
    first; and a git ended by a signal was told as `git exited -6`, which dies with one fatal line, a line it may never
    have written (break test of 05fd206, H5).

    Git finds the repository from `cwd` alone (check_env() drops the caller's GIT_DIR and the
    rest): a GIT_DIR from the caller would name the same repository for any directory. The
    output is read as bytes, and only git's own line ending comes off: a path may end in
    spaces, a newline or a carriage return, which text mode would turn into a newline.

    With Git for Windows the bytes are read as strict UTF-8, as git prints them, and a path
    that is no UTF-8 is None (GPT review of af27f30, R35-F2): os.fsdecode() follows Python's
    file system encoding, which PYTHONLEGACYWINDOWSFSENCODING makes the ANSI code page's with
    `replace`. With code page 1252 the git directories `<x>/\u00ca` and `<x>/\u00da` were read
    as `<x>/\u00c3\u0160` and `<x>/\u00c3\u0161`, which Windows' paths take for one, so an
    unrelated checkout was taken for one of the gate's repository; and a checkout whose path is
    not ASCII was refused.

    git's words where it fails are read as its paths are (os.fsdecode(); with Git for Windows as
    UTF-8, a byte that is no UTF-8 replaced), so a path git names in them is the path Python
    names, and _say() writes its bytes back where the console does. They were read as UTF-8
    with `replace`: a byte of a path that is no UTF-8 became U+FFFD, and the `git config
    --global --add safe.directory '<path>'` git gives for a checkout it refuses as another
    user's named another directory (break test of 4171b61, H3)."""
    def failed(reason: str) -> None:
        if why is not None:
            why.append(reason)

    env = {name: value for name, value in check_env().items()
           if name.upper() != "LANGUAGE" and not name.upper().startswith("GIT_TRACE")}
    env.update(LC_ALL="C", GIT_TRACE2="0", GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0")
    try:
        done = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", *args],
                              capture_output=True, env=env, timeout=60)
    except subprocess.TimeoutExpired:
        return failed("git gave no answer in 60 s")
    except (OSError, subprocess.SubprocessError) as e:
        return failed(f"git could not be run: {e}")
    out = done.stdout[:-1] if done.stdout.endswith(b"\n") else done.stdout
    if sys.platform == "win32" and out.endswith(b"\r"):
        out = out[:-1]  # no Windows path ends in a carriage return
    if done.returncode != 0:
        # read as git's paths are, so a path git names is the path Python names (break test of 4171b61, H3)
        words = done.stderr.decode("utf-8", "replace") if GIT_NAMES_ARE_UTF8 else os.fsdecode(done.stderr)
        wrote = [line for line in words.split("\n") if line.strip()]  # at LF alone
        lines = [line.strip() for line in wrote]
        # ranked as git wrote them: git begins its own `fatal: ` and `error: ` at the line's start, where a line of
        # its messages' data may begin with blanks (break test of 05fd206, H5)
        rank = [0 if line.startswith("fatal:") else 1 if line.startswith("error:") else 2 for line in wrote]
        order = sorted(range(len(lines)), key=lambda n: rank[n])
        keep = GIT_SAID_MAX - len(GIT_SAID_CUT)
        died = done.returncode == 128       # die()'s, after its one fatal message
        told = (f"git exited {done.returncode}" if done.returncode >= 0 else
                f"git was ended by signal {-done.returncode}")
        fatal = [n for n in order if rank[n] == 0]
        lead = [fatal[-1], fatal[0]] if len(fatal) > 1 else fatal
        if len(fatal) > 1:      # git writes one at most: data in its messages began the rest
            told += (f" and wrote {len(fatal)} lines that begin `fatal:`, where it dies with one; data in its "
                     f"messages began the others, so the last and the first of them come first" if died else
                     f" and wrote {len(fatal)} lines that begin `fatal:`, where it writes one at most; data in its "
                     f"messages began at least {len(fatal) - 1}, so the last and the first of them come first")
        # the message git died with, written last, holds at most GIT_MESSAGE_MAX bytes and its LF: where its stderr is
        # consistent with that message reaching it, git may have cut its end, the key, file and reason with it (break
        # test of 0e2efff, H3), and the words say only that it is consistent (GPT review of 6d82ef5, R50-F3)
        at = len(done.stderr) - GIT_MESSAGE_MAX - 1
        if (died and at >= 0 and done.stderr.endswith(b"\n") and done.stderr.startswith(b"fatal: ", at)
                and done.stderr[max(at - 1, 0):at] in (b"", b"\n")):
            told += (f"; its stderr is consistent with a fatal message reaching git's usual {GIT_MESSAGE_MAX}-byte "
                     f"limit, so git may have cut its end")
        # the line git wrote last ends the message it died with (die() writes that message last, and nothing is
        # traced), and holds the key, file and reason it died on: where that line does not begin `fatal:`, it comes
        # last, so that the end the cut keeps is its end (break test of 4171b61, H1)
        last = [len(lines) - 1] if fatal and len(lines) - 1 not in lead else []
        order = lead + [n for n in order if n not in lead and n not in last] + last
        said = "; ".join(lines[n] for n in order)
        if len(said) > GIT_SAID_MAX and len(order) > 1 and lead:
            room = keep * 3 // 4 - len("; ") * (len(lead) - 1)     # all whole in the start the cut keeps
            # each cut only by what they exceed it together: the shorter whole where it fits in its share, and the
            # longer given what the shorter leaves (break test of 4171b61, H4)
            for i, n in enumerate(sorted(lead, key=lambda n: len(lines[n]))):
                share = room // (len(lead) - i)
                if len(lines[n]) > share:                   # its start and its end, as the words' cut keeps
                    head = (share - len(GIT_SAID_CUT)) // 2
                    lines[n] = lines[n][:head] + GIT_SAID_CUT + lines[n][-(share - len(GIT_SAID_CUT) - head):]
                room -= len(lines[n])
            said = "; ".join(lines[n] for n in order)
        if len(said) > GIT_SAID_MAX:
            said = said[:keep * 3 // 4] + GIT_SAID_CUT + said[-(keep - keep * 3 // 4):]
        return failed(told + (f": {said}" if said else ""))
    if not out:
        return failed("git printed no path")
    if not GIT_NAMES_ARE_UTF8:
        return Path(os.fsdecode(out)).resolve()
    try:
        return Path(out.decode("utf-8")).resolve()
    except UnicodeDecodeError:
        return failed("git printed a path that is no UTF-8")


def _named(value: str) -> str:
    """repr() of a name the file system gave, or of a value naming one, with each byte Python decoded as a surrogate
    left as it is, for _say() to write back where the console does. repr() escapes those surrogates, so under the
    ASCII locale the refusals and the failure summary named the user's checkout (the one LOCAL_STATE_OPTION names,
    which the hook passes) as `caf\\udcc3\\udca9`, where the `== name ==` lines wrote its bytes (break test of
    4171b61, H2). Only where the file system's names are decoded with surrogateescape (POSIX) is such a surrogate a
    byte; elsewhere repr() stands. Only those surrogates are left: a character the locale decoded stays as repr()
    shows it, so a name's character repr() escapes (a no-break space, a control, a bidi mark) is shown escaped (break
    test of 0e2efff, H2). And only those of bytes that read as printable characters (_readable()): under the ASCII
    locale the bytes of such a character were written raw, E2 80 AE (U+202E, a bidi override) and C2 9B (CSI) as
    themselves, where under a UTF-8 locale repr() escapes them (owner's decision on known limit 2: "Escape them")."""
    shown = repr(value)
    if sys.getfilesystemencodeerrors() != "surrogateescape":
        return shown
    # an escape repr() wrote follows an even number of backslashes, as repr() doubles each backslash of the name
    shown = re.sub(r"(?<!\\)((?:\\\\)*)\\udc([89a-f][0-9a-f])", lambda m: m[1] + chr(0xDC00 + int(m[2], 16)), shown)
    return re.sub("[\udc80-\udcff]+", lambda m: _readable(m[0]), shown)


def _readable(run: str) -> str:
    """A run of bytes Python decoded as surrogates, each left as it is where the bytes it is one of read as a printable
    character, and else escaped as repr() escapes it (`\\udce2`): read as UTF-8 where they are UTF-8, and a byte that is
    none as Latin-1, whose 80-9F are the C1 controls. A terminal takes the bytes of a control, format or bidi character
    for what they mean, not as text: E2 80 AE (U+202E) turns what follows it around, and C2 9B or a lone 9B begins a
    control sequence (owner's decision on known limit 2: "Escape them"). A byte of a printable character is written back
    as before: C3 A9 (U+00E9), and E9 alone, which is no UTF-8 (`lat\\xe9`). So is a printable character one of whose
    bytes a console reading 8-bit C1 controls, not UTF-8, takes for a control: 9B (CSI) in U+015B (C5 9B), U+011B (C4
    9B) and U+201B (E2 80 9B) (break test of a324284, H2: a known limit; escaping each such byte would escape names that
    read as text, each of U+0440-U+044F (D1 80-D1 8F) among them)."""
    data = run.encode("utf-8", "surrogateescape")
    shown, at = [], 0
    while at < len(data):
        for size in (2, 3, 4, 1):     # a lead byte says how many bytes its character takes; else one, as Latin-1
            try:
                ch = data[at:at + size].decode("utf-8" if size > 1 else "latin-1")
            except UnicodeDecodeError:
                continue
            if len(ch) == 1:
                break
        part = run[at:at + size]
        shown.append(part if ch.isprintable() else part.encode("ascii", "backslashreplace").decode("ascii"))
        at += size
    return "".join(shown)


def _shown(text: str) -> str:
    """text as a line of the gate shows it: each character a terminal would not show as text (a control, a format or
    bidi character, a line break; str.isprintable()) escaped as repr() escapes it, and each run of bytes Python decoded
    as surrogates as _readable() leaves it, where the file system's names are decoded with surrogateescape. The
    `== name ==` lines and the line that names the checkout audited wrote the checkout's name raw under any locale, and
    the refusals and the failure summary under the ASCII locale wrote the bytes _named() left, so a name holding U+202E
    or U+009B reached the terminal as those characters or their bytes (owner's decision on known limit 2: "Escape
    them"). A refusal is shown so whole: git's words in it can quote the checkout too. A name that reads as text is
    shown as before, even where its bytes hold one that a console reading 8-bit C1 controls takes for a control
    (_readable())."""
    byte = sys.getfilesystemencodeerrors() == "surrogateescape"
    shown = []
    for run in re.split("([\udc80-\udcff]+)", text) if byte else [text]:
        if byte and run[:1] and "\udc80" <= run[0] <= "\udcff":
            shown.append(_readable(run))
        else:
            shown.append("".join(ch if ch.isprintable() else repr(ch)[1:-1] for ch in run))
    return "".join(shown)


def local_state_root(value: str, gate_checkout: Path = REPO_ROOT) -> Path:
    """The checkout named by LOCAL_STATE_OPTION, checked.

    Raises ValueError unless `value` is an absolute path to the top of a checkout of the same
    repository as `gate_checkout`: an unrelated directory holds no local state, and both
    redirected checks would pass on it."""
    root = Path(value)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError(f"{LOCAL_STATE_OPTION} {_named(value)} is not an absolute path to a directory")
    # Where git gives no answer, the refusal says so, in git's words, and does not say what it could not tell:
    # "is not the top of a git checkout" was given for a malformed global config (under the hook, a .gitconfig the
    # commit holds) and for a checkout git refuses as another user's (break test of a03f4bb, H3)
    why: list[str] = []
    top = _git_path(root, "--show-toplevel", why=why)
    if top is None:
        raise ValueError(f"{LOCAL_STATE_OPTION} {_named(value)}: git could not tell whether it is the top of a git "
                         f"checkout ({why[0]})")
    # One string too: git takes core.worktree, which may name another directory than `root`, such as its sibling
    # `Repo` where `root` is `repo`, one to Windows' Path (GPT review of 57a5f91, R37-F1)
    if str(top) != str(root.resolve()):
        raise ValueError(f"{LOCAL_STATE_OPTION} {_named(value)} is not the top of a git checkout")
    theirs = _git_path(root, "--git-common-dir", why=why)
    mine = _git_path(gate_checkout, "--git-common-dir", why=why)
    if theirs is None or mine is None:
        raise ValueError(f"{LOCAL_STATE_OPTION} {_named(value)}: git could not name the git directory of "
                         + (_named(value) if theirs is None else f"the gate's checkout ({gate_checkout})")
                         + f" ({why[0]})")
    # One git directory only where the resolved names are one string: on Windows Path's equality folds case, while
    # NTFS lets a directory be case sensitive, so `<x>/Repo.git` and `<x>/repo.git` of two repositories were one
    # (GPT review of 47e8324, R36-F1). There resolve() gives an existing directory's name as the file system
    # holds it where it can; where one directory still gives two strings (another name for its volume or share,
    # a resolution that fails, as resolve() does not require one), the checkout is refused, never taken for
    # another's (GPT review of 57a5f91, R37-F2). On POSIX the comparison is the one Path made.
    if str(theirs) != str(mine):
        raise ValueError(f"{LOCAL_STATE_OPTION} {_named(value)} is not a checkout of the repository "
                         f"the gate runs in ({gate_checkout})")
    return root


# The checks that audit the user's machine through a home directory and paths in their
# environment, and, for credential_hygiene, the git config that applies to the user's
# checkout. With LOCAL_STATE_OPTION each runs on the commit and on that checkout, in place of
# its plain run (see the top of this file).
HOME_CHECKS = ("credential_hygiene", "app_db_secrets")
# The checks that take relative paths in their environment from the user's checkout, in one
# run in place of their plain one, reading the commit's copy of those inside it too.
FROM_CHECKOUT = ("check_calibration_evidence",)

# Every file a check of the gate runs (the script of each check that is not a test suite, and
# the files of this repository it loads) whose code reads the environment, the home directory
# or the working directory, and what the gate does about it with LOCAL_STATE_OPTION.
# tools/test_run_regression.py (Inventory) fails when such a file is not here, or one here is
# not such a file.
OUTSIDE_THE_TREE = {
    "tools/check_credential_hygiene.py": "HOME_CHECKS: the OS store, gh's config dir (GH_CONFIG_DIR, "
        "XDG_CONFIG_HOME, APPDATA on Windows, home), <home>/.git-credentials, .secrets/holdshort and "
        ".secrets/smart-router, git's global and system config files",
    "tools/check_app_db_secrets.py": "HOME_CHECKS: the app root (FREEBUFF_APP_DB_DIR, USERPROFILE, HOME)",
    "tools/check_calibration_evidence.py": "FROM_CHECKOUT: HOLDSHORT_CALIBRATION_PACK_ROOTS",
    "tools/user_checkout.py": "the mechanism HOME_CHECKS and FROM_CHECKOUT use",
    "tools/check_custody_acl.py": "USERPROFILE, else HOME, judged only on Windows, where USERPROFILE "
        "names the real profile under any HOME: runs as without the option",
    "tools/check_hook_wiring.py": "GITHUB_ACTIONS, whether it runs on CI: not data",
    "tools/comparison_manifest.py": "HOLDSHORT_PRIVATE_TASKS_DIR, an absolute directory outside the "
        "repository, read only for a private task set's content: the gate checks the private "
        "manifest with --structure-only, which does not read it",
    "tools/host_execution.py": "LC_CTYPE, passed on to a command it builds: not data",
    "tools/host_keeper.py": "the environment, passed whole to the command it starts, with "
        "LC_CTYPE as host_execution.py passes it: not data",
}


def commands(root: Path | None = None) -> list:
    """(name, command) for each check, in order; each runs in the checkout the gate runs in.
    With a local-state checkout, each local-state check also runs on it, right after the same
    check on the gate's checkout; each home check runs twice in place of its plain run: on the
    commit (the gate's checkout, with that checkout's locations), then on that checkout; and
    each FROM_CHECKOUT check runs once, with that checkout, in place of its plain run."""
    if root is None:
        return list(CHECKS)
    out = []
    for name, cmd in CHECKS:
        if name in HOME_CHECKS:
            out.append((f"{name} (committed tree)",
                        cmd + ["--user-checkout", str(root), "--committed-tree", str(REPO_ROOT)]))
            out.append((f"{name} (user's checkout {root})", cmd + ["--user-checkout", str(root)]))
            continue
        if name in FROM_CHECKOUT:
            out.append((f"{name} (paths from {root})", cmd + ["--user-checkout", str(root)]))
            continue
        out.append((name, cmd))
        if name in LOCAL_STATE_ARGS:
            out.append((f"{name} (local state in {root})", cmd + LOCAL_STATE_ARGS[name](root)))
    return out


# Each check runs without the caller's config from a git command line, with no file system
# monitor, and finds its repository itself; see tools/git_env.py.
_spec = importlib.util.spec_from_file_location("git_env", TOOLS / "git_env.py")
git_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(git_env)


def _say(text: str = "", **kw) -> None:
    """print() that cannot crash on the console's encoding, as main's tools print since #204. Under an ASCII
    locale with Python's UTF-8 mode off (LC_ALL=C, PYTHONUTF8=0) stdout is ASCII, and the em dash of the line
    that refuses a checkout raised UnicodeEncodeError out of print(): the gate still failed, but with a traceback
    in place of git's words and the reason. Every line main() writes goes through it: the checks' names hold the
    checkout given with LOCAL_STATE_OPTION, and where Python's name for it holds a character stdout cannot encode
    (macOS under that locale decodes names as UTF-8 and writes ASCII; Windows writes a pipe in its ANSI code page),
    `== name ==` raised after every check before it had passed, and the commit was refused with a traceback (break
    test of 05fd206, H1). A line the stream can hold prints unchanged; one it cannot is written with backslash escapes
    for what it cannot hold, and only for that: each character is written as itself where the stream writes it as
    itself, that is where it encodes, or where it is a byte Python decoded as a surrogate and the stream's
    surrogateescape writes back; each where it stands in the line: tried a character at a time, a character a codec
    encodes only with the one before it was escaped, such as the mark of \u304b\u309a (U+304B U+309A, one code in
    euc_jis_2004, shift_jisx0213 and iso2022_jp_3) where another character of the line failed (GPT review of 4171b61,
    R48-F1; break test of 4171b61, H7). surrogatepass was taken as writing it back too, and writes the surrogate's own
    code (with UTF-8 ED B3 83 for U+DCC3), neither the byte nor an escape, a surrogate below U+DC80 too (break test of
    4171b61, H5). Only where the file system's names are decoded with surrogateescape (POSIX) is such a surrogate a
    byte, as _named() asks: elsewhere (Windows, whose names are decoded with surrogatepass, *unverified*) it is one the
    name holds, and a stream whose errors are surrogateescape wrote it as the byte it encodes, U+DCC3 as the byte C3
    under cp1252 (break test of 4171b61, H6). The line was escaped whole: under the ASCII locale, where a path's bytes
    are such surrogates, the em dash of a refusal had the checkout's name shown as `caf\\udcc3\\udca9` where the stream
    would have written its bytes (break test of 05fd206, H4). And the stream's own errors decided whether to escape at
    all, so a stream that replaces (`ascii:replace`) wrote the em dash as `?` (GPT review of 05fd206, F1). This holds
    for the codecs a console's stream takes (ASCII, UTF-8, a single-byte or ANSI code page, a CJK locale's codec),
    none of which encodes a surrogate itself. utf-7 does (PYTHONIOENCODING=utf-7): a line with such a surrogate is one
    the stream can hold, and prints unchanged, the surrogate as its own code (`caf+3MPcqQ-` for caf\\udcc3\\udca9),
    neither the byte nor an escape, as print() writes it (break test of 0e2efff, H4). A byte is written back only where
    the stream's codec reads it apart from what follows it: in one whose lead byte takes the byte after it as a pair
    (gb18030, big5), a byte written back before a backslash escape (repr()'s or this one's) was read as one character
    with the backslash, `'x` C3 `\\n'` as `'x\\u80bbn'`, and such a byte is escaped (break test of 0e2efff, H4). So is
    one before bytes the codec cannot read at all: iso2022_jp reads no ESC `$` X, under surrogateescape too, and the
    decoding that looked for the byte apart raised UnicodeDecodeError out of _say() for `x\\udcc3` and ESC `$` X, the
    line unwritten (GPT review of 6d82ef5, R50-F1). A stateful codec (iso2022_*) is read there from its initial state,
    not from the state the line before the byte leaves it in."""
    stream = kw.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding)
        except UnicodeEncodeError:
            errors = getattr(stream, "errors", None)
            # a surrogate is a byte Python decoded only where names are decoded with surrogateescape (POSIX)
            byte = errors == "surrogateescape" and sys.getfilesystemencodeerrors() == "surrogateescape"
            back = "surrogateescape" if byte else "strict"

            def written(ch: str) -> str:
                try:
                    ch.encode(encoding, back)
                    return ch
                except UnicodeEncodeError:
                    return ch.encode(encoding, "backslashreplace").decode(encoding)

            shown, rest = [], text
            while True:     # each character tried where it stands in the line, and what fails there escaped
                try:
                    rest.encode(encoding, back)
                    break
                except UnicodeEncodeError as e:
                    end = max(e.end, e.start + 1)
                    shown += [rest[:e.start], "".join(map(written, rest[e.start:end]))]
                    rest = rest[end:]
            text = "".join(shown) + rest
            if byte:
                def apart(m: re.Match) -> str:     # bytes written back where the codec reads them apart, else escaped
                    try:    # what the codec cannot read at all shows nothing apart (iso2022_jp: ESC $ X)
                        run, after = (part.encode(encoding, back) for part in (m[0], m.string[m.end():]))
                        read = (run + after).decode(encoding, back)
                        if read == "".join(b.decode(encoding, back) for b in (run, after)):
                            return m[0]
                    except UnicodeError:
                        pass
                    return m[0].encode(encoding, "backslashreplace").decode(encoding)

                text = re.sub("[\udc80-\udcff]+", apart, text)
    print(text, **kw)


def check_env(environ=None) -> dict:
    """The environment each check runs in: the caller's, minus its command-line git config (in
    its place, core.fsmonitor off), the variables that point git at a repository and an
    attribute source (see tools/git_env.py), and PYTHONUNBUFFERED, which hides what a buffered
    stdout does wrong (a container may set it; CI does not)."""
    env = git_env.isolated_env(environ)
    env.pop("PYTHONUNBUFFERED", None)
    return env


def default_jobs() -> str:
    """HOLDSHORT_GATE_JOBS, or one job per CPU this process may use, at most MAX_JOBS."""
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):       # not on macOS or Windows
        cpus = os.cpu_count() or 1
    return os.environ.get(JOBS_VARIABLE) or str(min(cpus, MAX_JOBS))


def _jobs(value: str) -> int:
    if not re.fullmatch("[0-9]+", value) or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of jobs (1 or more)")
    return int(value)


def _start(cmd: list, **kw) -> subprocess.Popen:
    """A check, started in a session of its own, so that _end() reaches what it started."""
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, start_new_session=True, **kw)


def _processes() -> list:
    """(pid, parent, process group, session, state, name) of every process, from /proc, else from ps, which gives no
    session on macOS: the kernel is asked for it."""
    rows = []
    try:
        if os.path.isdir("/proc/self"):
            for entry in filter(str.isdigit, os.listdir("/proc")):
                try:
                    with open(f"/proc/{entry}/stat", "rb") as f:
                        head, _, rest = f.read().rpartition(b")")
                except OSError:
                    continue    # ended meanwhile
                state, *ids = rest.split()[:4]
                rows.append((int(entry), *map(int, ids), state.decode(), os.fsdecode(head.partition(b"(")[2])))
        else:
            listed = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat=,comm="], capture_output=True,
                                    start_new_session=True, timeout=30)     # no Ctrl-C of the terminal's reaches it
            for line in os.fsdecode(listed.stdout).splitlines():
                pid, parent, group, state, *name = line.split(None, 4)
                try:
                    session = os.getsid(int(pid))
                except OSError:
                    session = int(group)    # ended meanwhile
                rows.append((int(pid), int(parent), int(group), session, state, "".join(name)))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return rows


def _has_ended(proc) -> bool:
    """Whether a check has ended, without waiting for it: until _end() has, its pid, which is its group's and its
    session's too, is no other process's. (On Windows its handle keeps it.)"""
    if sys.platform == "win32":
        return proc.poll() is not None
    if hasattr(os, "waitid"):       # not on macOS before Python 3.13
        return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(proc.pid)], capture_output=True,
                           start_new_session=True).stdout.strip()
    return state.startswith(b"Z")


def _end(proc) -> list:
    """End a check, running or ended, with what is left of its session and every process below those (on Windows the
    process tree of one that runs), then wait for it. Returns the names of the others that ran. A process that has left
    them all, its parent gone and in a session of its own, is not found and runs on; so can one or two that a child in
    a session of its own starts at this very moment."""
    if sys.platform == "win32":
        if proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
            proc.kill()
        proc.wait()
        return []

    def send(kill, pid: int, number: int) -> None:
        try:
            kill(pid, number)
        except OSError:
            pass

    send(os.killpg, proc.pid, signal.SIGSTOP)       # stopped, it starts no more while the rest is looked for
    rows = _processes()
    found = {row[0] for row in rows if proc.pid in (row[0], row[2], row[3])}
    todo = list(found)
    while todo:
        parent = todo.pop()
        below = {row[0] for row in rows if row[1] == parent} - found
        found |= below
        todo += below
    send(os.killpg, proc.pid, signal.SIGKILL)
    left = [row for row in rows if row[0] in found and row[0] != proc.pid and row[4][:1] not in ("Z", "X")]
    for row in left:
        send(os.kill, row[0], signal.SIGKILL)
    proc.wait()
    return sorted(row[5] for row in left)


class _Copy(threading.Thread):
    """Keeps in `output` what a check writes. It gets a pipe, not the file: opened again (`> /dev/stdout`), a file is
    emptied, and the check's earlier output was lost. The pipe is read to its end even where the output cannot be kept
    (`error`), so that the check does not end for that."""

    def __init__(self, pipe: int, output: Path):
        super().__init__(daemon=True)
        self.pipe, self.output, self.error, self.held, self.size = pipe, output, None, False, 0
        # times: the check's end, as over() is told of it; since when a read waits; when all the check wrote was kept
        self.ended = self.waits = self.whole = self.silent = None
        self.start()

    def run(self) -> None:
        try:
            self._keep()
        except BaseException as e:      # no memory, say: told as any other, not only by a thread that is gone
            self.error = self.error or e

    def _keep(self) -> None:
        kept = None
        with open(self.pipe, "rb", 0) as source:
            try:
                kept = open(self.output, "wb", 0)
            except OSError as e:
                self.error = e
            while True:
                last = self.ended is not None   # then this read gets all that is still in the pipe (1 MiB at most)
                self.waits = time.monotonic()
                try:
                    data = memoryview(source.read(1 << 20))
                except OSError as e:
                    self.error = self.error or e
                    break
                self.waits = None
                if not data:
                    break
                if self.whole and time.monotonic() - self.whole > 1:
                    self.held = True
                try:
                    while data and not self.error and not self.held:
                        taken = kept.write(data)        # a full disk takes a part first
                        self.size += taken
                        data = data[taken:]
                except OSError as e:
                    self.error = e
                if last and not self.whole:
                    self.whole = time.monotonic()
        try:
            if kept is not None:
                kept.close()
        except OSError as e:
            self.error = self.error or e

    def over(self) -> bool:
        """Whether all is kept that the check wrote, asked once it has ended. Then only a process _end() did not find
        can still hold the pipe (`held`): it writes a second after all of the check's own was kept, or is silent for
        one."""
        if not self.is_alive() or self.held:
            return True
        now, waits = time.monotonic(), self.waits
        self.ended = self.ended or now
        if waits is not None and now - max(waits, self.ended) > 1:
            try:        # not where the pipe has its end or more to read, and only the thread has had no turn yet
                silent = sys.platform == "win32" or not select.select([self.pipe], [], [], 0)[0]
            except ValueError:
                silent = True       # select() takes no descriptor from 1024 on
            except OSError:
                silent = False      # closed: the thread is about to end
            # seen so twice: at the first look a read can just have emptied the pipe, its thread not yet on again
            if silent and self.silent == waits:
                self.held = True
            self.silent = waits if silent else None
        return self.held

    def lost(self) -> str | None:
        """Why not all is there that was to be kept, or None."""
        if self.error:
            return str(self.error) or type(self.error).__name__
        try:
            there = self.output.stat().st_size
        except OSError as e:
            return str(e)
        return f"{there} of {self.size} bytes are left" if there < self.size else None


class _Whole(io.RawIOBase):
    """Writes all it is given to `raw`, or raises. A raw stream may take a part: when a signal, or a stop and a continue,
    interrupts it, or where another program has set O_NONBLOCK on the pipe or terminal; there it takes nothing while that
    is full, and Python's buffer raises. The rest was lost, and the gate passed (break test of 2f7753b6)."""

    def __init__(self, raw):
        self.raw = raw

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:     # so that a text stream writes a byte order mark where sys.stdout would
        return self.raw.seekable()

    def tell(self) -> int:
        return self.raw.tell()

    def seek(self, *to) -> int:
        return self.raw.seek(*to)

    def write(self, data) -> int:
        left, pause = memoryview(data).cast("B"), 0.001
        size = len(left)
        while left:
            taken = self.raw.write(left)
            if taken:
                left, pause = left[taken:], 0.001
            elif taken == 0:    # not full, but it will not have this: a Windows console and a part of a character
                raise OSError(f"stdout takes no more of {bytes(left[:9])!r}")
            else:       # full: asked again a little later, which every kind of descriptor allows
                time.sleep(pause)
                pause = min(2 * pause, 0.05)
        return size


CONSOLE = getattr(io, "_WindowsConsoleIO", ())      # it takes whole UTF-8 characters only


def _stdout():
    """sys.stdout as the gate writes to it, each write whole (_Whole); itself where it has no bytes below it, None where
    the caller closed it (`>&-`)."""
    stream = sys.stdout
    buffer = getattr(stream, "buffer", None)
    if buffer is None or not getattr(stream, "encoding", None):
        return stream
    stream.flush()
    return io.TextIOWrapper(_Whole(getattr(buffer, "raw", buffer)), encoding=stream.encoding, errors=stream.errors,
                            write_through=True)


def _show(stream, copy: _Copy) -> str | None:
    """Write the output a check wrote to `stream`, byte for byte, ending in a newline. A Windows console, and a stream
    without bytes, gets the characters those bytes are in UTF-8. Returns why not all of it was there, or None."""
    if stream is None:
        return copy.lost()
    raw = getattr(stream, "buffer", None)
    text = raw is None or isinstance(getattr(raw, "raw", None), CONSOLE)
    # in pieces: a process that writes on until it is seen to hold the pipe can leave a great deal
    piece = end = "\n" if text else b"\n"
    size = copy.size
    try:
        kept = open(copy.output, encoding="utf-8", errors="replace", newline="") if text else open(copy.output, "rb")
    except OSError as e:
        return str(e)
    with kept:
        while more := kept.read(1 << 16):
            piece = more
            if raw is None:
                stream.write(piece)
            else:
                raw.write(piece.encode() if text else piece)
        there = (kept.buffer if text else kept).tell()
    if piece[-1:] != end:
        (stream.write if raw is None else raw.write)("\n" if raw is None else b"\n")
    return f"{there} of {size} bytes are left" if there < size else None


def _tell(stream, name: str, copy: _Copy | None, ended: dict, n: int) -> None:
    """Print what check `n` wrote and how it ended (`ended[n]`). Its output waited for its turn in a file, which another
    check can have deleted or cut since it was kept: looked at as it is printed, and the check then fails."""
    status, seconds, notes = ended[n]
    if copy is not None:
        _line(stream, f"== {_shown(name)} ==")
        lost = _show(stream, copy)
        if lost and not any("could not be kept" in note for note in notes):
            notes = [*notes, f"the output of {name} could not be kept: {lost}"]
            status = status or 1
            ended[n] = (status, seconds, notes)
    for note in notes:
        _line(stream, _shown(f"   {note}"))
    _line(stream, f"   {'PASS' if status == 0 else 'FAIL'} (exit {status}, {seconds:.1f} s)")


class _Writer:
    """Makes the gate's writes in their order, on a thread of its own: where the reader stops reading (`| less`) a
    write blocks, and Python goes back to it after a signal, so the gate ended for no signal and no time limit until
    the reader read on (break test of 37c24730, B2)."""

    def __init__(self, stream):
        self.stream = stream
        self.todo, self.now, self.error = [], None, None
        self.change = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            with self.change:
                self.change.wait_for(lambda: self.todo)
                self.now = self.todo.pop(0)
            try:
                if self.now is None:    # close()
                    return
                write, args = self.now
                write(self.stream, *args)
            except BaseException as e:      # raised where the gate waits
                self.error = e
            with self.change:
                self.now = None
                self.change.notify_all()

    def __call__(self, write, *args) -> None:
        with self.change:
            self.todo.append((write, args))
            self.change.notify_all()

    def wait(self, seconds: float) -> bool:
        """Whether all is written, waiting `seconds` for it at most. Raises what a write raised."""
        with self.change:
            done = self.change.wait_for(lambda: self.error or not (self.todo or self.now), seconds)
        if self.error:
            raise self.error
        return bool(done)

    def last(self, write, *args) -> bool:
        """Whether this write, in place of those not begun, was made within LAST_WORD seconds."""
        with self.change:
            self.todo[:] = [(write, args)]
            self.change.notify_all()
        try:
            return self.wait(LAST_WORD)
        except Exception:
            return False

    def close(self) -> None:
        with self.change:
            self.todo[:] = [None]
            self.change.notify_all()


def _line(stream, text: str) -> None:
    _say(text, file=stream, flush=True)


class Stopped(Exception):
    """A signal asked the gate to stop."""


def _pass_on(stop: list, checks: list) -> None:
    """Give the checks the signal the gate got, as a terminal gives it to all it runs, and wait for them to clean up
    and end: STOP_GRACE seconds at most, and not after a second signal."""
    for proc in checks:
        try:
            if sys.platform != "win32":     # there the console has given them its Ctrl-C
                os.killpg(proc.pid, stop[0])
        except OSError:
            pass
    end = time.monotonic() + STOP_GRACE
    while len(stop) == 1 and time.monotonic() < end and not all(map(_has_ended, checks)):
        time.sleep(0.02)


def run_checks(todo: list, jobs: int, env: dict, stop: list, out: _Writer) -> tuple | None:
    """Run (name, command) pairs, at most `jobs` at a time, and print each in the order given.
    Returns (name, status) of the first in that order that failed, or None. A signal number in
    `stop` ends it with Stopped, once the checks have had it too (_pass_on()). No check is left
    running, however it ends (see _end()): nor what a check that ended by itself had left
    running, which is told."""
    alone = {n for n, (name, _) in enumerate(todo) if jobs > 1 and name in ALONE}
    longest = [n for name in LONGEST for n in range(len(todo)) if jobs > 1 and todo[n][0] == name]
    waiting = [n for n in range(len(todo)) if n not in alone] + sorted(alone)
    running: dict = {}      # number of the check: (process, when it started)
    copies: dict = {}       # number of the check: what keeps its output
    closing: dict = {}      # as `ended`, of those whose output is not all kept yet
    ended: dict = {}        # number of the check: (status, seconds, lines on how it ended)
    bad = None              # the first in order that failed, of those ended
    scratch = Path(tempfile.mkdtemp(prefix="holdshort-gate-")) if jobs > 1 else None
    if scratch is not None:
        scratch.chmod(0o711)
    turn = 0                # the next check to print
    named = None            # the last check a serial run has named
    try:
        while waiting or running or closing or not out.wait(0.05):
            if stop:
                names = ", ".join(_shown(todo[n][0]) for n in sorted(running))
                raise Stopped(f"stopped by {signal.Signals(stop[0]).name} while running: {names or 'nothing'}")
            out.wait(0)     # raises what a write raised
            for n, (proc, since) in list(running.items()):
                over, seconds = _has_ended(proc), time.monotonic() - since
                if not over and seconds <= CHECK_TIMEOUT:
                    continue
                left = _end(proc)
                del running[n]
                notes = []
                if not over:
                    notes = [f"still running after {CHECK_TIMEOUT} s: killed"]
                elif left:
                    notes = [f"left running when it ended, now ended: {len(left)} process(es) ({', '.join(left)})"]
                closing[n] = (proc.returncode if over else TIMED_OUT, seconds, notes)
            for n, (status, seconds, notes) in list(closing.items()):
                copy = copies.get(n)
                if copy is not None:
                    if not copy.over():
                        continue
                    if lost := copy.lost():
                        notes.append(f"the output of {todo[n][0]} could not be kept: {lost}")
                        status = status or 1
                    elif copy.held:
                        notes.append("its output may be incomplete: a process it left, which was not found, holds it open")
                ended[n] = (status, seconds, notes)
                del closing[n]
            bad = min((n for n in ended if ended[n][0] != 0), default=None)
            if bad is not None:     # what comes after a failure cannot change the verdict
                waiting = [n for n in waiting if n < bad]
                for n in [n for n in running if n > bad]:
                    _end(running.pop(n)[0])
                closing = {n: how for n, how in closing.items() if n < bad}
            while waiting and len(running) < jobs and not alone & set(running):
                n = waiting[0]
                if len([k for k in running if k in longest]) < jobs - 1:
                    n = next((k for k in longest if k in waiting), n)
                if n in alone and running or scratch is None and turn in ended:     # serial: first how that one ended
                    break
                own, streams = env, {}
                if scratch is None:
                    if named != n:
                        named = n
                        out(_line, f"== {_shown(todo[n][0])} ==")
                    if not out.wait(0.05):      # the check writes to the same place: its name comes first
                        break
                else:
                    tmp = scratch / str(n)
                    tmp.mkdir()
                    tmp.chmod(0o1777)       # as /tmp: a test may write there as another user
                    if sys.platform != "win32":
                        own = {**env, "TMPDIR": str(tmp)}
                    pipe, end = os.pipe()
                    copies[n] = _Copy(pipe, scratch / f"{n}.out")
                    streams = {"stdout": end, "stderr": subprocess.STDOUT}
                waiting.remove(n)
                try:
                    running[n] = _start(todo[n][1], cwd=REPO_ROOT, env=own, **streams), time.monotonic()
                except OSError as e:
                    ended[n] = (NOT_STARTED, 0.0, [f"cannot be started: {e}"])
                    bad = n if bad is None else min(bad, n)
                    break
                finally:
                    if streams:
                        os.close(end)
            while turn in ended and (bad is None or turn <= bad):
                out(_tell, todo[turn][0], copies.get(turn), ended, turn)
                turn += 1
            if running or closing:
                time.sleep(0.05)
    finally:
        checks = [proc for proc, _ in running.values()]
        if stop and checks:
            _pass_on(stop, checks)
        for proc in checks:
            _end(proc)
        end = time.monotonic() + 1
        for copy in copies.values():        # Windows removes no open file
            copy.join(max(0, end - time.monotonic()))
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
    bad = min((n for n in ended if ended[n][0] != 0), default=None)     # _tell() may have failed one since
    return None if bad is None else (todo[bad][0], ended[bad][0])


def main(argv=()) -> int:
    parser = argparse.ArgumentParser(description="Run every repository check in order.")
    parser.add_argument(LOCAL_STATE_OPTION, dest="local_state_root", metavar="CHECKOUT",
                        help="also audit the local state git does not track in this checkout "
                             "(passed by .githooks/pre-commit)")
    parser.add_argument("--jobs", type=_jobs, default=default_jobs(), metavar="N",
                        help=f"checks to run at a time; 1 runs them one by one (default: {JOBS_VARIABLE}, "
                             f"or one per CPU, at most {MAX_JOBS})")
    args = parser.parse_args(list(argv))
    env = check_env()
    root = None
    if args.local_state_root is not None:
        try:
            root = local_state_root(args.local_state_root)
        except ValueError as e:
            _line(_stdout(), _shown(f"REGRESSION GATE: {e} — no check run"))
            return 1
    todo = commands(root)
    stop: list = []
    before = {}
    if threading.current_thread() is threading.main_thread():
        # where the caller ignores SIGCHLD the kernel keeps no status of a check, and a failure would read as exit 0
        child = getattr(signal, "SIGCHLD", None)
        if child is not None and signal.getsignal(child) is signal.SIG_IGN:
            before[child] = signal.signal(child, signal.SIG_DFL)
        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
                before[number] = signal.signal(number, lambda signum, _frame: stop.append(signum))
    out = _Writer(_stdout())
    try:
        if root is not None:
            out(_line, _shown(f"(local state also audited in {root})"))
        if args.jobs > 1:
            out(_line, f"({len(todo)} checks, up to {args.jobs} at a time; each one's output is printed in the list's "
                       f"order, once those before it have ended)")
        failure = run_checks(todo, args.jobs, env, stop, out)
        if failure is None:
            out(_line, "\nREGRESSION GATE: all checks PASS")
        else:
            name, code = failure
            out(_line, f"\nREGRESSION GATE: 1 failure(s): [({_named(name)}, {code})]")     # as the list's repr()
        while not out.wait(0.05) and not stop:
            pass
        if stop:
            raise Stopped(f"stopped by {signal.Signals(stop[0]).name}")
        return 0 if failure is None else 1
    except (Stopped, OSError) as e:
        if not stop:
            raise
        why = e if isinstance(e, Stopped) else f"stopped by {signal.Signals(stop[0]).name}"
        if not out.last(_line, f"\nREGRESSION GATE: {why}"):
            os._exit(128 + stop[0])     # nobody reads: Python's own end would wait for the write too
        return 128 + stop[0]
    finally:
        out.close()
        for number, handler in before.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
