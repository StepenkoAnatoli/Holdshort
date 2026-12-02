#!/usr/bin/env bash
# The owner's break test before a merge (docs/HANDOFF.md, "Rules learned"): run on the exact head of a pull request,
# after GPT's fixes, before it merges. See tools/break_test/README.md for what each step shows and what it cannot.
#
# usage: setsid tools/break_test/run.sh PR_NUMBER [WORK_DIR]
#        (setsid: the run and everything it starts form one process group; stop it with kill -- -<pgid>, then check
#        that no process of that group is left before the next run starts)
# env:   PY_MAIN   the Python CI's main gate job uses (default: python3.12)
#        PY_OLDEST the oldest Python a CI job runs the gate on (default: `uv python find 3.10`; skipped if none;
#                  install one under the work directory with UV_PYTHON_INSTALL_DIR=<dir> uv python install 3.10)
#        NODE      the Node for the route suite (default: node on PATH)
#        REPO      owner/name (default: StepenkoAnatoli/Holdshort)
# Needs gh (authenticated) and network access to GitHub. Writes only under WORK_DIR.
set -u
PR=${1:?usage: run.sh PR_NUMBER [WORK_DIR]}
WORK=${2:-${TMPDIR:-/tmp}/holdshort-break-test}
REPO=${REPO:-StepenkoAnatoli/Holdshort}
PY_MAIN=${PY_MAIN:-python3.12}
PY_OLDEST=${PY_OLDEST:-$(uv python find 3.10 2>/dev/null || true)}
NODE=${NODE:-node}
EXPECTED="00-hook_wiring"  # fails on every unwired clone by design (CONTRIBUTING.md); anything else is a finding
HERE=$(cd "$(dirname "$0")" && pwd)

pr_head() { gh api "repos/$REPO/pulls/$PR" --jq .head.sha; }
pr_base() { gh api "repos/$REPO/pulls/$PR" --jq .base.sha; }
# a result belongs to one commit: the head is read from the pull request, never typed, and read again at the end
HEAD_SHA=$(pr_head) && [ -n "$HEAD_SHA" ] || { echo "cannot read pull request #$PR"; exit 2; }
BASE_SHA=$(pr_base) || BASE_SHA="unknown"
D="$WORK/pr$PR-${HEAD_SHA:0:12}"
rm -rf "$D" && mkdir -p "$D" || exit 2
LOG="$D/results.txt"
say() { echo "[pr$PR ${HEAD_SHA:0:7}] $*" | tee -a "$LOG"; }
verdict() {  # name, failing set as printed by allchecks.py
  local got=${2#FAILING: }
  if [ "$got" = "$EXPECTED" ]; then say "$1: OK (only the expected $EXPECTED)"; else say "$1: FINDING, failing: $got"; fi
}

git clone -q "https://github.com/$REPO" "$D/clone" && cd "$D/clone" \
  && git fetch -q origin "pull/$PR/head" && git checkout -q --detach "$HEAD_SHA" || { say "clone or checkout failed"; exit 2; }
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
# the shim first on PYTHONPATH and the existing path kept. The step counts only if the shim is seen loaded, in this
# Python and in a child; a suite that fails with it is run again with the neutral shim (neutral/), and is a finding only
# if it passes there (otherwise the failure is the startup change's, not the fallback path's).
SHIM_PATH="$HERE/no_waitid${PYTHONPATH:+:$PYTHONPATH}"
NEUTRAL_PATH="$HERE/neutral${PYTHONPATH:+:$PYTHONPATH}"
loaded=$(PYTHONPATH="$SHIM_PATH" "$PY_MAIN" -c 'import os, subprocess, sys; child = subprocess.run([sys.executable, "-c", "import os; print(hasattr(os, \"waitid\"))"], capture_output=True, text=True).stdout.strip(); print("yes" if not hasattr(os, "waitid") and child == "False" else "no")' 2>&1)
if [ "$loaded" != "yes" ]; then
  say "macOS-like step: NOT RUN (the shim did not load in this Python or its child: $loaded)"
else
  for t in test_watchdog_crash test_host_execution_failures test_watchdog_containment; do
    out=$(PYTHONPATH="$SHIM_PATH" "$PY_MAIN" "tools/$t.py" 2>&1 | tail -1)
    if [ "${out#OK}" != "$out" ]; then
      say "macOS-like $t: $out"
    else
      control=$(PYTHONPATH="$NEUTRAL_PATH" "$PY_MAIN" "tools/$t.py" 2>&1 | tail -1)
      say "macOS-like $t: $out; with the neutral shim: $control$([ "${control#OK}" != "$control" ] && echo ' => FINDING (fallback path)' || echo ' => probe defect or a failure without the shim too')"
    fi
  done
fi

# 3. a core.autocrlf=true clone (a Windows checkout's line endings): the suites that hash or compare committed bytes
cd "$D" && git clone -q -c core.autocrlf=true --no-checkout "file://$D/clone" crlf && cd crlf \
  && git -c core.autocrlf=true checkout -q --detach "$HEAD_SHA" || { say "autocrlf clone failed"; exit 2; }
say "autocrlf route suite: $($NODE --test hosts/claude-code/route.test.mjs 2>&1 | grep -E '^ℹ (pass|fail)' | tr '\n' ' ')"
say "autocrlf kit packet and caller-input classes: $($PY_MAIN tools/test_calibration_kit.py ReviewRunsLaunchPacket CallerInput 2>&1 | tail -1)"

# the result is void if the pull request moved while it ran; a failed read is not taken for "unchanged"
if ! END_SHA=$(pr_head) || [ -z "$END_SHA" ]; then say "UNVERIFIED: the pull request's head could not be read again at the end"; exit 3; fi
END_BASE=$(pr_base) || END_BASE="unknown"
if [ "$END_SHA" != "$HEAD_SHA" ]; then say "VOID: the pull request's head moved to $END_SHA during the run"; exit 1; fi
[ "$END_BASE" = "$BASE_SHA" ] || say "NOTE: the base moved to $END_BASE during the run; the result is for head $HEAD_SHA, not for its merge with the new base"
say "DONE: the pull request's head is still $HEAD_SHA"
