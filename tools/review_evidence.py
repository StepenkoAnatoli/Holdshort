"""Summarize independent checks for one pinned revision. Never issues a verdict."""
import json
import re
import sys

CHECKS = ("correctness", "coverage", "documentation", "verification", "independent")


def gaps(pin, live, rows):
    for sha in (pin,live):
        if not re.fullmatch("[0-9a-f]{40}",sha):
            raise ValueError("Supply the full lowercase SHA")
    if live!=pin:
        return ["SUPERSEDED"]
    by = {}
    issues = []
    for row in rows:
        name = row["check"]
        if name not in CHECKS or name in by:
            raise ValueError("Duplicate or unknown check")
        by[name] = row
        if row.get("sha")!=pin or row.get("passed") is not True:
            issues.append(name+" failed or stale")
        for key in ("evidence","reviewer"):
            if not isinstance(row.get(key),str) or not row[key].strip():
                issues.append(name+" missing "+key)
    issues.extend("missing "+k for k in CHECKS if k not in by)
    if "independent" in by:
        same = by["independent"].get("reviewer")
        if any(r.get("reviewer")==same for k,r in by.items() if k!="independent"):
            issues.append("independent reviewer reused")
    return issues


if __name__=="__main__":
    missing = gaps(sys.argv[1],sys.argv[2],json.load(sys.stdin))
    print(json.dumps({"gaps":missing}))
    sys.exit(2 if missing else 0)
