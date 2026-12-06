# Manual Grok chat run of the txn-report task (2026-12-06)

**What this is:** the owner pasted [`../readiness/grok-prompt-txn-report.md`](../readiness/grok-prompt-txn-report.md), in its first
version (commit `90e294d`, the 3-column `id,category,amount` CSV; its sha256 is in `hashes.txt`), into a Grok
chat and pasted Grok's reply back into the testing session, which checked it offline.

**What this is not: step (b).** The reply did not come through `hosts/grok/dispatch.py`, so there is no decision hash, no
spend-ledger entry, no request log and no provider identity check. Which Grok model or settings produced it is not recorded
(the chat does not report it). It cost nothing on the OpenRouter key. It shows what Grok writes for this prompt, not a
routed, accounted dispatch.

## Result: PASS on both acceptance checks

| step | command | result |
|---|---|---|
| apply | `python3 hosts/grok/apply_files.py --brief brief.json --reply grok-reply.txt` | 4 files written (`txncli/__init__.py`, `txncli/core.py`, `txncli/__main__.py`, `tests/test_txncli.py`), none discarded, exit 0 |
| check 1 | `python3 -m unittest discover -s tests -v` (inside bubblewrap via `run_checks.py`) | PASS, 5 tests OK |
| check 2 | `python3 -m txncli fixtures/transactions.csv -o report.txt` (inside bubblewrap) | PASS; `report.txt` is exactly `food: 52.90`, `office: 28.74`, `transport: 27.00`, `utilities: 101.20` |

The code was read before it ran: standard library only (csv, decimal, argparse), exact Decimal sums, no network, no
credentials. Grok's own summary ("5 tests OK" and the four totals) matches what the checks observed.

**Limit:** these are the brief's two visible checks only; no hidden test was involved, so this shows the reply meets the
prompt, not that it would pass a private grader.

## Files

| file | contents |
|---|---|
| `grok-reply.txt` | Grok's reply, verbatim as pasted |
| `brief.json` | the brief the reply was checked against (`make_txn_brief.py`; the work path replaced by `<work>`) |
| `check-logs.txt` | both checks' sandbox logs |
| `report.txt` | the report check 2 wrote |
| `hashes.txt` | sha256 of the above and of the prompt file |

Reproduce: `make_txn_brief.py --workspace W --out B`, then `apply_files.py --brief B --reply grok-reply.txt`, then
`run_checks.py --brief B --state-dir S` (bubblewrap installed). The brief's `now`/`deadline` differ on every run; nothing
else does.

**Later (same day):** the prompt and `make_txn_brief.py` switched to the 5-column CSV of the original run (see
`../run-2-recheck-2026-12-06/`). This reply was re-checked against the new CSV as well: it keys on `id` only, so both
checks still pass and the report is the same four lines. `brief.json` here is the 3-column brief it was first checked with.
