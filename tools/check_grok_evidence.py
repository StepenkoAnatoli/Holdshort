#!/usr/bin/env python3
"""Recompute the numbers in docs/evidence/grok-openrouter's written summaries from the raw files committed beside them.

    python3 tools/check_grok_evidence.py [--raw] [FOLDER]

It reads the raw files, writes down what each summary must therefore say, and compares: the spend tables cell by cell
with their totals, the key-usage arithmetic, the sha256 values, the README's table of the two paid runs, every number
in the README's index, and the re-grade tables. A number in the index that no raw file explains is a problem, so a new
one has to be added here. What no committed file can prove is listed (NOT_CHECKED), never counted as checked.
Exit 0 when all agree, 1 with one line per problem. --raw also lists the raw files that were read, with their sha256."""
import hashlib
import json
import re
import sys
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "docs" / "evidence" / "grok-openrouter"
SIX = D("0.000001")
NOT_CHECKED = (
    "key-usage.md, the snapshot values themselves (key-before.json, key-after.json were never committed); only their "
    "arithmetic, the two runs' agreement and run 1's equality with the reported costs are checked",
    "spend tables: the time of each call (the results record none; only the last calibration call is compared, with "
    "finished-at)",
    "the response-content and decision sha256 values: only that every file naming one names the same (response-content.txt "
    "and the brief and policy behind a decision were never committed)",
    "private-manifest-summary.json: the hashes and counts of private files (the counts are compared with the validators')",
    "README.md outside its two tables and the sentences named above: it describes commits and rules, not results",
    "the commit a grader or probe ran on, where its file names none (such as 0/66 on b2c1ab4)",
)


class Evidence:
    def __init__(self, folder: Path):
        self.dir, self.problems, self.checked, self.read = folder, [], 0, {}

    def text(self, name: str) -> str:
        raw = (self.dir / name).read_bytes()
        self.read[name] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8")

    def json(self, name: str):
        return json.loads(self.text(name), parse_float=D)

    def same(self, where: str, said, want) -> None:
        self.checked += 1
        if str(said) != str(want):
            self.problems.append(f"{where}: says {said}, the raw files give {want}")

    def find(self, where: str, pattern: str, text: str):
        m = re.search(pattern, text, re.M | re.S)
        if m is None:
            self.problems.append(f"{where}: nothing matches {pattern!r}")
        return m


def rows(text: str, first: str) -> list:
    """The cells of every row of the first Markdown table whose header starts with `first`."""
    lines = text.splitlines()
    at = next((i for i, line in enumerate(lines) if line.startswith(first)), None)
    out = []
    for line in lines[at + 2:] if at is not None else ():
        if not line.startswith("|"):
            break
        out.append([c.strip() for c in line.strip().strip("|").split(" | ")])
    return out


