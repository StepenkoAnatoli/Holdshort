#!/usr/bin/env python3
"""Report a model comparison from its exported evidence (run.json, cells.jsonl, attribution.jsonl).

    python tools/comparison_report.py docs/evidence/model-comparison/<run-id>

The report is descriptive. It shows, per profile and per scoring dimension, the
pooled accuracy over completed cells and over all scheduled cells (a failed,
truncated, refused, interrupted or unrun cell scores zero there), the spread
across repeats (minimum, maximum, standard deviation) and per order condition,
with a Wilson 95% interval whose limits it states. It never names a winner: the
sample is a handful of repeats on one frozen task set, so it cannot select a
production model. Usage comes from the attributed records (unknown stays
unknown); every dollar figure names its price revision and billing assumptions,
or is reported as unknown.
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
NO_WINNER = ("No production model is selected or ranked from this sample. Differences that fit inside the "
             "intervals below, or that rest on a few cells, are not evidence that one model is better.")


def wilson(correct: int, total: int, z: float = 1.96):
    if total == 0:
        return None
    p = correct / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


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


def _cost_lines(run: dict, cells: list[dict], records: list[dict]) -> list[str]:
    lines = []
    by_profile = records_by_profile(cells, records)
    for profile in run["profiles"]:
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
        total, unknown, assumptions = 0.0, 0, set()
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
            assumptions.update(estimate["billing_assumptions"])
            if estimate["cost_usd"] is None:
                unknown += 1
            else:
                total += estimate["cost_usd"]
        figure = (f"**unknown** ({unknown} of {len(mine)} calls lack the counters to price)" if unknown else
                  f"${total:.4f} USD")
        lines.append(f"- `{pid}`: {figure}; price revision `{price['price_revision']}` "
                     f"({price.get('sheet')}); assumptions: "
                     f"{'; '.join(sorted(assumptions)) or 'input and output billed at the sheet rates'}. "
                     "Provider-reported tokens times list rates, not a provider bill.")
    return lines


def build_report(directory: Path, cells: list = None, note: str = None) -> str:
    """The report for an evidence directory; `cells` replaces its cells.jsonl (a re-score), `note` heads it."""
    run, exported, records = load_evidence(directory)
    cells = exported if cells is None else cells
    key_totals = None
    for cell in cells:
        if cell.get("score"):
            key_totals = {d: v["total"] for d, v in cell["score"]["dimensions"].items()}
            break
    if key_totals is None:
        key = cp.load_key()
        key_totals = cp.dimension_totals(key) if key else {}
    out = [f"# Model comparison report: `{run['run_id']}`", ""]
    if note:
        out += [note, ""]
    if run.get("smoke"):
        out += ["> **Smoke run.** Only the first scheduled cell of each resolved profile was sent; every other "
                "cell is recorded `not-run` (`smoke-only`). It checks keys, model ids, settings and identity "
                "before the full run; its figures are not a comparison.", ""]
    if run["mode"] != "live":
        out += ["> **Dry run.** Every answer below came from the offline mock contestant, not from a model. "
                "It exercises recording, scoring and reporting only.", ""]
    per_profile = run["repeats"] * len(run["order_conditions"])
    out += [f"Manifest `{run['manifest_id']}` (`{run['manifest_sha256']}`), task set `{run['task_set_sha256']}`, "
            f"sealed answer key `{run['answer_key_sha256']}`. Started {run['started_at']}.", "",
            f"Recorded {run['recorded_cells']} of {run['planned_cells']} scheduled cells"
            f"{'' if run['complete'] else ' (**incomplete run**)'}: "
            + ", ".join(f"{k} {v}" for k, v in run["status_counts"].items()) + ".", "",
            "## Sample size and limits", "", NO_WINNER, "",
            f"Each profile has at most {run['repeats']} fresh-context repeats x {len(run['order_conditions'])} order "
            f"condition(s) = {per_profile} cells. One cell moves a per-cell rate by {100 / per_profile:.0f} "
            "percentage points. The Wilson intervals pool the case items of all cells and treat them as "
            "independent; items inside one response are correlated, so the true uncertainty is wider. Order "
            "conditions and ordinary run-to-run variation are separated only as far as the declared conditions "
            "allow. The task set is one synthetic packet; it is not a workload sample.", ""]
    out += ["## Protocol and harness differences", ""]
    out += [f"- {name}: {value}" for name, value in sorted(run.get("protocol", {}).items())]
    out += [f"- {name}: {value}" for name, value in sorted(run.get("harness", {}).items())] + [""]
    out += ["## Per-profile results", ""]
    for profile in run["profiles"]:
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
                   "serving provider." if profile["provider"] == "arena" else ""), ""]
        mismatched = sum(1 for c in mine if c.get("identity_check") == "mismatch")
        dated = sum(1 for c in mine if c.get("identity_check") == "dated")
        if mismatched or dated:
            out += [f"Identity check: {dated} answer(s) from a dated snapshot of the requested id (accepted); "
                    f"{mismatched} from another model (`identity-mismatch`: completed, not scored, spend kept, "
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
                "| Wilson 95% (all) |",
                "| --- | --- | --- | --- | --- |"] + _dimension_rows(mine, key_totals, per_profile) + [""]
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
    out += ["## Usage and latency (attributed records)", "",
            "Counters are provider-reported where exposed and null otherwise; cached input is inside input and "
            "reasoning inside output, never added twice. Latency is the `utc+monotonic` transport interval "
            "(see tools/comparison_runner.py), not provider-side inference time.", "",
            "| Observed model | Calls | Input | Cached input | Output | Reasoning | Median latency ms | Interrupted |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for model, t in ua.by_model(records).items():
        def cell(name):
            return "unknown" if t[name] is None else f"{t[name]} ({t[name + '_unknown']} unknown)" \
                if t[name + "_unknown"] else str(t[name])
        out.append(f"| `{model}` | {t['observations']} | {cell('input_tokens')} | {cell('cached_input_tokens')} "
                   f"| {cell('output_tokens')} | {cell('reasoning_output_tokens')} | "
                   f"{t['latency_ms_median'] if t['latency_ms_median'] is not None else 'unknown'} | {t['interrupted']} |")
    warm = sum(1 for r in records if (r["counters"]["cached_input_tokens"] or 0) > 0)
    out += ["", f"Cold-cache rule: {warm} call(s) reported cached input. Each prompt starts with a per-cell header "
            "so no two prompts share a prefix; no warm-prefix credit is claimed.", "",
            "## Dollars", ""] + (_cost_lines(run, cells, records) if run["mode"] == "live" else [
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
