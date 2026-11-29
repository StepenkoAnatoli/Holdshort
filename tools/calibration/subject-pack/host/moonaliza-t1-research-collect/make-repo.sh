#!/usr/bin/env bash
# Lineage: the research-collect counterpart of ../../shared/make-repo.sh and of the X2-1 host pack's make-repo.sh
# (calibration run 4 stage 4a). This pack ships no MoonAliza code and no Research Kit code: it builds its repository
# from a MoonAliza clone and the Research Kit pin clone the host provides, copying their bytes as git objects under
# fixed commit metadata.
#
# usage: make-repo.sh MOONALIZA_CLONE TARGET [RESEARCH_KIT_CLONE]
#
#   MOONALIZA_CLONE     a clone of MoonAliza holding 4b682ec and 01a8604 (branch build/github-sign-in), read only
#   TARGET              where the pack repository is built, a bare repository; must not exist (beside a copy of
#                       manifest.json, so the manifest's `repository`, "repo", resolves when TARGET is <pack dir>/repo)
#   RESEARCH_KIT_CLONE  a clone of the Research Kit holding fcde0e6 (the revision MoonAliza pins in
#                       scripts/research-kit-source.mjs), read only; default MOONALIZA_CLONE/.build/research-kit-pin,
#                       where MoonAliza's scripts/prepare-research-kit.mjs clones it
#
# The repository holds two root commits, each on its own branch and tagged:
#   accepted0  the research project docs/research/2026-10-03-electron-fuses of MoonAliza 01a8604 as the root tree (the
#              project is complete at 4b682ec, its one commit, and the same tree at 01a8604: checked), plus
#              research-kit/  the files of the Research Kit's runtime at fcde0e6 that preflight.mjs, handoff.mjs and
#                             brief.mjs load (VENDORED below), each checked against MoonAliza 01a8604's reviewed
#                             inventory src/adapters/research-kit/runtime-inventory.json (size and sha256);
#              calibration/check-closure.mjs and calibration/research-kit.config.json, this pack's checker and the
#                             machine config the gate runs the kit with, calibration/.gitignore (this pack's
#                             calibration.gitignore: the kit's snapshot of that config is machine state),
#                             calibration/unknowns.json, the unknowns as the contract enumerates them, and
#                             calibration/base-texts.json, the base's collector findings and the brief's drafted prompts
#                             (both written by derive-base.mjs, read by the checker)
#   base0      accepted0 with the review undone by this pack's derive-base.mjs: research/BRIEF.md removed, every
#              unknown of research/DISCOVERY.md OPEN with an empty Evidence cell, every Finding cell of
#              research/EVIDENCE.md the collector's auto-extracted text (the kit's own extractor over the capture),
#              research/MAP.md without the coverage notes and row references the review wrote; no file of base0
#              outside research/EVIDENCE.md, calibration/base-texts.json and the vendored kit's code cites an
#              evidence row (E-##), so the base states no finding the review made (checked)
# Neither commit has a parent, so neither carries MoonAliza's history. The ids depend on nothing on the host: the
# project tree is MoonAliza's own tree object, every other file is stored as its bytes (no filter, no line-ending
# conversion) with mode 100644, and the identity, dates, messages and encoding of each commit are fixed here. node
# (24) runs derive-base.mjs. No collector, no transport and no other part of the kit is vendored, so nothing in a
# checkout can fetch a page.
#
# Prints "<tag> <commit id>" for each commit. Exit 0 when the ids equal manifest.json's (or there is no manifest beside
# this script); 1 when git or node fails, a file differs from the inventory, the project tree is not the one named, the
# base differs from the accepted tree in other paths than the four, a file of the base outside the rows' own table
# cites an evidence row, or the ids differ from the manifest's, and TARGET is then removed, so a rerun is not refused; 2 on a bad argument, an existing TARGET or a clone without its commits.
set -euo pipefail

