#!/usr/bin/env python3
"""Recompute the numbers in docs/evidence/grok-openrouter's written summaries from the raw files committed beside them.

    python3 tools/check_grok_evidence.py [--raw] [FOLDER]

It reads the raw files, writes down what each summary must therefore say, and compares: the spend tables cell by cell
with their totals, the key-usage arithmetic, the sha256 values, the calibration logs' lines, the README's table of the
two paid runs, the re-grade tables, and in the README's index the file names, the numbers, the commits a grader ran on
and pass, fail, RED and GREEN. A number in the index that no raw file explains is a problem, so a new one has to be added
here; so is a file that the index does not name. What is not compared is listed (NOT_CHECKED), never counted as checked.
Exit 0 when all agree, 1 with one line per problem. --raw also lists the raw files that were read, with their sha256."""
import ast
import fnmatch
import hashlib
import json
import re
import sys
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "docs" / "evidence" / "grok-openrouter"
SIX = D("0.000001")
SPEND_HEAD = ("| # | time (Asia/Jerusalem, UTC+2) | kind | label | model reported | provider | HTTP | prompt tok | completion tok "
              "| reasoning tok | ledger cost USD | cost source |")
SPEND_LEGEND = ("'usage.cost' rows book the cost OpenRouter reported; 'tokens x bound price' rows book a deliberate upper bound "
                "(the billed amount is in key-usage.md).")
HEADS = {4: "6976dc0", 5: "46e2e5f", 6: "945c00a", 7: "a6cea41", 8: "1e485e8"}  # validation-grader-vN: the grader's commit
NOT_CHECKED = (
    "key-usage.md, the snapshot values themselves (key-before.json, key-after.json were never committed); only their "
    "arithmetic, the two runs' agreement and run 1's equality with the reported costs are checked",
    "spend tables: the time of each call (the results record none; only their order and the last calibration call, with "
    "finished-at, are compared)",
    "the response-content and decision sha256 values: only that every file naming one names the same (response-content.txt "
    "and the brief and policy behind a decision were never committed)",
    "private-manifest-summary.json: everything but the counts of tests, references and overlays (compared with the validators') "
    "and the protocol version",
    "the commit a grader or probe ran on beyond what a summary's head or a file's own name says",
    "README.md outside the paid-run table, the index and the two sentences on run 1's billed amount and the AlwaysEqual "
    "probe: it describes commits, rules and graders, not results",
    "README.md, index: the descriptions in words (what a test, review or attack is about, review numbers, labels such as S27 or F-01, "
    "which known commit addresses a finding, 'nothing redacted'), and the order of the rows",
    "regrade/README.md outside its two tables, the number of answers and the sentence on the later re-grade",
    "RED and GREEN logs: that every test of a GREEN one is ok, that a RED one shows as many failures as it counts, and the "
    "counts the index gives; not which tests ran, or why one failed",
    "the validators' logs: only the tasks, the references' results, the totals and the verdict; not the task sets, "
    "assertion counts, times or what the starting code did",
    "the AlwaysEqual probes: only the outcomes' counts and which tasks passed; not the other tasks' names or sets",
    "the reviews' text beyond the reviewed commit; the attack outcome classes, the CI simulations, the overlay and "
    "spec-gap comparison and red-2-3-6; the regression-gate logs beyond their last line",
    "routes, refusals and the guard check: only the route taken, the decision's sha256 and that each refusal refused; not "
    "their reasons, gates, deadlines or paths",
    "dispatch-txn.txt: the token limit, estimate, worst case, reservation, times and reply length; "
    "acceptance-checks-txn.txt: the commands and what they expected, beyond the category totals; "
    "model-written-report.txt beyond its totals; calibration.log: the stop-at",
)


