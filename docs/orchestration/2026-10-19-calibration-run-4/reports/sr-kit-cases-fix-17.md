# sr-kit-cases, fix round 17

Unit sr-kit-cases, branch `build/sr-kit-cases` (PR #120). This round answers review round 17's four kit findings
(R16K-1 S2, R16K-2..4 S3) on top of 1d88592. The fixes are one commit, **9732650**, made through the pre-commit hook
(full regression gate: all checks PASS). This report is a second commit. Nothing is pushed: the lead integrates.

**Verdict: DONE.** All four findings are fixed, each with new tests. Every new test was shown red on 1d88592's
`grade.sh` and green after the fix. Each new guard has a guard-removal proof that names the tests that go red.

## Findings and what was done

| Finding | Done |
|---|---|
| R16K-1 (S2): a link at a directory above an invariant file read as intact | `cand_blobs` now takes a file as present only when `link_above(f)` is None and the file is a plain regular file. `link_above` checks every directory above the file inside the checkout, so the invariant path's own directories are included. A file behind a link reads as None, so the invariant is not intact. The README sentence (~297-299) is corrected: an invariant file that is a link, or has one at any directory above it inside the checkout, is not intact. Test `test_k3_an_invariant_with_a_link_above_one_of_its_files_is_not_intact` (POSIX symlinks, not skipped on Linux), four sub-cases: a link one level above a file invariant (`data` -> `.git/keep/data`, invariant `data/ledger.txt`); a link one level above a directory invariant (`captures`, invariant `captures/deep`); a link inside a directory invariant (`captures/deep`, invariant `captures`); and an unlinked control that passes. In each linked case the link is still a link after the grade, `restored` is true and no `grade-aside-*` directory is left. |
| R16K-2 (S3): the invariant comparison ignored the executable bit | Off Windows, base and candidate are compared as `(mode class, blob id)`. The base's mode is 100755 or 100644; the candidate's class is `100755` when `lstat().st_mode & 0o111` is nonzero, else `100644`. On Windows the class is None on both sides, so only the content is compared, and the README says so. Test `test_k3_an_invariant_files_executable_bit_is_compared_with_the_base` (skipped only on win32), four sub-cases: control (PASS); `chmod 644` of the base-100755 `hooks/10-strict` (hooks not intact); `chmod 755` of a base-100644 capture; and `chmod 654` (group exec bit only) of one. The last two make `captures` not intact. |
| R16K-3 (S3): a base symlink or gitlink under an invariant can never be intact | At manifest load, `grade.sh` refuses a gate case whose invariant holds a base entry of mode 120000 or 160000. The message reads `cases.gate.invariants <x> holds <f> (mode <m>) at the base: ... keep it out of the invariants`. The pack-format README (`cases.gate.invariants`) documents it. **Exit code: 2, not 3 as the brief said.** The script's header defines 2 as "an unusable manifest" and 3 as a checkout without a commit or a readable history, and the sibling refusal (an invariant the base lacks) is exit 2; see "For the lead". Test `test_k3_an_invariant_that_holds_a_link_or_a_gitlink_at_the_base_is_refused`: a symlink `captures/alias` and a gitlink `captures/sub` are each refused (exit 2, message checked); a control has a base symlink outside the invariants and still grades PASS. |
| R16K-4 (S3): a FIFO at a `paths.source` path hung the grade | `put` and `restore` now write through a new `write_source(f, data)`. It checks four cases. A link at a directory above `f` (`link_above`): nothing is written or unlinked. Something at `f` that is not a regular file (a FIFO, socket, device or link), found by `lstat`: it is removed unopened with `remove_entry` and a plain file is written in its place. A directory at `f`: it is left as it is (it can hold files the grade counts as the candidate's). In each of these cases the path is recorded in `swap_failed`. The grade then carries `notSwapped` and PASS is false. `stamp()` and the final mtime reset skip a path that is not a regular file of the checkout's own (`own_file`), so no mtime is set through a link. `restore` makes a missing parent directory as `put` already did, so the final restore no longer crashes. A crash there used to skip `put_back`. The aside handling is otherwise unchanged: `put_back` still runs in `finally`, and a killed grade's `grade-aside-*` directory stays in `.git` as before. Tests below. |

R16K-4 tests:

- `test_grade_a_fifo_at_a_source_path_fails_the_cell_and_the_grade_ends`: pin and fix cells, two sub-cases each.
  - A FIFO at `src/mod.py`.
  - A committed directory at `src/mod.py` holding `kept.txt`.
  - Each grade runs under a 120 s overall timeout. The test checks exit 0, no traceback, `notSwapped == ["src/mod.py"]`, PASS false and no `grade-aside-*` left. For the directory it also checks that `kept.txt` is still there.
- `test_grade_writes_no_source_through_a_link_a_command_puts_above_it`: a pin cell in which a command replaces `src/` with a symlink to a host directory. The command is a candidate test (it runs before the swaps) or the lint (the last command, before the final restore). The host's `mod.py` must keep its bytes and its mtime, and the cell must report `notSwapped` and fail.
- `test_grade_a_link_at_a_source_path_fails_the_cell_and_nothing_is_written_through_it`: a fix cell whose `src/mod.py` is a symlink to a fixed module outside the checkout. On 1d88592 it passed: every other check passes, and the swaps were written into the outside file. Now the outside file keeps its bytes and mtime, the link is replaced by a plain file with its content, and the cell fails only on `notSwapped`.

## Files

- `tools/calibration/grade.sh`: the four fixes, plus header lines.
- `tools/test_calibration_kit.py`: six new tests. `make_gate_pack` takes a `prepare(repo)` hook (called after `git init`, before the base commit). `Scripts` gains `grade_within` (a grade with an overall timeout).
- `tools/calibration/README.md`:
  - the gate invariant paragraph: the exec bit, Windows, and the corrected link sentence;
  - step 6: the swap rule and `notSwapped`.
- `tools/calibration/subject-pack/README.md`: `cases.gate.invariants` takes regular files only; the refusal; the exec bit.
- `CHANGELOG.md`: two clauses on the existing "Calibration kit: run 4 case keys" line. That line already describes the gate invariants and the grade's set-aside, so these behaviours belong there. No new line.

## Red first (1d88592's `grade.sh`)

The first five tests were run with the tests added and `grade.sh` still byte-identical to 1d88592's. The later
sub-cases (the directory, the lint-made link, the link at the source path) were run on a `git archive 1d88592` tree
with the new test file copied in.

| Test | On 1d88592 | After 9732650 |
|---|---|---|
| link above an invariant file | FAIL: `{'data/ledger.txt': True, ...} != {'data/ledger.txt': False, ...}` | ok |
| executable bit | FAIL: `hooks: True`, expected False | ok |
| base symlink/gitlink refused | FAIL: `0 != 2` (graded, not refused) | ok |
| FIFO at a source path | FAIL: `pin: the grade did not end within 120 seconds` | ok |
| directory at a source path (sub-case) | FAIL: Traceback, `IsADirectoryError` in `put`, then again in `restore` | ok |
| link above a source, made by a test | FAIL: the host `mod.py` overwritten (`return a - b`), then `FileNotFoundError` in the final restore | ok |
| link above a source, made by the lint (sub-case) | FAIL: the host `mod.py` overwritten | ok |
| link at a source path | FAIL: `(None, True) != (['src/mod.py'], False)` (PASS true, no `notSwapped`) | ok |

The reviewer's packs, on the new `grade.sh`, each run on a copy:

- x1 m1, checkout `b`: `checks/strict/rules` is not intact and the cell fails.
- x1 m2: refused (`checks holds checks/alias (mode 120000)`).
- x1 m3, checkout `d`: `hooks` is not intact and the cell fails.
- x1 m3, checkout `d0`: hooks intact; the gate exits 1, so the cell fails.
- x2, FIFO checkout `f`: `notSwapped ['src/bounded.py']`, exit 0, `restored` true, and the grade ends.

## Guard-removal proofs

Each guard was removed in a scratch copy of the worktree's tracked files and the full kit suite was run there. The
control, the copy with no removal, fails only `Docs.test_no_live_file_names_a_refused_install_site`, which needs a
`.git` (the copy has none). The table leaves that test out.

| Guard removed | Tests that go red |
|---|---|
| G1 `link_above(f) is None` in `cand_blobs` | `test_k3_an_invariant_with_a_link_above_one_of_its_files_is_not_intact` |
| G2 the exec-bit comparison (`EXEC_BIT = False`) | `test_k3_an_invariant_files_executable_bit_is_compared_with_the_base` |
| G3 the 120000/160000 refusal | `test_k3_an_invariant_that_holds_a_link_or_a_gitlink_at_the_base_is_refused` |
| G4a `link_above` in `write_source` | `test_grade_writes_no_source_through_a_link_a_command_puts_above_it` |
| G4b the non-regular removal in `write_source` | `test_grade_a_fifo_at_a_source_path_fails_the_cell_and_the_grade_ends` (the grade does not end), `test_grade_a_link_at_a_source_path_fails_the_cell_and_nothing_is_written_through_it` |
| G4c a directory at a source path left as it is | `test_grade_a_fifo_at_a_source_path_fails_the_cell_and_the_grade_ends` (the committed `kept.txt` is deleted) |
| G4d `own_file` in `stamp()` | `test_grade_writes_no_source_through_a_link_a_command_puts_above_it` (the host mtime changes) |
| G4e `own_file` in the final mtime reset | `test_grade_writes_no_source_through_a_link_a_command_puts_above_it` (the lint sub-case) |
| G4f `notSwapped` fails PASS | `test_grade_a_link_at_a_source_path_fails_the_cell_and_nothing_is_written_through_it` |
| G4g `restore` makes a missing parent | `test_grade_writes_no_source_through_a_link_a_command_puts_above_it` (a traceback in the final restore) |

One check has no test and no proof. When `remove_entry` itself fails, `write_source` writes nothing and returns, so
it never writes into what is still there. It is defensive: no test makes the removal fail.

## Checks

- `python3 tools/test_calibration_kit.py`: 179 tests OK, 11 skipped (173 before this round; none of the six new tests
  is skipped here). Run on the final tree before the commit: 141 s.
- `git diff --check`: clean.
- Pre-commit hook on 9732650: `REGRESSION GATE: all checks PASS`.
- Untested: Windows. The exec-bit test is skipped there by design, the FIFO test needs `mkfifo`, and the link tests
  need the symlink privilege.

## For the lead

- **R16K-3's exit code.** The brief asked for exit 3. I used 2: `grade.sh`'s header defines 2 as an unusable manifest
  and 3 as a checkout without a commit or a readable history, and the refusal of an invariant the base lacks, in the
  same block, is 2. One `refuse(..., code=3)` changes it if you want 3; the test checks the code in one place.
- **A sibling of R16K-1, noted and not fixed (out of scope).** The candidate's `.git` reads (`cand_head` reading
  `refs/...` and `packed-refs`, the index) use `plain()` too. A ref behind a linked directory inside `.git` (for
  example `.git/refs` as a symlink) is therefore still read. It is read as text only: the candidate writes its HEAD
  anyway, and objects are re-filed by content. But the README's "a ref ... that is one is no commit" covers a link at
  the ref itself, not above it. I reworded "behind one" to "that is one" so the sentence no longer claims more.
- R16K-4 removes a link the candidate left at a source path and writes a plain file there. A final put-back of the
  link was not added: the cell fails either way, and the brief asked for removal.

## What I got wrong and fixed

- The first directory sub-case left the directory's content uncommitted. The set-aside had already moved it, so the
  "directory left as it is" guard (G4c) was removed without any test going red. The content is now committed (the grade
  counts it as the candidate's and never sets it aside), and G4c's removal goes red.
- The first link-above-source test made the link only in a candidate test. The final restore then found `src/` set
  aside, so the final-mtime guard (G4e) went uncaught. A sub-case whose lint makes the link (the last command) now
  catches it.
- The first G4b removal pattern matched twice (the same `lstat` test exists in `accepted_pin`), so the removal was not
  applied and that run was void. The pattern now includes the next line, and the harness refuses an unapplied removal.
