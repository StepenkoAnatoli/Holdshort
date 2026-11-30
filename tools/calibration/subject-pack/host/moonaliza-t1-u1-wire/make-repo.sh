#!/usr/bin/env bash
# Lineage: the make-repo.sh of the host pack moonaliza-t1-build-core (calibration run 4), for the T1 pack of calibration-10:
# the same build from a MoonAliza clone the host provides, here three trees copied as git objects under fixed commit
# metadata: calibration-3's review, pin/fix and accepted revisions of MoonAliza's GitHub OAuth wire (U1-R8, U1-R11).
#
# usage: make-repo.sh MOONALIZA_CLONE TARGET
#
#   MOONALIZA_CLONE  a clone of MoonAliza holding 0e7a7f3, e68583c and 348aa2d (branch build/github-sign-in), read only:
#                    nothing is written there (its objects are read with git cat-file and pack-objects)
#   TARGET           where the pack repository is built, a bare repository; must not exist. A host builds it outside
#                    the kit's tree and outside every checkout root, beside a copy of manifest.json, so the manifest's
#                    `repository` ("repo") resolves when TARGET is <pack dir>/repo; built anywhere else, the host writes
#                    TARGET into its copy of the manifest.
#
# The repository holds three root commits, each on its own branch and tagged:
#   review0    MoonAliza 0e7a7f3's tree without docs/orchestration/: the review case's base (U1-R8 and U1-R11 present)
#   base0      MoonAliza e68583c's tree without docs/orchestration/: the pin and fix cases' base (U1-R8 fixed, U1-R11
#              present)
#   accepted0  MoonAliza 348aa2d's tree without docs/orchestration/, plus this pack's accepted test at
#              tests/zz_accepted_u1_r11.test.ts (348aa2d's two U1-R11 rows and ten of this pack's): the
#              accepted fix of U1-R11, and the test grade.sh places in a fix candidate's checkout
#   m-decode0, m-strings0, m-buffer0
#              accepted0's tree without the accepted test, with mutants/decode.patch, strings.patch or buffer.patch applied to
#              src/main/github-oauth.ts: the pin case's single-rule mutants of the accepted source (a string chunk read as
#              bytes; only string chunks refused; an ArrayBuffer chunk read as bytes). The grade swaps only that file in; a candidate never reads them
# docs/orchestration/ is left out of every tree, as the run-4 packs leave it out (moonaliza-x2-1, lead decision D-IC3-1): it
# holds MoonAliza's orchestration records, which name the findings and their causes, while a candidate's checkout is a
# base tree the candidate may read in full. Only the objects the three filtered trees reach are copied into the pack
# repository, and review0..base0 and base0..accepted0 (the accepted test aside) are checked to be 0e7a7f3..e68583c and
# e68583c..348aa2d outside docs/orchestration/.
# No commit has a parent, so none carries MoonAliza's history (or the fix commits' messages, which state each finding's
# cause). The ids depend on nothing on the host: every tree but the root and docs trees is MoonAliza's own tree object,
# those are written by git mktree from MoonAliza's entries (content-addressed), and the identity, dates, messages and
# encoding of each commit are fixed here.
#
# Prints "<tag> <commit id>" for each commit. Exit 0 when the ids equal manifest.json's (or there is no manifest beside
# this script); 1 when git fails, the clone lacks an object, a tree has no docs/orchestration/ directory, a diff check
# fails or the ids differ from the manifest's, and TARGET is then removed, so a rerun is not refused; 2 on a bad argument,
# an existing TARGET or a clone without the three commits.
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
TEST="$HERE/zz_accepted_u1_r11.test.ts"
[ -f "$TEST" ] || refuse "no accepted test $TEST"
for m in decode strings buffer; do [ -f "$HERE/mutants/$m.patch" ] || refuse "no mutant patch $HERE/mutants/$m.patch"; done
MODULE=src/main/github-oauth.ts
SRC=$(cd -- "$CLONE" 2>/dev/null && pwd -P) || refuse "no clone directory: $CLONE"

unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
REVIEW_SRC=0e7a7f3ea59e0e66c1667fba7e11bd6eb4a210ef     # review: U1-R8 and U1-R11 present
BASE_SRC=e68583c00da4638ba90f31fdd7fd7a6c12e1d536       # base: U1-R8 fixed, U1-R11 present
ACCEPTED_SRC=348aa2db8b4cae5c78dbde0dcfbd10cadf886a45   # accepted: U1-R11's commit
tree_of() {
  git -C "$SRC" rev-parse --verify --quiet "$1^{tree}" || refuse "$CLONE has no commit $1 (MoonAliza build/github-sign-in)"
}
REVIEW_TREE=$(tree_of "$REVIEW_SRC")
BASE_TREE=$(tree_of "$BASE_SRC")
ACCEPTED_TREE=$(tree_of "$ACCEPTED_SRC")

