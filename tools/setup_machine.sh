#!/usr/bin/env bash
# setup_machine.sh — one command to get a new machine enforcing the gate AND
# ending with a verified go-live preflight (runbook §0–§2), not just a gate
# proof.
#
# POSIX bash; works on Linux, macOS, and Git-for-Windows bash. Either run it
# inside an existing checkout, or give it a repo URL to clone first:
#
#   bash tools/setup_machine.sh                                  # current checkout
#   bash tools/setup_machine.sh https://github.com/StepenkoAnatoli/Holdshort.git
#
# Sequence:
#   1. (optional) clone -> wire core.hooksPath
#   2. gate baseline on the fresh checkout (full regression gate, exit 0)
#   2b. BOOT redaction re-verify: the filter fires on a synthetic probe
#       (placeholder out, value nowhere) and the message-schema guard is green
#   3. PROOF 1: scratch commit allowed, and the output shows the gate ran and
#      passed (a hook that allows it without the gate fails the proof; rolled back)
#   4. PROOF 2: staged fake key REFUSED, and the output shows the gate's secret
#      scan refused it (a refusal for any other reason fails the proof; rolled back)
#   Both proof commits are unsigned (-c commit.gpgsign=false): they are never kept.
#   5. PREFLIGHT (runbook §0–§2, automated):
#      - §0 secrets scan clean; live refusal exit 2 with NO .env (no HTTP call)
#      - §2 dry-run cloud-C dispatch -> simulated, ledger line written, exit 0
#      - §2 dry-run cloud-XYZ -> unknown-profile (Gate-4 fail-closed), exit 1
#   6. SESSION-CLOSE proof (runbook §5, the --with-sheet single command):
#      pilot_close --with-sheet on a mocked-send ledger -> closures + totals +
#      mechanically-filled live-fill sheet in one artifact; accounting intact,
#      sheet tally clean, idempotent re-run, ALL artifacts temp.
#   All artifacts are temp; nothing is committed or pushed.
#
# SETUP_SKIP_BASELINE_GATE=1 skips step 2 only, for a caller that has just run the
# same regression gate on the same commit (CI's gate-checks job does, beside it). It
# cannot let a red gate through: PROOF 1 runs the full gate again through the hook
# and fails, printing the hook's output.
set -u

# The interpreter: python3 exists on every supported platform, while a bare `python`
# is absent on many distributions; a missing interpreter fails here, before any proof
# stage runs half-way.
PY="$(command -v python3 || command -v python || true)"
[ -n "$PY" ] || { echo "setup_machine: FAIL — no python3 (or python) on PATH" >&2; exit 1; }

fail() { echo "setup_machine: FAIL — $*"; shift || true; exit 1; }
die() { echo "setup_machine: FAIL — $*" >&2; exit 1; }

REPO_URL="${1:-}"
if [ -n "$REPO_URL" ]; then
  DEST="${2:-$(basename "$REPO_URL" .git)}"
  echo "==> cloning into $DEST"
  git clone "$REPO_URL" "$DEST" || die "clone of $REPO_URL"
  cd "$DEST" || die "cd $DEST"
else
  git rev-parse --show-toplevel >/dev/null 2>&1 || { echo "setup_machine: FAIL — not inside a git repo (pass a repo URL to clone)" >&2; exit 1; }
  cd "$(git rev-parse --show-toplevel)"
fi

if ! git diff --quiet || ! git diff --cached --quiet; then
  fail "worktree has uncommitted changes to tracked files — commit or stash them first; PROOF 1 rolls HEAD and must run on a clean tree (this guard exists because the proof once destroyed uncommitted work)"
fi

echo "==> wiring core.hooksPath"
"$PY" tools/install_hooks.py || die "install_hooks"

if [ "${SETUP_SKIP_BASELINE_GATE:-}" = "1" ]; then
  echo "==> gate baseline SKIPPED (SETUP_SKIP_BASELINE_GATE=1: the caller ran the gate on this commit; PROOF 1 runs it again through the hook)"
