#!/usr/bin/env python3
"""Write the files a delegated model returned, only inside the brief's workspace and permitted effects.

The reply uses the dispatcher's output contract:
  === FILE: <relative path> ===
  <content>
  === END FILE ===
A path is written only when it is relative, has no '..' or '~', resolves inside the workspace
(no symlink escape), and is one of the brief's permittedEffects or under one ending in '/'.
Everything else is listed as discarded. Exit 0 when at least one file was written and none was
discarded, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BLOCK = re.compile(r"^=== FILE: (?P<path>[^\n]+?) ===\n(?P<body>.*?)\n?^=== END FILE ===\s*$", re.S | re.M)
MAX_FILE_BYTES = 256 * 1024


def parse(reply: str) -> list[tuple[str, str]]:
    return [(m.group("path").strip(), m.group("body")) for m in BLOCK.finditer(reply)]


def permitted(path: str, effects: list[str]) -> bool:
    return any(path == e or (e.endswith("/") and path.startswith(e)) for e in effects)


def path_problem(ws: Path, rel: str, effects: list[str]):
    parts = rel.split("/")
    if rel.startswith(("/", "~")) or "\\" in rel or any(p in ("", ".", "..") for p in parts):
        return "not a plain relative path"
    if not permitted(rel, effects):
        return "outside permittedEffects"
    target = (ws / rel)
    cur = ws
    for p in parts:
        cur = cur / p
        if cur.is_symlink():
            return "symlink in path"
    if not target.resolve().is_relative_to(ws.resolve()):
        return "resolves outside the workspace"
    return None


def apply(brief: dict, reply: str) -> tuple[list[str], list[tuple[str, str]]]:
    ws = Path(brief["workspace"])
    written, discarded = [], []
    for rel, body in parse(reply):
        prob = path_problem(ws, rel, brief["permittedEffects"])
        if prob is None and len(body.encode("utf-8")) > MAX_FILE_BYTES:
            prob = "too large"
        if prob:
            discarded.append((rel, prob))
            continue
        t = ws / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(body if body.endswith("\n") else body + "\n", encoding="utf-8")
        written.append(rel)
    return written, discarded


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--reply", type=Path, required=True)
    a = ap.parse_args()
    brief = json.loads(a.brief.read_text(encoding="utf-8"))
    written, discarded = apply(brief, a.reply.read_text(encoding="utf-8"))
    for w in written:
        print(f"written:   {w}")
    for rel, why in discarded:
        print(f"discarded: {rel} ({why})")
    return 0 if written and not discarded else 1


if __name__ == "__main__":
    sys.exit(main())
