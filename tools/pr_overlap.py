#!/usr/bin/env python3
"""Which open branches change the same files, and which of them would conflict?

Why this exists: Holdshort is developed by many coding agents at once, one branch
or worktree each. On 18 December 2026 fourteen pull requests were open together;
seven of them edited tools/run_regression.py and seven the CI workflow. Each agent
saw only its own branch, so a clash surfaced only when the second PR tried to
merge. Multi-agent tools such as Orca show every agent's changes side by side to
avoid this. This tool does the same job for plain git branches, locally: the idea
is taken from those tools, with no code copied from them.

For each branch it works out the branch's own changes:

  * a branch whose tip contains another listed branch is STACKED on it, and its own
    changes are the files changed since that branch's tip (the closest one, when
    several listed branches are below it);
  * any other branch's own changes are the files changed since its merge-base with
    --base.

Then, for every pair of branches that are not in one stack, it reports the files
both change. Two branches that carry the same unmerged commits without one
containing the other's tip (a stack whose lower branch moved on, or two branches
cut from one unmerged branch) are listed as DIVERGED, and for that pair the shared
commits are left out: they are one change, not two. For each overlapping pair it
asks git whether merging both would conflict (`git merge-tree --write-tree`, git
2.38 or later). Only files both branches change count as the pair's clash; a file
that changed in base since one of them was cut is that branch's own conflict with
the base, which is checked for every branch on its own. When git cannot answer,
the result is reported as unknown, never as clean. Files that three or more branches each change are listed as hot spots, where
merge order matters most.

What it does not do: it reads no pull request from GitHub (fetch the heads first,
see docs/PR_OVERLAP.md), it predicts textual conflicts only (two clean merges can
still break each other's tests), and it decides no merge order.

Side effects: it moves no ref and touches no worktree or index. `git merge-tree`
may store the merged tree's objects in the object database, unreferenced, where
`git gc` later removes them.

Exit codes:
  0  report printed (with --fail-on-conflict: and nothing conflicts or is unknown)
  1  --fail-on-conflict and a pair, or a branch on its own, conflicts
  2  --fail-on-conflict, no known conflict, but a merge could not be checked
     (unknown is not a pass)
  3  usage error: not a git repository, an unknown ref, or no merge-base
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

EXIT_OK, EXIT_CONFLICT, EXIT_UNKNOWN, EXIT_USAGE = 0, 1, 2, 3
CLEAN, CONFLICT, UNKNOWN = "clean", "conflict", "unknown"
_OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")  # SHA-1 or SHA-256


class UsageError(Exception):
    """A question this tool cannot answer from the given repository and refs."""


@dataclass
class Branch:
    name: str
    sha: str
    stacked_on: str | None = None     # name of the listed branch directly below
    own_base: str = ""                # commit the branch's own changes are counted from
    files: list[str] = field(default_factory=list)
    same_as: str | None = None        # another listed name at the identical commit
    base_merge: str = UNKNOWN         # merging this branch alone into base
    base_conflicted: list[str] = field(default_factory=list)
    base_reason: str = ""


@dataclass
class Pair:
    a: str
    b: str
    shared: list[str]
    merge: str                        # CLEAN, CONFLICT or UNKNOWN
    conflicted: list[str]
    reason: str = ""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def resolve(repo: Path, ref: str) -> str:
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        raise UsageError(f"not a commit in {repo}: {ref!r}")
    return sha


def expand_glob(repo: Path, pattern: str) -> list[str]:
    proc = _git(repo, "for-each-ref", "--format=%(refname:short)", pattern)
    if proc.returncode != 0:
        raise UsageError(f"cannot list refs matching {pattern!r}: {proc.stderr.strip()}")
    return [line for line in proc.stdout.splitlines() if line]


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    proc = _git(repo, "merge-base", "--is-ancestor", older, newer)
    if proc.returncode not in (0, 1):
        raise UsageError(f"cannot compare {older[:12]} and {newer[:12]}: {proc.stderr.strip()}")
    return proc.returncode == 0


def merge_base(repo: Path, a: str, b: str) -> str:
    proc = _git(repo, "merge-base", a, b)
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        raise UsageError(f"no merge-base for {a[:12]} and {b[:12]}; a shallow clone may "
                         "need a deeper fetch (git fetch --depth=200 ...)")
    return sha


def changed_files(repo: Path, since: str, tip: str) -> list[str]:
    # --no-renames: a rename counts as both of its paths, so a branch that moves a file
    # overlaps a branch that edits it under the old name.
    proc = _git(repo, "diff", "--name-only", "-z", "--no-renames", since, tip, "--")
    if proc.returncode != 0:
        raise UsageError(f"cannot diff {since[:12]}..{tip[:12]}: {proc.stderr.strip()}")
    return sorted(p for p in proc.stdout.split("\0") if p)


def commits_between(repo: Path, older: str, newer: str) -> int:
    proc = _git(repo, "rev-list", "--count", f"{older}..{newer}")
    return int(proc.stdout.strip() or 0)


def simulate_merge(repo: Path, a: str, b: str) -> tuple[str, list[str], str]:
    """(CLEAN|CONFLICT|UNKNOWN, conflicted paths, reason) for merging b into a.

    git merge-tree exits 1 both for a conflict and for some errors (an object it cannot
    read), so a conflict is believed only when the output starts with the merged tree's
    id. Anything else is UNKNOWN. -z keeps paths unquoted, spaces and all."""
    proc = _git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", a, b)
    fields = proc.stdout.split("\0")
    if proc.returncode in (0, 1) and _OBJECT_ID.fullmatch(fields[0]):
        if proc.returncode == 0:
            return CLEAN, [], ""
        return CONFLICT, sorted({f for f in fields[1:] if f}), ""
    reason = (proc.stderr.strip().splitlines() or [f"git merge-tree exited {proc.returncode}"])[0]
    return UNKNOWN, [], reason


def analyse(repo: Path, base_ref: str, refs: list[str], merge=simulate_merge) -> dict:
    if _git(repo, "rev-parse", "--git-dir").returncode != 0:
        raise UsageError(f"not a git repository: {repo}")
    base = resolve(repo, base_ref)
    names = list(dict.fromkeys(refs))  # keep order, drop repeats
    if len(names) < 2:
        raise UsageError("give at least two branches to compare")
    branches = [Branch(name=n, sha=resolve(repo, n)) for n in names]

    first_at = {}
    for b in branches:
        if b.sha in first_at:
            b.same_as = first_at[b.sha]
        else:
            first_at[b.sha] = b.name

    counts: dict[str, int] = {}

    def depth(commit: str) -> int:
        """Commits between base and `commit`; 0 for a commit already in base."""
        if commit not in counts:
            counts[commit] = commits_between(repo, base, commit)
        return counts[commit]

    def closest(candidates: list[str]) -> str:
        # Every candidate is an ancestor of the branch, so the deepest one is the nearest.
        # On a tie (all in base) the first, the branch's merge-base with base, wins.
        return max(candidates, key=depth)

    in_base = {b.sha: is_ancestor(repo, b.sha, base) for b in branches}

    # Stacking: the closest listed branch whose tip this branch contains, ignoring
    # branches already contained in base (those add nothing of their own).
    for b in branches:
        base_fork = merge_base(repo, base, b.sha)
        below = [o for o in branches
                 if o.sha != b.sha and o.same_as is None and not in_base[o.sha]
                 and is_ancestor(repo, o.sha, b.sha)]
        if below:
            lower = max(below, key=lambda o: depth(o.sha))
            b.stacked_on = lower.name
            b.own_base = closest([base_fork, lower.sha])
        else:
            b.own_base = base_fork
        b.files = [] if b.same_as else changed_files(repo, b.own_base, b.sha)
        if not b.same_as:
            b.base_merge, b.base_conflicted, b.base_reason = merge(repo, base, b.sha)

    def in_one_stack(x: Branch, y: Branch) -> bool:
        return x.sha == y.sha or is_ancestor(repo, x.sha, y.sha) or is_ancestor(repo, y.sha, x.sha)

    pairs, diverged = [], []
    for x, y in combinations(branches, 2):
        if x.same_as or y.same_as or in_one_stack(x, y):
            continue
        # Commits both branches carry but base does not (a stack whose lower branch moved
        # on, or two branches cut from one unmerged branch) are the same change on both
        # sides, so they are counted from the newest such shared commit instead.
        fork = merge_base(repo, x.sha, y.sha)
        x_files, y_files = x.files, y.files
        if not is_ancestor(repo, fork, base):
            diverged.append([x.name, y.name])
            if closest([x.own_base, fork]) != x.own_base:
                x_files = changed_files(repo, fork, x.sha)
            if closest([y.own_base, fork]) != y.own_base:
                y_files = changed_files(repo, fork, y.sha)
        shared = sorted(set(x_files) & set(y_files))
        if not shared:
            continue
        state, conflicted, reason = merge(repo, x.sha, y.sha)
        if state == CONFLICT:
            # merge-tree merges from the two branches' own merge-base, so a file that
            # changed in base since one of them was cut can conflict too. Only the files
            # both branches change are this pair's clash; the rest show up as that
            # branch's conflict with the base.
            conflicted = [f for f in conflicted if f in shared]
            if not conflicted:
                state = CLEAN
        pairs.append(Pair(x.name, y.name, shared, state, conflicted, reason))

    # A hot spot is a file that several branches each change on their own, so only the
    # overlapping pairs count: a commit two branches merely carry is not two changes.
    touched: dict[str, set[str]] = {}
    for p in pairs:
        for f in p.shared:
            touched.setdefault(f, set()).update((p.a, p.b))
    order = {b.name: i for i, b in enumerate(branches)}

    return {
        "base": {"ref": base_ref, "sha": base},
        "branches": [{"name": b.name, "sha": b.sha, "stacked_on": b.stacked_on,
                      "same_as": b.same_as, "files": b.files,
                      "base_merge": None if b.same_as else b.base_merge,
                      "base_conflicted": b.base_conflicted, "base_reason": b.base_reason}
                     for b in branches],
        "pairs": [{"a": p.a, "b": p.b, "shared": p.shared, "merge": p.merge,
                   "conflicted": p.conflicted, "reason": p.reason} for p in pairs],
        "diverged": diverged,
        "touched_by": {f: sorted(who, key=order.get) for f, who in sorted(touched.items())},
    }


def hot_files(report: dict, threshold: int) -> dict[str, list[str]]:
    return {f: who for f, who in report["touched_by"].items() if len(who) >= threshold}


def exit_code(report: dict, fail_on_conflict: bool) -> int:
    if not fail_on_conflict:
        return EXIT_OK
    states = {p["merge"] for p in report["pairs"]}
    states |= {b["base_merge"] for b in report["branches"] if b["base_merge"]}
    if CONFLICT in states:
        return EXIT_CONFLICT
    if UNKNOWN in states:
        return EXIT_UNKNOWN
    return EXIT_OK


def render(report: dict, hot_threshold: int, max_lines: int = 0) -> str:
    """Plain-text report. max_lines > 0 caps each file list; --json always has them all."""

    def capped(lines: list[str], indent: str) -> list[str]:
        if max_lines <= 0 or len(lines) <= max_lines:
            return lines
        return lines[:max_lines] + [f"{indent}... and {len(lines) - max_lines} more (--json lists all)"]

    out = [f"Base: {report['base']['ref']} ({report['base']['sha'][:12]})",
           f"Branches compared: {len(report['branches'])}"]
    for b in report["branches"]:
        if b["same_as"]:
            out.append(f"  {b['name']}: same commit as {b['same_as']}, compared once")
        elif not b["files"]:
            out.append(f"  {b['name']}: no changes of its own (already in its base)")
    stacked = [b for b in report["branches"] if b["stacked_on"]]
    if stacked:
        out.append("Stacked (merge the lower branch first):")
        out += [f"  {b['name']} is stacked on {b['stacked_on']}" for b in stacked]

    against_base = [b for b in report["branches"] if b["base_merge"] in (CONFLICT, UNKNOWN)]
    if against_base:
        out.append("Already conflict with the base on their own (rebase these first):")
        for b in against_base:
            if b["base_merge"] == CONFLICT:
                out.append(f"  {b['name']}: CONFLICT in " + ", ".join(b["base_conflicted"]))
            else:
                out.append(f"  {b['name']}: merge result UNKNOWN ({b['base_reason']})")

    if report["diverged"]:
        out.append("Share commits the base lacks, but neither contains the other's tip "
                   "(a lower branch moved on or was rewritten; rebase the upper one):")
        out += [f"  {a} and {b}" for a, b in report["diverged"]]

    pairs = report["pairs"]
    if not pairs:
        out.append("No two independent branches change the same file.")
    else:
        conflicts = sum(p["merge"] == CONFLICT for p in pairs)
        unknown = sum(p["merge"] == UNKNOWN for p in pairs)
        out.append(f"Branch pairs that change the same files: {len(pairs)} "
                   f"({conflicts} would conflict, {unknown} unknown)")
        for p in pairs:
            n = len(p["shared"])
            head = f"  {p['a']} + {p['b']}: {n} shared file{'s' if n != 1 else ''}"
            if p["merge"] == CONFLICT:
                head += " - CONFLICT in " + ", ".join(p["conflicted"] or ["(paths not reported)"])
            elif p["merge"] == CLEAN:
                head += " - merges cleanly"
            else:
                head += f" - merge result UNKNOWN ({p['reason']})"
            out.append(head)
            out += capped([f"      {f}" for f in p["shared"]], "      ")

    hot = hot_files(report, hot_threshold)
    if hot:
        out.append(f"Files changed by {hot_threshold} or more branches:")
        ranked = sorted(hot.items(), key=lambda item: (-len(item[1]), item[0]))
        out += capped([f"  {f}: {', '.join(who)}" for f, who in ranked], "  ")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("refs", nargs="*", help="branches or commits to compare")
    ap.add_argument("--base", default="origin/main",
                    help="the branch they will merge into (default: origin/main)")
    ap.add_argument("--glob", action="append", default=[],
                    help="also compare every ref matching this for-each-ref pattern, "
                         "for example 'refs/remotes/pr/*' (repeatable)")
    ap.add_argument("--repo", default=".", help="repository to read (default: .)")
    ap.add_argument("--hot", type=int, default=3,
                    help="list files changed by at least this many branches (default: 3)")
    ap.add_argument("--max-lines", type=int, default=10,
                    help="show at most this many files per list in the text report; "
                         "0 shows all (default: 10)")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--fail-on-conflict", action="store_true",
                    help="exit 1 on any conflict (a pair, or a branch with the base), "
                         "2 when a merge could not be checked")
    args = ap.parse_args(argv)
    repo = Path(args.repo)
    try:
        refs = list(args.refs)
        for pattern in args.glob:
            refs += expand_glob(repo, pattern)
        report = analyse(repo, args.base, refs)
    except UsageError as exc:
        print(f"pr_overlap: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        report["hot"] = hot_files(report, args.hot)
        print(json.dumps(report, indent=2))
    else:
        print(render(report, args.hot, args.max_lines))
    return exit_code(report, args.fail_on_conflict)


if __name__ == "__main__":
    sys.exit(main())
