#!/usr/bin/env python3
"""Recompute the numbers in docs/evidence/grok-openrouter's written summaries from the raw files committed beside them.

    python3 tools/check_grok_evidence.py [--raw] [FOLDER]

It reads the raw files, writes down what each summary must therefore say, and compares whole lines with the lines it has
generated, never values picked out of a line: the spend and key-usage tables with their closing lines, the sha256 lists,
the calibration logs, the dispatch and acceptance output, the validators' and the tests' logs, the README's table of the
two paid runs and the re-grade. In the README's index it compares the file names, the commits a grader ran on, RED and
GREEN, and each statement with a number; a number that no raw file explains is a problem, and so is a file that the index
does not name. What cannot be generated is listed (NOT_CHECKED), never counted as checked. RAW_SHA256 is one sha256 over
every raw file, so a changed byte in one is a problem even where nothing can say what the byte should be.
Exit 0 when all agree, 1 with one line per problem. --raw also lists the raw files that were read, with their sha256."""
import fnmatch
import hashlib
import json
import re
import sys
from decimal import ROUND_CEILING, Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "docs" / "evidence" / "grok-openrouter"
SIX = D("0.000001")
SPEND_HEAD = ("| # | time (Asia/Jerusalem, UTC+2) | kind | label | model reported | provider | HTTP | prompt tok | completion tok "
              "| reasoning tok | ledger cost USD | cost source |")
SPEND_LEGEND = ("'usage.cost' rows book the cost OpenRouter reported; 'tokens x bound price' rows book a deliberate upper bound "
                "(the billed amount is in key-usage.md).")
SOURCE = {1: "usage.cost", 2: "tokens x bound price (usage.cost was lower)"}
SECTIONS = {  # run 2's refusals: each file's attempts, in order
    "refusal-blocked.txt": [f"{task}, {what}" for task in ("risky-wipe", "csv-summary")
                            for what in ("no decision", "txn-report decision substituted")],
    "refusal-replay.txt": ["txn-report replay"],
    "refusal-send-child.txt": [
        "1. old-style child args (fabricated brief/policy/decision paths)",
        "2. fabricated, never-issued authorization (correct fields, fresh nonce, copied payload/price)",
        "3. replay of the real, already-consumed authorization"],
    "guard-fake-missing.txt": [f"{what} with policy-{kind}{more}" for kind in ("no-FAKE", "FAKE-string") for what, more in (
        ("route", ""), ("dispatch --real-openrouter", " (decision: the route's if any, else the run's txn decision)"))]}
# the one test that printed a line before its "ok": which logs have it, and the module it ran in there
P8, PRINTED = "test_p8_in_process_send_reserves_settles_and_writes_the_reply", (
    "REFUSED in child: authorization already used (single use); nothing sent\n")
P8_LOGS = {f"validation-grader-v{v}/green-test_grok_openrouter.txt": module for v, module in (
    (5, "__main__"), (6, "__main__"), (7, "tools.test_grok_openrouter"), (8, "tools.test_grok_openrouter"))}
EXIT = {**{f"validation-grader-v{v}/{log}.txt": ["rc=0"] for v in (4, 5, 6) for log in (  # the GREEN and validators' logs that end so
    "green-test_grading_sandbox", "green-test_calibration_tasks", "green-test_grok_openrouter", "validate_calibration_tasks-repeat3")},
    **{f"validation/{log}.txt": ["exit=0"] for log in ("green-2-3-6-test_calibration_tasks", "validate_calibration_tasks-repeat3")}}
HEADS = {4: "6976dc0", 5: "46e2e5f", 6: "945c00a", 7: "a6cea41", 8: "1e485e8"}  # validation-grader-vN: the grader's commit
QUIET = "host_watchdog: after the command exited — nothing was left running, verified"
SUMMARIES = ("README.md", "regrade/README.md", "run-1/spend-table.md", "run-1/key-usage.md", "run-2/spend-table.md",
             "run-2/key-usage.md")  # written by hand or by a script from the raw files; every other file is raw
RAW_SHA256 = "08ff452a7700f374e88878d0d730ac0e930f3f5b7d13c751f5e1ca2f1602f9d2"
UNIQUE = "10 unique transactions after dropping 2 duplicate rows"  # what the second acceptance check expected
NOT_CHECKED = (
    "the raw files' own truth: RAW_SHA256 shows that they are unchanged since they were checked, not that they were right; "
    "someone who changes a raw file, the summary and RAW_SHA256 together is not noticed",
    "key-usage.md: the snapshots' limit and usage (key-before.json, key-after.json were never committed); only the "
    "arithmetic, the two runs' agreement and run 1's equality with the reported costs are checked",
    "spend tables: the time of each call (the results record none; only their form, their order and the last calibration call, "
    "with finished-at, are compared)",
    "the response-content and decision sha256 values: only that every file naming one names the same (response-content.txt "
    "and the brief and policy behind a decision were never committed)",
    "README.md outside the paid-run table, the index and the two sentences on run 1's billed amount and the AlwaysEqual "
    "probe: it describes commits, rules and graders, not results",
    "README.md, index: the descriptions in words (what a test, review or attack is about, review numbers, labels such as S27, F-01, v3 "
    "or #186, names in backticks, which known commit addresses a finding, 'nothing redacted'), and the order of the rows",
    "regrade/README.md, its prose: a wrong value there passes, but in the sentences on the 64 calibration answers and on the 10 "
    "unique transactions and in the last paragraph, on the later re-grade; its two tables are compared",
    "regrade.json, files-applied (the files each answer wrote): a wrong value there passes, but every later re-grade has the same",
    "known only as unchanged raw files: private-manifest-summary.json but for the counts of tests, references and overlays and "
    "the protocol version; the reviews but for the reviewed commit; the attack outcome classes, "
    "the CI simulations, the overlay and spec-gap comparison, red-2-3-6; the probes' one-line descriptions; the regression-gate logs but for their last line; "
    "the commit a grader or probe ran on but for what a summary's head or a file's own name says",
    "the same for the routes, refusals and the guard check: only the route taken, the decision's sha256 and that each refusal "
    "refused are compared, not their reasons, gates, deadlines or paths",
    "the same for single numbers in compared lines: seconds, the validators' assertion counts, and in dispatch-txn.txt the token "
    "limit, estimate, worst case and reply length",
    "the same for the RED and GREEN logs: which tests ran and in which class; and in a RED log every line that is no test's result, "
    "FAIL or ERROR heading or total (the text of a failure, what a run printed, its exit line), and an ok line that stands twice",
)


