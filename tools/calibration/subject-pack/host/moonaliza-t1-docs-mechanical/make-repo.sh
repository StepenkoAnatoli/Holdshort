#!/usr/bin/env bash
# Lineage: the docs-mechanical counterpart of ../../shared/make-repo.sh and of the X2-1 host pack's make-repo.sh
# (calibration run 4 stage 4a). This pack ships no MoonAliza code: it builds its repository from a MoonAliza clone the
# host provides, copying the subject's tree as git objects under fixed commit metadata.
#
# usage: make-repo.sh MOONALIZA_CLONE TARGET
#
#   MOONALIZA_CLONE  a clone of MoonAliza holding 18a6d21 (U2-R7, branch build/github-sign-in), read only: nothing is
#                    written there (its objects are read with git cat-file, ls-tree, pack-objects and diff-tree)
#   TARGET           where the pack repository is built, a bare repository; must not exist (beside a copy of
#                    manifest.json, so the manifest's `repository`, "repo", resolves when TARGET is <pack dir>/repo)
#
# The repository holds two root commits, each on its own branch and tagged:
#   base0      MoonAliza 18a6d21's tree (the change applied) without its docs/orchestration/ directory, plus
#              calibration/u2-r7.diff        18a6d21^..18a6d21 as git writes a full-index patch (made here; its sha256
#                                            is pinned below, so a git that writes it otherwise stops the build)
#              calibration/u2-r7-tests.txt   this pack's test log of the change (red first, then green)
#              calibration/check-report.py   this pack's checker
#   accepted0  base0's tree plus this pack's accepted-report.md at reports/u2-r7-report.md
# docs/orchestration/ goes as in the X2-1 pack (D-IC3-1): it holds MoonAliza's orchestration records, which may carry
# the commit's own report. Neither commit has a parent and neither message is 18a6d21's, so a candidate's history is one
# root commit that does not hold the report it is asked to write. The ids depend on nothing on the host: every tree but
# the root and docs trees is MoonAliza's own tree object, those are written by git mktree, every other file is stored as
# its bytes (no filter, no line-ending conversion) with mode 100644, and each commit's metadata is fixed here.
#
# Prints "<tag> <commit id>" for each commit. Exit 0 when the ids equal manifest.json's (or there is no manifest beside
# this script); 1 when git fails, the diff's hash differs, the tree has no docs/orchestration/ or the ids differ from
# the manifest's, and TARGET is then removed, so a rerun is not refused; 2 on a bad argument, an existing TARGET or a
# clone without the commit.
set -euo pipefail

