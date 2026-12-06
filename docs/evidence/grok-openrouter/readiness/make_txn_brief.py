#!/usr/bin/env python3
"""Write the txn-report workspace fixture and a task brief with CURRENT dates (no network, no key).

dispatch.py walks Gates 1-5 again at the real clock, so a brief's `now` and `deadline` must be live:
a brief written for an earlier run is past its deadline and is refused. Run this just before step (b).
The brief is a reconstruction of PR #186's txn-report task: the two acceptance check COMMANDS are verbatim from
docs/evidence/grok-openrouter/run-*/acceptance-checks-txn.txt (check 1's expect text is shortened to the exact "exit 0" the current Gate 3 requires); the objective text and the CSV are NOT
in the evidence (they stayed on the operator's machine). The CSV is rebuilt from the sample in the unit test of run 2's
own reply (docs/evidence/grok-openrouter/run-2-recheck-2026-12-06/): columns id,date,description,category,amount, 12 rows,
t001 and t003 duplicated, 10 unique transactions, totals food 52.90, transport 27.00, office 28.74, utilities 101.20; on it
run 2's code reproduces run 2's recorded report byte for byte. (An earlier id,category,amount reconstruction was replaced.)
"""
from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path

CSV = """id,date,description,category,amount
t001,2026-11-01,Coffee shop,food,4.50
t002,2026-11-01,Metro card,transport,15.00
t003,2026-11-02,Grocery store,food,32.10
t001,2026-11-01,Coffee shop,food,4.50
t004,2026-11-02,Office supplies,office,18.75
t005,2026-11-03,Coffee shop,food,4.50
t006,2026-11-03,Electricity bill,utilities,61.20
t007,2026-11-04,Taxi,transport,12.00
t003,2026-11-02,Grocery store,food,32.10
t008,2026-11-04,Internet,utilities,40.00
t009,2026-11-05,Lunch,food,11.80
t010,2026-11-05,Notebooks,office,9.99
"""

OBJECTIVE = ("Add a small Python command-line tool, package txncli, that reads fixtures/transactions.csv "
             "(columns id,date,description,category,amount), drops duplicate rows, and writes a report listing the total "
             "amount per category, sorted by category name, two decimals, one 'category: total' line each. "
             "Usage: python3 -m txncli <csv> -o <report>. Add unit tests under tests/ covering the dedupe and the "
             "per-category totals. Standard library only.")


def iso(delta_s: int) -> str:
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=delta_s)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def brief(workspace: Path, hours: float = 3.0) -> dict:
    return {
        "taskId": "txn-report",
        "objective": OBJECTIVE,
        "category": "general-coding",
        "workspace": str(workspace),
        "permittedEffects": ["txncli/", "tests/"],
        "requiredIsolation": "directory",   # without it a delegate needs worktree+branch and Gate 1 blocks (run policy gives directory)
        "sources": ["fixtures/transactions.csv"],
        "nonGoals": ["No network", "No credentials"],
        "dataClasses": ["user-workspace"],
        "acceptanceChecks": [
            {"command": "python3 -m unittest discover -s tests -v",
             "expect": "exit 0"},   # exactly "exit 0": since #185 GPT round 2, Gate 3 needs the verifier contract's own expect text (run 1 and 2 wrote more after "exit 0" and would now block)
            {"command": "python3 -m txncli fixtures/transactions.csv -o report.txt",
             "expect": "exit 0; report lists category totals that match the deduped sample (food 52.90, transport 27.00, "
                       "office 28.74, utilities 101.20); 10 unique transactions after dropping 2 duplicate rows"},
        ],
        "needsVision": False,
        "projectStop": {"redSuite": False, "gateOff": False, "researchGateFailing": False},
        "deadline": iso(int(hours * 3600)),
        "now": iso(0),   # must be AFTER the calibration finished (a profile's qualified-at): write the brief after the calibration
        "estimatedTokens": 16000,
        "requiredTools": [],   # the generated profiles are text-only chat completions (tools: []); requiring bash/edit blocks at Gate 2
        "notes": "readiness rehearsal / paid run of the txn-report task",
    }


def write(workspace: Path, out: Path, hours: float = 3.0) -> dict:
    (workspace / "fixtures").mkdir(parents=True, exist_ok=True)
    (workspace / "fixtures" / "transactions.csv").write_text(CSV, encoding="utf-8")
    b = brief(workspace, hours)
    out.write_text(json.dumps(b, indent=2) + "\n", encoding="utf-8")
    return b


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--hours", type=float, default=3.0, help="deadline this many hours from now")
    a = ap.parse_args()
    b = write(a.workspace.resolve(), a.out)
    print(f"brief written: {a.out} (now {b['now']}, deadline {b['deadline']}); fixture: {a.workspace}/fixtures/transactions.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