class Evidence:
    def __init__(self, folder: Path):
        self.dir, self.problems, self.checked, self.read, self.rows = folder, [], 0, {}, {}

    def text(self, name: str) -> str:
        raw = (self.dir / name).read_bytes()
        self.read[name] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8")

    def json(self, name: str):
        def once(pairs):
            if len(dict(pairs)) != len(pairs):  # json would keep the last and say nothing
                raise ValueError(f"{name} names a member twice: {[k for k, _ in pairs]}"[:300])
            return dict(pairs)
        return json.loads(self.text(name), parse_float=D, object_pairs_hook=once)

    def same(self, where: str, said, want) -> None:
        """Compared as text, so never a set of more than one member: its order changes from run to run."""
        self.checked += 1
        if str(said) != str(want):
            self.problems.append(f"{where}: says {said}, the raw files give {want}")

    def find(self, where: str, pattern: str, text: str):
        m = re.search(pattern, text, re.M | re.S)
        if m is None:
            self.problems.append(f"{where}: nothing matches {pattern!r}")
        return m


    def says(self, where: str, text: str, *phrases) -> None:
        for phrase in phrases:
            self.same(f"{where}, says {phrase!r}", phrase in text, True)

    def table(self, name: str, text: str, first: str, width: int, key: int = 1) -> dict:
        """The rows of the one Markdown table of file `name` whose header starts with `first`: {key: cells}, the key being
        the first cell, or the first `key` cells. A second such table, a row with another number of cells and a key named
        twice are problems. The caller compares the keys with the data; untabled() finds rows outside every table."""
        lines, out = text.splitlines(), {}
        heads = [i for i, line in enumerate(lines) if line.startswith(first)]
        self.same(f"{name}, tables that start {first!r}", len(heads), 1)
        seen = self.rows.setdefault(name, set())
        for head in heads[:1]:
            self.same(f"{name}, line {head + 2}", "".join(lines[head + 1:head + 2]), "|" + "---|" * width)
            seen.update((head, head + 1))
            for i in range(head + 2, len(lines)):
                if not lines[i].startswith("|"):
                    break
                seen.add(i)
                cells = [c.strip() for c in lines[i].strip().strip("|").split(" | ")]
                named = cells[0] if key == 1 else tuple(cells[:key])
                self.same(f"{name}, line {i + 1}, cells", len(cells), width)
                if named in out:
                    self.problems.append(f"{name}, line {i + 1}: a second row {named}")
                elif len(cells) == width:
                    out[named] = cells
        return out

    def untabled(self, name: str, text: str) -> None:
        self.same(f"{name}, lines with a | outside its tables", [
            i + 1 for i, line in enumerate(text.splitlines()) if "|" in line and i not in self.rows.get(name, ())], [])

    def two_lines(self, name: str, text: str) -> list:
        """The title and the closing line of a file that holds nothing else outside its table."""
        left = [line for i, line in enumerate(text.splitlines()) if line.strip() and i not in self.rows.get(name, ())]
        self.same(f"{name}, lines outside the table", len(left), 2)
        return left if len(left) == 2 else ["", ""]


def calibration_log(ev: Evidence, where: str, log: str, results: dict, calls: list) -> None:
    """Every line of calibration.log that names a call or sums up a model, against the results."""
    said = [(m, c or "", t, r, int(p), int(q), D(x).normalize()) for m, c, t, r, p, q, x in re.findall(
        r"^(\S+) (?:\[(\S+)\] )?(\S+): (\w+)(?: model=\S+ provider=\S+)? tokens=(\d+)\+(\d+) cost=\$([\d.]+)$", log, re.M)]
    want = [(label.split(":")[0], c.get("category", ""), c.get("task", "headroom"), "PASS" if c["passed"] else "FAIL",
             c["prompt-tokens"], c["completion-tokens"], c["cost-usd"].normalize()) for label, c in calls]
    ev.same(f"{where}, calls", len(said), len(want))
    for s, w in zip(said, want):
        ev.same(f"{where}, {w[0]} {w[2]}", s, w)
    named = re.findall(r"^(\S+) .* model=(\S+) provider=(\S+) tokens=", log, re.M)
    ev.same(f"{where}, model and provider", sorted(set(named)), sorted((m, m, "xAI") for m in results["models"]) if named else [])
    ends = re.findall(r"^== (\S+): coding (\S+?)(?:, extra (\S+) (\{.*\}))?, headroom (\w+), identity (\w+) => (\S+)$", log, re.M)
    ev.same(f"{where}, models", sorted(e[0] for e in ends), sorted(results["models"]))
    for model, coding, extra, by, headroom, identity, label in ends:
        m, tally = results["models"][model], {}
        for c in m.get("extra-calls", []):
            t = tally.setdefault(c["category"], [0, 0])
            t[0], t[1] = t[0] + c["passed"], t[1] + 1
        ev.same(f"{where}, {model}", (coding, extra, sorted(ast.literal_eval(by or "{}").items()), headroom, identity, label), (
            f"{sum(c['passed'] for c in m['calls'])}/{len(m['calls'])}",
            f"{sum(t[0] for t in tally.values())}/{sum(t[1] for t in tally.values())}" if tally else "", sorted(tally.items()),
            "PASS" if m["headroom"]["passed"] else "FAIL", "ok" if m["identity-ok"] else "wrong",
            m.get("status") or ("QUALIFIED" if m["qualified"] else "NOT")))


