"""Summarize independent checks for one pinned revision. Never issues a verdict."""
import json
import os
import re
import sys
import unicodedata

CHECKS = ("correctness", "coverage", "documentation", "verification", "independent")
USAGE = "usage: python tools/review_evidence.py PIN LIVE < checks.json"


def who(row):
    """The row's reviewer as one identity for the reuse rule: case, spacing and Unicode compatibility forms ignored.
    Matching two spellings only adds a gap; failing to match them would let a reused reviewer read clean."""
    v = row.get("reviewer")
    if not isinstance(v,str):
        return v
    return " ".join(unicodedata.normalize("NFKC",unicodedata.normalize("NFKC",v).casefold()).split())


def unique(pairs):
    """json object_pairs_hook: refuse an object that repeats a key, which json.load would resolve last-wins."""
    keys = [k for k,_ in pairs]
    if len(set(keys))!=len(keys):
        raise ValueError("Duplicate key in a JSON object")
    return dict(pairs)


def gaps(pin, live, rows):
    for sha in (pin,live):
        if not isinstance(sha,str) or not re.fullmatch("[0-9a-f]{40}",sha):
            raise ValueError("Supply the full lowercase SHA")
    if not isinstance(rows,list):
        raise ValueError("Supply an array of rows")
    by = {}
    issues = []
    for row in rows:
        if not isinstance(row,dict) or "check" not in row:
            raise ValueError("Each row must be an object with a check")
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
        same = who(by["independent"])
        if any(who(r)==same for k,r in by.items() if k!="independent"):
            issues.append("independent reviewer reused")
    # Last, so refused input is refused whatever LIVE says.
    return ["SUPERSEDED"] if live!=pin else issues


def main(argv, stdin, stdout):
    """Exit status for one run: 0 no gaps, 2 gaps. Refused input raises (exit 1)."""
    if len(argv)!=2:
        raise SystemExit(USAGE)
    if stdin.isatty():  # a file named as an argument would otherwise wait on the terminal
        raise SystemExit("pipe the rows on stdin: "+USAGE)
    found = gaps(argv[0],argv[1],json.load(stdin,object_pairs_hook=unique))
    report = json.dumps({"gaps":found})
    try:
        print(report,file=stdout,flush=True)
    except (OSError, ValueError):
        # The reader went away (OSError, a closed pipe) or the stream was already closed (ValueError); the
        # exit status still reports the result. What could not be written to a pipe stays buffered, and the
        # interpreter's final flush would fail again and turn the exit into 120, so point the descriptor at
        # /dev/null (the recipe in the signal module's SIGPIPE note). A closed stream has no descriptor.
        try:
            fd = stdout.fileno()
        except (AttributeError, OSError, ValueError):
            fd = None
        if fd is not None:
            try:
                devnull = os.open(os.devnull, os.O_WRONLY)
            except OSError:  # best effort: the result is in the exit status either way
                devnull = None
            # A descriptor closed under an open stream is the lowest free number, so os.open may hand it back:
            # it is /dev/null already, and closing it would undo that.
            if devnull is not None and devnull!=fd:
                os.dup2(devnull, fd)
                os.close(devnull)
    return 2 if found else 0


if __name__=="__main__":
    sys.exit(main(sys.argv[1:],sys.stdin,sys.stdout))
