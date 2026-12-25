#!/usr/bin/env python3
"""Isolation-provenance check — does the delivered diff match its worktree+branch claim?

The reviewer's question (see skills/holdshort-review/references/isolation-provenance.md):
a worker that was supposed to own brief T in `sr/<id>/<slug>` must have produced a diff
that comes from THAT branch and touches ONLY permitted-effects paths. A diff that drifts
outside its provenance is either a scope violation (Gate 1 / Brief permitted-effects) or
evidence the work did not happen in the claimed isolation at all.

Checks, in order (first failure decides):
  1. task id valid (`tools/task_ids.py` format) and branch named exactly
     `sr/<task-id>/<slug>` with a non-empty slug
  2. branch exists in the repo (fail-closed when git is unreadable)
  3. the branch's own changes touch only `--permitted` path prefixes (repeatable; empty =
     nothing may change): those of its own (first-parent) line since it left the base,
     without what it took in by merging the base. The base may move on, with other
     workers' merges. Where the base already holds commits of the branch's line, the
     history does not say whose they are: the branch's, merged earlier, or the base's,
     which another branch's fast-forward put aside. Both readings are judged, and where
     only one is in scope the answer is fail-closed. A branch with no commit past the
     base is fail-closed too, never "no files changed": it holds no work, or the base
     was fast-forwarded to it
  4. when `--worktree` is given, it must still exist and `git worktree list` must
     show it on exactly this branch (a removed post-merge worktree is fine —
     pass `--worktree ""` after cleanup and the ledger merge commit is checked
     instead when `--merge-commit` is given). Paths are compared with links resolved,
     as git lists them

What the history cannot show: commits of the branch are not seen once the base, or the
branch, was fast-forwarded over them and the branch went on. `--base` with the commit the
branch was cut from (`base_commit`, which `tools/spawn_worker.py` prints and records) shows
them; it also charges the branch with whatever it merged from the base since.

`--base` and `--merge-commit` are each resolved once, to a commit, before any check:
an annotated tag is peeled to its commit; a name git can read two ways, a special
revision name (HEAD, FETCH_HEAD, ...) and a name that names no commit fail closed.

Exit 0 proven; 1 provenance violation (names the offending files/branch);
2 fail-closed (missing branch, a branch with nothing past the base, a --base or --merge-commit git can read two ways, that is
special or that names no commit, unreadable git, bad args).
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ti = _load("tids_prov", TOOLS / "task_ids.py")


class FailClosed(RuntimeError):
    pass


class Violation(RuntimeError):
    pass


# git's commit text (subjects, messages) is UTF-8 unless a repository says otherwise (i18n.logOutputEncoding).
# It is only ever looked up here, never compared, so an undecodable byte reads as U+FFFD instead of raising.
COMMIT_TEXT = {"encoding": "utf-8", "errors": "replace"}


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, timeout=120)
    except OSError as e:
        raise FailClosed(f"git unavailable ({e})") from e


def _must(repo: Path, *args: str, what: str, text: dict | None = ti.GIT_PATH_TEXT) -> str | bytes:
    """git's output decoded with `text`, or its raw bytes when `text` is None.

    `for-each-ref`, `diff-tree --name-only -z` and `worktree list` write ref names and paths as raw bytes: read as
    Python reads a path (task_ids.GIT_PATH_TEXT), a non-ASCII or non-UTF-8 name never fails to decode. The paths
    are taken as bytes and split on git's own terminator before they are decoded (task_ids.git_records,
    git_lines), so each compares exactly with the --permitted prefixes and --worktree it is checked against,
    whitespace at either end of a name included."""
    proc = _git(repo, *args)
    if proc.returncode != 0:
        raise FailClosed(f"{what} failed (exit {proc.returncode}): "
                         f"{proc.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    return proc.stdout if text is None else proc.stdout.decode(**text)


def _commit(repo: Path, name: str, what: str) -> str:
    """The commit `name` names, read once (task_ids.revision_commit: an annotated tag peeled to its commit);
    FailClosed when git could read it two ways, reads it outside refs/ (HEAD), or it names no commit."""
    try:
        return ti.revision_commit(name, lambda *args: _git(repo, *args))
    except ValueError as e:
        raise FailClosed(f"{what} {e}") from e


def _say(text: str = "", **kw) -> None:
    """print() that cannot crash on the console's encoding. Under an ASCII locale with Python's UTF-8 mode off
    (LC_ALL=C, PYTHONUTF8=0) stdout is ASCII, and a non-ASCII character raised UnicodeEncodeError out of print(),
    so the tool died with a traceback instead of returning its exit code. A line the stream can hold prints
    unchanged; one it cannot is written with backslash escapes for what it cannot hold."""
    stream = kw.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, getattr(stream, "errors", None) or "strict")
        except UnicodeEncodeError:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text, **kw)


def _own_changes(repo: Path, tip: str, held: set[str]) -> tuple[str, list[str]] | None:
    """(the commit the branch began at, the paths it changed), taking the commits in `held` for the base's: the
    branch began at the newest of them on its own first-parent line. None when there is none.

    Its line is cut at each merge of a commit of the base's, and each piece's net change is taken, so the base's work
    is not charged to it. The net change since the newest such merge is added: it shows a merge that dropped the
    base's work. A merge of anything else is a change like any other."""
    listed = _must(repo, "rev-list", "--first-parent", "--parents", tip, what="branch history")
    pieces, end, against = [], tip, ""
    for line in listed.splitlines():
        commit, *parents = line.split()
        if commit in held:
            pieces += [(commit, end), (against or commit, tip)]
            break
        if len(parents) > 1 and all(parent in held for parent in parents[1:]):
            pieces.append((commit, end))
            end, against = parents[0], against or parents[1]
    else:
        return None
    # diff-tree is plumbing: it reads none of the diff UI config `git diff` does (diff.renames, diff.relative,
    # diff.ignoreSubmodules), and names each path from the root wherever --repo is in the checkout. Under
    # diff.relative `git diff` in a subdirectory listed only the changes below it. --ignore-submodules=none overrides
    # a submodule's `ignore` in .gitmodules or .git/config, which every diff command honours: with `ignore = all` a
    # changed gitlink was left out, so a branch that moved a submodule outside --permitted was proved.
    # --no-renames keeps rename detection off (`git diff` turned it on through diff.renames): with it `--name-only`
    # listed only a renamed file's new path, so a file moved from outside --permitted to inside it was proved and the
    # deletion went unseen. Each side of a rename (or copy) is listed as its own path.
    touched: set[str] = set()
    for old, new in dict.fromkeys(pieces):
        if old != new:
            touched.update(ti.git_records(_must(repo, "diff-tree", "-r", "-z", "--name-only", "--no-renames",
                                                "--ignore-submodules=none", old, new, what="diff", text=None)))
    return commit, sorted(touched)