else
  echo "==> gate baseline (must be green on a fresh clone)"
  GATE_OUT="$(mktemp)" || die "mktemp"
  "$PY" tools/run_regression.py > "$GATE_OUT" 2>&1 || {
    cat "$GATE_OUT"; rm -f "$GATE_OUT"; die "regression gate is red on a fresh clone — do not commit to this clone";
  }
  tail -1 "$GATE_OUT"
  rm -f "$GATE_OUT"
fi

echo "==> BOOT: redaction layer re-verify (every restart self-checks the triggers)"
R1='github_pa'; R2='t_'; R3='A1b2C3d4E5A1b2C3d4E5A1b2C3d4E5'
BOOT_FAKE="${R1}${R2}${R3}"
if printf '%s' "$BOOT_FAKE" | python3 tools/redact_text.py --check >/dev/null 2>&1; then
  unset BOOT_FAKE; die "redaction filter did not fire on a token-shaped probe"
fi
BOOT_OUT="$(printf '%s' "$BOOT_FAKE" | python3 tools/redact_text.py)" || { unset BOOT_FAKE; die "redact_text filter failed"; }
case "$BOOT_OUT" in
  *"[REDACTED-github-pat-fine-grained]"*) echo "    PASS — probe redacted to class placeholder" ;;
  *) unset BOOT_FAKE BOOT_OUT; die "redaction placeholder missing from filter output" ;;
esac
BOOT_LEAK="$(printf '%s' "$BOOT_OUT" | grep -c -F -- "$BOOT_FAKE" || true)"
[ "$BOOT_LEAK" = "0" ] || { unset BOOT_FAKE BOOT_OUT; die "redacted output still carries the probe value"; }
unset BOOT_FAKE BOOT_OUT BOOT_LEAK R1 R2 R3
echo "    PASS — value nowhere in output (count-only check, never printed)"
python3 tools/check_message_schema.py >/dev/null 2>&1 || die "message schema guard red — a messages table was recreated without its redaction triggers"
echo "    PASS — schema guard green (absent store skips clean)"

echo "==> PROOF 1: pre-commit hook fires on a clean scratch commit"
# Supply identity only to each proof commit, preserving the user's config.
# A bare runner/VM otherwise fails before its hook runs. The proof commits are
# never kept or pushed, so they are not signed: a personal commit.gpgsign=true
# with no working signer would otherwise fail them after the hook has passed.
PROOF_GIT=(git -c user.name=setup-gate-proof -c user.email=setup-gate-proof@example.invalid -c commit.gpgsign=false)
# What the hook and the gate print. A proof counts only when this output shows
# the gate itself caused the result, not merely that the commit went through or
# was refused (a hook that skips the gate, or another refusal, would do that).
GATE_PASS_LINE='REGRESSION GATE: all checks PASS'
HOOK_PASS_LINE='pre-commit: regression gate PASS'
HOOK_FAIL_LINE='pre-commit: regression gate FAILED'
# The gate checks that run the secret scan (tools/check_secrets.py scan()); the
# first of them in the gate's order refuses a staged key.
SECRET_REFUSAL_RE="REGRESSION GATE: 1 failure\\(s\\): \\[\\('(test_secrets_env_guard|check_secrets)',"
SCRATCH="setup_gate_proof_$$"
echo "# gate proof (rolled back)" > "$SCRATCH.txt"
git add "$SCRATCH.txt"
PROOF_OUT="$(mktemp)" || die "mktemp"
if "${PROOF_GIT[@]}" commit -m "setup: gate proof (rolled back, not pushed)" >"$PROOF_OUT" 2>&1; then
  # keep the tree clean: the proof commit is dropped immediately, never pushed
  git reset -q --hard HEAD~1
  rm -f "$SCRATCH.txt"
  if ! grep -qF "$GATE_PASS_LINE" "$PROOF_OUT" || ! grep -qF "$HOOK_PASS_LINE" "$PROOF_OUT"; then
    echo "    --- the allowed commit's output (expected the gate's '$GATE_PASS_LINE') ---" >&2
    tail -60 "$PROOF_OUT" >&2 || true
    rm -f "$PROOF_OUT"
    die "the hook allowed a clean commit but the gate did not report a full pass — the hook is not running the regression gate (proof commit rolled back)"
  fi
  rm -f "$PROOF_OUT"
  echo "    PASS — hook ran the gate and allowed a clean commit"
