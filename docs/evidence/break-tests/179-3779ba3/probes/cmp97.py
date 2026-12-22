# cmp96.py: the kept counterexamples, bt95 (277b373 = 26acf2d) against bt96 (e3f740e, the round-94 fix)
# a452f2f), this head's (bt92 probe-{k,b}-*, e3f740e) and the fix's (bt92 pf-{k,b}-*): for each, the outcome as a
# normalised signature (rc line, what ran, passed / skipped / failed, the failing rows, each failure's and skip's
# reason, the stand-in's messages, the direct probes' answers, and what containment found left)
import os
import re
import sys

S = "/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad"
OLD, NEW = f"{S}/bt96", f"{S}/bt97"
KEEP = re.compile(r"^(FAIL|ERROR): |^AssertionError|^[A-Za-z]*Error: |skipped |^Ran |^OK|^FAILED|CONTAINMENT|"
                  r"hide_from_proc\(|^  H|^== |^left|cprobe|^hidden|^namespace|^as it is|ONFS: left|\(failures=")


def norm(line):
    line = re.sub(r"/tmp/[^\s'\"),:]*", "<path>", line)
    line = re.sub(r"\b0x[0-9a-f]+\b", "<addr>", line)
    line = re.sub(r"\b\d+\.\d+s\b", "<t>s", line)
    line = re.sub(r"\b\d{3,}\b", "<n>", line)
    line = re.sub(r"(owner|pid) <n>", r"\1 <n>", line)
    return line.rstrip()


def signature(log):
    if not os.path.exists(log):
        return None
    out = []
    with open(log, encoding="utf-8", errors="replace") as f:
        for line in f:
            if KEEP.search(line) and not line.startswith("Traceback"):
                out.append(norm(line)[:400])
    return out


def summary(sig):
    if sig is None:
        return "(no log)"
    ran = [s for s in sig if s.startswith(("Ran ", "OK", "FAILED"))]
    return " ".join(ran)[:160] + f" | {sum(1 for s in sig if s.startswith(('FAIL:', 'ERROR:')))} failing rows"


names = sys.argv[1:]
same_last = same_fix = 0
for name in names:
    bare = name.split("-", 1)[1]
    last = signature(f"{OLD}/pf-{name}.log")
    head = signature(f"{NEW}/pf-{name}.log")
    fix = head
    a = "same" if last == head else ("no last run" if last is None else "DIFF")
    b = "same" if head == fix else "DIFF"
    same_last += a == "same"
    same_fix += b == "same"
    print(f"{name:28} last->e3f740e: {a:11} e3f740e->fix: {b:5} | e3f740e: {summary(head)}")
    for label, x, y in (("last->e3f740e", last, head), ("e3f740e->fix", head, fix)):
        if x is not None and y is not None and x != y:
            xs, ys = set(x), set(y)
            for s in sorted(xs - ys)[:6]:
                print(f"    {label} only before: {s[:260]}")
            for s in sorted(ys - xs)[:6]:
                print(f"    {label} only after:  {s[:260]}")
print(f"{len(names)} kept: last->e3f740e same {same_last}; e3f740e->fix same {same_fix}")