def _place(path) -> str:
    """A worktree's path as git lists it: absolute, links resolved (macOS's /tmp is one), case folded on Windows."""
    return os.path.normcase(os.path.realpath(path))


def expected_branch(task_id: str, slug: str) -> str:
    return ti.branch_for(task_id, slug)  # ValueError on bad id/slug -> caller maps


def check(repo: Path, *, task_id: str, branch: str, permitted: list[str],
          base: str = "main", worktree: str = "", merge_commit: str = "") -> dict:
    """Run checks 1-4. Returns the proof report; raises Violation or FailClosed."""
    try:
        slug = branch.split("/", 2)[2] if branch.count("/") == 2 else ""
        want = expected_branch(task_id, slug or "x")
    except ValueError as e:
        raise Violation(f"task id invalid: {e}") from e
    if branch != want or not slug:
        raise Violation(f"branch {branch!r} is not sr/<task-id>/<slug> for task {task_id!r} "
                        f"(want sr/{task_id}/<slug>)")
    # for-each-ref prints full ref names in a fixed format; `git branch --list` is human output, which a repository's
    # color.branch or color.ui (always) wraps in color escapes, so an existing branch read as absent. The pattern
    # also matches the refs below the branch: the name is compared exactly (task_ids.git_ref_names).
    refs = _must(repo, "for-each-ref", "--format=%(refname)", f"refs/heads/{branch}", what="branch lookup",
                 text=None)
    if branch not in ti.git_ref_names(refs):
        raise FailClosed(f"branch {branch!r} absent — nothing to prove provenance of")
    # Each name the caller gave is resolved once, to a commit, before any check uses it. git reads a short name as the
    # first ref of that name it finds, a file in its own directory and then tags before branches: a tag `main` at the
    # branch's tip stood in for the branch main, and the empty diff was PROVED. A name with two readings, a special
    # revision name (HEAD) and a name that names no commit fail closed; an annotated tag is peeled to its commit,
    # which `rev-parse --verify` alone left as the tag object, so a release tag at the base never equalled the
    # merge-base.
    base_sha = _commit(repo, base, "base")
    merge = _commit(repo, merge_commit, "merge commit") if merge_commit else ""
    # The branch's own ref: git resolves a short name to refs/tags/<name> before refs/heads/<name>, so a tag named as
    # the branch stood in for it.
    tip = _must(repo, "rev-parse", "--verify", f"refs/heads/{branch}", what="branch resolve").strip()
    # Read twice: with only the base's own (first-parent) line for the base's, and with every commit it holds.
    line = set(_must(repo, "rev-list", "--first-parent", base_sha, what="base history").split())
    held = set(_must(repo, "rev-list", base_sha, what="base history").split())
    wide, narrow = _own_changes(repo, tip, line), _own_changes(repo, tip, held)
    if wide is None or narrow is None:
        raise FailClosed(f"{branch!r} holds no commit of base {base!r}'s own line — nothing says where it began")
    fork, touched = wide
    if fork == tip:
        raise FailClosed(f"{branch!r} has no commit past base {base!r}: it holds no work, or the base was "
                         f"fast-forwarded to it, which hides where it began — give --base the commit it was cut from "
                         f"(spawn_worker's base_commit) or, if it merged the base since, the base's commit from "
                         f"before the fast-forward")

    def outside(paths: list[str]) -> list[str]:
        return [f for f in paths if not any(f == p or f.startswith(p.rstrip("/") + "/") for p in permitted)]
    # A branch the base holds whole has only the wide reading.
    offenders = outside(narrow[1]) or (outside(touched) if tip in held else [])
    if offenders:
        raise Violation(f"{len(offenders)} file(s) outside permitted-effects "
                        f"{permitted}: {offenders[:10]} (branch {fork[:12]}..{tip[:12]})")
    unsettled = outside(touched)
    if unsettled:
        raise FailClosed(f"{len(unsettled)} file(s) outside permitted-effects {permitted}: {unsettled[:10]}, changed "
                         f"on {branch!r}'s line in {fork[:12]}..{narrow[0][:12]}, which base {base!r} already holds: "
                         f"merged from the branch earlier, or the base's own — give --base the commit the branch was "
                         f"cut from (spawn_worker's base_commit)")
    touched = sorted({*touched, *narrow[1]})
    if worktree:
        # plain `--porcelain` (no `-z`, which older Git releases reject), parsed line by line as
        # host_dry_run.py and guard_launch.py do: an unparsed worktree can only fail the claim
        listed = _must(repo, "worktree", "list", "--porcelain", what="worktree list", text=None)
        here = {}
        current = None
        for line in ti.git_lines(listed):
            if line.startswith("worktree "):
                current = _place(line[9:])
                here[current] = None
            elif line.startswith("branch ") and current is not None:
                here[current] = line[7:]
        claimed = _place(worktree)
        if claimed not in here:
            raise Violation(f"worktree {worktree!r} not listed on this checkout")
        if here[claimed] != f"refs/heads/{branch}":
            raise Violation(f"worktree {worktree!r} is not on {branch!r}")
    if merge_commit:
        msg = _must(repo, "log", "-1", "--pretty=%H %s", merge, what="merge lookup", text=COMMIT_TEXT)
        if tip not in _must(repo, "log", "--pretty=%H", merge, what="merge history"):
            raise Violation(f"merge commit {merge_commit!r} does not contain {branch!r}")
    return {"task_id": task_id, "branch": branch, "base": base, "fork": fork, "tip": tip,
            "files": touched, "worktree": worktree or None,
            "merge_commit": merge_commit or None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Prove a diff matches its worktree+branch provenance.")
    ap.add_argument("--repo", type=Path, required=True)
    ap.add_argument("--task-id", required=True)
    ap.add_argument("--branch", required=True)
    ap.add_argument("--permitted", action="append", default=[], metavar="PATH-PREFIX")
    ap.add_argument("--base", default="main")
    ap.add_argument("--worktree", default="")
    ap.add_argument("--merge-commit", default="")
    args = ap.parse_args(argv)
    try:
        report = check(args.repo, task_id=args.task_id, branch=args.branch,
                       permitted=args.permitted, base=args.base,
                       worktree=args.worktree, merge_commit=args.merge_commit)
    except Violation as e:
        print(f"check_provenance: VIOLATION — {e}", file=sys.stderr)
        return 1
    except FailClosed as e:
        print(f"check_provenance: FAIL-CLOSED — {e}", file=sys.stderr)
        return 2
    files = ", ".join(report["files"]) if report["files"] else "(no files changed)"
    _say(f"check_provenance: PROVED {report['branch']} touches only {args.permitted}: {files}")
    _say(f"check_provenance: the branch is {report['fork'][:12]}..{report['tip'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
