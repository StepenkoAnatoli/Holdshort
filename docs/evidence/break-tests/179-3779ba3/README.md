# Kept counterexamples: break test of #179 at 3779ba3

The probes, mutants and outcomes of the break test of `3779ba3eba03a771adcff6a1d7c30789eee36eed`
(base `31e877544c78ca773ff29dd72a9df48cde845336`, 2026-12-22), kept so that a later run can rerun them
(break-test skill, section 3A, step 5). No PR: a branch of its own, `wip/bt97-probes`.

The scripts were written for the session's scratch directory, and name it by absolute path; to rerun them
elsewhere, set those paths to a scratch directory of your own. Python builds are referenced by path too
(3.10.20, 3.12.13, 3.14, 3.15.0b4). Every run that starts a suite goes through a containment script of the
session's (`contained.sh NAME cmd`: a cgroup whose processes are counted and removed); it is not kept here.

## Inventory

| id | head found on | command | expected on a fixed head |
|----|---------------|---------|--------------------------|
| H2 open(fd).name | 3779ba3 | `direct97.sh TREE PY h2.py` | "hidden" rows: `int`, `json ok` (now `TapFile`, `json TypeError`) |
| H3 link then `..` | 3779ba3 | `direct97.sh TREE PY h3.py` | stat/open found in every row (now EACCES hidden, ENOENT outside) |
| H4 error filename | 3779ba3 | `direct97.sh TREE PY h4.py` | filename the path given, strerror the system's (now the hidden prefix, "a stand-in: ...") |
| H5 names under 200 bytes | 3779ba3 | `direct97.sh TREE PY h5.py` | a skip, not SystemExit (owner's follow-up) |
| H11 absent part then `..` | 3779ba3 | `direct97.sh TREE PY h11.py` | ENOENT and ENOTDIR as in the namespace row (now EACCES/EACCES hidden, ENOENT/ENOENT outside) |
| H10 DirEntry | 3779ba3 | `run10.sh` | stated limit; is_dir agrees with os.path.isdir, or the docstring names DirEntry |
| H12 owner's thread | 3779ba3 | `run10.sh` | `/proc/<tid>` hidden outside the view (now read, Tgid owner) |
| H1 blind / pidns / none | 3779ba3 | `mut97.sh h1-blind PY nons\|strict` (and h1-pidns, h1-none) | the hook test fails (now h1-blind and h1-pidns pass) |
| H1 positive control | 3779ba3 | `pos97.py FILE` then the hook test with `H_ROW`/`H_PREFIX` | real code OK under every row; h1-blind, h1-pidns fail the "hidden" row |
| H7 tapfile / deep-fd | 3779ba3 | `mut97.sh h7-tapfile PY nons` (and h7-deep-fd) | the preflight fails (now OK); `v7.py` shows the mutant's effect |
| H8 hide-more / no-boundary | 3779ba3 | `mut97.sh h8-hide-more PY nons` (and h8-no-boundary) | the preflight fails (now OK); `v7.py`, `v8.py` show the effect |
| 68 kept (k-*, b-*) | bt96 and earlier | `queue97k.sh`, compared by `cmp97.py` | as in `results/queue97k.out` |
| m1-m10 undo mutants | 26acf2d / 3779ba3 | `mut96.sh` with `cprobe96f.py` | each fails the preflight |

`hypotheses.md` is the fresh reviewer's H1-H15. `results/` holds the outcomes on 3779ba3
(`d97-31x.out` for 3.10, 3.12 and 3.15b4; `mut97.out`; the chain's baselines and queue).