refuse() {
  echo "make-repo: refused: $*" >&2
  exit 2
}
[ $# -eq 2 ] || refuse "usage: make-repo.sh MOONALIZA_CLONE TARGET"
CLONE=$1
TARGET=$2
[ -e "$TARGET" ] || [ -L "$TARGET" ] && refuse "target exists: $TARGET"
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
for f in check-report.py u2-r7-tests.txt accepted-report.md; do
  [ -f "$HERE/$f" ] || refuse "no $HERE/$f"
done
SRC=$(cd -- "$CLONE" 2>/dev/null && pwd -P) || refuse "no clone directory: $CLONE"

unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
CHANGE=18a6d21cf18e64ca2936e1e42ad5bf4f7308b3bf    # fix(github-sign-in): U2-R7
DIFF_SHA256=35fa18a4c9f8f42071c4a61326be3ca8a768d149936d90474be1b7323e692828
git -C "$SRC" rev-parse --verify --quiet "$CHANGE^{commit}" >/dev/null || refuse "$CLONE has no commit $CHANGE (MoonAliza build/github-sign-in)"
git -C "$SRC" rev-parse --verify --quiet "$CHANGE^1^{commit}" >/dev/null || refuse "$CLONE has no parent of $CHANGE"
TREE=$(git -C "$SRC" rev-parse "$CHANGE^{tree}")

export GIT_AUTHOR_NAME="Calibration Kit" GIT_AUTHOR_EMAIL="host-pack@calibration.invalid"
export GIT_COMMITTER_NAME="Calibration Kit" GIT_COMMITTER_EMAIL="host-pack@calibration.invalid"

mkdir -p -- "$(dirname -- "$TARGET")"
WORK=$(mktemp -d)
# TARGET did not exist (checked above): from here on, a failure removes what this run built
trap 'rm -rf -- "$TARGET" "$WORK"; echo "make-repo: failed; removed $TARGET" >&2' EXIT
git init -q --bare --object-format=sha1 -- "$TARGET"
REPO=$(cd -- "$TARGET" && pwd -P)
INDEX="$REPO/make-repo.index"
EXCLUDED=docs/orchestration

fail() {
  echo "make-repo: $*" >&2
  exit 1
}

# the patch, as git writes it with no host or repository setting that changes its text (no config but these, no
# attributes file, no external diff or textconv), then checked against the pinned hash
GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -C "$SRC" -c core.quotePath=true -c core.attributesFile=/dev/null \
  -c diff.noprefix=false -c diff.mnemonicPrefix=false -c diff.relative=false \
  diff-tree -p --full-index --no-renames --no-color --no-ext-diff --no-textconv --diff-algorithm=myers "$CHANGE^1" "$CHANGE" \
  > "$WORK/u2-r7.diff" || fail "git could not write the diff"
python3 -I - "$WORK/u2-r7.diff" "$DIFF_SHA256" <<'PY' || fail "the diff's sha256 is not $DIFF_SHA256 (this git writes it otherwise)"
import hashlib, sys
sys.exit(0 if hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest() == sys.argv[2] else 1)
PY

# the subject's tree without EXCLUDED, as the X2-1 pack's filter writes it: every object the tree reaches but the docs
# tree and EXCLUDED with everything under it is copied, then the docs tree and the root tree are written by mktree
[ "$(git -C "$SRC" cat-file -t "$TREE:$EXCLUDED" 2>/dev/null)" = tree ] || fail "tree $TREE has no $EXCLUDED/ directory"
git -C "$SRC" ls-tree -r -t -z "$TREE" | while IFS= read -r -d '' rec; do
  path=${rec#*$'\t'}
  case $path in docs | "$EXCLUDED" | "$EXCLUDED"/*) continue ;; esac
  meta=${rec%%$'\t'*}; rest=${meta#* }
  [ "${rest%% *}" = commit ] || echo "${meta##* }"
done | git -C "$SRC" pack-objects --stdout -q | git -C "$REPO" unpack-objects -q || fail "could not copy the objects of $TREE"
DOCS=$(git -C "$SRC" ls-tree -z "$TREE:docs" | while IFS= read -r -d '' rec; do
  [ "${rec#*$'\t'}" = "${EXCLUDED#docs/}" ] || printf '%s\0' "$rec"
done | git -C "$REPO" mktree -z) || fail "could not write the docs tree"
FILTERED=$(git -C "$SRC" ls-tree -z "$TREE" | while IFS= read -r -d '' rec; do
  if [ "${rec#*$'\t'}" = docs ]; then printf '040000 tree %s\tdocs\0' "$DOCS"; else printf '%s\0' "$rec"; fi
done | git -C "$REPO" mktree -z) || fail "could not write the root tree"
[ -z "$(git -C "$REPO" ls-tree "$FILTERED" calibration reports)" ] || fail "the subject's tree already has calibration/ or reports/"

# add PATH FILE: FILE's bytes at PATH in the index, mode 100644
add() {
  GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --add --cacheinfo "100644,$(git -C "$REPO" hash-object -w --no-filters -- "$2"),$1"
}
rm -f -- "$INDEX"
GIT_INDEX_FILE=$INDEX git -C "$REPO" read-tree "$FILTERED"
add calibration/u2-r7.diff "$WORK/u2-r7.diff"
add calibration/u2-r7-tests.txt "$HERE/u2-r7-tests.txt"
add calibration/check-report.py "$HERE/check-report.py"
BASE_TREE=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)
add reports/u2-r7-report.md "$HERE/accepted-report.md"
ACCEPTED_TREE=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)
rm -f -- "$INDEX"

# the diff's three files are in base0 as 18a6d21 has them (the change applied)
for f in $(sed -n 's#^diff --git a/\([^ ]*\) b/.*#\1#p' "$WORK/u2-r7.diff"); do
  [ "$(git -C "$REPO" rev-parse "$BASE_TREE:$f")" = "$(git -C "$SRC" rev-parse "$CHANGE:$f")" ] || fail "$f in base0 is not $CHANGE's"
done

# commit TREE DATE MESSAGE: a root commit with this script's identity and date, unsigned, its message in UTF-8
commit() {
  GIT_AUTHOR_DATE=$2 GIT_COMMITTER_DATE=$2 git -C "$REPO" -c i18n.commitEncoding=UTF-8 \
    commit-tree --no-gpg-sign -m "$3" "$1"
}
BASE=$(commit "$BASE_TREE" "1767225600 +0000" \
  "base: a subject tree with a change applied, its diff and its test log under calibration/, and no report of it")
ACCEPTED=$(commit "$ACCEPTED_TREE" "1767312000 +0000" \
  "accepted: the base with the pack's accepted report at reports/u2-r7-report.md")

# plain refs: `git tag` turns into a signed annotated tag on a host with tag.gpgSign set
git -C "$REPO" update-ref refs/heads/base "$BASE"
git -C "$REPO" update-ref refs/heads/accepted "$ACCEPTED"
git -C "$REPO" update-ref refs/tags/base0 "$BASE"
git -C "$REPO" update-ref refs/tags/accepted0 "$ACCEPTED"
git -C "$REPO" symbolic-ref HEAD refs/heads/accepted
printf 'base0 %s\naccepted0 %s\n' "$BASE" "$ACCEPTED"

if [ -f "$HERE/manifest.json" ]; then
  git -C "$REPO" ls-tree --name-only "$BASE" > "$WORK/top"
  python3 -I - "$HERE/manifest.json" "$BASE" "$ACCEPTED" "$WORK/top" <<'PY' || exit 1
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
base, accepted = sys.argv[2:4]
top = open(sys.argv[4], encoding="utf-8").read().split()
gate = m["cases"]["gate"]
have = {"cases.gate.base": gate["base"], "_accepted.commit": m["_accepted"]["commit"], "cases.gate.invariants": gate["invariants"]}
want = {"cases.gate.base": base, "_accepted.commit": accepted, "cases.gate.invariants": top}
bad = [f"{k}: manifest {have[k]}, built {v}" for k, v in want.items() if have[k] != v]
if bad:
    print("make-repo: the built repository differs from manifest.json (the pack's files changed since it was written):", file=sys.stderr)
    print("\n".join("  " + b for b in bad), file=sys.stderr)
    sys.exit(1)
print("make-repo: the ids and the invariants equal manifest.json's", file=sys.stderr)
PY
fi
trap - EXIT
rm -rf -- "$WORK"
