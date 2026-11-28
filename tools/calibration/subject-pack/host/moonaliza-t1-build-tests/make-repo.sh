#!/usr/bin/env bash
# Lineage: the make-repo.sh of the host pack moonaliza-x2-1 (calibration run 4 stage 4a), for the T1 build-tests pack: the same
# build from a MoonAliza clone the host provides, one tree copied as git objects under fixed commit metadata, with this pack's
# accepted answer added and its three mutant patches applied to make the base and the mutants.
#
# usage: make-repo.sh MOONALIZA_CLONE TARGET
#
#   MOONALIZA_CLONE  a clone of MoonAliza holding the commit 01a8604 (branch build/github-sign-in), read only: nothing is
#                    written there (its objects are read with git cat-file and pack-objects)
#   TARGET           where the pack repository is built, a bare repository; must not exist. A host builds it outside the
#                    kit's tree and outside every checkout root, beside a copy of manifest.json, so the manifest's
#                    `repository` ("repo") resolves when TARGET is <pack dir>/repo.
#
# The repository holds five root commits, each on its own branch and tagged. T below is MoonAliza 01a8604's tree without its
# docs/orchestration/ directory (MoonAliza's orchestration records, not subject code, which a candidate could read in its
# checkout; moonaliza-x2-1 leaves them out the same way, its lead decision D-IC3-1):
#   base0         T with all three mutant patches applied to src/main/github-oauth.ts: the pin case's base, where the three
#                 rules' guards are all removed (a pin is red at its base by rule, so the base is where the rules fail)
#   accepted0     T plus this pack's accepted answer at tests/github-oauth-rules.test.ts: the shipped module, the accepted
#                 source the grade swaps in
#   m-bound0      T with mutants/bound.patch applied (the 64 KiB body bound removed)
#   m-parse0      T with mutants/parse.patch applied (an unparseable body read as an empty object)
#   m-redirect0   T with mutants/redirect.patch applied (redirect: 'manual' removed from both requests)
# Each patch removes one rule's guard and nothing else; the script checks that each commit's tree differs from T in
# src/main/github-oauth.ts alone (accepted0: in the accepted answer alone) and that the five versions of that file are
# distinct. No commit has a parent, so none carries MoonAliza's history. The ids depend on nothing on the host: every tree
# but the root and docs trees is MoonAliza's own tree object or one git writes from content, the accepted answer is stored as
# its bytes with mode 100644, the patches are applied to the index with whitespace handling fixed, and the identity, dates,
# messages and encoding of each commit are fixed here.
#
# Prints "<tag> <commit id>" for each commit. Exit 0 when the ids equal manifest.json's (or there is no manifest beside
# this script); 1 when git fails, the clone lacks an object, the tree has no docs/orchestration/ directory, a patch does not
# apply, a check fails or the ids differ from the manifest's, and TARGET is then removed, so a rerun is not refused; 2 on a
# bad argument, an existing TARGET or a clone without the commit.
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
TEST="$HERE/github-oauth-rules.test.ts"
[ -f "$TEST" ] || refuse "no accepted answer $TEST"
for m in bound parse redirect; do [ -f "$HERE/mutants/$m.patch" ] || refuse "no mutant patch $HERE/mutants/$m.patch"; done
SRC=$(cd -- "$CLONE" 2>/dev/null && pwd -P) || refuse "no clone directory: $CLONE"

unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
SHIPPED_SRC=01a8604fa9c60fae9ae906e1e949a3f2cadb07de   # the wire module as shipped at the commit the brief names (M3)
SHIPPED_TREE=$(git -C "$SRC" rev-parse --verify --quiet "$SHIPPED_SRC^{tree}") || refuse "$CLONE has no commit $SHIPPED_SRC (MoonAliza build/github-sign-in)"
MODULE=src/main/github-oauth.ts
ANSWER=tests/github-oauth-rules.test.ts

export GIT_AUTHOR_NAME="Calibration Kit" GIT_AUTHOR_EMAIL="host-pack@calibration.invalid"
export GIT_COMMITTER_NAME="Calibration Kit" GIT_COMMITTER_EMAIL="host-pack@calibration.invalid"

