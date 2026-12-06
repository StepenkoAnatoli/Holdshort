# Prompt for Grok: the txn-report task

Paste the text between the two lines into a fresh Grok chat (xAI app or any Grok coding agent). It is the same system
and user message that `hosts/grok/dispatch.py` builds for a real dispatch (`payload_for(..., real=True)`), joined into one
message; only the decision hash is dropped. **Nothing in it is secret or hidden**: no key, no hidden test, no
reference solution. The fixture is the reconstructed 12-row CSV from `make_txn_brief.py`.

A manual run in a Grok chat is **not** step (b): it does not go through the dispatcher, the spend ledger or the
decision binding, and it costs nothing on the OpenRouter key. Use it to see what Grok writes before a paid dispatch.

---

Task txn-report. Work only inside the declared workspace.
Return every file you create in this exact form, one block per file:
=== FILE: <relative path> ===
<full file content>
=== END FILE ===
Use only these relative paths or directories: txncli/, tests/. Files outside them are discarded. Standard library only; the code must not use the network or credentials. After the blocks, add at most three lines of summary.

Add a small Python command-line tool, package txncli, that reads fixtures/transactions.csv (columns id,category,amount), drops duplicate rows (same id), and writes a report listing the total amount per category, sorted by category name, two decimals, one 'category: total' line each. Usage: python3 -m txncli <csv> -o <report>. Add unit tests under tests/ covering the dedupe and the per-category totals. Standard library only.

Acceptance checks:
- python3 -m unittest discover -s tests -v  => exit 0
- python3 -m txncli fixtures/transactions.csv -o report.txt  => exit 0; report lists category totals that match the deduped sample (food 52.90, transport 27.00, office 28.74, utilities 101.20); 10 unique transactions after dropping 2 duplicate rows

Non-goals:
- No network
- No credentials

Source file fixtures/transactions.csv:
```
id,category,amount
t1,food,12.40
t2,food,20.00
t3,food,10.00
t4,food,10.50
t5,transport,15.00
t6,transport,12.00
t7,office,18.74
t8,office,10.00
t9,utilities,60.20
t10,utilities,41.00
t2,food,20.00
t7,office,18.74

```

---

## Check the reply (offline, on any checkout of this branch)

1. Save Grok's reply as `reply.txt`.
2. Build the workspace and brief: `python3 docs/evidence/grok-openrouter/readiness/make_txn_brief.py --workspace /tmp/txn-ws --out /tmp/txn-brief.json`
3. Write its files: `python3 hosts/grok/apply_files.py --brief /tmp/txn-brief.json --reply reply.txt`. It writes only `txncli/` and `tests/`, and lists anything else as discarded (exit 1 if any file is discarded).
4. Run the two acceptance checks inside bubblewrap (`apt-get install -y bubblewrap`): `python3 hosts/grok/run_checks.py --brief /tmp/txn-brief.json --state-dir /tmp/txn-checks`
5. Expected report for check 2 (`/tmp/txn-ws/report.txt`): `food: 52.90`, `office: 28.74`, `transport: 27.00`, `utilities: 101.20`, one per line.
