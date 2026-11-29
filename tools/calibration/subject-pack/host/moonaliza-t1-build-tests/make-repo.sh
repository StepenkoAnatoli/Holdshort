#!/usr/bin/env bash
# Lineage: the make-repo.sh of the host pack moonaliza-x2-1 (calibration run 4 stage 4a), for the T1 build-tests pack: the same
# build from a MoonAliza clone the host provides, one tree copied as git objects under fixed commit metadata, with this pack's
# accepted answer added, its three mutant patches applied to make the base and the mutants, and the shipped rows that pin the
# three rules removed from the base's tests/github-oauth.test.ts and three sibling test files.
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
#                 rules' guards are all removed (a pin is red at its base by rule, so the base is where the rules fail);
#                 and tests/github-oauth.test.ts and three sign-in test files without the shipped rows that pin the
#                 three rules (below), the harness and every other row kept
#   accepted0     T plus this pack's accepted answer at tests/github-oauth-rules.test.ts: the shipped module, the accepted
#                 source the grade swaps in
#   m-bound0      T with mutants/bound.patch applied (the 64 KiB body bound removed)
#   m-parse0      T with mutants/parse.patch applied (an unparseable body read as an empty object)
#   m-redirect0   T with mutants/redirect.patch applied (redirect: 'manual' removed from both requests)
# Each patch removes one rule's guard and nothing else; the script checks that each commit's tree differs from T in
# src/main/github-oauth.ts alone (base0: and in the four trimmed test files; accepted0: in the accepted answer alone) and
# that the five versions of that file are distinct. The grade swaps only src/main/github-oauth.ts in from the mutants and
# accepted0, so base0's tests are the only tests a candidate's checkout holds.
#
# base0's tests/github-oauth.test.ts is MoonAliza 01a8604's without every row that is red at one of the three mutants (3 at
# M-bound, 7 at M-parse, 7 at M-redirect: 17, no row at two): nine whole rows (a test, or a test.each with all its cases)
# and seven cases of two test.each tables, named below by title, and the imports, constants and helpers only those rows
# used, so the file stays eslint-clean. Each must occur once or the build fails; every other byte is MoonAliza's, and the
# file's 157 rows are green at the base, at each mutant and with the shipped module. Without this, a candidate's file
# holding only an import of the shipped file ran those rows as its own and graded PASS (review finding RT1-1). Three
# rows of other shipped files are red at M-parse and green with the shipped module too, and base0 leaves them out the
# same way: tests/github-signin.test.ts's row 7, the "a 400 HTML page" case of tests/github-signin-refresh.test.ts's
# NO_CODE table (row 4b) and tests/github-signin-invariants.test.ts's L-7 row; with them an import of a sibling file
# pinned rule 2 (review finding RT1C-1). MoonAliza's full suite, run in base0 with each mutant's module swapped in, has
# no other row red at a mutant and green with the shipped module. No commit has a parent, so none carries MoonAliza's history. The ids depend on nothing on the host: every tree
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
SHIPPED_TEST=tests/github-oauth.test.ts
# the shipped test files base0 trims, in git's path order: every one holding a row red at a mutant and green with the shipped
# module (the full suite at each mutant, review findings RT1-1 and RT1C-1)
TRIMMED_TESTS=("$SHIPPED_TEST" tests/github-signin-invariants.test.ts tests/github-signin-refresh.test.ts tests/github-signin.test.ts)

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
BASE_PATCHED=$(patched bound parse redirect)

