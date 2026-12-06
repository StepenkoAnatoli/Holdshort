# Re-check of #186's paid run 2 reply under the sandboxed checks (2026-12-06)

The owner uploaded grok-4.20's reply from #186's paid **run 2** (the txn-report dispatch). Its sha256,
`70ab8a5468863d73d162756d91d62d24cac97bcd68c5daafa00c0a1936749a42`, equals the `txn-report response-content sha256` in
`run-2/hashes.txt` (PR #189), and its 4817 characters match `run-2/dispatch-txn.txt`. So this is exactly what run 2 received.
It holds no key, header or hidden test (the txn task has none). No new model call was made.

Why re-check: run 2's acceptance checks ran **unsandboxed** on the operator machine (#188's README notes this). Here the same
reply was applied with `hosts/grok/apply_files.py` and both checks were run with `hosts/grok/run_checks.py` inside bubblewrap,
on #188 `b4ac1f2` merged into `test/holdshort-readiness`.

| fixture | apply_files | check 1 (unittest) | check 2 (`python3 -m txncli ...`) |
|---|---|---|---|
| **B: rebuilt from the reply's own test sample** (columns `id,date,description,category,amount`; 12 rows, ids `t001`..`t010`, `t001` and `t003` duplicated) | 4 files written; `report.txt` discarded (outside `txncli/`, `tests/`), so exit 1 | **PASS** (2 tests) | **PASS**; the report is **byte-identical** to run 2's recorded `model-written-report.txt` |
| A: this branch's reconstructed fixture (`make_txn_brief.py`, columns `id,category,amount`) | same | PASS | **FAIL**: `KeyError: 'date'` (the code dedupes on `id,date,description,category,amount`) |

## What this shows

1. **Run 2's result holds under the sandbox.** With a fixture in the original shape, both acceptance checks pass inside
   bubblewrap and reproduce run 2's report exactly. The fixture is rebuilt from the sample in the reply's own unit test; that
   sample's totals equal the expected ones and the report it yields is byte-identical to the recorded one, so it is very
   probably the original CSV (the original file itself stayed on the operator machine).
2. **The reply broke the output contract once**: it returned `report.txt`, which is outside the permitted effects.
   `apply_files.py` discards it and exits 1 (by design: a reply with a discarded file is not clean). Check 2 regenerates the
   report anyway.
3. **This branch's reconstructed fixture has the wrong shape.** The original CSV had `date` and `description` columns; the
   reconstruction in `make_txn_brief.py` (`id,category,amount`) was inferred from the totals only. Run 2's code crashes on it.
   The manual Grok chat run (`../manual-grok-chat-2026-12-06/`) used the reconstructed shape and its own code passed, so that
   run stands; but a step (b) meant to compare with runs 1 and 2 should use the original shape.
   **Done:** `make_txn_brief.py` and the Grok prompt now use fixture B (same rows, LF line endings); with it, run 2's reply
   passes both checks again and reproduces the recorded report byte for byte.
4. Smaller differences from this branch's brief text: the report starts with a `Category Totals:` line, and the sums use
   `float` (exact enough here; the manual-run reply used `Decimal`).

## Files

| file | contents |
|---|---|
| `grok-4.20-run-2-response-content.txt` | the reply, verbatim (sha256 above) |
| `transactions-rebuilt-from-reply-tests.csv` | fixture B |
| `report-rebuilt-fixture.txt` | the report check 2 wrote on fixture B |
| `check-logs-A.txt`, `check-logs-B.txt` | both checks' sandbox logs for each fixture |
