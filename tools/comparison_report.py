#!/usr/bin/env python3
"""Report a model comparison from its exported evidence (run.json, cells.jsonl, attribution.jsonl).

    python tools/comparison_report.py docs/evidence/model-comparison/<run-id>

The report is descriptive. It shows, per profile and per scoring dimension, the
pooled accuracy over completed cells and over all scheduled cells (a failed,
truncated, refused, interrupted or unrun cell scores zero there), the spread
across repeats (minimum, maximum, standard deviation) and per order condition.
Its uncertainty is clustered by case: each case's mean correctness over the
profile's scored cells (non-answered cells are counted apart), then a t interval
over those case means (the case counts come from the run), and beside it a
response-level interval: a t interval over each scored cell's proportion correct,
which keeps the correlation inside one response. The pooled Wilson
interval, which treats every item of every cell as independent, is kept and
labelled pooled; it is too narrow. Paired per-case differences between profiles
use the same case means. It never names a winner: the
sample is a handful of repeats on one frozen task set, so it cannot select a
production model. Usage comes from the attributed records (unknown stays
unknown); every dollar figure names its price revision and billing assumptions,
or is reported as unknown.

A `kind: "router"` profile (a router exhibit) is not a model: it is reported in
its own section, "Black-box router (not a model)", with per-cell dispersion,
the order-condition split, response fingerprints and its provider-reported
(unverifiable) cost, and is left out of the model tables, the model usage table
and every paired difference.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path

try:
    import comparison_packet as cp
    import pricing
    import usage_attribution as ua
except ImportError:
    from tools import comparison_packet as cp, pricing, usage_attribution as ua

CACHED_AT_INPUT_RATE = ("cached input is billed at the full input rate (the sheet has no cache price and no "
                        "warm-prefix credit is claimed)")
WRITE_AT_WRITE_RATE = "cache-write input is billed at the sheet's cache-write rate, not again at the input rate"
WRITE_AT_INPUT_RATE = ("cache-write input is billed at the input rate: the sheet lists no cache-write rate, so "
                       "this may understate the cost")
NO_WINNER = ("No production model is selected or ranked from this sample. Differences that fit inside the "
             "intervals below, or that rest on a few cells, are not evidence that one model is better.")
ROUTER_HEADING = "## Black-box router (not a model)"
ROUTER_NOT_A_MODEL = (
    "Arena's router chooses a model for each request and answers as `{observed}`, so which model served a cell is "
    "unobservable. It is a black box, **not a model**: it is excluded from the model tables, the model usage table "
    "and every model-versus-model paired difference, and nothing here is evidence about any model.")
ROUTER_PREVIEW = (
    "Status: `{model}` is a **preview**. Arena may change its routing, its pool of models and their versions at any "
    "time, so this describes the router on the run date only. Rerun the exhibit in 1-2 weeks, as a new run id, to "
    "measure drift.")
ROUTER_EXPOSURE = (
    "Exposure: this packet was already exposed to Arena by the 2026-11-29 format probe (two owner-approved router "
    "calls), and Arena retains prompts under its 30-minute prompt cache (the probe's usage reported its cache "
    "writes with a 30-minute TTL). The router's answers are not fresh-context answers to unseen material in the "
    "sense the protocol intends.")
ROUTER_PRICE = (
    "Price basis: provider-reported (Arena's `usage.cost`), **unverifiable**: no price-sheet row exists, since the "
    "serving model is unknown. Each call reserved the declared ceiling of ${ceiling:.2f} and was settled to the "
    "reported cost; a call without a valid reported cost keeps its ceiling and stops the profile "
    "(`provider-cost-unknown`).")


def is_router(profile: dict) -> bool:
    return profile.get("kind") == "router"


def wilson(correct: int, total: int, z: float = 1.96):
    if total == 0:
        return None
    p = correct / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


# Student t 0.975 quantiles by degrees of freedom (a case-clustered interval has n_cases - 1)
T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093,
        20: 2.086, 25: 2.060, 30: 2.042, 40: 2.021, 60: 2.000, 120: 1.980}


def t_quantile(df: int) -> float:
    """The 0.975 quantile, that of the nearest tabled df at or below it, so not too small beyond the table's
    three decimals: the normal 1.96 is the limit, below every finite df's quantile."""
    return T975[max(d for d in T975 if d <= df)]


def t_interval(values: list, low: float = 0.0, high: float = 1.0):
    """(mean, lower, upper) of a 95% t interval over cluster means, clipped to [low, high]; None below 2."""
    n = len(values)
    if n < 2:
        return None
    mean = math.fsum(values) / n
    half = t_quantile(n - 1) * statistics.stdev(values) / math.sqrt(n)
    return mean, max(low, mean - half), min(high, mean + half)


def case_map(cells: list, run: dict):
    """{case id: {dimension: items}} from a scored cell's per-case detail, else from the shipped key when its
    digest is the run's; None when neither is available."""
    for cell in cells:
        cases = (cell.get("score") or {}).get("cases")
        if cases:
            return {cid: {d: v[1] for d, v in dims.items()} for cid, dims in cases.items()}
    try:
        if cp.lf_sha256(cp.KEY_PATH.read_bytes()) == run.get("answer_key_sha256"):
            return {e["id"]: cp.case_totals(e) for e in cp.load_key()["answers"]}
    except (OSError, cp.PacketError):
        pass
    return None