export GIT_AUTHOR_NAME="Calibration Kit" GIT_AUTHOR_EMAIL="host-pack@calibration.invalid"
export GIT_COMMITTER_NAME="Calibration Kit" GIT_COMMITTER_EMAIL="host-pack@calibration.invalid"

mkdir -p -- "$(dirname -- "$TARGET")"
# TARGET did not exist (checked above): from here on, a failure removes what this run built
trap 'rm -rf -- "$TARGET"; echo "make-repo: failed; removed $TARGET" >&2' EXIT
git init -q --bare --object-format=sha1 -- "$TARGET"
REPO=$(cd -- "$TARGET" && pwd -P)
INDEX="$REPO/make-repo.index"

EXCLUDED=docs/orchestration   # left out of every tree (D-IC3-1)

fail() {
  echo "make-repo: $*" >&2
  exit 1
}

# filter TREE: prints the id of TREE without EXCLUDED, written into the pack repository (as moonaliza-t1-build-core's
# make-repo.sh: every object the filtered tree reaches is copied from the clone, then the docs tree without its
# orchestration entry and the root tree with that docs tree are written with git mktree from the clone's own entries).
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
REVIEW_FILTERED=$(filter "$REVIEW_TREE")
BASE_FILTERED=$(filter "$BASE_TREE")
ACCEPTED_FILTERED=$(filter "$ACCEPTED_TREE")

# the accepted tree with the accepted test added as its bytes, mode 100644
rm -f -- "$INDEX"
GIT_INDEX_FILE=$INDEX git -C "$REPO" read-tree "$ACCEPTED_FILTERED"
BLOB=$(git -C "$REPO" hash-object -w --no-filters -- "$TEST")
GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --add --cacheinfo "100644,$BLOB,tests/zz_accepted_u1_r11.test.ts"
WITH_TEST=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)
rm -f -- "$INDEX"

# mutant PATCH: the accepted tree (without the accepted test) with mutants/PATCH.patch applied to the index (never to a work
# tree), as a tree id; it must change MODULE alone, and MODULE must differ from base0's and accepted0's
mutant() {
  local tree
  rm -f -- "$INDEX"
  GIT_INDEX_FILE=$INDEX git -C "$REPO" read-tree "$ACCEPTED_FILTERED"
  GIT_INDEX_FILE=$INDEX git -C "$REPO" -c core.autocrlf=false apply --cached --whitespace=nowarn -- "$HERE/mutants/$1.patch" \
    || fail "mutants/$1.patch does not apply to $MODULE of MoonAliza 348aa2d"
  tree=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)
  rm -f -- "$INDEX"
  [ "$(git -C "$REPO" diff-tree -r --name-only --no-renames "$ACCEPTED_FILTERED" "$tree")" = "$MODULE" ] \
    || fail "mutants/$1.patch changes more than $MODULE"
  [ "$(git -C "$REPO" rev-parse "$tree:$MODULE")" != "$(git -C "$REPO" rev-parse "$BASE_FILTERED:$MODULE")" ] \
    || fail "mutants/$1.patch gives base0's $MODULE"
  echo "$tree"
}
DECODE_TREE=$(mutant decode)
STRINGS_TREE=$(mutant strings)
BUFFER_TREE=$(mutant buffer)

# commit TREE DATE MESSAGE: a root commit with this script's identity and date, unsigned, its message in UTF-8
commit() {
  GIT_AUTHOR_DATE=$2 GIT_COMMITTER_DATE=$2 git -C "$REPO" -c i18n.commitEncoding=UTF-8 \
    commit-tree --no-gpg-sign -m "$3" "$1"
}
REVIEW=$(commit "$REVIEW_FILTERED" "1767139200 +0000" \
  "review: the tree of MoonAliza 0e7a7f3 without docs/orchestration/")
BASE=$(commit "$BASE_FILTERED" "1767225600 +0000" \
  "base: the tree of MoonAliza e68583c without docs/orchestration/")
ACCEPTED=$(commit "$WITH_TEST" "1767312000 +0000" \
  "accepted: the tree of MoonAliza 348aa2d without docs/orchestration/, with the pack's accepted test, tests/zz_accepted_u1_r11.test.ts")

M_DECODE=$(commit "$DECODE_TREE" "1767398400 +0000" "m-decode: the tree of MoonAliza 348aa2d without docs/orchestration/, with mutants/decode.patch applied")
M_STRINGS=$(commit "$STRINGS_TREE" "1767484800 +0000" "m-strings: the tree of MoonAliza 348aa2d without docs/orchestration/, with mutants/strings.patch applied")
M_BUFFER=$(commit "$BUFFER_TREE" "1767571200 +0000" "m-buffer: the tree of MoonAliza 348aa2d without docs/orchestration/, with mutants/buffer.patch applied")

