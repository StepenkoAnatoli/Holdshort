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
#      only the "Tests" lines must be stated. "<n> of <total>" reads as a count when nothing or "passed", "failed" or
#      "tests" follows it ("<n> of <total> failed" is a failed count), and not after "run" ("log run 1 of 2") or before
#      another word ("2 of 2 new tests" says which tests, not how a run went) (review finding RT1-4).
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
COUNTS = re.compile(r"\b(\d+) of (\d+)\b(?:\s+tests?\b)?(?:\s+(passed|failed)\b)?|\b(\d+) passed\b|\b(\d+) failed\b", re.IGNORECASE)
AFTER_RUN = re.compile(r"\bruns?\s*#?\s*$", re.IGNORECASE)
BEFORE_WORD = re.compile(r"\s+[A-Za-z]")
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
for m in COUNTS.finditer(verified):
    if m.group(1):
        n, t = int(m.group(1)), int(m.group(2))
        if AFTER_RUN.search(verified[:m.start()]) or (m.end() == m.end(2) and BEFORE_WORD.match(verified, m.end())):
            continue  # "run 1 of 2", "2 of 2 new tests": no count of a run
        if (m.group(3) or "").lower() == "failed":
            said["failed of"].add((n, t))
            if not any((r[1], r[2]) == (n, t) for r in counts):
                fail("counts/unknown", f'"{n} of {t} failed" is no run of the log')
        else:
            said["of"].add((n, t))
            if not any((r[0], r[2]) == (n, t) for r in counts):
                fail("counts/unknown", f'"{n} of {t}" is no run of the log ({", ".join(f"{r[0]} of {r[2]}" for r in runs)})')
    elif m.group(4):
        said["passed"].add(int(m.group(4)))
        if not any(r[0] == int(m.group(4)) for r in counts):
            fail("counts/unknown", f'"{m.group(4)} passed" is no run of the log')
    else:
        said["failed"].add(int(m.group(5)))
        if not any(r[1] == int(m.group(5)) for r in counts):
            fail("counts/unknown", f'"{m.group(5)} failed" is no run of the log')
for p, f_, t in runs:
    if p not in said["passed"] and (p, t) not in said["of"]:
        fail("counts/missing", f"the run with {p} passed of {t} is not stated")
    if f_ and f_ not in said["failed"] and (f_, t) not in said["failed of"]:
        fail("counts/missing", f"the run with {f_} failed of {t} does not state its failures")

for line in failures:
    print(line)
print(f"check-report: FAIL, {len(failures)} finding(s)" if failures else "check-report: PASS")
sys.exit(1 if failures else 0)