def paid_run(ev: Evidence, n: int) -> dict:
    """run-N: its calls from the results and the dispatch output; checks spend-table.md, key-usage.md and hashes.txt."""
    run = f"run-{n}"
    results, log = ev.json(f"{run}/calibration-results.json"), ev.text(f"{run}/calibration.log")
    dispatch = ev.text(f"{run}/dispatch-txn.txt")
    calls = []
    for model in re.findall(r"^== (\S+):", log, re.M):  # the order they ran in
        m = results["models"][model]
        calls += [(f"{model}:{c['task']}", c) for c in m["calls"]]
        calls += [(f"{model}:x:{c['task']}", c) for c in m.get("extra-calls", [])]
        calls.append((f"{model}:headroom", m["headroom"]))
    want = [["calibration", label, c["model-reported"], c["provider-reported"], c["http-status"], c["prompt-tokens"],
             c["completion-tokens"], c["reasoning-tokens"], c["cost-usd"].quantize(SIX), c["cost-source"]] for label, c in calls]
    d = ev.find(f"{run}/dispatch-txn.txt", r"HTTP (\d+), model (\S+), provider (\w+).*?tokens (\d+)\+(\d+) "
                r"\(reasoning (\d+)\), cost \$([\d.]+) \((.+?)\); content", dispatch)
    task, spent = (ev.find(f"{run}/dispatch-txn.txt", p, dispatch).group(1)
                   for p in (r"^Dispatching decision \w+ for (\S+) to", r"spent so far \$([\d.]+)"))
    want.append(["dispatch", task, d[2], d[3], d[1], d[4], d[5], d[6], D(d[7]).quantize(SIX), d[8]])
    table = ev.text(f"{run}/spend-table.md")
    said = rows(table, "| # | time")
    ev.same(f"{run}/spend-table.md, rows", len(said), len(want))
    for i, (s, w) in enumerate(zip(said, want), 1):
        ev.same(f"{run}/spend-table.md, row {i}, #", s[0], i)
        for col, a, b in zip(("kind", "label", "model", "provider", "HTTP", "prompt tok", "completion tok", "reasoning tok",
                              "cost", "cost source"), s[2:], w):
            ev.same(f"{run}/spend-table.md, row {i}, {col}", a, b)
    finished = re.match(r"(\d{4}-\d\d-\d\d)T(\d\d)(:\d\d:\d\d)Z", results["finished-at"])
    ev.same(f"{run}/spend-table.md, time of the last calibration call (UTC+2)", said[len(want) - 2][1],
            f"{finished[1]} {int(finished[2]) + 2:02}{finished[3]}")
    calibration = sum((c["cost-usd"] for _, c in calls), D(0))
    exact = calibration + D(d[7])
    total = exact.quantize(SIX)
    ev.same(f"{run}/calibration.log, ledger total", ev.find(f"{run}/calibration.log", r"ledger total \$([\d.]+)", log)[1],
            calibration.quantize(SIX))
    ev.same(f"{run}/dispatch-txn.txt, spent so far", spent, calibration.quantize(SIX))
    foot = table.splitlines()[-1]
    ev.same(f"{run}/spend-table.md, total", re.findall(r"^\d+ settled calls; ledger total \$[\d.]+\d", foot),
            [f"{len(want)} settled calls; ledger total ${total}"])
    if n == 1:
        cells = sum((w[8] for w in want), D(0))
        ev.same(f"{run}/spend-table.md, the other numbers of the total", re.findall(r"\$([\d.]+\d)", foot)[1:],
                [str(x) for x in (exact, calibration, D(d[7]), cells)])
        ev.same(f"{run}/spend-table.md, how many costs", re.findall(r"the (\d+) reported costs, \S+ \((\d+) in", foot),
                [(str(len(want)), str(len(calls)))])
    usage = ev.text(f"{run}/key-usage.md")
    snaps = [[D(x) for x in r[1:]] for r in rows(usage, "| snapshot")]
    for r in snaps:
        ev.same(f"{run}/key-usage.md, limit - usage", r[2], r[0] - r[1])
    billed = snaps[-1][1] - snaps[0][1]
    ev.same(f"{run}/key-usage.md, billed", ev.find(f"{run}/key-usage.md", r"during this run: \$([\d.]+\d)", usage)[1], billed)
    if n == 1:
        ev.same("run 1, billed against the sum of the reported costs", billed, exact)
    hashes = dict(line.rsplit(" ", 1) for line in ev.text(f"{run}/hashes.txt").splitlines())
    shas = {}
    for kind in ("protocol", "results"):
        name = f"{run}/calibration-{kind}.json"
        ev.text(name)
        shas[kind] = ev.read[name]
        ev.same(f"{run}/hashes.txt, {kind}", hashes[f"calibration/{kind}.json sha256"], shas[kind])
    ev.same(f"{run}/calibration.log, results.json sha256", ev.find(f"{run}/calibration.log", r"results\.json sha256 (\w+)", log)[1],
            shas["results"])
    ev.same(f"{run}/calibration-results.json, protocol-sha256", results["protocol-sha256"], shas["protocol"])
    decision = ev.json(f"{run}/decision-txn-report.json")["decision-sha256"]
    ev.same(f"{run}/hashes.txt, decision", hashes["txn-report decision sha256"], decision)
    ev.same(f"{run}/dispatch-txn.txt, decision", re.search(r"Dispatching decision (\w+)", dispatch)[1], decision)
    checks = re.findall(r"^check (\d+): PASS \(rc 0\)", ev.text(f"{run}/acceptance-checks-txn.txt"), re.M)
    labels = {}
    for model, m in results["models"].items():
        label = m.get("status") or f"legacy qualified={str(m['qualified']).lower()}"
        tallies = f"coding {sum(c['passed'] for c in m['calls'])}/{len(m['calls'])}"
        if "extra-calls" in m:
            tallies += f", extra {sum(c['passed'] for c in m['extra-calls'])}/{len(m['extra-calls'])}"
        labels[model] = f"{label}: {tallies}"
    return {"calls": len(want), "billed": billed, "total": total, "labels": labels, "shas": shas, "billed-after": snaps[-1][1],
            "billed-before": snaps[0][1], "checks": checks, "task-model": d[2], "results": results,
            "response": hashes["txn-report response-content sha256"]}


