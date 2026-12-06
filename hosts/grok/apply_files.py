#!/usr/bin/env python3
"""Write the files a delegated model returned, only inside the brief's workspace and permitted effects.

The reply uses the dispatcher's output contract:
  === FILE: <relative path> ===
  <content>
  === END FILE ===
A path is written only when it is relative, has no '..' or '~', and is one of the brief's
permittedEffects or under one ending in '/'. The write itself never follows a symlink: it walks
from a directory descriptor of the workspace one component at a time with O_NOFOLLOW (creating
missing directories with mkdir relative to that descriptor), so a symlink swapped in after the
check fails the open (ELOOP / ENOTDIR) instead of writing outside the workspace.
Everything else is listed as discarded. Exit 0 when at least one file was written and none was
discarded, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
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
        try:
            write_nofollow(ws, rel, (body if body.endswith("\n") else body + "\n").encode("utf-8"))
        except OSError as exc:
            discarded.append((rel, f"refused at write time: {exc.strerror or exc}"))
            continue
        written.append(rel)
    return written, discarded


def write_nofollow(ws: Path, rel: str, data: bytes) -> None:
    """Create or replace ws/rel without following any symlink at any component."""
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None or os.open not in os.supports_dir_fd:
        raise OSError(0, "no O_NOFOLLOW / dir_fd support on this platform: refusing to write")
    parts = rel.split("/")
    fd = os.open(ws, os.O_RDONLY | os.O_DIRECTORY | nofollow)
    try:
        for comp in parts[:-1]:
            try:
                nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(comp, 0o755, dir_fd=fd)
                nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
            os.close(fd)
            fd = nfd
        ffd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC | nofollow, 0o644, dir_fd=fd)
        try:
            if not stat.S_ISREG(os.fstat(ffd).st_mode):
                raise OSError(0, "not a regular file")
            view = memoryview(data)
            while view:
                view = view[os.write(ffd, view):]
        finally:
            os.close(ffd)
    finally:
        os.close(fd)


def shown(text) -> str:
    """Model-reply text printed on one line: every non-printable character escaped (as brief_route.shown())."""
    return "".join("\\\\" if ch == "\\" else ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii")
                   for ch in str(text))


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # as route.py: a cp1252 console gets escapes, never an error mid-output
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--reply", type=Path, required=True)
    a = ap.parse_args()
    if ".INCOMPLETE." in a.reply.name or ".UNVERIFIED." in a.reply.name:
        # dispatch.py writes a reply cut off at max_tokens, or one not verified as the requested model's, under these
        # names: it is never applied, not even its complete blocks
        print(shown(f"refused: {a.reply.name} is an incomplete or unverified reply; nothing applied"), file=sys.stderr)
        return 3
    brief = json.loads(a.brief.read_text(encoding="utf-8"))
    written, discarded = apply(brief, a.reply.read_text(encoding="utf-8"))
    for w in written:
        print(shown(f"written:   {w}"))
    for rel, why in discarded:
        print(shown(f"discarded: {rel} ({why})"))
    return 0 if written and not discarded else 1


if __name__ == "__main__":
    sys.exit(main())