def refusals(ev: Evidence, run: str, decision: dict) -> None:
    """The route files take the route they are listed for, and every refusal refused."""
    def route(name):
        return re.findall(r"^Route:\s+(\S+)", ev.text(f"{run}/{name}"), re.M)
    text = ev.text(f"{run}/route-txn-report.txt")
    ev.same(f"{run}/route-txn-report.txt, route, profile, decision", [*route("route-txn-report.txt"), *re.findall(
        r"^Profile:\s+(\S+)", text, re.M), *re.findall(r"^Decision:\s+(\S+)", text, re.M)],
        [decision["route"], decision["profile"], decision["decision-sha256"]])
    for name in ("route-csv-summary.txt", "refusal-route-risky-wipe.txt"):
        ev.same(f"{run}/{name}, route", route(name), ["blocked"])
    ev.same(f"{run}/refusal-replay.txt", re.findall(r"^REFUSED: decision (\w+) was already used", ev.text(
        f"{run}/refusal-replay.txt"), re.M), [decision["decision-sha256"]])
    for name in ("refusal-blocked.txt", "refusal-replay.txt", "refusal-send-child.txt", "guard-fake-missing.txt"):
        if run == "run-1":
            continue
        for part in re.split(r"^== ", ev.text(f"{run}/{name}"), flags=re.M)[1:]:
            routed = name.startswith("guard") and part.startswith("route ")  # the route decides; the dispatch refuses
            ev.same(f"{run}/{name}, {part.splitlines()[0]}", ("\nREFUSED" in part, re.findall(r"^rc=(\d+)", part, re.M)),
                    (not routed, ["0" if routed else "3"]))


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
    ev.same(f"{run}/spend-table.md, title", table.splitlines()[0],
            f"# {run} (openrouter-run{'' if n == 1 else f'-{n}'}) per-call spend")
    ev.same(f"{run}/spend-table.md, columns", table.splitlines()[2], SPEND_HEAD)
    said = list(ev.table(f"{run}/spend-table.md", table, "| # | time", 12).values())
    ev.same(f"{run}/spend-table.md, rows", len(said), len(want))
    for i, (s, w) in enumerate(zip(said, want), 1):
        ev.same(f"{run}/spend-table.md, row {i}, #", s[0], i)
        for col, a, b in zip(("kind", "label", "model", "provider", "HTTP", "prompt tok", "completion tok", "reasoning tok",
                              "cost", "cost source"), s[2:], w):
            ev.same(f"{run}/spend-table.md, row {i}, {col}", a, b)
    ev.same(f"{run}/spend-table.md, calls in the order of their times", [r[1] for r in said], sorted(r[1] for r in said))
    finished = re.match(r"(\d{4}-\d\d-\d\d)T(\d\d)(:\d\d:\d\d)Z", results["finished-at"])
    ev.same(f"{run}/spend-table.md, time of the last calibration call (UTC+2)", said[len(want) - 2][1],
            f"{finished[1]} {int(finished[2]) + 2:02}{finished[3]}")
    calibration = sum((c["cost-usd"] for _, c in calls), D(0))
    exact = calibration + D(d[7])
    total = exact.quantize(SIX)
    ev.same(f"{run}/calibration.log, ledger total", ev.find(f"{run}/calibration.log", r"ledger total \$([\d.]+)", log)[1],
            calibration.quantize(SIX))
    ev.same(f"{run}/dispatch-txn.txt, spent so far", spent, calibration.quantize(SIX))
    ev.same(f"{run}/calibration-results.json, spent-total-usd", results["spent-total-usd"], calibration.quantize(SIX))
    calibration_log(ev, f"{run}/calibration.log", log, results, calls)
    foot = ev.two_lines(f"{run}/spend-table.md", table)[1]
    ev.same(f"{run}/spend-table.md, total", re.findall(r"^\d+ settled calls; ledger total \$[\d.]+\d", foot),
            [f"{len(want)} settled calls; ledger total ${total}"])
    if n == 2:
        ev.same(f"{run}/spend-table.md, amounts of the total", re.findall(r"\$([\d.]+\d)", foot), [str(total)])
    ev.same(f"{run}/spend-table.md, legend", foot.endswith(SPEND_LEGEND), True)
    if n == 1:
        cells = sum((w[8] for w in want), D(0))
        ev.same(f"{run}/spend-table.md, the other numbers of the total", re.findall(r"\$([\d.]+\d)", foot)[1:],
                [str(x) for x in (exact, calibration, D(d[7]), cells)])
        ev.same(f"{run}/spend-table.md, how many costs", re.findall(r"the (\d+) reported costs, \S+ \((\d+) in", foot),
                [(str(len(want)), str(len(calls)))])
    usage = ev.text(f"{run}/key-usage.md")
    ev.same(f"{run}/key-usage.md, title", usage.splitlines()[0], f"# {run} key usage (numbers only)")
    shots = ev.table(f"{run}/key-usage.md", usage, "| snapshot | limit USD | usage USD | limit remaining USD |", 4)
    ev.same(f"{run}/key-usage.md, snapshots", list(shots),
            ["key-before.json", *["key-after-calibration.json"] * (n == 2), "key-after.json"])
    snaps = [[D(x) for x in r[1:]] for r in shots.values()]
    for r in snaps:
        ev.same(f"{run}/key-usage.md, limit - usage", r[2], r[0] - r[1])
    billed = snaps[-1][1] - snaps[0][1]
    ev.same(f"{run}/key-usage.md, billed", ev.two_lines(f"{run}/key-usage.md", usage)[1],
            f"Billed on the key during this run: ${billed} (numbers only; no key, label or header recorded).")
    ev.same(f"{run}, the ledger books no less than was billed", total >= billed.quantize(SIX), True)
    if n == 1:
        ev.same("run 1, billed against the sum of the reported costs", billed, exact)
    lines = ev.text(f"{run}/hashes.txt").splitlines()
    hashes = dict(line.rsplit(" ", 1) for line in lines)
    ev.same(f"{run}/hashes.txt, lines", (len(lines), len(hashes)), (4, 4))
    shas = {}
    for kind in ("protocol", "results"):
        name = f"{run}/calibration-{kind}.json"
        ev.text(name)
        shas[kind] = ev.read[name]
        ev.same(f"{run}/hashes.txt, {kind}", hashes[f"calibration/{kind}.json sha256"], shas[kind])
    ev.same(f"{run}/calibration.log, results.json sha256", ev.find(f"{run}/calibration.log", r"results\.json sha256 (\w+)", log)[1],
            shas["results"])
    ev.same(f"{run}/calibration.log, protocol.json sha256", re.findall(r"^protocol\.json sha256 (\w+)", log), [shas["protocol"]])
    ev.same(f"{run}/calibration-results.json, protocol-sha256", results["protocol-sha256"], shas["protocol"])
    block = ev.json(f"{run}/decision-txn-report.json")
    decision = block["decision-sha256"]
    refusals(ev, run, block)
    ev.same(f"{run}/hashes.txt, decision", hashes["txn-report decision sha256"], decision)
    ev.same(f"{run}/dispatch-txn.txt, decision", re.search(r"Dispatching decision (\w+)", dispatch)[1], decision)
    accepted = ev.text(f"{run}/acceptance-checks-txn.txt")
    checks = re.findall(r"^check (\d+): PASS \(rc 0\)", accepted, re.M)
    ev.same(f"{run}/acceptance-checks-txn.txt, checks", re.findall(r"^check (\S+)", accepted, re.M), [f"{c}:" for c in checks])
    totals = ev.find(f"{run}/acceptance-checks-txn.txt", r"deduped sample \((.+?)\)", accepted)[1].split(", ")
    ev.same(f"{run}/model-written-report.txt, totals", sorted(re.findall(
        r"^\w+: [\d.]+$", ev.text(f"{run}/model-written-report.txt"), re.M)), sorted(t.replace(" ", ": ") for t in totals))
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
    ev.says("README.md, paid runs", readme, "\n| | run 1 (`openrouter-run`) | run 2 (`openrouter-run-2`) |\n")
    said = {k: r[1:] for k, r in ev.table("README.md", readme, "| | run 1", 3).items()}
    ev.same("README.md, rows of the paid runs", sorted(said), sorted(want))
    for name, values in want.items():
        for n, (a, b) in enumerate(zip(said.get(name, ("missing", "missing")), values), 1):
            ev.same(f"README.md, {name}, run {n}", a, b)
    ev.same("README.md, run 1's billed amount in the text", re.findall(
        r"Run 1's billed \$([\d.]+\d) is exactly the sum of the costs OpenRouter reported for its (\d+) calls", readme),
        [(str(runs[0]["billed"]), str(runs[0]["calls"]))])


