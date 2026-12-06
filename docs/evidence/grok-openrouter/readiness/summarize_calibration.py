#!/usr/bin/env python3
"""Print a SHAREABLE summary of a calibration results.json: labels, counts, task ids with outcome classes, cost.

Run this on the machine that holds the private task folder, and share only its output. It never prints a
per-attempt `detail` (grader output can quote hidden assertions), a reply, a prompt, or an expected value.
Task ids are public (the prompts are in hosts/grok/calibration-tasks/). Offline; no key.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

KEEP_MODEL = ("label", "status", "passed", "total", "by-category", "repeat-matching", "repeat-total", "security-failures",
              "invalid-attempts", "identity-ok", "complete", "reasons", "cost-usd", "tokens", "reported-models")


def summarize(results: dict, raw: bytes) -> dict:
    out = {"results-sha256": hashlib.sha256(raw).hexdigest(), "protocol-sha256": results.get("protocol-sha256"),
           "finished-at": results.get("finished-at"), "spent-total-usd": results.get("spent-total-usd"),
           "stopped": results.get("stopped"), "models": {}}
    for mid, r in (results.get("models") or {}).items():
        m = {k: r.get(k) for k in KEEP_MODEL if k in r}
        h = r.get("headroom") or {}
        m["headroom"] = {k: h.get(k) for k in ("passed", "http-status", "identity-ok", "prompt-tokens", "completion-tokens",
                                                "cost-usd")}
        m["first-attempts"] = {a.get("task"): a.get("outcome") for a in r.get("attempts", [])}
        m["repeats"] = {a.get("task"): a.get("outcome") for a in r.get("repeats", [])}
        out["models"][mid] = m
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("results", type=Path, help="calibration out dir's results.json")
    a = ap.parse_args()
    raw = a.results.read_bytes()
    print(json.dumps(summarize(json.loads(raw), raw), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