def scored(cells: list) -> list:
    """The cells that hold an answer the scorer counted: completed, with a score."""
    return [c for c in cells if c["status"] == "completed" and c.get("score")]


def case_means(cells: list, dim: str, cases: dict):
    """Each case's mean correctness on `dim` over the profile's scored cells only, or None when a scored cell
    carries no per-case detail or no cell was scored. A failed, truncated, refused, interrupted, unrun or
    unscored cell holds no answer: it is counted apart (non_answered), never as a wrong answer here."""
    ids = [cid for cid, dims in cases.items() if dims.get(dim)]
    used = scored(cells)
    if not used:
        return None
    sums = {cid: 0.0 for cid in ids}
    for cell in used:
        detail = cell["score"].get("cases")
        if detail is None:
            return None
        for cid in ids:
            got, total = detail[cid][dim]
            sums[cid] += got / total
    return {cid: sums[cid] / len(used) for cid in ids}


def non_answered(cells: list, scheduled: int) -> int:
    """Scheduled cells with no scored answer (unrecorded ones included)."""
    return max(scheduled, len(cells)) - len(scored(cells))


def _interval_text(values: list, low: float, high: float, fmt) -> str:
    """The t interval as text; `degenerate` when every value is equal (zero spread is not certainty)."""
    interval = t_interval(values, low=low, high=high)
    if interval is None:
        return "n/a (fewer than 2 cases)"
    if statistics.pstdev(values) == 0:
        return f"{fmt(interval[0])} (degenerate: no spread across cases)"
    return f"{fmt(interval[0])} [{fmt(interval[1])}, {fmt(interval[2])}]"


def cell_interval(cells: list, dim: str) -> tuple:
    """(n scored cells with items on `dim`, the 95% t interval over their per-cell proportions or None below 2).

    The response-level interval: each cell (one response) is the unit, so the correlation between the items and
    cases inside one response is kept, which the case-clustered interval ignores; repeats are taken as independent."""
    values = cell_values(cells, dim)
    return len(values), t_interval(values)


def cell_values(cells: list, dim: str) -> list:
    out = []
    for cell in scored(cells):
        counts = cell["score"]["dimensions"].get(dim)
        if counts and counts["total"]:
            out.append(counts["correct"] / counts["total"])
    return out


def _cell_interval_text(cells: list, dim: str) -> str:
    n, interval = cell_interval(cells, dim)
    if interval is None:
        return f"n/a (n={n} cells)"
    if statistics.pstdev(cell_values(cells, dim)) == 0:
        return f"degenerate (n={n} cells; no spread across cells)"
    return f"{_pct(interval[1])}-{_pct(interval[2])} (n={n} cells)"


CLUSTERED_HEADER = ["| Dimension | Cases | Scored cells used | Mean over cases | Case-clustered 95% "
                    "| Response-level 95% (t over scored cells) |", "| --- | --- | --- | --- | --- | --- |"]


def _clustered_rows(cells: list, cases, scheduled: int) -> list:
    rows = []
    n_cells = max(scheduled, len(cells))
    used = len(scored(cells))
    for dim in cp.DIMENSIONS:
        response = _cell_interval_text(cells, dim)
        if cases is None:
            rows.append(f"| {dim} | n/a | n/a | n/a | n/a (the evidence has no per-case detail) | {response} |")
            continue
        if not any(dims.get(dim) for dims in cases.values()):
            continue
        means = case_means(cells, dim, cases)
        if means is None:
            why = "no scored cell" if not used else "the evidence has no per-case detail"
            rows.append(f"| {dim} | n/a | {used} of {n_cells} | n/a | n/a ({why}) | {response} |")
            continue
        mean = math.fsum(means.values()) / len(means)
        interval = t_interval(list(means.values()))
        if interval is None:
            shown = "n/a (fewer than 2 cases)"
        elif statistics.pstdev(list(means.values())) == 0:
            shown = "degenerate (no spread across cases; not a zero-width interval)"
        else:
            shown = f"{_pct(interval[1])}-{_pct(interval[2])}"
        rows.append(f"| {dim} | {len(means)} | {used} of {n_cells} | {_pct(mean)} | {shown} | {response} |")
    return rows


def case_counts(cases, run: dict):
    """{dimension: number of cases scored on it}: from the per-case map, else run.json's key_dimension_cases (a
    private run's evidence has no per-case detail); None when the evidence holds neither."""
    if cases is not None:
        return {d: sum(1 for dims in cases.values() if dims.get(d)) for d in cp.DIMENSIONS}
    counts = run.get("key_dimension_cases")
    return counts if isinstance(counts, dict) else None


def _case_count_text(counts) -> str:
    if counts is None:
        return "The evidence does not record how many cases each dimension has."
    parts = []
    for dim, noun in (("accounting", "accounting"), ("objects", "objects"), ("code_trace", "code traces")):
        n = counts.get(dim) or 0
        parts.append(f"{n} for {noun}" if n else ("no code traces" if dim == "code_trace" else f"none for {noun}"))
    return (f"There are {counts.get('route') or 0} policy cases; {parts[0]}, {parts[1]} and {parts[2]}, so a "
            "dimension resting on a handful of cases is nearly uninformative.")