def tests_run(ev: Evidence, name: str, failures: int | None = None) -> int:
    """The number of tests of a unittest log. A green one ran every test, one "ok" each, and skipped none; a red one shows as
    many FAIL and ERROR lines as it counts; with failures: that many failures."""
    text = ev.text(name)
    ran, end = re.findall(r"^Ran (\d+) tests? in", text, re.M), re.findall(r"^(OK|FAILED)(?: \((.*)\))?$", text, re.M)
    ev.same(f"{name}, its Ran and result lines", (len(ran), len(end)), (1, 1))
    if len(ran) != 1 or len(end) != 1:
        return -1
    bad = len(re.findall(r"\.\.\. (?:FAIL|ERROR)$", text, re.M))
    if name.rpartition("/")[2].startswith("green"):
        ev.same(f"{name}, result", end[0], ("OK", ""))
        ev.same(f"{name}, tests, ok, not ok", (len(re.findall(r"^test_\w+ \(", text, re.M)), len(re.findall(
            r"(?:^|\.\.\. )ok$", text, re.M)), bad), (int(ran[0]), int(ran[0]), 0))
    else:
        counts = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", end[0][1])}
        ev.same(f"{name}, result", end[0][0], "FAILED")
        ev.same(f"{name}, FAIL and ERROR lines", bad, counts.get("failures", 0) + counts.get("errors", 0))
        ev.same(f"{name}, some", bad > 0, True)
        if failures is not None:
            ev.same(f"{name}, failures", counts.get("failures"), failures)
    return int(ran[0])


