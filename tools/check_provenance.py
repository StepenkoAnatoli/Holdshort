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
  3. merging the branch changes only `--permitted` path prefixes of the base (repeatable;
     empty = nothing may change). The question is asked of git, not read off the history:
     - not merged yet: the result of merging it into the base now (`git merge-tree
       --write-tree`, which touches no ref, index or worktree, and adds objects) against
       the base. Where the
       branch holds the whole base, that result is the branch itself. A merge that
       conflicts has no result to judge: fail-closed. So has a base that moved on under
       Git before 2.38, which cannot say: merge the base into the branch, or use a newer Git.
       So has one in a shallow clone, where git can take an older common commit for the
       merge's base, and says nothing: `git fetch --unshallow` first
     - merged: the merge commit on the base's first-parent line that took this branch's tip
       in, against its first parent. A base that was fast-forwarded to the branch, or that
       got it inside another branch, holds no such commit: fail-closed, and `--base` with
       the commit the branch was cut from judges it
     A merge that changes nothing is fail-closed too, never "no files changed": the work is
     absent, or the base has it already (a squash merge). So a task that may change
     nothing is never proved, only not refuted
  4. when `--worktree` is given, it must still exist and `git worktree list` must
     show it on exactly this branch (a removed post-merge worktree is fine —
     pass `--worktree ""` after cleanup and the ledger merge commit is checked
     instead when `--merge-commit` is given). Paths are compared with links resolved,
     as git lists them

Judged is what this merge changes. Work of the branch that the base took in by an earlier
merge, or by a squash merge the branch then went on from, is part of the base by then, and is
not judged again; nor is what a later commit of the branch took back. A base fast-forwarded to
another branch that held some of this one's commits looks, to git, like one this branch was cut
from: they are not judged either. The PROVED report names the two trees compared and, for a
merged branch, says that it holds only if the base was not fast-forwarded to that merge. `--base` with
the commit the branch was cut from covers all of the branch, and charges it with whatever it
merged from the base since.

`--repo` is best a checkout of the base: git takes the merge attributes (.gitattributes) for the
result from the checkout it runs in, as a real merge there does. A merge driver of the local
config (merge=ours, say), or a .gitattributes file git does not track, can so hide a change that
a merge elsewhere, on GitHub for one, would make.

`--base` and `--merge-commit` are each resolved once, to a commit, before any check:
an annotated tag is peeled to its commit; a name git can read two ways, a special
revision name (HEAD, FETCH_HEAD, ...) and a name that names no commit fail closed.

Exit 0 proven; 1 provenance violation (names the offending files/branch);
2 fail-closed (missing branch, a merge with no result to judge, a --base or --merge-commit git
can read two ways, that is special or that names no commit, unreadable git, bad args).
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
    # The objects as they are, not a local replacement (refs/replace), and attributes from the checkout, not from a
    # tree the caller's environment names: either can make another branch of the one that is judged.
    env = {k: v for k, v in os.environ.items() if k != "GIT_ATTR_SOURCE"} | {"GIT_NO_REPLACE_OBJECTS": "1"}
    try:
        return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, timeout=120)
    except OSError as e:
        raise FailClosed(f"git unavailable ({e})") from e
    except subprocess.TimeoutExpired as e:  # a merge driver can hang; a traceback's exit code 1 reads as a violation
        raise FailClosed(f"git {args[0]} did not finish within {e.timeout:g} s") from e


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


def _place(path) -> str:
    """A worktree's path as git lists it: absolute, links resolved (macOS's /tmp is one), case folded on Windows."""
    return os.path.normcase(os.path.realpath(path))