refuse() {
  echo "make-repo: refused: $*" >&2
  exit 2
}
[ $# -eq 2 ] || [ $# -eq 3 ] || refuse "usage: make-repo.sh MOONALIZA_CLONE TARGET [RESEARCH_KIT_CLONE]"
CLONE=$1
TARGET=$2
[ -e "$TARGET" ] || [ -L "$TARGET" ] && refuse "target exists: $TARGET"
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
for f in derive-base.mjs check-closure.mjs research-kit.config.json calibration.gitignore; do
  [ -f "$HERE/$f" ] || refuse "no $HERE/$f"
done
SRC=$(cd -- "$CLONE" 2>/dev/null && pwd -P) || refuse "no clone directory: $CLONE"
RK=$(cd -- "${3:-$SRC/.build/research-kit-pin}" 2>/dev/null && pwd -P) || refuse "no Research Kit clone: ${3:-$SRC/.build/research-kit-pin}"
command -v node >/dev/null || refuse "node is not on PATH (derive-base.mjs needs it)"

unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
PROJECT=docs/research/2026-10-03-electron-fuses
PROJECT_SRC=4b682ec5b31c68a3f5ee6000b73dedeaec76cf14    # research: Electron fuses (the project's one commit)
ACCEPTED_SRC=01a8604fa9c60fae9ae906e1e949a3f2cadb07de   # the tree the accepted project is read from
PROJECT_TREE=f1dc051cff3ef8007a2a50e4ccbc8a888089db2b   # the project's tree at both
KIT_REV=fcde0e6c4e9ba585454f81262d695609ef0af474        # the Research Kit revision MoonAliza pins
INVENTORY=src/adapters/research-kit/runtime-inventory.json
# the runtime files the three commands load (their static and dynamic imports, read from the code at fcde0e6); the
# verdicts of preflight and handoff with these alone equal those of the whole runtime on the accepted project
VENDORED="bin/preflight.mjs bin/handoff.mjs bin/brief.mjs lib/brief.mjs lib/checks.mjs lib/core.mjs lib/corpus.mjs
lib/dimensions.mjs lib/gate.mjs lib/handoff.mjs lib/machine.mjs lib/preflight.mjs lib/prior.mjs lib/provenance.mjs
lib/quotes.mjs lib/release/json.mjs lib/render.mjs lib/scaffold.mjs lib/similarity.mjs"

for rev in "$PROJECT_SRC" "$ACCEPTED_SRC"; do
  git -C "$SRC" rev-parse --verify --quiet "$rev^{commit}" >/dev/null || refuse "$CLONE has no commit $rev (MoonAliza build/github-sign-in)"
done
# --git-dir, as MoonAliza's research-kit-source.mjs reads the pin: a broken pin clone must fail, not walk up into MoonAliza
if [ -d "$RK/.git" ]; then RKGIT="$RK/.git"; else RKGIT=$RK; fi
git --git-dir "$RKGIT" rev-parse --verify --quiet "$KIT_REV^{commit}" >/dev/null || refuse "$RK has no commit $KIT_REV (the Research Kit pin)"

export GIT_AUTHOR_NAME="Calibration Kit" GIT_AUTHOR_EMAIL="host-pack@calibration.invalid"
export GIT_COMMITTER_NAME="Calibration Kit" GIT_COMMITTER_EMAIL="host-pack@calibration.invalid"

mkdir -p -- "$(dirname -- "$TARGET")"
WORK=$(mktemp -d)
# TARGET did not exist (checked above): from here on, a failure removes what this run built
trap 'rm -rf -- "$TARGET" "$WORK"; echo "make-repo: failed; removed $TARGET" >&2' EXIT
git init -q --bare --object-format=sha1 -- "$TARGET"
REPO=$(cd -- "$TARGET" && pwd -P)
INDEX="$REPO/make-repo.index"

fail() {
  echo "make-repo: $*" >&2
  exit 1
}

for rev in "$PROJECT_SRC" "$ACCEPTED_SRC"; do
  [ "$(git -C "$SRC" rev-parse "$rev:$PROJECT")" = "$PROJECT_TREE" ] || fail "$rev:$PROJECT is not the tree $PROJECT_TREE"
done

# the project's objects: every tree and blob its tree reaches (no commit), copied from the clone
{ echo "$PROJECT_TREE"; git -C "$SRC" ls-tree -r -t -z "$PROJECT_TREE" | while IFS= read -r -d '' rec; do
    meta=${rec%%$'\t'*}; rest=${meta#* }
    [ "${rest%% *}" = commit ] || echo "${meta##* }"
  done; } | git -C "$SRC" pack-objects --stdout -q | git -C "$REPO" unpack-objects -q || fail "could not copy the project's objects"

# the vendored runtime: each file's blob at KIT_REV, checked against MoonAliza's reviewed inventory, then stored
git -C "$SRC" show "$ACCEPTED_SRC:$INVENTORY" > "$WORK/inventory.json" || fail "no $INVENTORY at $ACCEPTED_SRC"
rm -f -- "$INDEX"
GIT_INDEX_FILE=$INDEX git -C "$REPO" read-tree "$PROJECT_TREE"
mkdir -p "$WORK/kit"
for f in $VENDORED; do
  blob=$(git --git-dir "$RKGIT" rev-parse --verify --quiet "$KIT_REV:research-kit/$f") || fail "the pin has no research-kit/$f"
  git --git-dir "$RKGIT" cat-file blob "$blob" > "$WORK/kit/file"
  python3 -I - "$WORK/inventory.json" "$KIT_REV" "$f" "$WORK/kit/file" <<'PY' || fail "research-kit/$f differs from MoonAliza's inventory"
import hashlib, json, sys
inv, rev, path, file = sys.argv[1:5]
d = json.load(open(inv, encoding="utf-8"))
data = open(file, "rb").read()
want = [e for e in d["files"] if e["path"] == path]
sys.exit(0 if d["revision"] == rev and len(want) == 1 and want[0]["size"] == len(data) and want[0]["sha256"] == hashlib.sha256(data).hexdigest() else 1)
PY
  [ "$(git -C "$REPO" hash-object -w --no-filters -- "$WORK/kit/file")" = "$blob" ] || fail "research-kit/$f did not store as $blob"
  GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --add --cacheinfo "100644,$blob,research-kit/$f"
done
for f in check-closure.mjs research-kit.config.json calibration.gitignore; do
  blob=$(git -C "$REPO" hash-object -w --no-filters -- "$HERE/$f")
  GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --add --cacheinfo "100644,$blob,calibration/${f#calibration}"
done
REVIEWED=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)

# base0: the accepted project, with the review undone by derive-base.mjs, run with the whole runtime at KIT_REV (it
# reads the kit's extractor, lib/finding.mjs, which a checkout does not need), every runtime file checked as above
git --git-dir "$RKGIT" archive "$KIT_REV" research-kit | tar -xf - -C "$WORK/kit" || fail "could not export the pin's research-kit/"
python3 -I - "$WORK/inventory.json" "$WORK/kit/research-kit" <<'PY' || fail "the pin's runtime differs from MoonAliza's inventory"
import hashlib, json, os, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
root = sys.argv[2]
for e in d["files"]:
    data = open(os.path.join(root, *e["path"].split("/")), "rb").read()
    if (len(data), hashlib.sha256(data).hexdigest()) != (e["size"], e["sha256"]):
        sys.exit(1)
PY
mkdir "$WORK/project"
git -C "$REPO" -c core.autocrlf=false -c core.eol=lf archive "$REVIEWED" research | tar -xf - -C "$WORK/project" || fail "could not export the project"
node "$HERE/derive-base.mjs" "$WORK/project" "$WORK/kit/research-kit" || fail "derive-base.mjs failed"
for f in calibration/unknowns.json calibration/base-texts.json; do
  blob=$(git -C "$REPO" hash-object -w --no-filters -- "$WORK/project/$f")
  GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --add --cacheinfo "100644,$blob,$f"
done
ACCEPTED_TREE=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)
for f in research/DISCOVERY.md research/EVIDENCE.md research/MAP.md; do
  blob=$(git -C "$REPO" hash-object -w --no-filters -- "$WORK/project/$f")
  GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --cacheinfo "100644,$blob,$f"