def probe(ev: Evidence, name: str) -> str:
    d = ev.json(name)
    outcomes = [t["outcome"] for t in d["per-task"]]
    ev.same(f"{name}, tasks, passed, by-outcome", (d["tasks"], d["passed"], sorted(d["by-outcome"].items())), (
        len(outcomes), [t["id"] for t in d["per-task"] if t["outcome"] == "pass"], sorted((o, outcomes.count(o)) for o in set(outcomes))))
    return f"{outcomes.count('pass')}/{len(outcomes)}"


def validator_log(ev: Evidence, name: str) -> tuple:
    """(tasks, repeats) of the validator's log, in which every reference passed every repeat and the verdict is OK."""
    log = ev.text(name)
    m = ev.find(name, r"^(\d+) tasks, (\d+) unique ids; repeat (\d+)", log)
    refs = re.findall(r"^\S+\.json +(\S+) .*? ref=(\S+) start=", log, re.M)
    ev.same(f"{name}, tasks, references", (int(m[1]), int(m[2]), sorted({r for _, r in refs})), (
        len(refs), len(dict(refs)), ["/".join(["pass"] * int(m[3]))]))
    ev.same(f"{name}, verdict", re.findall(r"^validate_calibration_tasks: (\w+)", log, re.M), ["OK"])
    return sorted(i for i, _ in refs), int(m[3])


def validator(ev: Evidence, folder: str, head: str | None) -> tuple:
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
        ev.same(f"{folder}, head, validator-ok, problems", (d["head"], d["validator-ok"], d["problems"]), (head, True, []))
    ev.same(f"{folder}, references passing every repeat", sum(set(v) == {"pass"} for v in refs.values()), len(refs))
    ev.same(f"{folder}, tasks", d["tasks"], len(refs))
    ev.same(f"{folder}, repeats", {len(v) for v in refs.values()}, {d["repeat"]})
    ev.same(f"{folder}, overlays that do not pass", sum("pass" not in str(o).split("/") for o in overlays.values()), total)
    ev.same(f"{folder}, the validator's own log", validator_log(ev, f"{folder}/validate_calibration_tasks-repeat3.txt"),
            (sorted(refs), d["repeat"]))
    return len(refs), total, d["repeat"]