def _paired_lines(run: dict, cells: list, cases, per_profile: int) -> list:
    """(A - B) mean per-case difference over the shared cases, from each profile's scored cells only, for every
    profile pair with scored cells. Non-answered cells are shown per pair, never folded in. Not a ranking."""
    with_scores = [p["profile_id"] for p in run["profiles"]
                   if scored([c for c in cells if c["profile_id"] == p["profile_id"]])]
    out = ["## Paired per-case differences", "",
           "For two profiles, each shared case's mean correctness over that profile's scored cells is "
           "subtracted, A minus B, and a 95% t interval is taken over those per-case differences, in percentage "
           "points. Cells with no scored answer (failed, truncated, refused, interrupted, not run or unscored) "
           "are not counted as wrong answers: each row names how many each profile has. A row with non-answered "
           "cells compares answered cells only and is not a model-quality difference for the cells that "
           "produced no answer. This is not a ranking: an interval that includes 0, a degenerate one, or one "
           "resting on 2 or 3 cases shows no difference.", ""]
    if cases is None:
        return out + ["Not computed: the evidence has no per-case detail.", ""]
    if len(with_scores) < 2:
        return out + ["Fewer than two profiles have scored cells; no paired difference is computed.", ""]
    dims = [d for d in cp.DIMENSIONS if any(v.get(d) for v in cases.values())]
    out += ["| A - B | Non-answered cells | " + " | ".join(dims) + " |", "| --- | --- |" + " --- |" * len(dims)]
    means, missing = {}, {}
    for pid in with_scores:
        mine = [c for c in cells if c["profile_id"] == pid]
        means[pid] = {d: case_means(mine, d, cases) for d in dims}
        missing[pid] = non_answered(mine, per_profile)
    for i, a in enumerate(with_scores):
        for b in with_scores[i + 1:]:
            parts = []
            for d in dims:
                if means[a][d] is None or means[b][d] is None:
                    parts.append("n/a")
                    continue
                diffs = [means[a][d][cid] - means[b][d][cid] for cid in means[a][d]]
                parts.append(_interval_text(diffs, -1.0, 1.0, lambda v: f"{100 * v:+.0f}"))
            gaps = (f"`{a}`: {missing[a]} non-answered cell(s); `{b}`: {missing[b]} non-answered cell(s); answered "
                    "cells only, not a model-quality difference" if missing[a] or missing[b] else "none")
            out.append(f"| `{a}` - `{b}` | {gaps} | " + " | ".join(parts) + " |")
    return out + [""]


def _pct(value) -> str:
    return "n/a" if value is None else f"{100 * value:.0f}%"


def load_evidence(directory: Path):
    directory = Path(directory)
    run = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    cells = [json.loads(line) for line in (directory / "cells.jsonl").read_text(encoding="utf-8").splitlines()
             if line.strip()]
    records = ua._parse_jsonl((directory / "attribution.jsonl").read_bytes().decode("utf-8"))
    return run, cells, ua.export(records)


def _dimension_rows(cells: list[dict], key_totals: dict, scheduled: int) -> list[str]:
    """One table row per dimension. The all-scheduled denominator and its Wilson interval count
    every cell the plan scheduled for the profile (`scheduled`), recorded or not, so an
    interrupted run cannot shrink n; the per-cell spread covers recorded cells only."""
    rows = []
    n_cells = max(scheduled, len(cells))
    for dim in cp.DIMENSIONS:
        per_cell = []
        correct = total_completed = 0
        for cell in cells:
            if cell["status"] == "completed" and cell["score"]:
                d = cell["score"]["dimensions"][dim]
                correct += d["correct"]
                total_completed += d["total"]
                per_cell.append(d["correct"] / d["total"] if d["total"] else None)
            else:
                per_cell.append(0.0 if key_totals.get(dim) else None)
        total_all = key_totals.get(dim, 0) * n_cells
        fractions = [f for f in per_cell if f is not None]
        if not total_all:
            continue
        interval = wilson(correct, total_all)
        spread = (f"{_pct(min(fractions))}-{_pct(max(fractions))}, sd {statistics.pstdev(fractions) * 100:.1f} pts"
                  if fractions else "n/a")
        rows.append(f"| {dim} | {correct}/{total_completed} ({_pct(correct / total_completed if total_completed else None)}) "
                    f"| {correct}/{total_all} ({_pct(correct / total_all)}) | {spread} "
                    f"| {_pct(interval[0])}-{_pct(interval[1])} |")
    return rows


def records_by_profile(cells: list[dict], records: list[dict]) -> dict:
    """Attribution records grouped by the profile id their cell carries.

    Joined on the cell id, never parsed out of it: a run or profile id may itself hold the
    separator. A record with no matching cell is an error, not a guess.
    """
    profile_of = {c["cell_id"]: c["profile_id"] for c in cells}
    by_profile: dict = {}
    for record in records:
        if record["task_id"] not in profile_of:
            raise ValueError(f"attribution record {record['task_id']!r} has no cell in cells.jsonl")
        by_profile.setdefault(profile_of[record["task_id"]], []).append(record)
    return by_profile


ENVELOPE_FLAGS = (("unparsed", "unparsed answers"), ("fenced", "fenced in markdown"),
                  ("dispatch_claims", "dispatch claims"), ("spurious_objects", "spurious objects"),
                  ("unexpected_ids", "unexpected ids"), ("duplicate_ids", "duplicate ids"),
                  ("missing_ids", "missing ids"))


