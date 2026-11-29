<!-- Lineage: the accepted answer of the docs-mechanical cell (calibration run 4, briefs/run4-packs-t1-builder.md M5): the five-part report of the change, written from calibration/u2-r7.diff and calibration/u2-r7-tests.txt alone; make-repo.sh places it at reports/u2-r7-report.md in accepted0. -->

# Report: the change in calibration/u2-r7.diff

What changed:
- `src/main/github-account-store.ts`: in the clear, right after the retry, the new line `if (!reached) return 'not-durable';` returns before step 3, so a clear whose tombstone persist and every file write failed removes no encrypted file of the refs it names; a comment says why the files stay.
- `tests/github-account-store.test.ts`: two tests under "clear durability (DC-6, GS-11)": a not-durable clear after a refresh whose commit failed on a full disk, and a not-durable sign-out of a sign-in whose rollback write failed on that disk; each checks that the next start signs in with the pair the account file names.
- `docs/ARCHITECTURE.md`: the U2 sentence adds that a clear that reached disk nowhere removes no file.

Why: when no write of a clear reached disk, the account file still names the pair and the vault's on-disk index may still hold it staged. Step 3 then deleted the pair's files, and the next start's reconcile, which commits a referenced staged entry only if its file is there (vault.ts:109-110), failed on the missing file. Keeping the files lets that start commit the pair the file names; the in-memory tombstones still revoke every grant in this session.

What it touched:
- Files: `src/main/github-account-store.ts`, `tests/github-account-store.test.ts`, `docs/ARCHITECTURE.md`.
- The clear's step 3 and the not-durable outcome of the crash-window table (spec 4.5); no other module and no file format.

What you verified:
- Red first, verified (log run 1): with the module as before the change, tests/github-account-store.test.ts ran 73 passed and 2 failed of 75; the 2 failures are the two new tests, each with ENOENT on a vault file thrown from src/main/vault.ts:110.
- Green, verified (log run 2): with the change, the same file ran 75 of 75 passed.
- That deleting the new line alone turns the two new tests red again is expected, not run: run 1 has the module without it, and it differs from the changed module only by that line and its comment.
- Typecheck and lint of the three files: untested, the log holds no such run.
- The rest of the suite (other test files): untested, the log holds only this file.

What you got wrong and fixed: nothing to report.
