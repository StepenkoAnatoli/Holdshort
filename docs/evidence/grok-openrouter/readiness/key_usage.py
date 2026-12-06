#!/usr/bin/env python3
"""Write the key's usage numbers (GET /key, free) to a JSON file: limit, remaining and usage only.

Nothing else from the response is kept (no label, no key). It reads OPENROUTER_API_KEY, so run it only for a
paid step that has the owner's go: once before and once after the step. Prints the same numbers.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location("grok_openrouter_keyusage", ROOT / "hosts" / "grok" / "openrouter.py")
OR = importlib.util.module_from_spec(spec)
spec.loader.exec_module(OR)


def snapshot() -> dict:
    s = OR.key_status()
    return {"limit-usd": s.get("limit"), "limit-remaining-usd": s.get("limit_remaining"), "usage-usd": s.get("usage"),
            "usage-daily-usd": s.get("usage_daily"), "taken-at": OR.now_iso()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    if not OR.has_key():
        raise SystemExit(f"{OR.KEY_ENV} is not set")
    snap = snapshot()
    a.out.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(snap, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
