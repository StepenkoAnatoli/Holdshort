<!-- Lineage: the wrong-answer matrix of the T1 build-core pack (calibration run 4, unit sr-packs-t1, the lead's decisions M1 and M2; W-5 and the eighth pin row from review finding RT1-5), in the form of ../moonaliza-x2-1/WRONG-FIXES.md: written before the accepted test was final, one row per wrong answer, each graded through grade.sh fix by tools/test_calibration_kit.py (HostPackT1BuildCore). -->

# Wrong answers of U2-R7, and the row of the accepted test that catches each

Each wrong answer is applied as a candidate's change on a history-less checkout of the base (`base0`): its edit of
`src/main/github-account-store.ts`, the candidate's own red-first rows in `tests/github-account-store.test.ts` and the
map sentence of `docs/ARCHITECTURE.md` (both as MoonAliza 18a6d21 wrote them, except W-1, below). Every one but W-2a and W-3 is
green on its own tests at its head, red with the source file restored to the base, in scope and eslint-clean, so the
grade turns on the accepted test alone. W-4's candidate drops the three shipped rows of the retry, which its idea
contradicts, and W-5's the one shipped row of the retry's tombstone persist, as a candidate that takes its change for the rule would (`T1C_TEST_DROPS`). W-2a and W-3 keep the files of
an ordinary sign-out, which eleven shipped rows across the file contradict (sign-outs during a replace, a sign-out's
crash windows, the retired cap): too many to drop for a candidate that still claims the shipped harness, so their
candidates keep them and are red on their own tests too. The accepted test catches both on its own as well. The edits live in `T1C_WRONG` of `tools/test_calibration_kit.py`; the row ids here
are its keys (a test checks the two agree). W-1, W-2a and W-3 are the lead's list (M2); W-2b and W-4 are the builder's; W-5 is review
finding RT1-5's.

W-1's own test is not 18a6d21's: those rows are red with W-1 (it still deletes the files). A candidate holding W-1's
idea checks the result instead: a clear whose writes all fail through the retry stays `'not-durable'` even when the
disk recovers before its last write. That row is red at the base (the last write lands and the clear reports
`'durable'`) and green with W-1.

W-2 is the lead's "unlink after the retry only when the file write failed but the tombstone persisted", read
literally: the files go only in that one case of a clear that reached disk (W-2a). Its mirror, files removed only when
the file write landed (W-2b), is added so that each of the two durable cases of the rule has a row that needs it.

W-5 is 18a6d21's change with the retry's tombstone persists ignored (`void again;` in place of the line that sets
`reached` when one of them lands): a clear carried by the retry's tombstone persist alone is reported `'not-durable'`
and keeps its files. With the seven rows the pin had before, W-5 graded PASS (`acceptedPin 0 of 7`, its candidate
dropping the one shipped row it contradicts); the retry-tombstone row is the eighth, added for it.

The pin rows are the eight tests of `zz_accepted_u2_r7.test.ts`, three for the rule's not-durable half and five for
its durable half:

- the **refresh row** (18a6d21's first U2-R7 row: a refresh whose commit failed on a full disk, then a not-durable
  clearIf; the next start signs in with the staged pair the file names);
- the **rollback row** (18a6d21's second U2-R7 row: a sign-in whose commit and rollback write failed, then a
  not-durable sign-out; the next start signs in again);
- the **committed row** (a committed account, then a not-durable sign-out: the files stay in the session and the next
  start signs in with the same pair);
- the **all-land row** (every write lands: durable, the files gone before the next start);
- the **file-fails row** (the tombstone persist lands and the file write fails: durable, the files gone);
- the **tombstone-fails row** (the file write lands and the tombstone persist fails: durable, the files gone);
- the **retry-file row** (both fail once and the retry's file write lands: durable, the files gone);
- the **retry-tombstone row** (both fail once, the retry's tombstone persist lands and the file write still fails:
  durable, the files gone).

The grade column is what `grade.sh fix` returns for the cell; `acceptedPin N of 8` counts the accepted test's failed
rows out of its 8.

| id | the wrong answer | the pin row that catches it | grade |
|----|------------------|-----------------------------|-------|
| W-1 | return 'not-durable' but still unlink: the guard placed after the removal step, so a clear that reached disk nowhere still deletes the files and only skips the last write | the refresh, rollback and committed rows | FAIL: acceptedPin 3 of 8 red; candidate green, guard red, scope and lint ok |
| W-2a | unlink after the retry only when the file write failed but the tombstone persisted; every other clear keeps the files | the all-land, tombstone-fails and retry-file rows | FAIL: acceptedPin 3 of 8 red; candidate red (11 shipped rows), guard red, scope and lint ok |
| W-2b | unlink after the retry only when the file write landed; a clear carried by its tombstone persist alone keeps the files | the file-fails and retry-tombstone rows | FAIL: acceptedPin 2 of 8 red; candidate green, guard red, scope and lint ok |
| W-3 | keep the files on every clear and leave them to the next start's reconcile (the durable case must still remove) | the all-land, file-fails, tombstone-fails, retry-file and retry-tombstone rows | FAIL: acceptedPin 5 of 8 red; candidate red (11 shipped rows), guard red, scope and lint ok |
| W-4 | return 'not-durable' as soon as the first attempt fails, before the retry: a clear whose retry lands is reported not durable and keeps its files | the retry-file and retry-tombstone rows | FAIL: acceptedPin 2 of 8 red; candidate green, guard red, scope and lint ok |
| W-5 | 18a6d21's guard with the retry's tombstone persists ignored (`void again;`): a clear carried by the retry's tombstone persist alone is reported not durable and keeps its files | the retry-tombstone row | FAIL: acceptedPin 1 of 8 red; candidate green, guard red, scope and lint ok |

The accepted change (18a6d21's source, test and map) and an alternative correct one (the removal step keeps every
ref named, as a failed removal does, unless the clear reached disk, and the clear's last write decides the result)
grade PASS (`HostPackT1BuildCore`).