else
  # The commit was refused: nothing was created, so HEAD must not move.
  git reset -q -- "$SCRATCH.txt" >/dev/null 2>&1 || true
  rm -f "$SCRATCH.txt"
  # The hook's own output says which gate check refused it, or why the hook did not run.
  echo "    --- last 60 lines of the refused commit's output (the hook and its gate) ---" >&2
  tail -60 "$PROOF_OUT" >&2 || true
  rm -f "$PROOF_OUT"
  die "hook did not allow a clean commit — a gate check failed or the gate wiring is broken; see the output above (HEAD untouched)"
fi

echo "==> PROOF 2: a staged fake key is REFUSED (fail-closed)"
K1='ANTHROP'; K2='IC_API_KEY'
ba_varname="${K1}${K2}"
FAKE_VAL='sk-ant-fake-setup-proof-'; FAKE_VAL2='000000'
FAKE_VAL="${FAKE_VAL}${FAKE_VAL2}"
FILE_SLUG=$(mktemp -u)
cat > "$FILE_SLUG" <<PROOF
${ba_varname}=${FAKE_VAL}
PROOF
cat "$FILE_SLUG" >> README.md
rm -f "$FILE_SLUG"
git add README.md
LEAK_OUT="$(mktemp)" || die "mktemp"
if "${PROOF_GIT[@]}" commit -m "setup: leak proof (must be refused)" >"$LEAK_OUT" 2>&1; then
  git reset -q --hard HEAD~1
  rm -f "$LEAK_OUT"
  die "hook ACCEPTED a fake key — enforcement is not working"
fi
git reset -q -- README.md >/dev/null 2>&1 || true
git checkout -q -- README.md >/dev/null 2>&1 || true
if ! grep -qF "$HOOK_FAIL_LINE" "$LEAK_OUT" || ! grep -qE "$SECRET_REFUSAL_RE" "$LEAK_OUT"; then
  echo "    --- the refused commit's output (expected the gate's secret scan to refuse it) ---" >&2
  tail -60 "$LEAK_OUT" >&2 || true
  rm -f "$LEAK_OUT"
  die "the fake-key commit was refused, but not by the gate's secret scan — the leak refusal is unproven"
fi
rm -f "$LEAK_OUT"
echo "    PASS — refusal confirmed (the gate's secret scan blocked it; worktree otherwise untouched)"

# ---------------------------------------------------------------------
# PREFLIGHT (runbook §0–§2) — a fresh machine ends ready, not just gated.
# ---------------------------------------------------------------------
echo "==> PREFLIGHT §0: secrets scan (must be clean)"
"$PY" tools/check_secrets.py >/dev/null 2>&1 || die "check_secrets not clean on fresh clone — aborting before preflight"
echo "    PASS — clean (0 hits)"

echo "==> PREFLIGHT §0: fail-closed live refusal (NO .env expected)"
DR_TMP=""  # not made where a .env exists; the cleanup at the end names it, and set -u ended the run there
if [ -f .env ]; then
  echo "    NOTE — .env exists on this machine; skipping the no-key refusal proof (it requires a keyless clone)"
else
  DR_TMP="$(mktemp -d)" || die "mktemp -d"
  "$PY" tools/live_dispatcher.py --live \
    --profile cloud-C --task-id setup-preflight --request x \
    --work-bound 0.01 --review-bound 0.01 \
    --ledger "$DR_TMP/preflight.jsonl" > "$DR_TMP/live.json" 2>&1
  RC=$?
  if [ "$RC" -ne 2 ]; then
    cat "$DR_TMP/live.json" >&2
    die "live dispatch without .env must refuse with exit 2 (got $RC) — fail-closed path broken"
  fi
  grep -q "dispatch-refused" "$DR_TMP/live.json" || { cat "$DR_TMP/live.json" >&2; die "refusal JSON missing dispatch-refused"; }
  echo "    PASS — no key ⇒ no HTTP call (exit 2, dispatch-refused)"