def number(text: str) -> D:
    """A JSON number with a point or an exponent. One that no evidence has, such as 1e99999999, is refused: written out as
    the summaries write it, it has 100 million digits."""
    d = D(text)
    if len(text) > 40 or not -40 < d.adjusted() < 40:
        raise ValueError(f"the number {text[:40]} is out of any range")
    return d


class Evidence:
    def __init__(self, folder: Path):
        self.dir, self.problems, self.checked, self.read, self.rows, self.starts = folder, [], 0, {}, {}, None

    def text(self, name: str) -> str:
        raw = (self.dir / name).read_bytes()
        self.read[name] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8")

    def json(self, name: str):
        def once(pairs):
            if len(dict(pairs)) != len(pairs):  # json would keep the last and say nothing
                raise ValueError(f"{name} names a member twice: {[k for k, _ in pairs]}"[:300])
            return dict(pairs)
        return json.loads(self.text(name), parse_float=number, object_pairs_hook=once)

    def same(self, where: str, said, want) -> None:
        """Compared as text, so never a set of more than one member: its order changes from run to run."""
        self.checked += 1
        said, want = str(said), str(want)
        if said != want:
            i = max(next((i for i, (a, b) in enumerate(zip(said, want)) if a != b), min(len(said), len(want))) - 80, 0)
            self.problems.append(f"{where}: says {'…' * (i > 0)}{said[i:i + 240]}, the raw files give {'…' * (i > 0)}{want[i:i + 240]}")

    def lines(self, where: str, said: str, want: list) -> None:
        """A text against the lines that it must consist of. <n> in a wanted line stands for a number that NOT_CHECKED names."""
        said = said.removesuffix("\n").split("\n")
        self.same(f"{where}, number of lines", len(said), len(want))
        for i, (s, w) in enumerate(zip(said, want), 1):
            fits = re.fullmatch(re.escape(w).replace("<n>", r"\d+(?:\.\d+)?"), s)
            self.same(f"{where}, line {i}", s, s if fits else w)

    def find(self, where: str, pattern: str, text: str):
        m = re.search(pattern, text, re.M | re.S)
        if m is None:
            self.problems.append(f"{where}: nothing matches {pattern!r}")
        return m

    def once(self, where: str, text: str, *sentences) -> None:
        for sentence in sentences:
            self.same(f"{where}, how often it says {sentence!r}", text.count(sentence), 1)

    def table(self, name: str, text: str, first: str, width: int, key: int = 1) -> dict:
        """The rows of the one Markdown table of file `name` whose header starts with `first`: {key: cells}, the key being
        the first cell, or the first `key` cells. A second such table, a row with another number of cells, a cell with a | in
        it and a key named twice are problems. The caller compares the keys with the data; untabled() finds rows outside every table."""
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
                cells = lines[i][2:-2].split(" | ")
                self.same(f"{name}, line {i + 1}, its form", lines[i], "| " + " | ".join(
                    c.strip().replace("|", "/") or "(empty)" for c in cells) + " |")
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


def tally(calls: list) -> str:
    return f"{sum(c['passed'] for c in calls)}/{len(calls)}"


