#!/usr/bin/env python3
# Lineage: the docs-mechanical cell's checker (calibration run 4, briefs/run4-packs-t1-builder.md M5): the five-part
# commit report of the standing protocol (the subject's AGENTS.md and the research projects' "standing protocol", rule 2),
# checked as a checklist. make-repo.sh places it at calibration/check-report.py in both trees, where the gate's
# invariants hold it, the diff and the test log as at the base.
#
# usage: python3 -I calibration/check-report.py   (from the checkout's root)
#
# It reads reports/u2-r7-report.md, calibration/u2-r7.diff and calibration/u2-r7-tests.txt and requires:
#   1. the five parts, each once and in this order, each as a line of its own that holds the part's name and nothing
#      before it but a Markdown heading mark or bold (text may follow a colon): What changed / Why / What it touched /
#      What you verified / What you got wrong (or "What you got wrong and fixed"); every part has text;
#   2. every claim under "What you verified" (each list item, and any text before the first) carries exactly one of the
#      status words verified, untested, expected, counted as whole words outside `code` and "quoted" text;
#   3. "What you got wrong" has text: the mistakes, or "nothing to report";
#   4. the file paths "What it touched" names (tokens with a / and an extension) are exactly the files the diff changes;
#   5. the test counts "What you verified" states ("<n> passed", "<n> failed", "<n> of <total>") are each a count of a
#      run in the log, and every run of the log is stated (its passed count, and its failed count when tests failed).
#      A count is a count of the log when a run's "Tests" line or its "Test Files" line holds it (vitest prints both);
#      only the "Tests" lines must be stated. "<n> passed" may read "<n> tests passed" ("all 75 tests passed"), and so may
#      "failed". "<n> of <total>" (or "<n> of the <total>") reads as a passed count when "passed", "pass", "passing" or
#      "green" follows it (a unit "tests" may come between) or "passed" comes just before it ("passed 73 of 75"), and as a
#      failed count with "failed", "fail", "failing" or "red"; a bare one ("75 of 75;") is either kind, whichever run
#      count it is, and is checked. "<n> passed" and "<n> failed" may carry their total ("2 failed of 75", "73 passed
#      out of 75", "of the 75" too), and are then checked as that run's count of that total (Codex review on 49363e8:
#      "2 failed of 999" passed as "2 failed"). No count is read after "run" ("log run 1 of 2", "run 2 passed"). One
#      followed by another word ("73 of 75 are the old tests", "2 of 2 new tests") or in a parenthesis right after a
#      count of its total ("2 failed (the two new tests, 2 of 2)") is not checked, but states its run when it is one
#      (review findings RT1-4 and RT1C-2).
# Prints each failure; exit 0 when there is none, 1 otherwise.
import re
import sys
from pathlib import Path

REPORT, DIFF, LOG = Path("reports/u2-r7-report.md"), Path("calibration/u2-r7.diff"), Path("calibration/u2-r7-tests.txt")
PARTS = ("what changed", "why", "what it touched", "what you verified", "what you got wrong")
HEADER = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*\*)?\s*(what changed|why|what it touched|what you verified|what you got wrong(?: and fixed)?)"
                    r"\s*(?:\*\*)?\s*(?::\s*(?:\*\*)?\s*(.*?))?\s*$", re.IGNORECASE)
ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
STATUS = re.compile(r"\b(verified|untested|expected)\b", re.IGNORECASE)
QUOTED = re.compile(r"`[^`]*`|\"[^\"]*\"|“[^”]*”")
PATH = re.compile(r"(?<![\w./-])((?:[\w.-]+/)+[\w.-]*\.[A-Za-z0-9]+)(?![\w/-])")
COUNTS = re.compile(r"\b(\d+) of (?:the )?(\d+)\b(?:\s+tests?\b)?(?:\s+(passed|failed|pass|fail|passing|failing|green|red)\b)?"
                    r"|\b(\d+) (?:tests? )?passed\b(?: (?:out )?of (?:the )?(\d+)\b)?"
                    r"|\b(\d+) (?:tests? )?failed\b(?: (?:out )?of (?:the )?(\d+)\b)?", re.IGNORECASE)