def _holds(repo: Path, commit: str, other: str) -> bool:
    """Whether `commit` is `other` or one of its ancestors."""
    found = _git(repo, "merge-base", "--is-ancestor", commit, other)
    if found.returncode not in (0, 1):
        raise FailClosed(f"history check failed (exit {found.returncode}): "
                         f"{found.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    return found.returncode == 0


MERGED = "the merge"  # how the judged merge of a merged branch is named in a report


def _merge_to_judge(repo: Path, base: str, tip: str, name: str, branch: str) -> tuple[str, str, str]:
    """(the tree or commit before the merge, the one after it, what they are) for the merge of `tip` into `base`;
    FailClosed when there is none to judge. `name` and `branch` are for the messages."""
    if _holds(repo, base, tip) and base != tip:
        return base, tip, f"{name} and the branch"
    cut = "give --base the commit the branch was cut from"
    if not _holds(repo, tip, base):
        # A cut history only loses paths between commits. What it still shows is true (each holds, above; the merge of
        # a merged branch, below), but the merge's base, and that neither holds the other, may not be.
        if _must(repo, "rev-parse", "--is-shallow-repository", what="shallow check").strip() != "false":
            raise FailClosed(f"{name!r} and {branch!r} have each gone on, and this clone's history is cut (shallow): "
                             f"what a merge would change cannot be told from it — run git fetch --unshallow")
        done = _git(repo, "merge-tree", "--write-tree", "-z", "--no-messages", base, tip)
        tree = done.stdout.split(b"\0")[0].decode("ascii", "replace").strip()
        if done.returncode == 0 and ti.OBJECT_ID.fullmatch(tree):
            return base, tree, f"{name} and the result of merging the branch into it"
        if done.returncode == 1:
            raise FailClosed(f"{branch!r} does not merge into {name!r} without conflicts: no result to judge — "
                             f"merge {name!r} into the branch and check again; if {name!r} already has the branch's "
                             f"work (a squash or rebase merge), {cut}")
        if done.returncode == 129:  # usage: --write-tree is not known
            raise FailClosed(f"{name!r} has moved on since {branch!r}, and only Git 2.38 or later can say what merging "
                             f"it would change — merge {name!r} into the branch, or use a newer Git")
        if done.returncode == 0:
            raise FailClosed(f"git merge-tree printed no tree for {branch!r} merged into {name!r}: a merge driver that "
                             f"prints does this")
        raise FailClosed(f"merge of {branch!r} into {name!r} failed (exit {done.returncode}): "
                         f"{done.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    line = _must(repo, "rev-list", "--first-parent", "--parents", base, what="base history").splitlines()
    since = set(_must(repo, "rev-list", "--ancestry-path", f"{tip}..{base}", what="base history").split())
    took = None
    for entry in line:  # newest first: the last one that holds the tip took it in
        commit, *parents = entry.split()
        if commit == tip:
            raise FailClosed(f"{branch!r} has no commit past base {name!r}: it holds no work, or the base was "
                             f"fast-forwarded to it, and then no commit says what it brought — {cut}")
        if commit not in since:
            break
        took = commit, parents
    if took is None or took[1][1:] != [tip]:
        raise FailClosed(f"base {name!r} got {branch!r} in a merge that is not of it alone, which does not say what it "
                         f"brought — {cut}")
    return took[1][0], took[0], f"{MERGED} {took[0][:12]} and its first parent"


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
    before, after, judged = _merge_to_judge(repo, base_sha, tip, base, branch)
    # diff-tree is plumbing: it reads none of the diff UI config `git diff` does (diff.renames, diff.relative,
    # diff.ignoreSubmodules), and names each path from the root wherever --repo is in the checkout. Under
    # diff.relative `git diff` in a subdirectory listed only the changes below it. --ignore-submodules=none overrides
    # a submodule's `ignore` in .gitmodules or .git/config, which every diff command honours: with `ignore = all` a
    # changed gitlink was left out, so a branch that moved a submodule outside --permitted was proved.
    # --no-renames keeps rename detection off (`git diff` turned it on through diff.renames): with it `--name-only`
    # listed only a renamed file's new path, so a file moved from outside --permitted to inside it was proved and the
    # deletion went unseen. Each side of a rename (or copy) is listed as its own path.
    touched = sorted(ti.git_records(_must(repo, "diff-tree", "-r", "-z", "--name-only", "--no-renames",
                                          "--ignore-submodules=none", before, after, what="diff", text=None)))
    offenders = [f for f in touched
                 if not any(f == p or f.startswith(p.rstrip("/") + "/") for p in permitted)]
    if offenders:
        raise Violation(f"{len(offenders)} file(s) outside permitted-effects "
                        f"{permitted}: {offenders[:10]} (between {judged})")
    if not touched:
        raise FailClosed(f"merging {branch!r} into {base!r} changes nothing: it holds no work, took its work back, or "
                         f"the base has it already (a squash merge) — to judge the branch itself, give --base the "
                         f"commit it was cut from")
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
    return {"task_id": task_id, "branch": branch, "base": base, "before": before, "after": after, "judged": judged,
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
    files = ", ".join(report["files"])
    _say(f"check_provenance: PROVED {report['branch']} touches only {args.permitted}: {files}")
    _say(f"check_provenance: compared {report['judged']}: {report['before'][:12]}..{report['after'][:12]}")
    if report["judged"].startswith(MERGED):  # git's history does not tell such a base from any other
        _say(f"check_provenance: note: if {report['base']} was fast-forwarded to a branch that made this merge, this "
             f"does not hold: check again with --base the commit the branch was cut from")
    return 0


if __name__ == "__main__":
    sys.exit(main())