fi

echo "==> PREFLIGHT §2: dry-run warm-up (no network)"
DRY_TMP="$(mktemp -d)" || die "mktemp -d"
"$PY" tools/live_dispatcher.py \
  --profile cloud-C --task-id dryrun-1 --request "probe" \
  --work-bound 0.01 --review-bound 0.01 \
  --expected-in-tokens 10000 --expected-out-tokens 1000 \
  --ledger "$DRY_TMP/dryrun_ledger.jsonl" > "$DRY_TMP/dry.json" 2>&1
RC=$?
if [ "$RC" -ne 0 ]; then cat "$DRY_TMP/dry.json" >&2; die "cloud-C dry-run must exit 0 (got $RC)"; fi
grep -q '"decision": "simulated"' "$DRY_TMP/dry.json" || { cat "$DRY_TMP/dry.json" >&2; die "dry-run JSON missing 'simulated'"; }
grep -q '"decision": "simulated"' "$DRY_TMP/dryrun_ledger.jsonl.dry-run.jsonl" || { cat "$DRY_TMP/dryrun_ledger.jsonl.dry-run.jsonl" >&2; die "ledger line not written"; }
echo "    PASS — cloud-C simulated, nothing sent, and ledger line written (exit 0)"

"$PY" tools/live_dispatcher.py \
  --profile cloud-XYZ --task-id dryrun-2 --request "x" \
  --work-bound 0.01 --review-bound 0.01 \
  --ledger "$DRY_TMP/dryrun_ledger.jsonl" > "$DRY_TMP/gate4.json" 2>&1
RC=$?
if [ "$RC" -ne 1 ]; then cat "$DRY_TMP/gate4.json" >&2; die "cloud-XYZ must be Gate-4 refused with exit 1 (got $RC)"; fi
grep -q '"decision": "unknown-profile"' "$DRY_TMP/gate4.json" || { cat "$DRY_TMP/gate4.json" >&2; die "Gate-4 JSON missing 'unknown-profile'"; }
grep -q '"decision": "unknown-profile"' "$DRY_TMP/dryrun_ledger.jsonl.dry-run.jsonl" || { cat "$DRY_TMP/dryrun_ledger.jsonl.dry-run.jsonl" >&2; die "refusal not recorded in ledger"; }
echo "    PASS — unknown-profile Gate-4 fail-closed (exit 1, ledger records it)"

# ---------------------------------------------------------------------
# SESSION-CLOSE proof (runbook §5) — the --with-sheet single close command
# is continuously proven on a ledger of one MOCKED send (offline, no key) and
# one refusal: closures + totals + the mechanically-filled live-fill sheet in
# one artifact. The §2 dry-run ledger cannot serve: a dry run sent nothing, so
# the sheet refuses its rows as observations. Assignments map the task ids
# into the sheet's arm/task grid; artifacts are temp.
# ---------------------------------------------------------------------
echo "==> SESSION-CLOSE proof: pilot_close --with-sheet (runbook §5 single command)"
CLOSE_TMP="$(mktemp -d)" || die "mktemp -d"
CLOSE_LEDGER="$CLOSE_TMP/mocked_ledger.jsonl"
"$PY" - "$CLOSE_LEDGER" <<'MOCK' || die "session-close proof: mocked send"
import sys
sys.path.insert(0, "tools")
import live_dispatcher as ld
def send(profile_id, request):  # stands in for the provider; no network
    return 10000, 1000
send.max_tokens, send.count_tokens = 1000, lambda profile_id, request: 10000
d = ld.LiveDispatcher(ld.load_prices(ld.PRICES_PATH), sys.argv[1], dispatch_fn=send, confirm_egress=True)
for task, profile, want in (("mocked-1", "cloud-C", "dispatched"), ("mocked-2", "cloud-XYZ", "unknown-profile")):
    entry = d.attempt(task, profile, "probe", work_bound=0.01, review_bound=0.01)
    assert entry.decision == want, entry