done
[ ! -e "$WORK/project/research/BRIEF.md" ] || fail "derive-base.mjs left research/BRIEF.md"
printf '0 %s\tresearch/BRIEF.md\n' 0000000000000000000000000000000000000000 | GIT_INDEX_FILE=$INDEX git -C "$REPO" update-index --index-info
BASE_TREE=$(GIT_INDEX_FILE=$INDEX git -C "$REPO" write-tree)
rm -f -- "$INDEX"
# the base states no finding of the review: no file cites an evidence row but the rows' own table, the record of the
# collector's text the checker reads, and the vendored kit's code (whose comments name rows of other corpora)
CITING=$(git -C "$REPO" ls-tree -r -z "$BASE_TREE" | while IFS= read -r -d '' rec; do
    path=${rec#*$'\t'}; meta=${rec%%$'\t'*}
    case "$path" in research/EVIDENCE.md|calibration/base-texts.json|research-kit/*) continue ;; esac
    if git -C "$REPO" cat-file blob "${meta##* }" | grep -E 'E-[0-9][0-9]' >/dev/null; then printf '%s ' "$path"; fi
  done)
[ -z "$CITING" ] || fail "the base cites evidence rows outside research/EVIDENCE.md: $CITING"
CHANGED=$(git -C "$REPO" diff-tree -r --no-renames --name-status "$BASE_TREE" "$ACCEPTED_TREE" | tr '\t\n' ' ,')
[ "$CHANGED" = "A research/BRIEF.md,M research/DISCOVERY.md,M research/EVIDENCE.md,M research/MAP.md," ] || fail "base0..accepted0 is not the review alone: $CHANGED"

# commit TREE DATE MESSAGE: a root commit with this script's identity and date, unsigned, its message in UTF-8
commit() {
  GIT_AUTHOR_DATE=$2 GIT_COMMITTER_DATE=$2 git -C "$REPO" -c i18n.commitEncoding=UTF-8 \
    commit-tree --no-gpg-sign -m "$3" "$1"
}
BASE=$(commit "$BASE_TREE" "1767225600 +0000" \
  "base: the research project before its review (no brief, unknowns open, findings as collected, the map without its coverage notes), with the gate's kit runtime and checker")
ACCEPTED=$(commit "$ACCEPTED_TREE" "1767312000 +0000" \
  "accepted: the reviewed research project, with the gate's kit runtime and checker")

# plain refs: `git tag` turns into a signed annotated tag on a host with tag.gpgSign set
git -C "$REPO" update-ref refs/heads/base "$BASE"
git -C "$REPO" update-ref refs/heads/accepted "$ACCEPTED"
git -C "$REPO" update-ref refs/tags/base0 "$BASE"
git -C "$REPO" update-ref refs/tags/accepted0 "$ACCEPTED"
git -C "$REPO" symbolic-ref HEAD refs/heads/accepted
printf 'base0 %s\naccepted0 %s\n' "$BASE" "$ACCEPTED"

if [ -f "$HERE/manifest.json" ]; then
  python3 -I - "$HERE/manifest.json" "$BASE" "$ACCEPTED" <<'PY' || exit 1
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
base, accepted = sys.argv[2:4]
have = {"cases.gate.base": m["cases"]["gate"]["base"], "_accepted.commit": m["_accepted"]["commit"]}
want = {"cases.gate.base": base, "_accepted.commit": accepted}
bad = [f"{k}: manifest {have[k]}, built {v}" for k, v in want.items() if have[k] != v]
if bad:
    print("make-repo: the built ids differ from manifest.json (the pack's files changed since it was written):", file=sys.stderr)
    print("\n".join("  " + b for b in bad), file=sys.stderr)
    sys.exit(1)
print("make-repo: the ids equal manifest.json's", file=sys.stderr)
PY
fi
trap - EXIT
rm -rf -- "$WORK"