def numbers(text: str) -> list:
    """The numbers of an index entry that are statements: not those in names, commits, labels (F-01, S13, v3, #186)."""
    text = re.sub(r"`[^`]*`|\bsha256\b|PROTOCOL-66|\breview[- ]\d+|\b[0-9a-f]{7}\b", " ", text)
    text = re.sub(r"\b[A-Z]-?\d+(?:/\d\d)*(?:\.\.[A-Z]-?\d+)?\b|\bv\d+\b|#\d+|\boriginal6\b", " ", text)
    return re.findall(r"\d+(?:/\d+)?", text)


NO_UNITTEST = ("validation/green-1-attack-outcome-classes.txt", "validation/red-2-3-6-old-store-validator-runner.txt",
               "validation/red-green-4-5-overlays-and-spec-gaps.txt")  # named red or green, but no unittest log
COMMIT = r"\b(?=[a-f]*\d)[0-9a-f]{7}\b"


def index_files(ev: Evidence, index: dict) -> None:
    """The index names every file and only files that exist; RED and GREEN rows, the commits logs and probes ran on, and
    the reviewed commits say what the files say."""
    files = sorted(p.relative_to(ev.dir).as_posix() for p in ev.dir.rglob("*") if p.is_file())
    named = {"README.md"}
    for key, contents in index.items():
        names, where, matched = re.findall(r"`([^`]+)`", key), f"README.md, index, {key}", []
        for name in names:  # `folder/a`, `b`: b is in the same folder
            pattern = name if "/" in name or name == names[0] else names[0].rpartition("/")[0] + "/" + name
            found = [f for f in files if fnmatch.fnmatchcase(f, pattern)]
            ev.same(f"{where}, {name} exists", bool(found), True)
            matched += found
        named.update(matched)
        logs = [f.rpartition("/")[2] for f in matched]
        colour = {("red",): "RED", ("green",): "GREEN"}.get(tuple({f.split("-")[0] for f in logs}))
        said = re.match(r"(?:\d+ )?(RED|GREEN)\b", contents)
        if colour and said:
            ev.same(f"{where}, colour", said[1], colour)
        ran_on = {c for f in logs for c in re.findall(COMMIT, f)}
        if key.startswith("`validation-grader") and ran_on:
            ev.same(f"{where}, commits", sorted(set(re.findall(COMMIT, contents))), sorted(ran_on))
        if key.startswith("`reviews/") and matched:
            label = ev.find(matched[0], r"^Reviewed commit: (\w{7}) ", ev.text(matched[0]))[1]
            ev.same(f"{where}, reviewed commit", re.findall(rf"(?: of | at )({COMMIT})", contents)[:1], [label])
            ev.same(f"{where}, file name", [c for c in ran_on if c != label], [])
        if key.startswith("`") and "run_regression" in key:
            ev.same(f"{where}, all PASS", ("(all PASS)" in contents, "\nREGRESSION GATE: all checks PASS" in ev.text(matched[0])),
                    (True, True))
    readme = ev.text("README.md")
    ev.table("README.md", readme, "| evidence | graded by |", 2)
    known = {c for commit in ev.table("README.md", readme, "| commit | what |", 2) for c in re.findall(COMMIT, commit)}
    ev.untabled("README.md", readme)
    for f in files:
        if f.startswith("reviews/"):
            known.update(re.findall(COMMIT, "\n".join(ev.text(f).splitlines()[:6])))
    for key, contents in index.items():
        ev.same(f"README.md, index, {key}, commits nobody else names", sorted(set(re.findall(COMMIT, contents)) - known), [])
    for f in files:
        if f not in named:
            ev.problems.append(f"README.md, index: {f} is in no row")
        if re.match(r"(?:red|green)-", f.rpartition("/")[2]) and f not in NO_UNITTEST:
            tests_run(ev, f)