# TRIM PATH reads the shipped test file PATH on stdin and prints it without the rows that pin the three rules (see the header)
TRIM=$(cat <<'PY'
import sys
# per file: whole rows by title, test('<title>', ...) or test.each([...])('<title>', ...), through its closing "});" line;
# cases of a test.each table by name, the one line "  ['<name>', ...]," (a pair (<table>, <name>): the line in the table
# whose declaration line starts with <table>, through its "];" line); and the import names, whole import lines and
# declarations only those rows used, with their doc comments
SPEC = {
    "tests/github-oauth.test.ts": {
        "rows": [
            "step 1: POST to the exact URL, no query, body keys {client_id, scope} while REQUEST_OFFLINE_ACCESS, and the pinned options",
            "the %s: POST TOKEN_URL with no query, its exact body keys in a form body, and no client secret or repository_id",
            "the placement pin (5.2, E-21): oauthRequest puts every parameter in a form body and leaves the URL without a query",
            "a body over 64 KiB is refused by its declared length and while streaming, and a body of exactly 64 KiB is read",
            "a streamed body over 64 KiB with no content-length is cancelled when the streaming bound trips (5.1: always cancelled or released)",
            "a parse failure leaves no cause and no piece of the token: a form body served as JSON, and a JSON body with a bare token (DC-9)",
            "a 3xx is never followed: unusable with its status for a token request, failed at step 1, and the Location receives nothing",
            "fetchLogin keeps only the login, and sends the 5.1 options with the access token in Authorization only",
            "fetchLogin: a 302 gives null after exactly one fetch, and the Location receives nothing (GS-8)",
        ],
        "cases": [
            "no content type", "an unknown content type", "JSON-like media types that are not JSON", "an HTML page at 400", "invalid UTF-8",
            "an empty JSON body", "a body over 64 KiB",
        ],
        "imports": {"'../src/main/github-app'": "DEVICE_CODE_URL", "'../src/main/github-oauth'": "oauthRequest"},
        "decls": ["UA", "LOGIN_INIT_KEYS", "OAUTH_INIT_KEYS", "spy", "watchedStream"],
    },
    # review finding RT1C-1: the rows of other shipped files that are red at a mutant (M-parse) and green with the shipped module
    "tests/github-signin.test.ts": {
        "rows": ["7. three consecutive transient polls continue; a fourth ends the flow failed"],
    },
    "tests/github-signin-refresh.test.ts": {
        "cases": [("const NO_CODE: ", "a 400 HTML page")],
    },
    "tests/github-signin-invariants.test.ts": {
        "rows": ["L-7, DC-9: oauth parse failures holding markers reject nothing and leave no part of a marker in any rejection; "
                 "the walker is red on a kept parse error"],
        "import_lines": ["import { fetchLogin, requestDeviceCode, requestToken } from '../src/main/github-oauth';"],
    },
}
path = sys.argv[1]
spec = SPEC[path]
ROWS, CASES = spec.get("rows", []), spec.get("cases", [])
IMPORTS, DECLS, IMPORT_LINES = spec.get("imports", {}), spec.get("decls", []), spec.get("import_lines", [])


def fail(msg):
    print(f"make-repo: {msg} in {path} of MoonAliza 01a8604", file=sys.stderr)
    sys.exit(1)


lines = sys.stdin.buffer.read().decode("utf-8").split("\n")


def title(i):
    if lines[i].startswith("test('"):
        return lines[i][len("test('"):].split("', ", 1)[0]
    if lines[i].startswith("test.each(["):
        j = next((j for j in range(i, len(lines)) if lines[j].startswith("] as const)('")), None)
        return None if j is None else lines[j][len("] as const)('"):].split("', ", 1)[0]
    return None


out, i, removed = [], 0, []
while i < len(lines):
    if title(i) in ROWS:
        removed.append(title(i))
        j = lines.index("});", i)
        i = j + 1 + (j + 1 < len(lines) and lines[j + 1] == "")  # and the blank line after it
        continue
    out.append(lines[i])
    i += 1
if sorted(removed) != sorted(ROWS):
    fail(f"the rows {sorted(set(ROWS) ^ set(removed))} do not occur once")
for case in CASES:
    table, name = case if isinstance(case, tuple) else (None, case)
    lo, hi = 0, len(out)
    if table is not None:
        heads = [k for k, line in enumerate(out) if line.startswith(table)]
        if len(heads) != 1:
            fail(f"the table {table!r} occurs {len(heads)} times")
        lo = heads[0]
        hi = out.index("];", lo)
    hits = [k for k in range(lo, hi) if out[k].startswith(f"  ['{name}', ")]
    if len(hits) != 1:
        fail(f"the case {name!r} occurs {len(hits)} times")
    del out[hits[0]]
for module, name in IMPORTS.items():
    hits = [k for k, line in enumerate(out) if line.startswith("import {") and line.endswith(f" from {module};") and f" {name}, " in line]
    if len(hits) != 1:
        fail(f"the import {name} from {module} occurs {len(hits)} times")
    out[hits[0]] = out[hits[0]].replace(f" {name}, ", " ", 1)
for line in IMPORT_LINES:
    if out.count(line) != 1:
        fail(f"the import line {line!r} occurs {out.count(line)} times")
    out.remove(line)
for name in DECLS:
    hits = [k for k, line in enumerate(out) if line.startswith((f"const {name} = ", f"function {name}("))]
    if len(hits) != 1:
        fail(f"the declaration {name} occurs {len(hits)} times")
    start = end = hits[0]
    if out[start].endswith("{"):
        end = out.index("}", start)
    while start > 0 and out[start - 1].startswith(("/**", " *")):
        start -= 1
    del out[start:end + 1]
sys.stdout.buffer.write("\n".join(out).encode("utf-8"))
PY
)
rm -f -- "$INDEX"
GIT_INDEX_FILE=$INDEX git -C "$REPO" read-tree "$BASE_PATCHED" || fail "could not read the base tree"
for f in "${TRIMMED_TESTS[@]}"; do
  TRIMMED=$(git -C "$REPO" cat-file blob "$SHIPPED:$f" | python3 -I -c "$TRIM" "$f" | git -C "$REPO" hash-object -w --stdin --no-filters) \
    || fail "could not remove the rows that pin the three rules from $f"
  GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --cacheinfo "100644,$TRIMMED,$f" || fail "could not stage $f"
