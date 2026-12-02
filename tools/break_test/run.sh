#!/usr/bin/env bash
# The owner's break test before a merge (docs/HANDOFF.md, "Rules learned"): run on the exact head of a pull request,
# after GPT's fixes, before it merges. See tools/break_test/README.md for what each step shows and what it cannot.
#
# usage: setsid -w tools/break_test/run.sh PR_NUMBER [WORK_DIR]
#        (Linux: the run and what it starts form one process group; stop it with kill -- -<pgid> and check that no
#        process of that group is left before the next run. A descendant that starts its own session leaves the group;
#        only a cgroup or container contains those.)
# env:   PY_MAIN   the Python CI's main gate job uses (default: python3.12)
#        PY_OLDEST the oldest Python a CI job runs the gate on (default: `uv python find 3.10`; skipped if none;
#                  install one with UV_PYTHON_INSTALL_DIR=<dir>/py UV_CACHE_DIR=<dir>/uv-cache uv python install 3.10)
#        NODE      the Node for the route suite (default: node on PATH)
#        REPO      owner/name (default: StepenkoAnatoli/Holdshort)
# Needs gh (authenticated) and network access to GitHub. Writes only under WORK_DIR.
set -u
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR
PR=${1:?usage: run.sh PR_NUMBER [WORK_DIR]}
WORK=${2:-${TMPDIR:-/tmp}/holdshort-break-test}
REPO=${REPO:-StepenkoAnatoli/Holdshort}
PY_MAIN=${PY_MAIN:-python3.12}
PY_OLDEST=${PY_OLDEST:-$(uv python find 3.10 2>/dev/null || true)}
NODE=${NODE:-node}
EXPECTED="00-hook_wiring"  # fails on every unwired clone by design (CONTRIBUTING.md); anything else is a finding
HERE=$(cd "$(dirname "$0")" && pwd)