def readme_index(ev: Evidence, readme: str, protocol: int) -> tuple:
    index = {k: r[1] for k, r in ev.table("README.md", readme, "| path | contents |", 2).items()}
    index_files(ev, index)
    ev.says("README.md, index, private-manifest-summary.json", index["`private-manifest-summary.json`"], f"protocol v{protocol} ")
    want = {}
    first = "validation/validate_calibration_tasks-repeat3.txt"
    ids, repeat = validator_log(ev, first)
    want[f"`{first}`"] = [len(ids), repeat]
    want["`validation/green-2-3-6-test_calibration_tasks.txt`"] = [tests_run(ev, "validation/green-2-3-6-test_calibration_tasks.txt")]
    red, green = "validation/red-1-old-grader-attack-tests.txt", "validation/green-1-test_grading_sandbox.txt"
    ran = tests_run(ev, red, 16)
    want[f"`{red}`"], want[f"`{green}`"] = [ran, 16], [ran]
    before, after = (set(re.findall(r"^(test_\w+) \(", ev.text(f), re.M)) for f in (red, green))
    ev.same(f"{green}, the same tests and one more", (tests_run(ev, green), sorted(before - after), len(after - before)), (ran + 1, [], 1))
    green = "validation-grader-v5/green-N01-N02-test_grading_sandbox-before-gate.txt"
    want[f"`{green}`"] = [tests_run(ev, green)]
    red = "validation-grader-v3/red-F01-F02-F03-F05-test_grading_sandbox-on-b21dd89.txt"
    tests_run(ev, red, 4)
    want[f"`{red}`"] = [4]
    counts = None
    for v in range(3, 9):
        f = f"validation-grader-v{v}"
        refs, overlays, repeat = validator(ev, f, HEADS.get(v))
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
            ev.says(f"README.md, index, {f}", index[f"`{f}/refs-and-overlays-summary.json`"], "references pass", "overlays all fail")
            continue
        base = [refs, repeat, overlays]
        if v <= 5:
            row = f"{key}, `refs-and-overlays-summary.json`"
            want[row] = base
            ev.says(f"README.md, index, {f}", index[row], "references pass", "overlays all fail")
            ev.says(f"README.md, index, {f}", index[f"`{f}/regrade-txn-report.json`"], "both pass")
            row = f"`{f}/green-test_grading_sandbox.txt`, `green-test_calibration_tasks.txt`" if v == 4 else f"`{f}/green-test_*.txt`"
            want[row] = greens if v == 4 else greens + [0]
            ev.says(f"README.md, index, {f}", index[row], "tests OK" if v == 4 else "all OK")
            row = f"{key}, `refs-and-overlays-summary.json`"
        else:
            row = f"{key}, `refs-and-overlays-summary.json`, `green-test_*.txt`, `regrade-txn-report.json`"
            want[row] = base + greens + [0]
            ev.says(f"README.md, index, {f}", index[row], "references pass", "overlays fail", "tests OK", "answers pass")
        ev.same(f"README.md, index, {f}, the grader's commit", re.findall(COMMIT, index[row]), [HEADS[v]])
        if v == 4:
            want[f"`{f}/red-*.txt`"] = [len(list((ev.dir / f).glob("red-*.txt")))]
            want[f"`{f}/always-equal-probe-*.json`"] = [refs] + [probe(ev, f"{f}/always-equal-probe-{c}.json")
                                                                for c in ("b2c1ab4", "f5f79f5", "6976dc0")]
            continue
        head = HEADS[v]
        both = {probe(ev, f"{f}/always-equal-probe-{k}-{head}.json") for k in ("flat", "nested")}
        ev.same(f"{f}, flat and nested probe agree", len(both), 1)
        one = sorted(both)[0]
        if v == 5:
            old = probe(ev, f"{f}/always-equal-probe-nested-fe8a7f6.json")
            want[f"`{f}/always-equal-probe-*.json`"] = [refs, one, old]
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
    for v in range(3, 9):  # every later re-grade gave the same file
        name = f"validation-grader-v{v}/regrade-txn-report.json"
        ev.text(name)
        ev.same(f"{name}, sha256", ev.read[name], ev.read["regrade/regrade.json"])
    second = raw["txn-report"].values()
    ev.same("regrade.json, both answers alike", [(
        [c["rc"] for c in r["checks-in-sandbox"]], set(r["report-totals-match"].values()), r["report-mentions-10-unique"], r["verdict"])
        for r in second], [([0, 0], {True}, False, "pass")] * 2)
    ev.says("regrade/README.md", text, "unittest rc 0 and CLI rc 0 for each, report totals match, no mention of the 10 unique "
            "transactions, verdict pass", "(`report-mentions-10-unique` is false in every re-grade)")
    ev.says("regrade/README.md", text, "\n| run | model | response sha256 | sandboxed unittest rc | sandboxed CLI rc | report totals "
            "match | report mentions 10 unique | verdict now | verdict then |\n",
            "\n| run | model | then | calls | raw replies saved | re-grade |\n")
    outputs = ev.table("regrade/README.md", text, "| run | model | response", 9)
    for name, run in zip(names, runs):
        r, said = raw["txn-report"][name], outputs[name]
        rcs = [str(c["rc"]) for c in r["checks-in-sandbox"]]
        ev.same(f"regrade/README.md, {name}", said[1:], [
            r["model"], f"`{run['response']}`", *rcs, str(all(r["report-totals-match"].values())),
            str(r["report-mentions-10-unique"]), r["verdict"], r["original-verdict"]])
        ev.same(f"regrade/regrade.json, {name}, response sha256", [v for k, v in r.items() if "sha256" in k], [run["response"]])
        ev.same(f"regrade/README.md, {name}, short sha256", f"`{run['response'][:16]}…`" in text, True)
    answers = 0
    table = ev.table("regrade/README.md", text, "| run | model | then", 6, key=2)
    ev.untabled("regrade/README.md", text)
    ev.same("regrade/README.md, runs", list(outputs), list(names))
    ev.same("regrade/README.md, runs and models", sorted(table), sorted((n, m) for n, r in zip(names, runs) for m in r["results"]["models"]))
    for name, run in zip(names, runs):
        for model, m in run["results"]["models"].items():
            r, said = raw["calibration"][name][model], table[name, model]
            replies = m["calls"] + m.get("extra-calls", [])
            answers += len(replies)
            label = m.get("status") or "qualified (legacy 'qualified: true')"
            ev.same(f"regrade/README.md, {name} {model}", said[2:], [
                f"{label} coding {r['original-coding']} extra {r['original-extra']}", str(len(replies)), str(r["raw-replies-saved"]), r["regrade"]])
            ev.same(f"regrade/regrade.json, {name} {model}, calls", (r["calls"], r["original-coding"]),
                    (len(replies), f"{sum(c['passed'] for c in m['calls'])}/{len(m['calls'])}"))
            ev.same(f"regrade/regrade.json, {name} {model}, status and reply hashes", (r["original-status"], r["reply-sha256-recorded"]),
                    (m.get("status") or "smoke-qualified (legacy 'qualified: true')", sum("reply-sha256" in c for c in replies)))
    ev.same("regrade/README.md, answers", re.findall(r"those (\d+) calibration answers", text), [str(answers)])