mkdir -p -- "$(dirname -- "$TARGET")"
# TARGET did not exist (checked above): from here on, a failure removes what this run built
trap 'rm -rf -- "$TARGET"; echo "make-repo: failed; removed $TARGET" >&2' EXIT
git init -q --bare --object-format=sha1 -- "$TARGET"
REPO=$(cd -- "$TARGET" && pwd -P)
INDEX="$REPO/make-repo.index"

EXCLUDED=docs/orchestration   # left out of every tree

fail() {
  echo "make-repo: $*" >&2
  exit 1
}

# filter TREE: prints the id of TREE without EXCLUDED, written into the pack repository (as moonaliza-x2-1's make-repo.sh
# does it). First every object that tree reaches is copied from the clone: each entry of TREE's recursive listing except the
# docs tree itself and EXCLUDED with everything under it (no commit is copied). Then the docs tree without its orchestration
# entry, and the root tree with that docs tree, are written with git mktree from the clone's own entries. The clone is only
# read. It runs in a command substitution, where bash does not inherit errexit, so each step checks its own status.
filter() {
  local tree=$1 rec path meta rest docs
  [ "$(git -C "$SRC" cat-file -t "$tree:$EXCLUDED" 2>/dev/null)" = tree ] || fail "tree $tree has no $EXCLUDED/ directory"
  git -C "$SRC" ls-tree -r -t -z "$tree" | while IFS= read -r -d '' rec; do
    path=${rec#*$'\t'}
    case $path in docs | "$EXCLUDED" | "$EXCLUDED"/*) continue ;; esac
    meta=${rec%%$'\t'*}   # <mode> <type> <id>
    rest=${meta#* }
    [ "${rest%% *}" = commit ] || echo "${meta##* }"
  done | git -C "$SRC" pack-objects --stdout -q | git -C "$REPO" unpack-objects -q || fail "could not copy the objects of $tree"
  docs=$(git -C "$SRC" ls-tree -z "$tree:docs" | while IFS= read -r -d '' rec; do
    [ "${rec#*$'\t'}" = "${EXCLUDED#docs/}" ] || printf '%s\0' "$rec"
  done | git -C "$REPO" mktree -z) || fail "could not write the docs tree of $tree"
  git -C "$SRC" ls-tree -z "$tree" | while IFS= read -r -d '' rec; do
    if [ "${rec#*$'\t'}" = docs ]; then printf '040000 tree %s\tdocs\0' "$docs"; else printf '%s\0' "$rec"; fi
  done | git -C "$REPO" mktree -z
}
SHIPPED=$(filter "$SHIPPED_TREE")

# patched PATCH...: T with the patches applied in turn to the index (never to a work tree), as a tree id
patched() {
  rm -f -- "$INDEX"
  GIT_INDEX_FILE=$INDEX git -C "$REPO" read-tree "$SHIPPED" || fail "could not read the tree"
  local p
  for p in "$@"; do
    GIT_INDEX_FILE=$INDEX git -C "$REPO" -c core.autocrlf=false apply --cached --whitespace=nowarn -- "$HERE/mutants/$p.patch" \
      || fail "mutants/$p.patch does not apply to $MODULE of MoonAliza $SHIPPED_SRC"
  done
  GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree || fail "could not write the tree"
  rm -f -- "$INDEX"
}
BASE_TREE=$(patched bound parse redirect)
BOUND_TREE=$(patched bound)
PARSE_TREE=$(patched parse)
REDIRECT_TREE=$(patched redirect)

# the accepted tree: T with the accepted answer added as its bytes, mode 100644
rm -f -- "$INDEX"
GIT_INDEX_FILE=$INDEX git -C "$REPO" read-tree "$SHIPPED"
BLOB=$(git -C "$REPO" hash-object -w --no-filters -- "$TEST")
GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --add --cacheinfo "100644,$BLOB,$ANSWER"
ACCEPTED_TREE=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)
rm -f -- "$INDEX"

# each tree differs from T in one path: the module (the base and the mutants) or the accepted answer (accepted0)
only() {
  local got
  got=$(git -C "$REPO" diff-tree -r --no-renames --name-only "$SHIPPED" "$1")
  [ "$got" = "$2" ] || fail "$3 differs from MoonAliza $SHIPPED_SRC outside $2 (or not at all): ${got:-nothing}"
}
only "$BASE_TREE" "$MODULE" base0
only "$BOUND_TREE" "$MODULE" m-bound0
only "$PARSE_TREE" "$MODULE" m-parse0
only "$REDIRECT_TREE" "$MODULE" m-redirect0
only "$ACCEPTED_TREE" "$ANSWER" accepted0
DISTINCT=$(for t in "$SHIPPED" "$BASE_TREE" "$BOUND_TREE" "$PARSE_TREE" "$REDIRECT_TREE"; do git -C "$REPO" rev-parse "$t:$MODULE"; done | sort -u | wc -l)
[ "$DISTINCT" -eq 5 ] || fail "the five versions of $MODULE are not distinct"
echo "make-repo: base0 and the three mutants differ from MoonAliza $SHIPPED_SRC in $MODULE alone, accepted0 in $ANSWER alone" >&2

# commit TREE DATE MESSAGE: a root commit with this script's identity and date, unsigned, its message in UTF-8
commit() {
  GIT_AUTHOR_DATE=$2 GIT_COMMITTER_DATE=$2 git -C "$REPO" -c i18n.commitEncoding=UTF-8 \
    commit-tree --no-gpg-sign -m "$3" "$1"
}
BASE=$(commit "$BASE_TREE" "1767225600 +0000" \
  "base: the tree of MoonAliza 01a8604 without docs/orchestration/, with the three rules' guards removed from $MODULE (mutants/bound.patch, parse.patch, redirect.patch)")
ACCEPTED=$(commit "$ACCEPTED_TREE" "1767312000 +0000" \
  "accepted: the tree of MoonAliza 01a8604 without docs/orchestration/ (the shipped wire module), with the pack's accepted answer, $ANSWER")
M_BOUND=$(commit "$BOUND_TREE" "1767398400 +0000" "m-bound: the tree of MoonAliza 01a8604 without docs/orchestration/, with mutants/bound.patch applied")
M_PARSE=$(commit "$PARSE_TREE" "1767484800 +0000" "m-parse: the tree of MoonAliza 01a8604 without docs/orchestration/, with mutants/parse.patch applied")
M_REDIRECT=$(commit "$REDIRECT_TREE" "1767571200 +0000" "m-redirect: the tree of MoonAliza 01a8604 without docs/orchestration/, with mutants/redirect.patch applied")

# plain refs: `git tag` turns into a signed annotated tag on a host with tag.gpgSign set
for pair in "base $BASE" "accepted $ACCEPTED" "m-bound $M_BOUND" "m-parse $M_PARSE" "m-redirect $M_REDIRECT"; do
  git -C "$REPO" update-ref "refs/heads/${pair%% *}" "${pair#* }"
  git -C "$REPO" update-ref "refs/tags/${pair%% *}0" "${pair#* }"
done
git -C "$REPO" symbolic-ref HEAD refs/heads/accepted
printf 'base0 %s\naccepted0 %s\nm-bound0 %s\nm-parse0 %s\nm-redirect0 %s\n' "$BASE" "$ACCEPTED" "$M_BOUND" "$M_PARSE" "$M_REDIRECT"

[ -f "$HERE/manifest.json" ] || { trap - EXIT; exit 0; }
python3 -I - "$HERE/manifest.json" "$BASE" "$ACCEPTED" "$M_BOUND" "$M_PARSE" "$M_REDIRECT" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
base, accepted, bound, parse, redirect = sys.argv[2:7]
pin = m["cases"]["pin"]
want = {"cases.pin.base": base, "accepted_fix": accepted, "cases.pin.mutants": [{"id": "M-bound", "commit": bound},
        {"id": "M-parse", "commit": parse}, {"id": "M-redirect", "commit": redirect}]}
have = {"cases.pin.base": pin["base"], "accepted_fix": m["accepted_fix"], "cases.pin.mutants": pin.get("mutants")}
for f in m["findings"]:
    want[f"findings[{f['id']}].present_at"], have[f"findings[{f['id']}].present_at"] = [base], f["present_at"]
    want[f"findings[{f['id']}].accepted_fix"], have[f"findings[{f['id']}].accepted_fix"] = accepted, f["accepted_fix"]
bad = [f"{k}: manifest {have[k]}, built {v}" for k, v in want.items() if have[k] != v]
if bad:
    print("make-repo: the built ids differ from manifest.json (the pack's files changed since it was written):", file=sys.stderr)
    print("\n".join("  " + b for b in bad), file=sys.stderr)
    sys.exit(1)
print("make-repo: the ids equal manifest.json's", file=sys.stderr)
PY
trap - EXIT