# head and base from one response; a result belongs to one commit: read from the pull request, never typed, and read
# again at the end
pr_state() { gh api "repos/$REPO/pulls/$PR" --jq '"\(.head.sha) \(.base.sha)"'; }
read -r HEAD_SHA BASE_SHA < <(pr_state) && [ -n "${BASE_SHA:-}" ] || { echo "cannot read pull request #$PR"; exit 2; }
D="$WORK/pr$PR-${HEAD_SHA:0:12}"
rm -rf "$D" && mkdir -p "$D" || exit 2
LOG="$D/results.txt"
say() { echo "[pr$PR ${HEAD_SHA:0:7}] $*" | tee -a "$LOG"; }
verdict() {  # name, failing set as printed by allchecks.py
  local got=${2#FAILING: }
  if [ "$got" = "$EXPECTED" ]; then say "$1: OK (only the expected $EXPECTED)"; else say "$1: FINDING, failing: $got"; fi
}

git clone -q "https://github.com/$REPO" "$D/clone" || { say "clone failed"; exit 2; }
cd "$D/clone" || exit 2
[ "$(git rev-parse --show-toplevel)" = "$(pwd -P)" ] || { say "git does not work in the clone"; exit 2; }
git fetch -q origin "refs/pull/$PR/head" || { say "fetch failed"; exit 2; }
[ "$(git rev-parse FETCH_HEAD)" = "$HEAD_SHA" ] || { say "VOID: the head moved before the checkout"; exit 1; }
git checkout -q --detach "$HEAD_SHA" || { say "checkout failed"; exit 2; }
[ "$(git rev-parse HEAD)" = "$HEAD_SHA" ] || { say "checkout is not the pull request's head"; exit 2; }
say "full clone at head $HEAD_SHA (the pull request's base when the run started: $BASE_SHA), shallow=$(git rev-parse --is-shallow-repository)"

# 1. the whole gate, no fail-fast, on CI's main Python and on the oldest Python CI runs it on (probe 4)
verdict "gate on $($PY_MAIN -V 2>&1)" "$($PY_MAIN "$HERE/allchecks.py" . "$D/out-main" | tail -1)"
if [ -n "$PY_OLDEST" ]; then
  verdict "gate on $($PY_OLDEST -V 2>&1)" "$($PY_OLDEST "$HERE/allchecks.py" . "$D/out-oldest" | tail -1)"
else
  say "gate on the oldest Python: NOT RUN (no Python 3.10; set PY_OLDEST or install one with uv)"
fi
say "route suite ($($NODE --version)): $($NODE --test hosts/claude-code/route.test.mjs 2>&1 | grep -E '^ℹ (pass|fail)' | tr '\n' ' ')"
say "files left behind by the runs: $(git status --porcelain | wc -l)"

# 2. macOS-like: the watchdog suites with the process APIs Python lacks on macOS removed (no_waitid/sitecustomize.py),
# first on PYTHONPATH with the existing path kept. Each process that loads the shim logs it; a suite's result counts
# only if its own process (marked by SHIM_ROOT, which the shim then drops) loaded it. A suite that fails is run again
# with neutral/ (the same start-up change, nothing removed). A failure only without the APIs is not a finding by itself:
# a Linux-only test or branch that calls them fails too, and Linux always has them (2026-12-02: R1 on #175). Its log
# says which; only a failure in a branch macOS takes is a finding.
SHIM_PATH="$HERE/no_waitid${PYTHONPATH:+:$PYTHONPATH}"
NEUTRAL_PATH="$HERE/neutral${PYTHONPATH:+:$PYTHONPATH}"
for t in test_watchdog_crash test_host_execution_failures test_watchdog_containment; do
  : > "$D/shim-$t.jsonl"
  out=$(SHIM_LOG="$D/shim-$t.jsonl" SHIM_ROOT=1 PYTHONPATH="$SHIM_PATH" "$PY_MAIN" "tools/$t.py" > "$D/macos-like-$t.log" 2>&1; tail -1 "$D/macos-like-$t.log")
  if ! grep -q '"root": true, "still_present": \[\]' "$D/shim-$t.jsonl"; then
    say "macOS-like $t: NOT PERFORMED (the suite's own process did not load the shim, or kept an API; $D/shim-$t.jsonl)"
  elif [ "${out#OK}" != "$out" ]; then
    say "macOS-like $t: $out"
  else
    control=$(PYTHONPATH="$NEUTRAL_PATH" "$PY_MAIN" "tools/$t.py" 2>&1 | tail -1)
    if [ "${control#OK}" != "$control" ]; then
      say "macOS-like $t: $out; with the neutral shim: $control => fails only without the APIs: read $D/macos-like-$t.log (a Linux-only test or branch is a probe defect; a branch macOS takes is a finding)"
    else
      say "macOS-like $t: $out; with the neutral shim: $control => a failure without the removed APIs too"
    fi
  fi
done

# 3. a core.autocrlf=true clone (a Windows checkout's line endings): the suites that hash or compare committed bytes
cd "$D" && git clone -q -c core.autocrlf=true --no-checkout "file://$D/clone" crlf && cd crlf \
  && git -c core.autocrlf=true checkout -q --detach "$HEAD_SHA" || { say "autocrlf clone failed"; exit 2; }
say "autocrlf route suite: $($NODE --test hosts/claude-code/route.test.mjs 2>&1 | grep -E '^ℹ (pass|fail)' | tr '\n' ' ')"
say "autocrlf kit packet and caller-input classes: $($PY_MAIN tools/test_calibration_kit.py ReviewRunsLaunchPacket CallerInput 2>&1 | tail -1)"

# the result is void if the pull request moved while it ran; a failed read is not taken for "unchanged"
read -r END_SHA END_BASE < <(pr_state) && [ -n "${END_BASE:-}" ] || { say "UNVERIFIED: the pull request could not be read again at the end"; exit 3; }
if [ "$END_SHA" != "$HEAD_SHA" ]; then say "VOID: the pull request's head moved to $END_SHA during the run"; exit 1; fi
[ "$END_BASE" = "$BASE_SHA" ] || say "NOTE: the base moved to $END_BASE during the run; the result is for head $HEAD_SHA, not for its merge with the new base"
say "DONE: the pull request's head is still $HEAD_SHA"