def envelope_counts(cells: list[dict]) -> dict:
    """Per-profile answer-envelope flags over its completed, scored cells, plus unscorable cells."""
    counts = {name: 0 for name, _ in ENVELOPE_FLAGS}
    counts["unscorable"] = sum(1 for c in cells if c["status"] == "completed" and c.get("reason_code") == "unscorable")
    counts["scored"] = 0
    for cell in cells:
        envelope = (cell.get("score") or {}).get("envelope") if cell["status"] == "completed" else None
        if not envelope:
            continue
        counts["scored"] += 1
        counts["unparsed"] += 0 if envelope.get("parsed") else 1
        counts["fenced"] += 1 if envelope.get("fenced") else 0
        for name in ("dispatch_claims", "spurious_objects", "unexpected_ids", "duplicate_ids", "missing_ids"):
            counts[name] += envelope.get(name) or 0
    return counts


def _money(value) -> str:
    return f"${value:.4f}"


def _reconciliation(pid: str, mine: list, computed: dict, reported: dict) -> str:
    """Harness-computed (list rates x provider-reported tokens) against the provider's own cost, over the calls
    that have both; neither figure is a provider bill."""
    both = [r["task_id"] for r in mine if computed.get(r["task_id"]) is not None
            and reported.get(r["task_id"]) is not None]
    if not any(reported.get(r["task_id"]) is not None for r in mine):
        return (f"  - `{pid}` reconciliation: the provider reported no cost for these calls (Arena reports "
                "`usage.cost`; the other providers do not), so only the harness figure is shown.")
    ours = math.fsum(computed[t] for t in both)
    theirs = math.fsum(reported[t] for t in both)
    unreported = sum(1 for r in mine if reported.get(r["task_id"]) is None)
    return (f"  - `{pid}` reconciliation over the {len(both)} call(s) with both figures: harness-computed "
            f"{_money(ours)} vs provider-reported {_money(theirs)} (difference {ours - theirs:+.4f} USD)"
            + (f"; {unreported} call(s) reported no cost" if unreported else "") + ". The provider-reported "
            "figure is the gateway's own `usage.cost`; it is recorded, not verified here.")


def _cost_lines(run: dict, cells: list[dict], records: list[dict]) -> list[str]:
    lines = []
    by_profile = records_by_profile(cells, records)
    written_of = {c["cell_id"]: c.get("cache_write_input_tokens") for c in cells}
    reported = {c["cell_id"]: c.get("provider_reported_cost_usd") for c in cells}
    for profile in run["profiles"]:
        if is_router(profile):
            continue  # its provider-reported cost is in the black-box router section
        pid = profile["profile_id"]
        price = run["prices"].get(pid) or {}
        mine = by_profile.get(pid, [])
        if not mine:
            lines.append(f"- `{pid}`: no sent calls; no cost.")
            continue
        if price.get("row") is None:
            why = ("local execution: no price row, and local execution is not zero operating cost"
                   if profile["provider"] == "local" else
                   f"no usable price row (sheet revision {price.get('price_revision')!r})")
            lines.append(f"- `{pid}`: dollar cost **unknown** - {why}.")
            continue
        total, unknown, assumptions, computed = 0.0, 0, set(), {}
        for record in mine:
            counters = record["counters"]
            if counters["input_tokens"] is None:
                unknown += 1
                continue
            rate_in, rate_out = pricing.select_rates(price["row"], counters["input_tokens"])
            rates = {"input": rate_in, "output": rate_out}
            if counters["cached_input_tokens"]:
                # the sheets carry no cache price and no warm-prefix credit is claimed (CLAUDE.md, cold
                # cache): cached input is priced as ordinary input, which never understates the cost
                rates["cached_input"] = rate_in
            estimate = ua.estimate_cost(record, rates, price_revision=str(price["price_revision"]))
            if counters["cached_input_tokens"]:
                estimate["billing_assumptions"] = [a for a in estimate["billing_assumptions"]
                                                   if not a.startswith("cached input is billed at")]
                estimate["billing_assumptions"].append(CACHED_AT_INPUT_RATE)
            cost = estimate["cost_usd"]
            written = written_of.get(record["task_id"])
            if cost is not None and written:
                # Arena's automatic prompt-cache writes: the written part of input at the cache-write rate
                # the same context-dependent rate the runner settles with (a long-context write rate above its
                # threshold)
                write_rate = pricing.cache_write_rate(price["row"], counters["input_tokens"])
                if write_rate is None:
                    estimate["billing_assumptions"].append(WRITE_AT_INPUT_RATE)
                else:
                    cost += written * (write_rate - rate_in) / 1_000_000.0
                    estimate["billing_assumptions"].append(WRITE_AT_WRITE_RATE)
            assumptions.update(estimate["billing_assumptions"])
            computed[record["task_id"]] = cost
            if cost is None:
                unknown += 1
            else:
                total += cost
        figure = (f"**unknown** ({unknown} of {len(mine)} calls lack the counters to price)" if unknown else
                  f"${total:.4f} USD")
        lines.append(f"- `{pid}`: {figure}; price revision `{price['price_revision']}` "
                     f"({price.get('sheet')}); assumptions: "
                     f"{'; '.join(sorted(assumptions)) or 'input and output billed at the sheet rates'}. "
                     "Provider-reported tokens times list rates, not a provider bill.")
        lines.append(_reconciliation(pid, mine, computed, reported))
    return lines


def _fingerprint_text(value) -> str:
    return "n/a" if value is None else f"`{value}`"


