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
       --write-tree` in a repository of its own, so the merge adds nothing to --repo) against the base.
       Where the branch holds the whole base, that result is the branch itself. A merge that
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
from: they are not judged either. The PROVED report names the two trees compared (the
result of a merge made here is not kept) and, for a
merged branch, says that it holds only if the base was not fast-forwarded to that merge. `--base` with
the commit the branch was cut from covers all of the branch, and charges it with whatever it
merged from the base since.

The merge is made in an empty repository of its own, in a temporary directory: no config, merge
driver or attributes of this machine or of --repo's `.git` take part, only the .gitattributes files
the base tracks. So it is the merge a clone without any setup makes; one that a configured driver
would make clean is a conflict here, or has that driver's paths merged as text. (Exception: a
.gitattributes that gives itself another working-tree-encoding is read as it is stored.) A submodule
moved on both sides is a conflict, as in a fresh clone. A check that a signal kills in the merge can
leave its small check-provenance-* directory behind. A repository whose alternates are more than
five deep fails closed. --repo is judged whatever GIT_DIR and its like
say, and one with grafts (info/grafts) fails closed. A pre-receive hook is refused; an update hook
is not, but the branches have not moved there yet, so the check would judge the old tip.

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
import stat
import subprocess
import sys
import tempfile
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


# What the caller's environment (a git hook's, say) can put in place of --repo's own: each is dropped.
NOT_OF_THE_REPO = frozenset((
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_PREFIX",  # another repository
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",  # other objects: git reads some without checking ids
    "GIT_GRAFT_FILE", "GIT_REPLACE_REF_BASE",  # other parents, other objects
    "GIT_SHALLOW_FILE",  # another cut of the history, or the sign that it is cut taken away
    "GIT_REFERENCE_BACKEND",  # other refs
    "GIT_TEST_COMMIT_GRAPH",  # git's own test switch: it overrides core.commitGraph
))
# Config, GIT_CONFIG_* included, is the user's as in any git command (safe.directory often comes that way): the commands
# run in --repo read history, trees and refs, which no other setting changes. The one that merges reads none
# (_merge_tree). core.commitGraph: the graph is a cache of commits' parents, believed unchecked.
SETTINGS = ("-c", "core.commitGraph=false", "-c", "core.useReplaceRefs=false")


def _git(repo: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    if env is None:
        env = {k: v for k, v in os.environ.items() if k.upper() not in NOT_OF_THE_REPO}
    env = env | {"GIT_NO_REPLACE_OBJECTS": "1"}  # the objects as they are, not a local replacement (refs/replace)
    try:
        return subprocess.run(["git", *SETTINGS, *args], cwd=repo, env=env, capture_output=True, timeout=120)
    except OSError as e:
        raise FailClosed(f"git unavailable ({e})") from e
    except subprocess.TimeoutExpired as e:  # a traceback's exit code 1 reads as a violation
        raise FailClosed(f"git {args[0]} did not finish within {e.timeout:g} s") from e


def _must(repo: Path, *args: str, what: str, text: dict | None = ti.GIT_PATH_TEXT,
          env: dict | None = None) -> str | bytes:
    """git's output decoded with `text`, or its raw bytes when `text` is None.

    `for-each-ref`, `diff-tree --name-only -z` and `worktree list` write ref names and paths as raw bytes: read as
    Python reads a path (task_ids.GIT_PATH_TEXT), a non-ASCII or non-UTF-8 name never fails to decode. The paths
    are taken as bytes and split on git's own terminator before they are decoded (task_ids.git_records,
    git_lines), so each compares exactly with the --permitted prefixes and --worktree it is checked against,
    whitespace at either end of a name included."""
    proc = _git(repo, *args, env=env)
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


def _same_place(a, b) -> bool | None:
    """Whether two paths name one directory, asked of the file system: links are followed, and a case-sensitive
    directory on Windows can hold both `Worker` and `worker`. One that is gone is none; where one may not be looked
    at, the answer is None."""
    try:
        return os.path.samefile(a, b)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None


def _refuse_grafts(repo: Path) -> None:
    """FailClosed where the repository has grafts (info/grafts): git then shows commits with parents they do not have,
    and no setting makes it stop."""
    path = Path(repo, ti.git_path(_must(repo, "rev-parse", "--git-path", "info/grafts", what="grafts lookup",
                                        text=None)))
    try:
        lines = [line.strip() for line in path.read_bytes().splitlines()]
    except FileNotFoundError:
        return
    except OSError as e:
        raise FailClosed(f"{path} cannot be read ({e}): whether the history is the real one is unknown") from e
    if any(line and not line.startswith(b"#") for line in lines):
        raise FailClosed(f"{path} gives commits other parents than they have: move it away and check again")


def _changed(repo: Path, before: str, after: str, env: dict | None = None) -> bytes:
    """The paths that differ between two trees or commits, NUL-terminated."""
    # diff-tree is plumbing: it reads none of the diff UI config `git diff` does (diff.renames, diff.relative,
    # diff.ignoreSubmodules), and names each path from the root wherever --repo is in the checkout. Under
    # diff.relative `git diff` in a subdirectory listed only the changes below it. --ignore-submodules=none overrides
    # a submodule's `ignore` in .gitmodules or .git/config, which every diff command honours: with `ignore = all` a
    # changed gitlink was left out, so a branch that moved a submodule outside --permitted was proved.
    # --no-renames keeps rename detection off (`git diff` turned it on through diff.renames): with it `--name-only`
    # listed only a renamed file's new path, so a file moved from outside --permitted to inside it was proved and the
    # deletion went unseen. Each side of a rename (or copy) is listed as its own path.
    return _must(repo, "diff-tree", "-r", "-z", "--name-only", "--no-renames", "--ignore-submodules=none", before,
                 after, what="diff", text=None, env=env)


def _tree_id(merged: subprocess.CompletedProcess) -> str:
    return merged.stdout.split(b"\0")[0].decode("ascii", "replace").strip()


def _merge_tree(repo: Path, base: str, tip: str) -> tuple[subprocess.CompletedProcess, bytes | None]:
    """`git merge-tree` of the two commits as a repository with nothing but their history would do it, and what its
    result changes in `base` (_changed), None without one. It runs in a repository made for it and then removed,
    without the user's, the system's or --repo's config (merge drivers, rename settings), attributes or replacements.
    That one borrows --repo's objects, writes the result into its own, and has the .gitattributes files `base` tracks,
    which a merge done on a checkout of `base` obeys."""
    objects = os.path.realpath(Path(repo, ti.git_path(_must(repo, "rev-parse", "--git-path", "objects",
                                                          what="object directory lookup", text=None))))
    # --full-tree: from a subdirectory, git lists that one alone, its names cut.
    listed = _must(repo, "ls-tree", "-r", "-z", "--full-tree", base, what="base's attributes lookup",
                   text=None).split(b"\0")
    # git reads the attributes of a directory through a link the base has there; none is made here.
    links = {name for about, _, name in (entry.partition(b"\t") for entry in listed) if about.startswith(b"120")}
    for name in _must(repo, "ls-tree", "-r", "-z", "--name-only", "--full-tree", tip, what="branch's files lookup",
                      text=None).split(b"\0") if links else ():
        parts = name.split(b"/")
        if any(b"/".join(parts[:n]) in links for n in range(1, len(parts))):
            raise FailClosed(f"the branch has {name!r} where the base has a link to a directory: merge the base into "
                             f"the branch and check again")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") or k.upper() == "GIT_EXEC_PATH"}
    try:
        with tempfile.TemporaryDirectory(prefix="check-provenance-", ignore_cleanup_errors=True) as made:
            made = os.path.realpath(made)  # git runs in it: a relative TMPDIR would name another place from there
            home, work = Path(made, "home"), Path(made, "work")
            home.mkdir()
            (home / "config").touch()
            env |= {"HOME": str(home), "XDG_CONFIG_HOME": str(home), "GIT_CONFIG_GLOBAL": str(home / "config"),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1"}
            kind = "sha1" if len(base) == 40 else "sha256"
            done = _git(home, "init", "-q", "--template=", f"--object-format={kind}", str(work), env=env)
            if done.returncode != 0:
                return done, None
            quoted = os.fsencode(objects.replace("\\", "/") if os.name == "nt" else objects)
            for plain, escaped in ((b"\\", b"\\\\"), (b'"', b'\\"'), (b"\n", b"\\n")):
                quoted = quoted.replace(plain, escaped)
            (work / ".git" / "objects" / "info").mkdir(exist_ok=True)
            (work / ".git" / "objects" / "info" / "alternates").write_bytes(b'"' + quoted + b'"\n')
            for entry in listed:
                about, _, name = entry.partition(b"\t")
                parts = name.split(b"/")
                if parts[-1] != b".gitattributes" or not about.startswith(b"100"):  # git obeys no symlink there
                    continue
                if any(part.lower() in (b"", b".", b"..", b".git") or os.name == "nt" and set(part) & set(b"\\:")
                       for part in parts):
                    raise FailClosed(f"{name!r} in the base is no path a checkout can have")
                file = Path(work, *(part.decode(**ti.GIT_PATH_TEXT) for part in parts))
                file.parent.mkdir(parents=True, exist_ok=True)
                with open(file, "xb") as f:
                    f.write(_must(repo, "cat-file", "blob", about.split()[2].decode("ascii"), what=f"{name!r} lookup",
                                  text=None))
            env |= {"GIT_DIR": str(work / ".git"), "GIT_WORK_TREE": str(work)}
            # A tree that is missing (a partial clone's) is an empty one to some Gits, without a word: those the merge
            # reads are looked for first, of the merge's base, or of all history where several are merged into one.
            bases = _git(work, "merge-base", "--all", base, tip, env=env).stdout.decode("ascii", "replace").split()
            read = ["--no-walk", base, tip, *bases] if len(bases) < 2 else [base, tip]
            there = _git(work, "rev-list", "--objects", "--quiet", "--filter=blob:none", *read, env=env)
            if there.returncode != 0:
                return there, None
            done = _git(work, "merge-tree", "--write-tree", "-z", "--no-messages", base, tip, env=env)
            clean = done.returncode == 0 and ti.OBJECT_ID.fullmatch(_tree_id(done))
            return done, _changed(work, base, _tree_id(done), env) if clean else None
    except (OSError, ValueError) as e:
        raise FailClosed(f"no clean repository to merge in could be made ({e})") from e


def _holds(repo: Path, commit: str, other: str) -> bool:
    """Whether `commit` is `other` or one of its ancestors."""
    found = _git(repo, "merge-base", "--is-ancestor", commit, other)
    if found.returncode not in (0, 1):
        raise FailClosed(f"history check failed (exit {found.returncode}): "
                         f"{found.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    return found.returncode == 0


MERGED = "the merge"  # how the judged merge of a merged branch is named in a report


def _merge_to_judge(repo: Path, base: str, tip: str, name: str, branch: str) -> tuple[str, str, str, bytes]:
    """(the tree or commit before the merge, the one after it, what they are, _changed() of the two) for the merge of
    `tip` into `base`; FailClosed when there is none to judge. `name` and `branch` are for the messages."""
    if _holds(repo, base, tip) and base != tip:
        return base, tip, f"{name} and the branch", _changed(repo, base, tip)
    cut = "give --base the commit the branch was cut from"
    if not _holds(repo, tip, base):
        # A cut history only loses paths between commits. What it still shows is true (each holds, above; the merge of
        # a merged branch, below), but the merge's base, and that neither holds the other, may not be.
        if _must(repo, "rev-parse", "--is-shallow-repository", what="shallow check").strip() != "false":
            raise FailClosed(f"{name!r} and {branch!r} have each gone on, and this clone's history is cut (shallow): "
                             f"what a merge would change cannot be told from it — run git fetch --unshallow")
        done, changed = _merge_tree(repo, base, tip)
        if changed is not None:
            return base, _tree_id(done), f"{name} and the result of merging the branch into it", changed
        if done.returncode == 1:
            raise FailClosed(f"{branch!r} does not merge into {name!r} without conflicts: no result to judge — "
                             f"merge {name!r} into the branch and check again; if {name!r} already has the branch's "
                             f"work (a squash or rebase merge), {cut}")
        if done.returncode == 129:  # usage: --write-tree is not known
            raise FailClosed(f"{name!r} has moved on since {branch!r}, and only Git 2.38 or later can say what merging "
                             f"it would change — merge {name!r} into the branch, or use a newer Git")
        partial = _git(repo, "config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$")
        raise FailClosed(f"merge of {branch!r} into {name!r} gave no result (exit {done.returncode}): "
                         f"{done.stderr.decode(**ti.GIT_PATH_TEXT).strip()}"
                         + (" — a partial clone that lacks objects has to fetch them first"
                            if partial.returncode == 0 else ""))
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
    return took[1][0], took[0], f"{MERGED} {took[0][:12]} and its first parent", _changed(repo, took[1][0], took[0])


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
    if "GIT_QUARANTINE_PATH" in os.environ:
        raise FailClosed("run by a pre-receive hook: the pushed commits are not in the repository yet, nor are the "
                         "branches moved — check once the push is in")
    _refuse_grafts(repo)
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
    before, after, judged, changed = _merge_to_judge(repo, base_sha, tip, base, branch)
    touched = sorted(ti.git_records(changed))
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
        try:
            there = stat.S_ISDIR(os.stat(worktree).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            there = False
        except OSError as e:
            raise FailClosed(f"worktree {worktree!r} cannot be looked at ({e})") from e
        if not there:
            raise Violation(f"worktree {worktree!r} does not exist")
        # plain `--porcelain` (no `-z`, which older Git releases reject), parsed line by line as
        # host_dry_run.py and guard_launch.py do: an unparsed worktree can only fail the claim
        listed = _must(repo, "worktree", "list", "--porcelain", what="worktree list", text=None)
        here = []  # the branch, or None, of each listed worktree that is the claimed one
        current, unseen = False, []
        for line in ti.git_lines(listed):
            if line.startswith("worktree "):
                current = _same_place(line[9:], worktree)
                here += [None] if current else []
                unseen += [line[9:]] if current is None else []
            elif line.startswith("branch ") and current:
                here[-1] = line[7:]
        if not here and unseen:
            raise FailClosed(f"worktree {worktree!r} is none of those git lists that can be looked at, but it may be "
                             f"one that cannot: {unseen[:10]}")
        if not here:
            raise Violation(f"worktree {worktree!r} not listed on this checkout")
        if len(here) > 1:  # a link stands where one was removed
            raise FailClosed(f"git lists {len(here)} worktrees at {worktree!r}: run git worktree prune, or remove the "
                             f"link that stands for one of them, and check again")
        if here != [f"refs/heads/{branch}"]:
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