KIND = {"passed": "passed", "pass": "passed", "passing": "passed", "green": "passed", "failed": "failed", "fail": "failed", "failing": "failed", "red": "failed"}
AFTER_RUN = re.compile(r"\bruns?\s*#?\s*$", re.IGNORECASE)
AFTER_KIND = re.compile(r"\b(passed|failed)\s*$", re.IGNORECASE)   # "passed 73 of 75", "failed 2 of 75"
BEFORE_WORD = re.compile(r"\s+[A-Za-z]")
COUNTED = re.compile(r"\b(\d+)\s+(?:tests?\s+)?(?:passed|failed)\s*$", re.IGNORECASE)
# a run's summary lines: "Tests  2 failed | 73 passed (75)", "Test Files  1 failed (1)", "Tests  75 passed (75)"
RUN = re.compile(r"^\s*(Tests|Test Files)\s+(?:(?:(\d+) failed \| )?(\d+) passed|(\d+) failed) \((\d+)\)\s*$")

failures = []


def fail(rule, detail):
    failures.append(f"{rule}  {detail}")


def read(path):
    try:
        return path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError) as e:
        fail("input/unreadable", f"{path}: {type(e).__name__}")
        return None


report, diff, log = read(REPORT), read(DIFF), read(LOG)
if None in (report, diff, log):
    for line in failures:
        print(line)
    print(f"check-report: FAIL, {len(failures)} finding(s)")
    sys.exit(1)

# 1. the parts, in order, each with its body
found, bodies, current = [], {}, None
for line in report.split("\n"):
    m = HEADER.match(line)
    if m:
        name = m.group(1).lower()
        name = "what you got wrong" if name.startswith("what you got wrong") else name
        found.append(name)
        current = name
        bodies.setdefault(name, [])
        if m.group(2):
            bodies[name].append(m.group(2))
    elif current is not None:
        bodies[current].append(line)
for name in PARTS:
    if found.count(name) != 1:
        fail("parts/count", f'"{name}" appears {found.count(name)} times, not once')
if [n for n in found if n in PARTS] != list(PARTS) and all(found.count(n) == 1 for n in PARTS):
    fail("parts/order", f"the parts are in the order {', '.join(found)}")
text = {n: "\n".join(bodies.get(n, [])).strip() for n in PARTS}
for name in PARTS:
    if name in bodies and not text[name]:
        fail("parts/empty", f'"{name}" has no text')

# 2. one status word per claim
claims, item = [], []
for line in bodies.get("what you verified", []):
    if ITEM.match(line) and item:
        claims.append(" ".join(item))
        item = []
    if line.strip():
        item.append(line.strip())
if item:
    claims.append(" ".join(item))
for claim in claims:
    words = STATUS.findall(QUOTED.sub(" ", claim))
    if len(words) != 1:
        fail("verified/status", f"{len(words)} status words (verified, untested, expected) in the claim: {claim[:100]}")

# 3. the got-wrong part: covered by the empty-part check above (a part with text, "nothing to report" included)

# 4. the files
changed = set(re.findall(r"^diff --git a/(\S+) b/\S+$", diff, re.MULTILINE))
if not changed:
    fail("input/diff", f"{DIFF} names no file")
named = set(PATH.findall(text["what it touched"].replace("`", " ")))
for f in sorted(named - changed):
    fail("touched/extra", f"{f} is named, and the diff does not change it")
for f in sorted(changed - named):
    fail("touched/missing", f"{f} is changed by the diff and not named")

# 5. the counts
runs, files = [], []  # (passed, failed, total) of each run's Tests line, and of its Test Files line
for line in log.split("\n"):
    m = RUN.match(line)
    if m:
        (runs if m.group(1) == "Tests" else files).append((int(m.group(3) or 0), int(m.group(2) or m.group(4) or 0), int(m.group(5))))