def readme_runs(ev: Evidence, readme: str, runs: list) -> None:
    ev.same("run 2 starts from run 1's usage", runs[1]["billed-before"], runs[0]["billed-after"])
    want = {"settled calls": [r["calls"] for r in runs], "billed on key": [f"${r['billed']}" for r in runs],
            "ledger total": [f"${r['total']}" for r in runs],
            **{f"calibration {k}.json sha256": [f"`{r['shas'][k]}`" for r in runs] for k in ("protocol", "results")},
            **{f"calibration {m} (as recorded then)": [r["labels"][m] for r in runs] for m in runs[0]["labels"]},
            "real task (txn-report)": [f"{r['task-model']}, both acceptance checks rc 0" if r["checks"] == ["1", "2"]
                                       else f"checks passed: {r['checks']}" for r in runs]}
    said = {r[0]: r[1:] for r in rows(readme, "| | run 1")}
    ev.same("README.md, rows of the paid runs", sorted(said), sorted(want))
    for name, values in want.items():
        for n, (a, b) in enumerate(zip(said.get(name, ("missing", "missing")), values), 1):
            ev.same(f"README.md, {name}, run {n}", a, b)
    ev.same("README.md, run 1's billed amount in the text", re.findall(
        r"Run 1's billed \$([\d.]+\d) is exactly the sum of the costs OpenRouter reported for its (\d+) calls", readme),
        [(str(runs[0]["billed"]), str(runs[0]["calls"]))])


def tests_run(ev: Evidence, name: str, failures: int | None = None) -> int:
    """The number of tests of a log that passed whole, with none skipped; with failures: that many failed instead."""
    text = ev.text(name)
    m = ev.find(name, r"^Ran (\d+) tests? in", text)
    end = re.findall(r"^(OK|FAILED)(?: \((.*)\))?$", text, re.M)[-1]
    if failures is None:
        ev.same(f"{name}, result", end, ("OK", ""))
    else:
        ev.same(f"{name}, failures", re.findall(r"failures=(\d+)", end[1]), [str(failures)])
    return int(m[1])


def probe(ev: Evidence, name: str) -> str:
    d = ev.json(name)
    outcomes = [t["outcome"] for t in d["per-task"]]
    ev.same(f"{name}, tasks", (d["tasks"], len(d["passed"])), (len(outcomes), outcomes.count("pass")))
    return f"{outcomes.count('pass')}/{len(outcomes)}"


def validator(ev: Evidence, folder: str) -> tuple:
    """(references, overlays, repeats) of a validator run in which every reference passed and every overlay failed."""
    d = ev.json(f"{folder}/refs-and-overlays-summary.json")
    if "per-task" in d:  # validation-grader-v3's shape
        refs = {t["id"]: t["reference"] for t in d["per-task"]}
        overlays = {f"{t['id']}/{o}": outcome for t in d["per-task"] for o, outcome in t["overlays"].items()}
        total = d["overlays"]["total"]
    else:
        refs, overlays, total = d["reference-outcomes"], d["overlay-outcomes"], d["overlays"]
        ev.same(f"{folder}, its own totals", (d["references-passing-every-repeat"], d["overlays-failing"]),
                (len(refs), len(overlays)))
    ev.same(f"{folder}, references passing every repeat", sum(set(v) == {"pass"} for v in refs.values()), len(refs))
    ev.same(f"{folder}, tasks", d["tasks"], len(refs))
    ev.same(f"{folder}, repeats", {len(v) for v in refs.values()}, {d["repeat"]})
    ev.same(f"{folder}, overlays that do not pass", sum("pass" not in str(o).split("/") for o in overlays.values()), total)
    log = ev.text(f"{folder}/validate_calibration_tasks-repeat3.txt")
    ev.same(f"{folder}, the validator's own count", re.findall(r"^(\d+) tasks, \d+ unique ids; repeat (\d+)", log, re.M),
            [(str(len(refs)), str(d["repeat"]))])
    return len(refs), total, d["repeat"]