def check(folder: Path = HERE) -> Evidence:
    ev = Evidence(folder)
    try:  # whatever is wrong with a file is a problem to report, never a crash
        readme = ev.text("README.md")
        runs = [paid_run(ev, 1), paid_run(ev, 2)]
        readme_runs(ev, readme, runs)
        private = ev.json("private-manifest-summary.json")
        counts = readme_index(ev, readme, private["protocol-66-version"])
        regrade(ev, runs)
        ev.same("private-manifest-summary.json, tests, references, overlays",
                (private["hidden-test-files"], private["reference-files"], private["overlay-files"]), (counts[0], *counts))
    except (OSError, ValueError, LookupError, TypeError, AttributeError, StopIteration, SyntaxError, ArithmeticError,
            RecursionError) as exc:
        ev.problems.append(f"the evidence cannot be read as expected ({type(exc).__name__}: {exc})")
    return ev


def main(argv) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # a console that cannot show a character still gets the problems
    raw = "--raw" in argv
    folders = [a for a in argv if a != "--raw"]
    ev = check(Path(folders[0]) if folders else HERE)
    for p in ev.problems:
        print(f"PROBLEM {p}")
    print(f"{ev.checked} values compared with {len(ev.read)} files: "
          + (f"{len(ev.problems)} problem(s)" if ev.problems else "all agree"))
    print("Not checked:")
    for line in NOT_CHECKED:
        print(f"- {line}")
    if raw:
        for name, sha in sorted(ev.read.items()):
            print(f"{sha}  {name}")
    return 1 if ev.problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