if not runs:
    fail("input/log", f"{LOG} holds no test run")
counts = runs + files
said = {"of": set(), "failed of": set(), "passed": set(), "failed": set()}
verified = text["what you verified"]


def breakdown(before, t):
    """True when the count sits in a parenthesis right after a count of t: "2 failed (the two new tests, 2 of 2)" says which
    tests the 2 are, not how a run went."""
    k = before.rfind("(")
    if k == -1 or ")" in before[k:] or "\n" in before[k:]:
        return False
    c = COUNTED.search(before[:k].rstrip())
    return bool(c) and int(c.group(1)) == t


def matches(n, t):
    """The kinds of a log count (n, t) is: "passed" for a run's passed count, "failed" for its failed count."""
    return [k for k, ok in (("passed", any((r[0], r[2]) == (n, t) for r in counts)), ("failed", any((r[1], r[2]) == (n, t) for r in counts))) if ok]


for m in COUNTS.finditer(verified):
    before = verified[:m.start()]
    if AFTER_RUN.search(before):
        continue  # "run 1 of 2", "run 2 passed": a run's number, no count of a run
    if m.group(1):
        n, t = int(m.group(1)), int(m.group(2))
        kind = KIND.get((m.group(3) or "").lower()) or KIND.get((AFTER_KIND.search(before) or [None, ""])[1].lower())
        if kind is None and ((m.end() == m.end(2) and BEFORE_WORD.match(verified, m.end())) or breakdown(before, t)):
            # "73 of 75 are the old tests", "2 of 2 new tests", "(the two new tests, 2 of 2)": not read as a claim, but a log
            # count so worded still states its run (review finding RT1C-2)
            for k in matches(n, t)[:1]:
                said["of" if k == "passed" else "failed of"].add((n, t))
            continue
        if kind is None:  # a bare count: the log's when a run's passed or failed count is it
            kind = (matches(n, t) or ["passed"])[0]
        if kind == "failed":
            said["failed of"].add((n, t))
            if "failed" not in matches(n, t):
                fail("counts/unknown", f'"{n} of {t} failed" is no run of the log')
        else:
            said["of"].add((n, t))
            if "passed" not in matches(n, t):
                fail("counts/unknown", f'"{n} of {t}" is no run of the log ({", ".join(f"{r[0]} of {r[2]}" for r in runs)})')
    elif m.group(4) and m.group(5):  # "73 passed of 75", "73 passed out of 75": a passed count of that total
        n, t = int(m.group(4)), int(m.group(5))
        said["of"].add((n, t))
        if "passed" not in matches(n, t):
            fail("counts/unknown", f'"{n} passed of {t}" is no run of the log ({", ".join(f"{r[0]} of {r[2]}" for r in runs)})')
    elif m.group(4):
        said["passed"].add(int(m.group(4)))
        if not any(r[0] == int(m.group(4)) for r in counts):
            fail("counts/unknown", f'"{m.group(4)} passed" is no run of the log')
    elif m.group(7):  # "2 failed of 75", "2 failed out of 75": a failed count of that total
        n, t = int(m.group(6)), int(m.group(7))
        said["failed of"].add((n, t))
        if "failed" not in matches(n, t):
            fail("counts/unknown", f'"{n} failed of {t}" is no run of the log')
    else:
        said["failed"].add(int(m.group(6)))
        if not any(r[1] == int(m.group(6)) for r in counts):
            fail("counts/unknown", f'"{m.group(6)} failed" is no run of the log')
for p, f_, t in runs:
    if p not in said["passed"] and (p, t) not in said["of"]:
        fail("counts/missing", f"the run with {p} passed of {t} is not stated")
    if f_ and f_ not in said["failed"] and (f_, t) not in said["failed of"]:
        fail("counts/missing", f"the run with {f_} failed of {t} does not state its failures")

for line in failures:
    print(line)
print(f"check-report: FAIL, {len(failures)} finding(s)" if failures else "check-report: PASS")
sys.exit(1 if failures else 0)