def numbers(text: str) -> list:
    """The numbers of an index entry that are statements: not those in names, commits, labels (F-01, S13, v3, #186)."""
    text = re.sub(r"`[^`]*`|\bsha256\b|PROTOCOL-66|\breview[- ]\d+|\b[0-9a-f]{7}\b", " ", text)
    text = re.sub(r"\b[A-Z]-?\d+(?:/\d\d)*(?:\.\.[A-Z]-?\d+)?\b|\bv\d+\b|#\d+|\boriginal6\b", " ", text)
    return re.findall(r"\d+(?:/\d+)?", text)


def readme_index(ev: Evidence, readme: str) -> tuple:
    index = {r[0]: r[1] for r in rows(readme, "| path | contents")}
    want = {}
    first = "validation/validate_calibration_tasks-repeat3.txt"
    m = ev.find(first, r"^(\d+) tasks, \d+ unique ids; repeat (\d+)", ev.text(first))
    want[f"`{first}`"] = [m[1], m[2]]
    want["`validation/green-2-3-6-test_calibration_tasks.txt`"] = [tests_run(ev, "validation/green-2-3-6-test_calibration_tasks.txt")]
    red = "validation/red-1-old-grader-attack-tests.txt"
    tests_run(ev, red, 16)
    want[f"`{red}`"] = [16]
    red = "validation-grader-v3/red-F01-F02-F03-F05-test_grading_sandbox-on-b21dd89.txt"
    tests_run(ev, red, 4)
    want[f"`{red}`"] = [4]
    counts = None
    for v in range(3, 9):
        f = f"validation-grader-v{v}"
        refs, overlays, repeat = validator(ev, f)
        ev.same(f"{f}, the same tasks as before", (refs, overlays), counts or (refs, overlays))
        counts = (refs, overlays)
        ev.same(f"{f}, re-grade of the two saved answers", sorted(
            (k, r["verdict"]) for k, r in ev.json(f"{f}/regrade-txn-report.json")["txn-report"].items()),
            [("openrouter-run", "pass"), ("openrouter-run-2", "pass")])
        names = ["test_grading_sandbox", "test_calibration_tasks"] + (["test_grok_openrouter"] if v >= 5 else [])
        greens = [tests_run(ev, f"{f}/green-{n}{'-first-run' if v == 3 and n == names[0] else ''}.txt") for n in names]
        key = f"`{f}/validate_calibration_tasks-repeat3.txt`"
        if v == 3:
            want[key] = [refs, repeat]
            want[f"`{f}/refs-and-overlays-summary.json`"] = [refs, repeat, overlays]
            want[f"`{f}/green-test_calibration_tasks.txt`"] = [greens[1]]
            continue
        base = [refs, repeat, overlays]
        if v <= 5:
            want[f"{key}, `refs-and-overlays-summary.json`"] = base
            want[f"`{f}/green-test_grading_sandbox.txt`, `green-test_calibration_tasks.txt`" if v == 4
                 else f"`{f}/green-test_*.txt`"] = greens if v == 4 else greens + [0]
        else:
            want[f"{key}, `refs-and-overlays-summary.json`, `green-test_*.txt`, `regrade-txn-report.json`"] = base + greens + [0]
        if v == 4:
            want[f"`{f}/always-equal-probe-*.json`"] = [refs] + [probe(ev, f"{f}/always-equal-probe-{c}.json")
                                                                for c in ("b2c1ab4", "f5f79f5", "6976dc0")]
            continue
        head = {5: "46e2e5f", 6: "945c00a", 7: "a6cea41", 8: "1e485e8"}[v]
        both = {probe(ev, f"{f}/always-equal-probe-{k}-{head}.json") for k in ("flat", "nested")}
        ev.same(f"{f}, flat and nested probe agree", len(both), 1)
        one = sorted(both)[0]
        if v == 5:
            old = probe(ev, f"{f}/always-equal-probe-nested-fe8a7f6.json")
            want[f"`{f}/always-equal-probe-flat-{head}.json`, `always-equal-probe-nested-{head}.json`"] = [refs, one, old]
        else:
            want[f"`{f}/always-equal-probe-*.json`"] = [refs, one]
    ev.same("README.md, commits, the AlwaysEqual probe after each fix", re.findall(
        r"passed (\d+/\d+) after the first fix, (\d+/\d+) after the second", readme),
        [tuple(probe(ev, f"validation-grader-v4/always-equal-probe-{c}.json") for c in ("f5f79f5", "6976dc0"))])
    red = "validation-grader-v8/red-S32-on-b68667e.txt"
    tests_run(ev, red, 2)
    want[f"`{red}`, `red-T14-SpendGuard-on-b68667e.txt`"] = [2]
    want["`reviews/calibration-set-review.txt`"] = re.findall(
        r"^\[evidence copy: (\d+) quoted lines .* removed", ev.text("reviews/calibration-set-review.txt"), re.M)
    for name, contents in index.items():
        ev.same(f"README.md, index, {name}", numbers(contents), [str(x) for x in want.pop(name, [])])
    for name in want:
        ev.problems.append(f"README.md, index: no row {name}")
    return counts