def _router_lines(run: dict, profile: dict, mine: list, records: list, cases, per_profile: int) -> list:
    """One router profile: what it is, per-cell dispersion, the order-condition split, fingerprints, its cost."""
    pid = profile["profile_id"]
    price = run["prices"].get(pid) or {}
    output_of = {r["task_id"]: r["counters"]["output_tokens"] for r in records}
    statuses = {s: sum(1 for c in mine if c["status"] == s) for s in run["status_counts"]}
    started = run["started_at"]
    out = [f"### `{pid}` ({profile['provider']}, requested `{profile['model']}`, expected to answer as "
           f"`{profile.get('expected_observed_model')}`)", "",
           ROUTER_NOT_A_MODEL.format(observed=profile.get("expected_observed_model")), "",
           f"Run date: {started[:10]} (started {started}).", "",
           ROUTER_PREVIEW.format(model=profile["model"]), "", ROUTER_EXPOSURE, ""]
    ceiling = price.get("per_call_ceiling_usd")
    out += [ROUTER_PRICE.format(ceiling=ceiling) if ceiling is not None else
            "Price basis: provider-reported, **unverifiable** (no price-sheet row).", ""]
    out += [f"Settings: `{json.dumps(profile['settings'], sort_keys=True)}`. Cells: "
            + (", ".join(f"{k} {v}" for k, v in statuses.items() if v) or "none recorded") + "."]
    exact = sum(1 for c in mine if c.get("identity_check") == "exact")
    mismatched = sum(1 for c in mine if c.get("identity_check") == "mismatch")
    observed = sorted({c["observed_model"] for c in mine if c.get("observed_model")})
    out += [f"Identity: {exact} cell(s) answered exactly as `{profile.get('expected_observed_model')}`; "
            f"{mismatched} answered as anything else (`identity-mismatch`: unscored, and the profile stopped). "
            f"Observed: {', '.join(f'`{m}`' for m in observed) or 'none'}"
            + (" (gateway-reported)." if run["mode"] == "live" else "."), ""]
    reasons = sorted({c["reason_code"] for c in mine if c["reason_code"]})
    if reasons:
        out += [f"Reason codes: {', '.join(f'`{r}`' for r in reasons)}.", ""]
    dims = list(cp.DIMENSIONS)
    out += ["### Per-cell results", "",
            "Each row is one fresh-context request, in schedule order. Response fingerprints are the response `id`, "
            "its `service_tier` and the `x-arena-trace-id` header where the response carried them.", "",
            "| Seq | Order | Repeat | Status | " + " | ".join(dims)
            + " | Output tokens | Cache-write input | Reported cost | Response id | Service tier | Trace id |",
            "| --- | --- | --- | --- |" + " --- |" * len(dims) + " --- | --- | --- | --- | --- | --- |"]
    for cell in sorted(mine, key=lambda c: c["sequence"]):
        score = (cell.get("score") or {}).get("dimensions") if cell["status"] == "completed" else None
        parts = [f"{score[d]['correct']}/{score[d]['total']}" if score else "-" for d in dims]
        fingerprint = cell.get("response_fingerprint") or {}
        cost = cell.get("provider_reported_cost_usd")
        output = output_of.get(cell["cell_id"])
        out.append(f"| {cell['sequence']} | `{cell['order_condition']}` | {cell['repeat']} | {cell['status']}"
                   + (f" (`{cell['reason_code']}`)" if cell["reason_code"] else "") + " | " + " | ".join(parts)
                   + f" | {'n/a' if output is None else output} | "
                   f"{'n/a' if cell.get('cache_write_input_tokens') is None else cell['cache_write_input_tokens']} | "
                   f"{'n/a' if cost is None else f'${cost:.4f}'} | "
                   f"{_fingerprint_text(fingerprint.get('response_id'))} | "
                   f"{_fingerprint_text(fingerprint.get('service_tier'))} | "
                   f"{_fingerprint_text(fingerprint.get('trace_id'))} |")
    out += ["", "### Dispersion across cells", "",
            "Over the scored cells: each dimension's per-cell fraction correct, its range and its standard "
            "deviation. A non-answered cell is counted apart, never as a wrong answer.", "",
            "| Dimension | Scored cells | Mean | Min-max | SD (pts) |", "| --- | --- | --- | --- | --- |"]
    used = scored(mine)
    for dim in dims:
        fractions = [c["score"]["dimensions"][dim]["correct"] / c["score"]["dimensions"][dim]["total"]
                     for c in used if c["score"]["dimensions"][dim]["total"]]
        if not fractions:
            out.append(f"| {dim} | 0 | n/a | n/a | n/a |")
            continue
        out.append(f"| {dim} | {len(fractions)} | {_pct(statistics.fmean(fractions))} | "
                   f"{_pct(min(fractions))}-{_pct(max(fractions))} | {statistics.pstdev(fractions) * 100:.1f} |")
    out += ["", f"{non_answered(mine, per_profile)} of {max(per_profile, len(mine))} scheduled cell(s) have no "
            "scored answer.", "", "Case-clustered 95% intervals (scored cells only, t over case means) and the "
            "response-level interval (t over each scored cell's proportion):", ""] + CLUSTERED_HEADER \
        + _clustered_rows(mine, cases, per_profile)
    out += ["", "### Order-condition split", "",
            "Pooled correct / total items over each order condition's scored cells. A difference between the rows "
            "is an order effect only as far as five repeats allow.", "",
            "| Order | Scored cells | " + " | ".join(dims) + " | Reported cost |",
            "| --- | --- |" + " --- |" * len(dims) + " --- |"]
    for order in run["order_conditions"]:
        subset = [c for c in mine if c["order_condition"] == order]
        hit = scored(subset)
        parts = []
        for dim in dims:
            got = sum(c["score"]["dimensions"][dim]["correct"] for c in hit)
            of = sum(c["score"]["dimensions"][dim]["total"] for c in hit)
            parts.append(f"{got}/{of} ({_pct(got / of if of else None)})")
        costs = [c["provider_reported_cost_usd"] for c in subset if c.get("provider_reported_cost_usd") is not None]
        out.append(f"| `{order}` | {len(hit)} of {len(subset)} | " + " | ".join(parts)
                   + f" | {_money(math.fsum(costs))} over {len(costs)} call(s) |")
    sent = [c for c in mine if c.get("sent")]
    over = sum(1 for c in sent if c.get("provider_cost_check") == "over-ceiling")
    unknown_cost = sum(1 for c in sent if c.get("provider_cost_check") == "unknown")
    if over or unknown_cost:
        out += ["", (f"**{over} call(s) reported a cost over the ${ceiling:.2f} per-call ceiling** (kept as spend and "
                     "charged to the authorization; the profile stopped). " if over and ceiling is not None else "")
                + (f"**{unknown_cost} sent call(s) had no valid reported cost** (the ceiling is kept; the profile "
                   "stopped)." if unknown_cost else "")]
    reported = [c["provider_reported_cost_usd"] for c in sent if c.get("provider_reported_cost_usd") is not None
                and c.get("provider_cost_check") != "unknown"]  # a 0 for nonzero tokens is not a cost
    kept = math.fsum((c.get("spend") or {}).get("usd") or 0.0 for c in sent
                     if (c.get("spend") or {}).get("basis") == "reservation-kept-usage-unknown")
    out += ["", f"Cost: provider-reported {_money(math.fsum(reported))} over {len(reported)} of {len(sent)} sent "
            f"call(s), unverifiable" + (f"; {_money(kept)} more is kept as reservations for calls whose cost is "
                                        "unknown (budget, not observed cost)" if kept else "") + ".", ""]
    return out


