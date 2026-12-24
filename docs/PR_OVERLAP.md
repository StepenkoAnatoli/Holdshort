# Branch clash check

`tools/pr_overlap.py` shows which open branches change the same files, and asks
git whether merging them would conflict. Use it before you start a new branch,
before you push to a busy PR, and before you choose a merge order.

Holdshort is built by many coding agents at once, one branch or worktree each.
Each agent sees only its own branch, so two agents can edit the same file for days
and find out only when the second PR merges. Multi-agent tools such as
[Orca](https://github.com/stablyai/orca) (MIT) avoid this by showing every agent's
changes side by side. This tool takes that idea and applies it to plain git
branches. No code from those projects is included.

## Run it

The tool reads local refs only. Fetch the open PR heads first, with enough history
for git to find where each branch started:

```bash
git fetch --depth=400 origin '+refs/heads/main:refs/remotes/origin/main' \
  '+refs/pull/*/head:refs/remotes/pr/*'
python tools/pr_overlap.py --base origin/main --glob 'refs/remotes/pr/*'
```

That fetches every PR head GitHub keeps, closed ones included. To check only the
open ones, fetch them by number (`+refs/pull/239/head:refs/remotes/pr/239` and so
on), or name branches directly:

```bash
python tools/pr_overlap.py --base origin/main my-branch origin/other-branch
```

| Option | Effect |
| --- | --- |
| `--glob PATTERN` | Add every ref matching a `git for-each-ref` pattern. Repeatable. |
| `--hot N` | List files that at least N branches each change (default 3). |
| `--max-lines N` | Show at most N files per list in the text report; `0` shows all (default 10). |
| `--json` | Print the whole report as JSON, with no list capped. |
| `--fail-on-conflict` | Exit 1 on any conflict, 2 when a merge could not be checked. |

## Read the report

- **Stacked:** the branch contains another listed branch's tip. Merge the lower
  branch first. Its own changes are counted from that tip, so a stack is not
  reported as clashing with itself.
- **Already conflict with the base on their own:** merging this branch into the
  base alone would conflict, because the base changed the same lines after the
  branch was cut. Rebase it first.
- **Share commits the base lacks, but neither contains the other's tip:** the
  lower branch of a stack moved on or was rewritten after the upper one was cut, or
  both were cut from one unmerged branch. The upper branch still carries the old
  commits. Rebase it onto the lower branch's new tip. For that pair the shared
  commits are left out, because they are one change, not two.
- **Branch pairs that change the same files or conflict:** every pair of
  independent branches is merged, so a pair is listed when it shares a file or
  when git reports a conflict without one (a file on one side and a directory of
  the same name on the other, for example). Each pair gives the shared files and
  git's answer: `merges cleanly`, `CONFLICT in` every path git reports, or
  `UNKNOWN` with git's reason. A path that also conflicts when one of the two
  branches merges into the base alone is marked "also conflicts with the base on
  its own"; rebasing may clear it, but the pair still counts as a conflict. A
  stacked branch is merged with the branches below it, so a lower branch's
  conflict can show on the upper one's pairs too. Unknown is never counted as clean.
- **Files changed by N or more branches:** hot spots, most-shared first. Agree an
  order for these files before more work starts on them.

| Exit code | Meaning |
| --- | --- |
| `0` | Report printed. With `--fail-on-conflict`, also no conflict and nothing unknown. |
| `1` | `--fail-on-conflict` and a pair, or a branch with the base, conflicts. |
| `2` | `--fail-on-conflict`, no known conflict, but a merge could not be checked. |
| `3` | Not a git repository, an unknown ref, fewer than two branches, or no merge-base (fetch deeper). |

## Limits

- Paths are compared as bytes, so a name with a carriage return or bytes that are
  not UTF-8 keeps its identity. The text report shows such characters escaped
  (`\r`, `\xe9`), and on a console that cannot show a character, such as an ASCII
  locale, that character is escaped too. `--json` keeps names as UTF-8, with bytes
  that are not UTF-8 as `\udcXX` escapes.
- It predicts textual merge conflicts only. Two branches that merge cleanly can
  still break each other's tests; the regression gate on the merged result is the
  check for that.
- It decides no merge order and changes nothing. It moves no ref and touches no
  worktree or index. `git merge-tree` may store the merged trees' objects in the
  object database, unreferenced; `git gc` removes them.
- The conflict check needs git 2.38 or later. With an older git every merge is
  reported as unknown, so `--fail-on-conflict` exits 2. On such a git,
  `tools/test_pr_overlap.py` skips the tests that need a real merge result and
  checks that fallback instead, so the regression gate still passes. CI's
  `gate-older-toolchain` job runs the gate on Git 2.34.1 with
  `HOLDSHORT_REQUIRE_OLD_GIT=1`, so that fallback check fails there rather
  than skip if the job ever gets a newer git. Only an old git's own answer
  (`fatal: unknown rev --write-tree`) counts as old: any other failure of the
  test's probe fails the tests, and the `regression-gate` job sets
  `HOLDSHORT_REQUIRE_MERGE_TREE=1`, so the real-merge tests cannot skip there.
- It is not part of the regression gate: whether open branches clash is a fact
  about the remote at one moment, not about the commit being tested.
  `tools/test_pr_overlap.py` tests the tool itself.

## Snapshot, 18 December 2026

Run on the 14 open PRs against `main` at `606fc7f`:

- 57 pairs of PRs share a file or conflict, and 46 of those pairs would conflict.
  In 11 of the 46, every conflicting path also conflicts with `main` on its own.
- #187 and #190 already conflict with `main` in `tools/test_host_watchdog.py`,
  and #214 in `CHANGELOG.md`, before any other PR merges.
- Seven PR branches change `tools/run_regression.py` (#186, #187, #188, #189,
  #190, #192, #239), and nine of their pairs conflict there. Seven change
  `.github/workflows/regression-gate.yml`; those merge cleanly.
- `CHANGELOG.md` conflicts between every pair of #193, #214, #237 and #239, and
  between #214 and each of #179 and #282.
- Several stacks have diverged. #186, #188, #189 and #192 do not contain the
  current tips of the PRs GitHub lists as their bases (#190, #187, #188 and #189),
  and #214 does not contain the current tip of #179. They carry older copies of
  those commits.

These figures describe that moment only. Run the tool again for the current state.