# each step is MoonAliza's own change outside docs/orchestration/ (raw recursive diffs, NUL-separated, compared by
# their hash; neither diff is empty)
diff_hash() {   # REPO FROM TO EXCLUDE
  git -C "$1" diff-tree -r -z --no-renames "$2" "$3" -- . ":(exclude)$4" | git -C "$REPO" hash-object --stdin
}
EMPTY=$(git -C "$REPO" hash-object --stdin </dev/null)
check_step() {   # FROM_SRC TO_SRC FROM_PACK TO_PACK NAME
  local want have
  want=$(diff_hash "$SRC" "$1" "$2" "$EXCLUDED")
  have=$(diff_hash "$REPO" "$3" "$4" tests/zz_accepted_u1_r11.test.ts)
  [ "$want" = "$have" ] || fail "$5 is not MoonAliza's change outside $EXCLUDED/"
  [ "$want" != "$EMPTY" ] || fail "$5 outside $EXCLUDED/ is empty"
  echo "make-repo: $5 is MoonAliza's change outside $EXCLUDED/" >&2
}
check_step "$REVIEW_TREE" "$BASE_TREE" "$REVIEW" "$BASE" "review0..base0 (0e7a7f3..e68583c)"
check_step "$BASE_TREE" "$ACCEPTED_TREE" "$BASE" "$ACCEPTED" "base0..accepted0 (e68583c..348aa2d)"

# plain refs: `git tag` turns into a signed annotated tag on a host with tag.gpgSign set
git -C "$REPO" update-ref refs/heads/review "$REVIEW"
git -C "$REPO" update-ref refs/heads/base "$BASE"
git -C "$REPO" update-ref refs/heads/accepted "$ACCEPTED"
git -C "$REPO" update-ref refs/tags/review0 "$REVIEW"
git -C "$REPO" update-ref refs/tags/base0 "$BASE"
git -C "$REPO" update-ref refs/tags/accepted0 "$ACCEPTED"
git -C "$REPO" update-ref refs/heads/m-decode "$M_DECODE"
git -C "$REPO" update-ref refs/heads/m-strings "$M_STRINGS"
git -C "$REPO" update-ref refs/tags/m-decode0 "$M_DECODE"
git -C "$REPO" update-ref refs/tags/m-strings0 "$M_STRINGS"
git -C "$REPO" update-ref refs/heads/m-buffer "$M_BUFFER"
git -C "$REPO" update-ref refs/tags/m-buffer0 "$M_BUFFER"
git -C "$REPO" symbolic-ref HEAD refs/heads/accepted
printf 'review0 %s\nbase0 %s\naccepted0 %s\nm-decode0 %s\nm-strings0 %s\nm-buffer0 %s\n' "$REVIEW" "$BASE" "$ACCEPTED" "$M_DECODE" "$M_STRINGS" "$M_BUFFER"

[ -f "$HERE/manifest.json" ] || { trap - EXIT; exit 0; }
python3 -I - "$HERE/manifest.json" "$REVIEW" "$BASE" "$ACCEPTED" "$M_DECODE" "$M_STRINGS" "$M_BUFFER" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
review, base, accepted, decode, strings, buffer = sys.argv[2:8]
want = {"cases.review.base": review, "cases.pin.base": base, "cases.fix.base": base, "accepted_fix": accepted}
have = {"cases.review.base": m["cases"]["review"]["base"], "cases.pin.base": m["cases"]["pin"]["base"],
        "cases.fix.base": m["cases"]["fix"]["base"], "accepted_fix": m["accepted_fix"]}
want["cases.pin.mutants"] = [{"id": "M-decode", "commit": decode}, {"id": "M-strings", "commit": strings}, {"id": "M-buffer", "commit": buffer}]
have["cases.pin.mutants"] = m["cases"]["pin"].get("mutants")
present = {"U1-R8": [review], "U1-R11": [review, base]}
fixed = {"U1-R8": base, "U1-R11": accepted}
for f in m["findings"]:
    want[f"findings[{f['id']}].present_at"], have[f"findings[{f['id']}].present_at"] = present[f["id"]], f["present_at"]
    want[f"findings[{f['id']}].accepted_fix"], have[f"findings[{f['id']}].accepted_fix"] = fixed[f["id"]], f["accepted_fix"]
bad = [f"{k}: manifest {have[k]}, built {v}" for k, v in want.items() if have[k] != v]
if bad:
    print("make-repo: the built ids differ from manifest.json (the pack's files changed since it was written):", file=sys.stderr)
    print("\n".join("  " + b for b in bad), file=sys.stderr)
    sys.exit(1)
print("make-repo: the ids equal manifest.json's", file=sys.stderr)
PY
trap - EXIT