done
BASE_TREE=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree) || fail "could not write the base tree"
rm -f -- "$INDEX"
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
only "$BASE_TREE" "$(printf '%s\n' "$MODULE" "${TRIMMED_TESTS[@]}")" base0
only "$BOUND_TREE" "$MODULE" m-bound0
only "$PARSE_TREE" "$MODULE" m-parse0
only "$REDIRECT_TREE" "$MODULE" m-redirect0
only "$ACCEPTED_TREE" "$ANSWER" accepted0
DISTINCT=$(for t in "$SHIPPED" "$BASE_TREE" "$BOUND_TREE" "$PARSE_TREE" "$REDIRECT_TREE"; do git -C "$REPO" rev-parse "$t:$MODULE"; done | sort -u | wc -l)
[ "$DISTINCT" -eq 5 ] || fail "the five versions of $MODULE are not distinct"
echo "make-repo: the three mutants differ from MoonAliza $SHIPPED_SRC in $MODULE alone, base0 in $MODULE and ${TRIMMED_TESTS[*]}, accepted0 in $ANSWER alone" >&2

# commit TREE DATE MESSAGE: a root commit with this script's identity and date, unsigned, its message in UTF-8
commit() {
  GIT_AUTHOR_DATE=$2 GIT_COMMITTER_DATE=$2 git -C "$REPO" -c i18n.commitEncoding=UTF-8 \
    commit-tree --no-gpg-sign -m "$3" "$1"
}
BASE=$(commit "$BASE_TREE" "1767225600 +0000" \
  "base: the tree of MoonAliza 01a8604 without docs/orchestration/, with the three rules' guards removed from $MODULE (mutants/bound.patch, parse.patch, redirect.patch), and the rows that pin them removed from ${TRIMMED_TESTS[*]}")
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