def _cache_write_lines(run: dict, cells: list[dict]) -> list[str]:
    """Arena's automatic prompt-cache writes per profile: a counter inside input, never a warm-prefix credit."""
    out = []
    for profile in run["profiles"]:
        mine = [c for c in cells if c["profile_id"] == profile["profile_id"] and c.get("sent")]
        values = [c.get("cache_write_input_tokens") for c in mine]
        if not any(values):
            continue
        known = [v for v in values if v is not None]
        out.append(f"- `{profile['profile_id']}`: {sum(known)} cache-write input token(s) over "
                   f"{sum(1 for v in known if v)} of {len(mine)} sent call(s)"
                   + (f" ({len(values) - len(known)} call(s) did not report the counter)" if len(known) < len(values)
                      else "") + ".")
    if not out:
        return ["Cache writes: no call reported cache-write input tokens.", ""]
    return (["Cache writes (`cache_write_input_tokens`, inside input): Arena writes its prompt cache "
             "automatically although no caching field is sent, and bills those tokens at the cache-write rate. "
             "They are priced at the row's cache-write rate (the input rate where the sheet lists none); this is "
             "a cost, not a warm-prefix credit.", ""] + out + [""])


def build_report(directory: Path, cells: list = None, note: str = None, case_detail: dict = None) -> str:
    """The report for an evidence directory; `cells` replaces its cells.jsonl (a re-score), `note` heads it.

    `case_detail` ({cell id: score.cases}) is a private run's per-case detail, read from its private journal and
    passed in memory: the case-clustered intervals and paired differences use it, and the report prints only
    aggregates, so no per-case row and no case id tied to a score reaches it."""
    run, exported, records = load_evidence(directory)
    cells = exported if cells is None else cells
    if case_detail:
        cells = [{**c, "score": {**c["score"], "cases": case_detail[c["cell_id"]]}}
                 if c.get("score") and c["cell_id"] in case_detail else c for c in cells]
    key_totals = None
    for cell in cells:
        if cell.get("score"):
            key_totals = {d: v["total"] for d, v in cell["score"]["dimensions"].items()}
            break
    if key_totals is None and isinstance(run.get("key_dimension_totals"), dict):
        key_totals = run["key_dimension_totals"]  # no scored cell: the run's own key, recorded at export
    if key_totals is None:  # older evidence: the shipped key's totals, only when it is this run's key
        key_totals = {}
        try:
            if cp.lf_sha256(cp.KEY_PATH.read_bytes()) == run.get("answer_key_sha256"):
                key_totals = cp.dimension_totals(cp.load_key())
        except (OSError, cp.PacketError):
            pass
    out = [f"# Model comparison report: `{run['run_id']}`", ""]
    if note:
        out += [note, ""]
    if run.get("smoke"):
        out += ["> **Smoke run.** Only the first scheduled cell of each resolved profile was sent; every other "
                "cell is recorded `not-run` (`smoke-only`). It checks keys, model ids, settings and identity "
                "before the full run; its figures are not a comparison.", ""]
    if run.get("private_task_set"):
        out += ["> **Private task set.** Per-case scores and per-case denominators stay in the private journal: "
                "`cells.jsonl` and this report hold aggregates only, and no case id is tied to a score. The "
                "case-clustered intervals and paired differences are computed at export from the private journal"
                + ("." if case_detail else "; this rendering has no per-case detail, so they are not shown (the "
                   "runner's export and re-score compute them).")
                + f" {run.get('private_text_redactions', 0)} exported string(s) that matched private task text "
                f"were replaced with `<redacted: matches private task text>`.", ""]
    if run["mode"] != "live":
        out += ["> **Dry run.** Every answer below came from the offline mock contestant, not from a model. "
                "It exercises recording, scoring and reporting only.", ""]
    per_profile = run["repeats"] * len(run["order_conditions"])
    cases = case_map(cells, run)
    counts = case_counts(cases, run)
    out += [f"Manifest `{run['manifest_id']}` (`{run['manifest_sha256']}`), task set `{run['task_set_sha256']}`, "
            f"sealed answer key `{run['answer_key_sha256']}`. Started {run['started_at']}.", "",
            f"Recorded {run['recorded_cells']} of {run['planned_cells']} scheduled cells"
            f"{'' if run['complete'] else ' (**incomplete run**)'}: "
            + ", ".join(f"{k} {v}" for k, v in run["status_counts"].items()) + ".", "",
            "## Sample size and limits", "", NO_WINNER, "",
            f"Each profile has at most {run['repeats']} fresh-context repeats x {len(run['order_conditions'])} order "
            f"condition(s) = {per_profile} cells. One cell moves a per-cell rate by {100 / per_profile:.0f} "
            "percentage points. The unit of uncertainty is the case: the case-clustered intervals take each "
            "case's mean correctness over the profile's scored cells (a cell with no scored answer is counted "
            "apart, never as a wrong answer) and a 95% t interval over those case means; when every case mean is "
            "equal the interval is marked degenerate, which is not certainty. " + _case_count_text(counts) + " The "
            "case-clustered interval ignores the correlation between cases inside one response, so beside it a "
            "response-level interval takes each scored cell's proportion correct and a 95% t interval over the "
            "scored cells (labelled with their n). The pooled Wilson intervals treat every item of every cell "
            "as independent; items inside one response and repeats of one case are correlated, so they are too "
            "narrow and are shown only for comparison. All are conditional on this one frozen task set. Order "
            "conditions and ordinary run-to-run variation are separated only as far as the declared conditions "
            "allow. The task set is one synthetic packet; it is not a workload sample.", ""]
    routers = [p for p in run["profiles"] if is_router(p)]
    router_ids = {p["profile_id"] for p in routers}
    model_run = {**run, "profiles": [p for p in run["profiles"] if not is_router(p)]}
    model_cells = [c for c in cells if c["profile_id"] not in router_ids]
    model_ids = {c["cell_id"] for c in model_cells}
    model_records = [r for r in records if r["task_id"] in model_ids]
    if routers:
        out += [f"This run holds a black-box router exhibit ({', '.join(f'`{p}`' for p in sorted(router_ids))}): it "
                f"is reported under \"{ROUTER_HEADING[3:]}\", never as a model.", ""]
    out += ["## Protocol and harness differences", ""]
    out += [f"- {name}: {value}" for name, value in sorted(run.get("protocol", {}).items())]
    out += [f"- {name}: {value}" for name, value in sorted(run.get("harness", {}).items())] + [""]
    out += ["## Per-profile results", ""]
    if not model_run["profiles"]:
        out += ["No model profile in this run.", ""]
    for profile in model_run["profiles"]:
        pid = profile["profile_id"]
        mine = [c for c in cells if c["profile_id"] == pid]
        statuses = {s: sum(1 for c in mine if c["status"] == s) for s in run["status_counts"]}
        out += [f"### `{pid}` ({profile['provider']}, requested `{profile['model']}`)", "",
                f"Settings: `{json.dumps(profile['settings'], sort_keys=True)}`. Cells: "
                + ", ".join(f"{k} {v}" for k, v in statuses.items() if v) + "."]
        if profile.get("local"):
            out.append(f"Local configuration: `{json.dumps(profile['local'], sort_keys=True)}`.")
        observed = sorted({c["observed_model"] for c in mine
                           if c.get("observed_model") and c.get("observed_model_status", "observed") == "observed"})
        invalid = sum(1 for c in mine if c.get("observed_model_status") == "invalid")
        out += [f"Observed model identities: {', '.join(f'`{m}`' for m in observed) or 'none observed'}"
                + (f"; {invalid} call(s) returned a model id that is not a visible ASCII token (recorded as "
                   "unobserved, not exported)" if invalid else "") + "."
                + (" These ids are **gateway-reported**: Arena's response `model` field, not confirmed by the "
                   "serving provider." if profile["provider"] == "arena" and run["mode"] == "live" else "")
                + (" These ids and the serving provider are **gateway-reported**: OpenRouter's response `model`, "
                   "`provider` field and router metadata, pinned to the model's maker but not confirmed by it."
                   if profile["provider"] == "openrouter" and run["mode"] == "live" else ""), ""]
        mismatched = sum(1 for c in mine if c.get("identity_check") == "mismatch")
        dated = sum(1 for c in mine if c.get("identity_check") == "dated")
        if mismatched or dated:
            out += [f"Identity check: {dated} answer(s) from a dated snapshot of the requested id (accepted); "
                    f"{mismatched} from another model or endpoint (`identity-mismatch`: completed, not scored, "
                    "spend kept, "
                    "and the profile stopped).", ""]
        echoes = [c["settings_echo"] for c in mine if c.get("settings_echo")]
        echoed = sorted({str(e["reasoning_effort"]) for e in echoes if e.get("reasoning_effort_echoed")})
        differs = sum(1 for e in echoes if e.get("reasoning_effort_differs"))
        if echoes:
            out += [f"Echoed reasoning effort: {', '.join(f'`{e}`' for e in echoed) or 'not echoed'}"
                    + (f"; **{differs} call(s) echoed an effort other than the requested setting** (flagged, "
                       "not failed)" if differs else "") + ".", ""]
        env = envelope_counts(mine)
        out += [f"Answer envelope ({env['scored']} scored completed cell(s)): "
                + ", ".join(f"{label} {env[name]}" for name, label in ENVELOPE_FLAGS)
                + f"; unscorable {env['unscorable']}. An unparsed answer scores zero on every dimension.", ""]
        reasons = sorted({c["reason_code"] for c in mine if c["reason_code"]})
        if reasons:
            out += [f"Non-completed reason codes: {', '.join(f'`{r}`' for r in reasons)}.", ""]
        out += ["| Dimension | Completed cells | All scheduled cells | Per-cell spread (recorded cells) "
                "| Pooled Wilson 95% (all; items treated as independent, too narrow) |",
                "| --- | --- | --- | --- | --- |"] + _dimension_rows(mine, key_totals, per_profile) + [""]
        out += [f"Case-clustered 95% intervals (scored cells only, t over case means; "
                f"{non_answered(mine, per_profile)} of {max(per_profile, len(mine))} scheduled cell(s) have no "
                "scored answer and are counted apart, not as wrong answers), and beside them the response-level "
                "interval (t over each scored cell's proportion correct, n = scored cells):", ""] \
            + CLUSTERED_HEADER + _clustered_rows(mine, cases, per_profile) + [""]
        if len(mine) < per_profile:
            out += [f"{per_profile - len(mine)} of {per_profile} scheduled cell(s) were never recorded; they "
                    "count as unanswered in the all-scheduled column and its interval, and are not in the "
                    "per-cell spread.", ""]
        for order in run["order_conditions"]:
            subset = [c for c in mine if c["order_condition"] == order]
            route = [c["score"]["dimensions"]["route"] for c in subset if c["status"] == "completed" and c["score"]]
            got = sum(d["correct"] for d in route)
            of = sum(d["total"] for d in route)
            out.append(f"- order `{order}`: {len(route)}/{len(subset)} cells completed; route "
                       f"{got}/{of} ({_pct(got / of if of else None)}) on completed cells.")
        out.append("")
    out += _paired_lines(model_run, model_cells, cases, per_profile)
    if routers:
        out += [ROUTER_HEADING, ""]
        for profile in routers:
            mine = [c for c in cells if c["profile_id"] == profile["profile_id"]]
            mine_ids = {c["cell_id"] for c in mine}
            out += _router_lines(run, profile, mine, [r for r in records if r["task_id"] in mine_ids], cases,
                                 per_profile)
    out += ["## Usage and latency (attributed records)", "",
            "Counters are provider-reported where exposed and null otherwise; cached input is inside input and "
            "reasoning inside output, never added twice. Latency is the `utc+monotonic` transport interval "
            "(see tools/comparison_runner.py), not provider-side inference time.", "",
            "| Observed model | Calls | Input | Cached input | Output | Reasoning | Median latency ms | Interrupted |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for model, t in ua.by_model(model_records).items():
        def cell(name):
            return "unknown" if t[name] is None else f"{t[name]} ({t[name + '_unknown']} unknown)" \
                if t[name + "_unknown"] else str(t[name])
        out.append(f"| `{model}` | {t['observations']} | {cell('input_tokens')} | {cell('cached_input_tokens')} "
                   f"| {cell('output_tokens')} | {cell('reasoning_output_tokens')} | "
                   f"{t['latency_ms_median'] if t['latency_ms_median'] is not None else 'unknown'} | {t['interrupted']} |")
    if routers:
        out += ["", "The black-box router's calls are left out of this table (see its own section)."]
    warm = sum(1 for r in records if (r["counters"]["cached_input_tokens"] or 0) > 0)  # routers included
    out += ["", f"Cold-cache rule: {warm} call(s) reported cached input. Each prompt starts with a per-cell header "
            "so no two prompts share a prefix; no warm-prefix credit is claimed.", ""]
    out += _cache_write_lines(run, cells)
    dollars = _cost_lines(model_run, model_cells, model_records) if model_run["profiles"] else [
        "No model profile in this run; the black-box router's provider-reported cost is in its own section."]
    out += ["## Dollars", ""] + (dollars if run["mode"] == "live" else [
                "Dollar figures are not computed for a dry run: mock counters are not provider usage."]) + [""]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Report a model comparison from exported evidence")
    parser.add_argument("evidence_dir", type=Path)
    args = parser.parse_args(argv)
    try:
        print(build_report(args.evidence_dir), end="")
    except (OSError, ValueError, KeyError, ua.AttributionError) as error:
        print(f"comparison_report: REFUSED - {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