MOCK
# NOTE: a refusal line (unknown-profile, cost 0) stays in the ledger: the
# close path must disclose it honestly (blocked:gate closure), never skip it.
ASSIGN="$CLOSE_TMP/assign.json"
printf '%s' '{"mocked-1": {"arm": "B", "cell": "T-01"}, "mocked-2": {"arm": "B", "cell": "T-02"}}' > "$ASSIGN" \
  || die "write assignments"
"$PY" tools/pilot_close.py \
  --ledger "$CLOSE_LEDGER" --with-sheet \
  --sheet "$CLOSE_TMP/live_fill_sheet.json" \
  --assignments "$ASSIGN" > "$CLOSE_TMP/close.json" 2> "$CLOSE_TMP/close.err"
RC=$?
if [ "$RC" -ne 0 ]; then
  cat "$CLOSE_TMP/close.err" >&2; cat "$CLOSE_TMP/close.json" >&2
  die "session-close proof: pilot_close --with-sheet must exit 0 on the mocked ledger (got $RC)"
fi
# The embedded sheet section must prove every claim the runbook §5 checklist
# makes about THE single close command:
"$PY" - "$CLOSE_TMP/close.json" <<'PROOF' || die "session-close proof: report content mismatch"
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
s = d["live_fill_sheet"]
assert s["integrity_ok"], s["problems"]                          # tally clean
assert d["pilot_totals"]["accounting_status"] == "intact"        # accounting intact
assert d["pilot_totals"]["tasks_closed"] == 2, d["closures"]     # ALL tasks closed
assert s["ledger_lines_placed"] == 2, s["ledger_lines_placed"]   # both lines placed mechanically
assert s["ledger_lines_unplaced"] == [], s["ledger_lines_unplaced"]  # nothing silently skipped
assert d["pilot_totals"]["blocked"] >= 1                         # Gate-4 refusal DISCLOSED as a closure
print("    close report: intact / all closed / placed+disclosed / tally clean")
PROOF
# Idempotency: a second close over the SAME sheet must report loaded-existing
# and identical fill counts, proving the never-overwrite-recorded-slots rule.
"$PY" tools/pilot_close.py \
  --ledger "$CLOSE_LEDGER" --with-sheet \
  --sheet "$CLOSE_TMP/live_fill_sheet.json" \
  --assignments "$ASSIGN" > "$CLOSE_TMP/close2.json" 2>&1 \
  || die "session-close proof: idempotent re-run must also exit 0"
"$PY" - "$CLOSE_TMP/close.json" "$CLOSE_TMP/close2.json" <<'PROOF' || die "session-close proof: idempotency mismatch"
import json, sys
s1 = json.load(open(sys.argv[1], encoding="utf-8"))["live_fill_sheet"]
s2 = json.load(open(sys.argv[2], encoding="utf-8"))["live_fill_sheet"]
assert s1["ledger_lines_placed"] == 2
assert s2["sheet_action"] == "loaded-existing", s2["sheet_action"]
assert s2["ledger_lines_placed"] == 0, s2["ledger_lines_placed"]
assert s2["observations_recorded"] == s1["observations_recorded"]
assert s2["ledger_lines_unplaced"] == s1["ledger_lines_unplaced"] == []
print("    idempotent: 2nd run loads existing sheet, no re-placement")
PROOF
echo "    PASS — close report intact + tally clean + idempotent (runbook §5 command proven)"

echo "==> cleaning scratch files"
[ -z "$DR_TMP" ] || rm -rf "$DR_TMP" 2>/dev/null || true
rm -rf "$DRY_TMP" 2>/dev/null || true
rm -rf "$CLOSE_TMP" 2>/dev/null || true
git status --porcelain | grep -q . && {
  echo "WARNING: worktree not clean after rollback:"; git status --porcelain; }

echo "setup_machine: DONE — gate enforced, preflight (§0–§5) verified on this machine."
exit 0