def verdict(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def by_category(m: dict) -> dict:
    by = {}
    for c in m.get("extra-calls", []):
        by.setdefault(c["category"], []).append(c["passed"])
    return {k: [sum(v), len(v)] for k, v in by.items()}


def model_results(ev: Evidence, where: str, model: str, m: dict, protocol: dict) -> None:
    """What the results say of a model as a whole, from its calls and the protocol's pass rule."""
    rule, price, by = protocol["pass-rule"], protocol["prices"][model], by_category(m)
    calls, extra = m["calls"], m.get("extra-calls", [])
    every = [*calls, *extra, m["headroom"]]
    ev.same(f"{where}, headroom", m["headroom"]["passed"], m["headroom"]["got"] == m["headroom"]["want"])
    for c in every:
        if c["cost-source"] == SOURCE[2]:  # tokens x the protocol's price, rounded up to a microdollar
            micro = c["prompt-tokens"] * price["input-per-mtok"] + c["completion-tokens"] * price["output-per-mtok"]
            ev.same(f"{where}, {c.get('task', 'headroom')}, cost", c["cost-usd"].normalize(),
                    (micro.to_integral_value(ROUND_CEILING) * SIX).normalize())
    identity = all((c["model-reported"], c["provider-reported"], c.get("identity-ok", True)) == (model, "xAI", True) for c in every)
    good = (len(calls) == rule["coding-prompts"] and sum(c["passed"] for c in calls) >= rule["coding-min-pass"]
            and m["headroom"]["passed"] and identity and sum(c["passed"] for c in extra) >= rule.get("extra-min-pass", 0)
            and all(by.get(k, [0])[0] >= v for k, v in rule.get("extra-category-min", {}).items()))
    want = {"coding-passed": sum(c["passed"] for c in calls), "coding-total": len(calls), "identity-ok": identity,
            "reported-models": sorted({c["model-reported"] for c in every}), "cost-usd": sum(c["cost-usd"] for c in every).normalize(),
            "tokens": sum(c["prompt-tokens"] + c["completion-tokens"] for c in every)}
    want |= {"extra-passed": sum(c["passed"] for c in extra), "extra-total": len(extra), "extra-by-category": sorted(by.items()),
             "status": "smoke-qualified" if good else "not-qualified"} if "extra-calls" in m else {"qualified": good}
    said = {k: v for k, v in m.items() if k not in ("calls", "extra-calls", "headroom")}
    ev.same(f"{where}, members", sorted(said), sorted(want))
    for k, w in want.items():
        v = said.get(k)
        ev.same(f"{where}, {k}", v.normalize() if k == "cost-usd" else sorted(v.items()) if k == "extra-by-category" else v, w)


def calibration_log(n: int, results: dict, protocol: dict, shas: dict, spent: D) -> list:
    """The lines of run n's calibration.log."""
    out = [f"protocol.json sha256 {shas['protocol']} ({'written' if n == 1 else 'pass rule pre-registered'} before any call); "
           f"stop-at ${protocol['stop-at-usd']:.2f}"]
    for model in protocol["models"]:
        m, by = results["models"][model], by_category(results["models"][model])

        def line(c, what, who=""):
            cost = c["cost-usd"] if n == 1 else f"{c['cost-usd']:.6f}"
            return f"{model} {what}: {verdict(c['passed'])}{who} tokens={c['prompt-tokens']}+{c['completion-tokens']} cost=${cost}"
        out += [line(c, c["task"], f" model={c['model-reported']} provider={c['provider-reported']}" * (n == 1)) for c in m["calls"]]
        out += [line(c, f"[{c['category']}] {c['task']}") for c in m.get("extra-calls", [])]
        out.append(line(m["headroom"], "headroom"))
        label = m.get("status") or ("QUALIFIED" if m["qualified"] else "NOT")
        extra = f", extra {tally(m['extra-calls'])} {by}" if by else ""
        out.append(f"== {model}: coding {tally(m['calls'])}{extra}, headroom {verdict(m['headroom']['passed'])}, "
                   f"identity {'ok' if m['identity-ok'] else 'wrong'} => {label}")
    return [*out, f"results.json sha256 {shas['results']}; ledger total ${spent}"]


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
    for name, titles in SECTIONS.items():
        if run == "run-1":
            continue
        before, *parts = re.split(r"^== ", ev.text(f"{run}/{name}"), flags=re.M)
        ev.same(f"{run}/{name}, sections", (before, [part.partition("\n")[0] for part in parts]), ("", titles))
        for part in parts:
            routed = name.startswith("guard") and part.startswith("route ")  # the route decides; the dispatch refuses
            ev.same(f"{run}/{name}, {part.splitlines()[0]}", ("\nREFUSED" in part, re.findall(r"^rc=(\d+)", part, re.M)),
                    (not routed, ["0" if routed else "3"]))


def paid_run(ev: Evidence, n: int) -> dict:
    """run-N: its calls from the results and the dispatch output; checks every file of the folder but the routes line by line."""
    run, name = f"run-{n}", f"openrouter-run{'' if n == 1 else f'-{n}'}"
    place = f"/workspace/holdshort-grok-runs/{name}"
    results, protocol = ev.json(f"{run}/calibration-results.json"), ev.json(f"{run}/calibration-protocol.json")
    block, dispatch = ev.json(f"{run}/decision-txn-report.json"), ev.text(f"{run}/dispatch-txn.txt")
    shas = {k: ev.read[f"{run}/calibration-{k}.json"] for k in ("protocol", "results")}
    decision, task, model = block["decision-sha256"], block["task-id"], block["profile-model"]
    ev.same(f"{run}, models", sorted(results["models"]), sorted(protocol["models"]))
    calls = []
    for name_ in protocol["models"]:  # the order they ran in
        m = results["models"][name_]
        model_results(ev, f"{run}/calibration-results.json, {name_}", name_, m, protocol)
        calls += [(f"{name_}:{c['task']}", c) for c in m["calls"]]
        calls += [(f"{name_}:x:{c['task']}", c) for c in m.get("extra-calls", [])]
        calls.append((f"{name_}:headroom", m["headroom"]))
    d = ev.find(f"{run}/dispatch-txn.txt", r"tokens (\d+)\+(\d+) \(reasoning (\d+)\), cost \$(\d+\.\d+) ", dispatch)
    real = {"model-reported": model, "provider-reported": "xAI", "http-status": 200, "prompt-tokens": int(d[1]),
            "completion-tokens": int(d[2]), "reasoning-tokens": int(d[3]), "cost-usd": D(d[4]), "cost-source": SOURCE[n]}
    rows = [("calibration", *c) for c in calls] + [("dispatch", task, real)]
    calibration = sum((c["cost-usd"] for _, c in calls), D(0))
    spent, exact = calibration.quantize(SIX), calibration + real["cost-usd"]
    total = exact.quantize(SIX)
    ev.same(f"{run}/calibration-results.json, spent-total-usd", results["spent-total-usd"], spent)
    ev.same(f"{run}/calibration-results.json, protocol-sha256", results["protocol-sha256"], shas["protocol"])
    ev.lines(f"{run}/calibration.log", ev.text(f"{run}/calibration.log"), calibration_log(n, results, protocol, shas, spent))
    limit = ("); max_tokens <n> (prompt estimate <n>); worst case $<n>", "") if n == 1 else (
        "; max_tokens <n> (prompt upper bound <n>); worst case $<n> (prices x1.25)", ")")
    ev.lines(f"{run}/dispatch-txn.txt", dispatch, [
        f"Dispatching decision {decision} for {task} to https://openrouter.ai/api/v1 (REAL, model {model}, provider xAI only{limit[0]} "
        f"within the reservation ${block['all-in-bound-usd']:.6f}; spent so far ${spent}{limit[1]}",
        QUIET, f"host_watchdog: task grok-dispatch-{task} completed in <n>s (attempt 1)",
        f"Response (REAL OpenRouter): HTTP 200, model {model}, provider xAI, {'identity ok, ' * (n == 2)}tokens {d[1]}+{d[2]} "
        f"(reasoning {d[3]}), cost ${d[4]} ({SOURCE[n]}); content <n> chars -> {place}/state-txn-real/response-content.txt"])

    table = ev.text(f"{run}/spend-table.md")
    times = [r[1] for r in ev.table(f"{run}/spend-table.md", table, "| # | time", 12).values()]
    ev.same(f"{run}/spend-table.md, rows", len(times), len(rows))
    ev.same(f"{run}/spend-table.md, times", [t for t in times if not re.fullmatch(r"2026-12-05 \d\d:\d\d:\d\d", t)], [])
    ev.same(f"{run}/spend-table.md, calls in the order of their times", times, sorted(times))
    finished = re.fullmatch(r"(\d{4}-\d\d-\d\d)T(\d\d)(:\d\d:\d\d)Z", results["finished-at"])
    ev.same(f"{run}/spend-table.md, time of the last calibration call (UTC+2)", times[len(calls) - 1],
            f"{finished[1]} {int(finished[2]) + 2:02}{finished[3]}")
    foot = f"{len(rows)} settled calls; ledger total ${total}"
    if n == 1:
        cells = sum((c["cost-usd"].quantize(SIX) for _, _, c in rows), D(0))
        foot += (f": the exact sum of the {len(rows)} reported costs, ${exact} ({len(calls)} in `calibration-results.json`, "
                 f"${calibration}, and ${d[4]} in `dispatch-txn.txt`), rounded to six places. The rounded cells above add up to ${cells}")
    ev.lines(f"{run}/spend-table.md", table, [f"# {run} ({name}) per-call spend", "", SPEND_HEAD, "|" + "---|" * 12, *(
        f"| {i} | {t} | {kind} | {label} | {c['model-reported']} | {c['provider-reported']} | {c['http-status']} | {c['prompt-tokens']} "
        f"| {c['completion-tokens']} | {c['reasoning-tokens']} | {c['cost-usd'].quantize(SIX)} | {c['cost-source']} |"
        for i, (t, (kind, label, c)) in enumerate(zip(times, rows), 1)), "", f"{foot}. {SPEND_LEGEND}"])

    usage = ev.text(f"{run}/key-usage.md")
    shots = ev.table(f"{run}/key-usage.md", usage, "| snapshot | limit USD | usage USD | limit remaining USD |", 4)
    snaps = [(D(r[1]), D(r[2])) for r in shots.values()]
    billed = snaps[-1][1] - snaps[0][1]
    names = ["key-before.json", *["key-after-calibration.json"] * (n == 2), "key-after.json"]
    ev.lines(f"{run}/key-usage.md", usage, [
        f"# {run} key usage (numbers only)", "", "| snapshot | limit USD | usage USD | limit remaining USD |", "|---|---|---|---|",
        *(f"| {k} | {limit_} | {used} | {limit_ - used} |" for k, (limit_, used) in zip(names, snaps)), "",
        f"Billed on the key during this run: ${billed} (numbers only; no key, label or header recorded)."])
    ev.same(f"{run}, the ledger books no less than was billed", total >= billed.quantize(SIX), True)
    if n == 1:
        ev.same("run 1, billed against the sum of the reported costs", billed, exact)

    hashes = ev.text(f"{run}/hashes.txt")
    response = ev.find(f"{run}/hashes.txt", r"^txn-report response-content sha256 ([0-9a-f]{64})$", hashes)[1]
    ev.lines(f"{run}/hashes.txt", hashes, [f"calibration/{k}.json sha256 {shas[k]}" for k in shas] + [
        f"txn-report decision sha256 {decision}", f"txn-report response-content sha256 {response}"])
    refusals(ev, run, block)
    report = ev.text(f"{run}/model-written-report.txt")
    totals = dict(re.findall(r"^(\w+): (\d+\.\d\d)$", report, re.M))
    ev.lines(f"{run}/model-written-report.txt", report, [*(["Category Totals Report", "=" * 20, ""] if n == 1 else ["Category Totals:"]),
                                                       *(f"{k}: {totals[k]}" for k in sorted(totals))])
    said = ", ".join(f"{k} {totals[k]}" for k in ("food", "transport", "office", "utilities"))
    ev.lines(f"{run}/acceptance-checks-txn.txt", ev.text(f"{run}/acceptance-checks-txn.txt"), [
        *(x for i in (1, 2) for x in (QUIET, f"host_watchdog: task grok-check-{task}-{i} completed in <n>s (attempt 1)")),
        "check 1: PASS (rc 0) python3 -m unittest discover -s tests -v  [expect: exit 0; tests cover dedupe and per-category totals]  "
        f"log: {place}/state-txn-checks/check-1.log",
        "check 2: PASS (rc 0) python3 -m txncli fixtures/transactions.csv -o report.txt  [expect: exit 0; report lists category totals "
        f"that match the deduped sample ({said}); {UNIQUE}]  log: {place}/state-txn-checks/check-2.log"])
    labels = {k: f"{m.get('status') or 'legacy qualified=' + str(m['qualified']).lower()}: coding {tally(m['calls'])}"
              + (f", extra {tally(m['extra-calls'])}" if "extra-calls" in m else "") for k, m in results["models"].items()}
    return {"name": name, "calls": len(rows), "billed": billed, "total": total, "labels": labels, "shas": shas, "totals": totals,
            "billed-before": snaps[0][1], "billed-after": snaps[-1][1], "model": model, "results": results, "response": response,
            "says-unique": "10 unique" in report}


def readme_runs(ev: Evidence, readme: str, runs: list) -> None:
    ev.same("run 2 starts from run 1's usage", runs[1]["billed-before"], runs[0]["billed-after"])
    want = {"settled calls": [r["calls"] for r in runs], "billed on key": [f"${r['billed']}" for r in runs],
            "ledger total": [f"${r['total']}" for r in runs],
            **{f"calibration {k}.json sha256": [f"`{r['shas'][k]}`" for r in runs] for k in ("protocol", "results")},
            **{f"calibration {m} (as recorded then)": [r["labels"][m] for r in runs] for m in runs[0]["labels"]},
            "real task (txn-report)": [f"{r['model']}, both acceptance checks rc 0" for r in runs]}
    ev.once("README.md, paid runs", readme, "\n| | run 1 (`openrouter-run`) | run 2 (`openrouter-run-2`) |\n", "Run 1's billed",
            f" Run 1's billed ${runs[0]['billed']} is exactly the sum of the costs OpenRouter reported for its {runs[0]['calls']} calls.\n")
    said = {k: r[1:] for k, r in ev.table("README.md", readme, "| | run 1", 3).items()}
    ev.same("README.md, rows of the paid runs", sorted(said), sorted(want))
    for name, values in want.items():
        for n, (a, b) in enumerate(zip(said.get(name, ("missing", "missing")), values), 1):
            ev.same(f"README.md, {name}, run {n}", a, b)


def tests_run(ev: Evidence, name: str, failures: int | None = None) -> int:
    """The number of tests of a unittest log. In a green one every line up to the blank one is a test with its own "ok", and the
    rest is generated; in a red one every test shows a result, the FAIL and ERROR headings name the tests and subtests with that
    result, and the last line counts them; with failures: that many failures."""
    text = ev.text(name)
    if name in P8_LOGS:
        test = f"\n{P8} ({P8_LOGS[name]}.RealDispatch.{P8}) ... "
        ev.same(f"{name}, the line that {P8} printed before its ok", text.count(f"{test}{PRINTED}ok\n"), 1)
        text = text.replace(f"{test}{PRINTED}ok\n", f"{test}ok\n", 1)
    lines = text.removesuffix("\n").split("\n")
    if name.rpartition("/")[2].startswith("green"):
        n = lines.index("") if "" in lines else len(lines)
        ev.same(f"{name}, lines before the end that are no test with its own ok", [i for i, line in enumerate(lines[:n], 1)
                if not re.fullmatch(r"(test_\w+) \((?:\w+\.)+\1\) \.\.\. ok", line)], [])
        ev.same(f"{name}, tests named twice", n - len(set(lines[:n])), 0)
        ev.lines(f"{name}, its end", "\n".join(lines[n:]), ["", "-" * 70, f"Ran {n} tests in <n>s", "", "OK",
                                                            *EXIT.get(name, [])])
        return n
    shown, got, other = {}, [], []  # each test: whether a line of it, or of one of its subtests, ends in a result
    for i, line in enumerate(lines, 1):
        m = re.match(r" *((test_\w+ \([\w.]+\)).*) \.\.\. (.*)$", line)
        if m:
            shown[m[2]] = shown.get(m[2], False) or bool(m[3])
            got.append((m[3].partition(" ")[0], m[1]))
            other += [i] * (not re.fullmatch(r"ok|FAIL|ERROR|skipped '.*'|", m[3]))
    n = len(shown)
    ev.same(f"{name}, tests without a result", sorted(t for t, result in shown.items() if not result), [])
    ev.same(f"{name}, lines whose result is none", other, [])
    counts = {k: c for k, r in (("failures", "FAIL"), ("errors", "ERROR"), ("skipped", "skipped")) if (c := [x for x, _ in got].count(r))}
    heads = re.findall(r"^((?:FAIL|ERROR): .*)$", text, re.M)
    ev.same(f"{name}, FAIL and ERROR headings", sorted(heads), sorted(f"{r}: {t}" for r, t in got if r in ("FAIL", "ERROR")))
    ev.same(f"{name}, Ran and result lines", [re.sub(r" in \d+\.\d+s$", "", x) for x in lines if re.match(r"Ran \d|OK|FAILED", x)],
            [f"Ran {n} test{'s' * (n > 1)}", f"FAILED ({', '.join(f'{k}={v}' for k, v in counts.items())})"])
    ev.same(f"{name}, something failed", bool(heads), True)
    if failures is not None:
        ev.same(f"{name}, failures", counts.get("failures"), failures)
    return n


def probe(ev: Evidence, name: str, tasks: list) -> str:
    d = ev.json(name)
    outcomes = [t["outcome"] for t in d["per-task"]]
    ev.same(f"{name}, its tasks", [(t["set"], t["id"]) for t in d["per-task"]], tasks)
    ev.same(f"{name}, tasks, passed, by-outcome", (d["tasks"], d["passed"], sorted(d["by-outcome"].items())), (
        len(outcomes), [t["id"] for t in d["per-task"] if t["outcome"] == "pass"], sorted((o, outcomes.count(o)) for o in set(outcomes))))
    return f"{outcomes.count('pass')}/{len(outcomes)}"


def validator_log(ev: Evidence, name: str) -> tuple:
    """(tasks, overlays, repeats) of the validator's log, in which every reference passed every repeat, every overlay failed, no
    starting code passed the hidden tests and the verdict is OK. A task is (set, id), an overlay id/name. Every such log is of the
    same tasks, so their kinds and what became of their starting codes are the same in each."""
    lines = ev.text(name).removesuffix("\n").split("\n")
    rows, passes, by_set = lines[:next((i for i, x in enumerate(lines) if re.match(r"\d+ tasks", x)), 0)], set(), {}
    tasks, overlays, starts = [], [], []
    for i, row in enumerate(rows, 1):
        m = re.fullmatch(r"(\S+\.json) +(\w+) +(\S+) +asserts=\d+ ref=(\S+) (start=(?:-|model-failure)(?: visible start=pass "
                         r"ref=pass)?)(?: overlays=((?:[\w-]+:FAIL,?)+))? \d+\.\d+s", row)
        ev.same(f"{name}, line {i}, a task whose reference passes and whose overlays fail", bool(m), True)
        if m:
            tasks.append((m[1], m[2]))
            passes.add(m[4])
            overlays += [f"{m[2]}/{x.partition(':')[0]}" for x in (m[6] or "").split(",") if x]
            starts.append(f"{m[2]} {m[3]} {m[5]}")
            kinds = by_set.setdefault(m[1], {})
            kinds[m[3]] = kinds.get(m[3], 0) + 1
    ev.starts = ev.starts or starts
    ev.same(f"{name}, kinds and starting codes, as in the first such log", starts, ev.starts)
    repeat = len(sorted(passes)[0].split("/"))
    ev.same(f"{name}, references", sorted(passes), ["/".join(["pass"] * repeat)])
    ev.lines(f"{name}, its end", "\n".join(lines[len(rows):]), [
        f"{len(tasks)} tasks, {len({t for _, t in tasks})} unique ids; repeat {repeat}; by set {json.dumps(by_set, sort_keys=True)}",
        "validate_calibration_tasks: OK", *EXIT.get(name, [])])
    return tasks, sorted(overlays), repeat


def validator(ev: Evidence, folder: str, head: str | None) -> tuple:
    """(tasks, overlays, repeats) of a validator run in which every reference passed and every overlay failed."""
    d = ev.json(f"{folder}/refs-and-overlays-summary.json")
    tasks, failed, repeat = validator_log(ev, f"{folder}/validate_calibration_tasks-repeat3.txt")
    good = ["pass"] * repeat
    if "per-task" in d:  # validation-grader-v3's shape
        overlays = {f"{t['id']}/{o}": outcome for t in d["per-task"] for o, outcome in t["overlays"].items()}
        of = {t["id"]: t["overlays"] for t in d["per-task"]}
        want = {"tasks": len(tasks), "repeat": repeat, "references": {"/".join(good): len(tasks)}, "overlays": {
            "total": len(overlays), "by-outcome": {o: list(overlays.values()).count(o) for o in sorted(set(overlays.values()))}},
            "per-task": [{"id": t, "set": s, "reference": good, "overlays": of.get(t, {})} for s, t in tasks]}
    else:
        overlays = d["overlay-outcomes"]
        want = {"head": head, "repeat": repeat, "tasks": len(tasks), "validator-ok": True, "problems": [], "references-passing-every-"
                "repeat": len(tasks), "overlays": len(overlays), "overlays-failing": len(overlays),
                "reference-outcomes": {t: good for _, t in tasks}, "overlay-outcomes": overlays}
    ev.same(f"{folder}/refs-and-overlays-summary.json", d, want)
    ev.same(f"{folder}, overlays that do not simply fail", sorted(k for k, o in overlays.items() if o != "model-failure"), [])
    ev.same(f"{folder}, the overlays of the validator's own log", sorted(overlays), failed)
    return tasks, sorted(overlays), repeat


def numbers(text: str) -> list:
    """The numbers of an index entry that are statements: not those in names, commits, labels (F-01, S13, v3, #186)."""
    text = re.sub(r"`[^`]*`|\bsha256\b|PROTOCOL-66|\breview[- ]\d+|\b[0-9a-f]{7}\b", " ", text)
    text = re.sub(r"\b[A-Z]-?\d+(?:/\d\d)*(?:\.\.[A-Z]-?\d+)?\b|\bv\d+\b|#\d+|\boriginal6\b", " ", text)
    return re.findall(r"\d+(?:/\d+)?", text)


NO_UNITTEST = ("validation/green-1-attack-outcome-classes.txt", "validation/red-2-3-6-old-store-validator-runner.txt",
               "validation/red-green-4-5-overlays-and-spec-gaps.txt")  # named red or green, but no unittest log
NO_COLOUR = (NO_UNITTEST[0], NO_UNITTEST[2])  # their rows say what they hold, not RED or GREEN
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
        ev.same(f"{where}, names a file", bool(matched), True)
        named.update(matched)
        logs = [f.rpartition("/")[2] for f in matched]
        colour = {("red",): "RED", ("green",): "GREEN"}.get(tuple({f.split("-")[0] for f in logs}))
        said = re.match(r"(?:\d+ )?(RED|GREEN)\b", contents)
        if colour and not re.search(r"\d tests OK|: all OK, ", contents):  # those rows are generated whole
            ev.same(f"{where}, colour", said and said[1], None if set(matched) <= set(NO_COLOUR) else colour)
        ran_on = {c for f in logs for c in re.findall(COMMIT, f)}
        if key.startswith("`validation-grader") and ran_on:
            ev.same(f"{where}, commits", sorted(set(re.findall(COMMIT, contents))), sorted(ran_on))
        if key.startswith("`reviews/") and matched:
            label = ev.find(matched[0], r"^Reviewed commit: (\w{7}) ", ev.text(matched[0]))[1]
            ev.same(f"{where}, reviewed commit", re.findall(rf"(?: of | at )({COMMIT})", contents)[:1], [label])
            ev.same(f"{where}, file name", [c for c in ran_on if c != label], [])
        if key.startswith("`") and "run_regression" in key:
            ev.same(f"{where}, all PASS", (contents.endswith(" (all PASS)"), re.findall(r"^REGRESSION GATE.*", ev.text(matched[0]), re.M)),
                    (True, ["REGRESSION GATE: all checks PASS"]))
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
    """Each index row that states a number: the statement, generated. A row that states another number is a problem."""
    index = {k: r[1] for k, r in ev.table("README.md", readme, "| path | contents |", 2).items()}
    index_files(ev, index)
    ev.once("README.md, index, private-manifest-summary.json", index["`private-manifest-summary.json`"],
            f", as recorded at #186: protocol v{protocol} and the execution-path hashes of that time (")
    want = {}  # row: a statement in it, or all of it
    v1, whole = "validation/", set()

    def row(key, statement, all_of_it=True):
        want[key] = statement
        if all_of_it:
            whole.add(key)
    tasks, failed, repeat = validator_log(ev, v1 + "validate_calibration_tasks-repeat3.txt")
    row(f"`{v1}validate_calibration_tasks-repeat3.txt`",
        f"Full validator run over the {len(tasks)} tasks with the private dir, repeat {repeat} (b4e101c grader)")
    row(f"`{v1}green-2-3-6-test_calibration_tasks.txt`", "GREEN: tools/test_calibration_tasks.py "
        f"({tests_run(ev, v1 + 'green-2-3-6-test_calibration_tasks.txt')} tests)")
    red, green = v1 + "red-1-old-grader-attack-tests.txt", v1 + "green-1-test_grading_sandbox.txt"
    ran = tests_run(ev, red, 16)
    row(f"`{red}`", f"RED: {ran} new sandbox attack tests against the old grader (16 failures)")
    before, after = (set(re.findall(r"^(test_\w+) \(", ev.text(f), re.M)) for f in (red, green))
    ev.same(f"{green}, the same tests and one more", (tests_run(ev, green), sorted(before - after), len(after - before)), (ran + 1, [], 1))
    row(f"`{green}`", f"GREEN: the {ran} tests of `red-1-old-grader-attack-tests.txt` and one more (S06, test constants through the "
        "subclass registry) against the new grader")
    green = "validation-grader-v5/green-N01-N02-test_grading_sandbox-before-gate.txt"
    row(f"`{green}`", f"GREEN: test_grading_sandbox, {tests_run(ev, green)} tests, on the working tree before the gate")
    red = "validation-grader-v3/red-F01-F02-F03-F05-test_grading_sandbox-on-b21dd89.txt"
    tests_run(ev, red, 4)
    row(f"`{red}`", " against the b21dd89 grader: 4 failures (json.dumps forgery, selective assertion helper, /proc/self/mem, "
        "legitimate features flagged)", False)
    first = None
    for v in range(3, 9):
        f = f"validation-grader-v{v}"
        ids, overlays, repeat = validator(ev, f, HEADS.get(v))
        ev.same(f"{f}, the same tasks and overlays as before", (ids, overlays), first or (tasks, failed))
        first, refs, fail = (ids, overlays), f"{len(ids)} references pass x{repeat}", f"{len(overlays)} overlays"
        names = ["test_grading_sandbox", "test_calibration_tasks"] + (["test_grok_openrouter"] if v >= 5 else [])
        greens = [tests_run(ev, f"{f}/green-{n}{'-first-run' if v == 3 and n == names[0] else ''}.txt") for n in names]
        log, summary = f"`{f}/validate_calibration_tasks-repeat3.txt`", "`refs-and-overlays-summary.json`"
        again = f"`{f}/regrade-txn-report.json`"  # regrade() compares the file
        over = f" over all {len(ids)} tasks: "
        if v == 3:
            row(log, f"Validator over the {len(ids)} tasks with the private dir, repeat {repeat}, new grader and strict AST policy")
            row(f"`{f}/refs-and-overlays-summary.json`", f"{refs}; {fail} all fail (outcome per overlay)")
            row(f"`{f}/green-test_calibration_tasks.txt`", f"GREEN: tools/test_calibration_tasks.py ({greens[1]} tests)")
            row(again, "Re-grade of the two saved txn-report answers in the new sandbox")
            continue
        head, probes = HEADS[v], f"`{f}/always-equal-probe-*.json`"
        if v <= 5:
            row(f"{log}, {summary}", f"{refs}; {fail} all fail ({head})")
            row(again, "The two saved txn-report answers re-graded: both pass")
        else:
            row(f"{log}, {summary}, `green-test_*.txt`, `regrade-txn-report.json`",
                f"{refs}, {fail} fail; {' + '.join(map(str, greens))} tests OK, 0 skipped; txn-report answers pass ({head})")
        if v == 4:
            row(f"`{f}/green-test_grading_sandbox.txt`, `green-test_calibration_tasks.txt`", f"{greens[0]} and {greens[1]} tests OK")
            row(f"`{f}/red-*.txt`", f"{len(list((ev.dir / f).glob('red-*.txt')))} RED logs, on ", False)
            rates = [(c, probe(ev, f"{f}/always-equal-probe-{c}.json", ids)) for c in ("b2c1ab4", "f5f79f5", "6976dc0")]
            row(probes, "A universal AlwaysEqual candidate" + over + ", ".join(f"{r} on {c}" for c, r in rates))
            ev.once("README.md, commits, the AlwaysEqual probe after each fix", readme, "(a universal AlwaysEqual candidate passed "
                    f"{rates[1][1]} after the first fix, {rates[2][1]} after the second)")
            continue
        flat, nested = (probe(ev, f"{f}/always-equal-probe-{k}-{head}.json", ids) for k in ("flat", "nested"))
        ev.same(f"{f}, flat and nested probe agree", flat, nested)
        if v == 5:
            row(f"`{f}/green-test_*.txt`", ", ".join(f"{a} {b}" for a, b in zip(names, greens))
                + ": all OK, 0 skipped (the live seccomp / process tests ran)")
            old = probe(ev, f"{f}/always-equal-probe-nested-fe8a7f6.json", ids)
            row(probes, "Universal AlwaysEqual candidate and a nested variant (container subclasses holding AlwaysEqual elements, keys, "
                f"values){over}{flat} each on {head} (the nested variant also scored {old} on fe8a7f6, so those tasks never exposed "
                "the defect; S27 is the red proof)")
        else:
            row(probes, f"Flat and nested AlwaysEqual candidates{over}{flat} each ({head})")
    red = "validation-grader-v8/red-S32-on-b68667e.txt"
    tests_run(ev, red, 2)
    row(f"`{red}`, `red-T14-SpendGuard-on-b68667e.txt`", " (S32, 2 failures); ", False)
    lines = re.findall(r"^\[evidence copy: (\d+) quoted lines .* removed", ev.text("reviews/calibration-set-review.txt"), re.M)
    row("`reviews/calibration-set-review.txt`", f"; {'+'.join(lines)} quoted lines of an old reference solution redacted (sha256 noted "
        "inline)", False)
    for name, contents in index.items():
        statement = want.pop(name, "")
        if name in whole:
            ev.same(f"README.md, index, {name}", contents, statement)
        else:
            ev.same(f"README.md, index, {name}, how often it says {statement!r}", contents.count(statement) if statement else 1, 1)
            ev.same(f"README.md, index, {name}, other numbers", numbers(contents.replace(statement, " ") if statement else contents), [])
    for name in want:
        ev.problems.append(f"README.md, index: no row {name}")
    for n, m in (("1", "2"), ("2", "1")):  # what both runs have is described alike
        for name in index:
            twin = name.replace(f"`run-{n}/", f"`run-{m}/")
            if twin != name and twin in index:
                ev.same(f"README.md, index, {name}", index[name], index[twin])
    return len(tasks), len(first[1])


def regrade(ev: Evidence, runs: list) -> None:
    text, raw = ev.text("regrade/README.md"), ev.json("regrade/regrade.json")
    for v in range(3, 9):  # every later re-grade gave the same file
        name = f"validation-grader-v{v}/regrade-txn-report.json"
        ev.text(name)
        ev.same(f"{name}, sha256", ev.read[name], ev.read["regrade/regrade.json"])
    impossible = ("not possible: the runner saved only pass/fail, details and (run 1) reply sha256, never the reply text")
    then = "pass (both acceptance checks rc 0, unsandboxed)"
    want, outputs, replies, answers = {"calibration": {}, "txn-report": {}}, [], [], 0
    for r in runs:
        checks = [("unittest discover -s tests -v", "OK"), ("txncli fixtures/transactions.csv -o report.txt", "Report written to report.txt")]
        now = want["txn-report"][r["name"]] = {
            "model": r["model"], "response-sha256": r["response"],
            "files-applied": raw["txn-report"][r["name"]]["files-applied"],  # NOT_CHECKED
            "checks-in-sandbox": [{"argv": f"-s -B -m {a}", "rc": 0, "timed_out": False, "last-line": b} for a, b in checks],
            "report-totals-match": {k: True for k in r["totals"]}, "report-mentions-10-unique": r["says-unique"], "verdict": "pass",
            "original-verdict": then}
        outputs.append(f"| {r['name']} | {r['model']} | `{r['response']}` | 0 | 0 | True | {now['report-mentions-10-unique']} | pass | {then} |")
        for model, m in r["results"]["models"].items():
            calls, extra = [*m["calls"], *m.get("extra-calls", [])], tally(m["extra-calls"]) if "extra-calls" in m else None
            answers += len(calls)
            saved = sum("reply" in c for c in calls)
            want["calibration"].setdefault(r["name"], {})[model] = {
                "original-status": m.get("status") or "smoke-qualified (legacy 'qualified: true')", "original-coding": tally(m["calls"]),
                "original-extra": extra, "calls": len(calls), "raw-replies-saved": saved,
                "reply-sha256-recorded": sum("reply-sha256" in c for c in calls), "regrade": impossible}
            label = m.get("status") or "qualified (legacy 'qualified: true')"
            replies.append(f"| {r['name']} | {model} | {label} coding {tally(m['calls'])} extra {extra} | {len(calls)} | {saved} | {impossible} |")
    for part, members in want.items():
        ev.same(f"regrade/regrade.json, {part}, runs", sorted(raw[part]), sorted(members))
        for name, w in members.items():
            said = raw[part][name]
            for k in sorted({*said, *w}):
                a, b = said.get(k, "nothing"), w.get(k, "nothing")
                ev.same(f"regrade/regrade.json, {part}, {name}, {k}", sorted(a.items()) if isinstance(a, dict) else a,
                        sorted(b.items()) if isinstance(b, dict) else b)
    ev.same("regrade/regrade.json, parts", sorted(raw), sorted(want))
    ev.table("regrade/README.md", text, "| run | model | response", 9)
    ev.table("regrade/README.md", text, "| run | model | then", 6, key=2)
    ev.untabled("regrade/README.md", text)
    ev.lines("regrade/README.md, its tables", "\n".join(x for x in text.split("\n") if "|" in x), [
        "| run | model | response sha256 | sandboxed unittest rc | sandboxed CLI rc | report totals match | report mentions 10 unique "
        "| verdict now | verdict then |", "|" + "---|" * 9, *outputs,
        "| run | model | then | calls | raw replies saved | re-grade |", "|" + "---|" * 6, *replies])
    short = [f"`{r['response'][:16]}…` (run {n})" for n, r in enumerate(runs, 1)]
    ev.same("neither report says how many transactions are unique", [r["says-unique"] for r in runs], [False, False])
    ev.once("regrade/README.md", text, f" The second acceptance check also expected \"{UNIQUE}\". Neither report says so "
            "(`report-mentions-10-unique` is false in every re-grade), and the verdict did not count it.\n",
            f", so those {answers} calibration answers cannot be re-graded. ")
    ev.same("regrade/README.md, last paragraph", text.removesuffix("\n").rpartition("\n")[2],
            "Both saved txn-report answers were re-graded again in the new sandbox: unittest rc 0 and CLI rc 0 for each, report totals "
            "match, no mention of the 10 unique transactions, verdict pass (`../validation-grader-v3/regrade-txn-report.json`). "
            f"Response sha256 unchanged: {', '.join(short)}.")


def raw_sha256(folder: Path) -> str:
    """One sha256 over the names and the sha256 of all raw files, in the order of their names."""
    names = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    return hashlib.sha256("".join(f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n" for n in names
                                  if n not in SUMMARIES).encode("utf-8", "surrogateescape")).hexdigest()


def check(folder: Path = HERE, raw_unchanged: bool = True) -> Evidence:
    """raw_unchanged=False leaves RAW_SHA256 out: for the tests of the other comparisons, which it would hide."""
    ev = Evidence(folder)
    try:  # whatever is wrong with a file is a problem to report, never a crash
        readme = ev.text("README.md")
        runs = [paid_run(ev, 1), paid_run(ev, 2)]
        readme_runs(ev, readme, runs)
        private = ev.json("private-manifest-summary.json")
        counts = readme_index(ev, readme, private["protocol-66-version"])
        regrade(ev, runs)
        if raw_unchanged:
            ev.same("the raw files, all together (RAW_SHA256; git diff shows which one changed)", raw_sha256(folder), RAW_SHA256)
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