def regrade(ev: Evidence, runs: list) -> None:
    text, raw = ev.text("regrade/README.md"), ev.json("regrade/regrade.json")
    names = ("openrouter-run", "openrouter-run-2")
    outputs = {r[0]: r for r in rows(text, "| run | model | response")}
    for name, run in zip(names, runs):
        r, said = raw["txn-report"][name], outputs[name]
        rcs = [str(c["rc"]) for c in r["checks-in-sandbox"]]
        ev.same(f"regrade/README.md, {name}", said[1:], [
            r["model"], f"`{run['response']}`", *rcs, str(all(r["report-totals-match"].values())), r["verdict"], r["original-verdict"]])
        ev.same(f"regrade/regrade.json, {name}, response sha256", [v for k, v in r.items() if "sha256" in k], [run["response"]])
        ev.same(f"regrade/README.md, {name}, short sha256", f"`{run['response'][:16]}…`" in text, True)
    answers = 0
    table = {(r[0], r[1]): r for r in rows(text, "| run | model | then")}
    for name, run in zip(names, runs):
        for model, m in run["results"]["models"].items():
            r, said = raw["calibration"][name][model], table[name, model]
            replies = m["calls"] + m.get("extra-calls", [])
            answers += len(replies)
            label = m.get("status") or "qualified (legacy 'qualified: true')"
            ev.same(f"regrade/README.md, {name} {model}", said[2:5], [
                f"{label} coding {r['original-coding']} extra {r['original-extra']}", str(len(replies)), str(r["raw-replies-saved"])])
            ev.same(f"regrade/regrade.json, {name} {model}, calls", (r["calls"], r["original-coding"]),
                    (len(replies), f"{sum(c['passed'] for c in m['calls'])}/{len(m['calls'])}"))
    ev.same("regrade/README.md, answers", re.findall(r"those (\d+) calibration answers", text), [str(answers)])


def check(folder: Path = HERE) -> Evidence:
    ev = Evidence(folder)
    try:
        readme = ev.text("README.md")
        runs = [paid_run(ev, 1), paid_run(ev, 2)]
        readme_runs(ev, readme, runs)
        counts = readme_index(ev, readme)
        regrade(ev, runs)
        private = ev.json("private-manifest-summary.json")
        ev.same("private-manifest-summary.json, tests, references, overlays",
                (private["hidden-test-files"], private["reference-files"], private["overlay-files"]), (counts[0], *counts))
    except (OSError, ValueError, KeyError, TypeError, IndexError, StopIteration, ArithmeticError) as exc:
        ev.problems.append(f"the evidence cannot be read as expected ({type(exc).__name__}: {exc})")
    return ev


def main(argv) -> int:
    raw = "--raw" in argv
    folders = [a for a in argv if a != "--raw"]
    ev = check(Path(folders[0]) if folders else HERE)
    for p in ev.problems:
        print(f"PROBLEM {p}")
    print(f"{ev.checked} values compared with {len(ev.read)} files: "
          + (f"{len(ev.problems)} problem(s)" if ev.problems else "all agree"))
    print("Not checked, because no committed file proves it:")
    for line in NOT_CHECKED:
        print(f"- {line}")
    if raw:
        for name, sha in sorted(ev.read.items()):
            print(f"{sha}  {name}")
    return 1 if ev.problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
