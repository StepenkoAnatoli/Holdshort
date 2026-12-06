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
check fails the open (ELOOP / ENOTDIR) instead of writing outside the workspace. The data goes to a new
temporary file renamed over the name, so an existing inode (a hard link to a file outside the workspace) is
replaced, never truncated or written in place. The workspace path is resolved once and opened from "/" one
component at a time with O_NOFOLLOW, so a symlinked ancestor swapped after the check cannot redirect a write.
Everything else is listed as discarded: a header with no parsed block, an END line outside any block (content
cut short), a path given more than once (no copy is written), and a block that contains another FILE header (an
unterminated block that ran into the next file; neither is written). Exit 0 when at least one file was written and none was
discarded, 1 otherwise.

A reply is applied only as the bundle dispatch.py publishes for a verified success: dispatch-<attempt>/reply.txt beside
reply.txt.binding.json, which must name --decision's hash, that attempt, the --brief's hash and the SHA-256 of exactly
the bytes read (each file opened without following a link, size-bounded); otherwise exit 3 and nothing is applied.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

BLOCK = re.compile(r"^=== FILE: (?P<path>[^\n]+?) ===\n(?P<body>.*?)\n?^=== END FILE ===\s*$", re.S | re.M)
MAX_FILE_BYTES = 256 * 1024


HEADER = re.compile(r"^=== FILE: (?P<path>.*?)\s*===\s*$", re.M)
END = re.compile(r"^=== END FILE ===\s*$", re.M)


def parse(reply: str) -> list[tuple[str, str]]:
    return [(m.group("path").strip(), m.group("body")) for m in BLOCK.finditer(reply)]


def unparsed(reply: str, blocks: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """What the reply holds that parse() did not turn into a block: a header with no block (unterminated, CRLF line
    ends), or an END line no block used (content cut short by a line equal to the END marker). Listed as discarded,
    never dropped silently (break test of 5f57d23, H9)."""
    out = []
    headers = [m.group("path").strip() or "(no path)" for m in HEADER.finditer(reply)]
    parsed_paths = [p for p, _ in blocks]
    for p in parsed_paths:
        if p in headers:
            headers.remove(p)
    out += [(p, "block not parsed (no END FILE line, or not LF line endings)") for p in headers]
    stray = len(END.findall(reply)) - len(blocks)
    if stray > 0:
        out.append(("(reply)", f"{stray} END FILE line(s) outside any block: a block's content may have been cut short"))
    return out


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
    # resolved once: every check and every write below use this symlink-free path, and write_nofollow walks it from
    # "/" with O_NOFOLLOW, so an ancestor symlink swapped after the check cannot redirect a write (GPT review of e761da9)
    ws = Path(os.path.realpath(brief["workspace"]))
    written, discarded = [], []
    effects = brief.get("permittedEffects")
    if not isinstance(effects, list) or not all(isinstance(e, str) for e in effects):
        # a string would be iterated per character, permitting one-letter paths (break test of bfc09fa, H8)
        return [], [(rel, "permittedEffects is not a list of strings") for rel, _ in parse(reply)]
    blocks = parse(reply)
    discarded += unparsed(reply, blocks)
    counts = {}  # every header counts, parsed or not: a path repeated in a malformed block is ambiguous too (F4)
    for m in HEADER.finditer(reply):
        rel = m.group("path").strip()
        counts[rel] = counts.get(rel, 0) + 1
    for rel, body in blocks:
        if counts.get(rel, 1) > 1:  # which copy is meant is ambiguous: none is written
            discarded.append((rel, "path given more than once in the reply"))
            continue
        if HEADER.search(body):  # an unterminated block ran into the next file: neither is written (GPT on 0ceffd8, P1)
            discarded.append((rel, "block contains another FILE header (a block was not terminated)"))
            continue
        try:
            prob = path_problem(ws, rel, effects)
            if prob is None and len(body.encode("utf-8")) > MAX_FILE_BYTES:
                prob = "too large"
        except (OSError, ValueError) as exc:  # a NUL byte, an over-long name, unencodable text: discarded, never fatal
            prob = f"unusable path or content ({type(exc).__name__})"
        if prob:
            discarded.append((rel, prob))
            continue
        try:
            write_nofollow(ws, rel, (body if body.endswith("\n") else body + "\n").encode("utf-8"))
        except (OSError, ValueError) as exc:
            discarded.append((rel, f"refused at write time: {getattr(exc, 'strerror', None) or exc}"))
            continue
        written.append(rel)
    return written, discarded


def _open_dir_nofollow(path: Path, nofollow: int) -> int:
    """A descriptor of the absolute directory path, opened from "/" one component at a time without following any
    symlink, so no ancestor of the workspace can be a symlink either."""
    if not os.path.isabs(path):
        raise OSError(0, "workspace path is not absolute")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for comp in Path(path).parts[1:]:
            nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
            os.close(fd)
            fd = nfd
    except BaseException:
        os.close(fd)
        raise
    return fd


def write_nofollow(ws: Path, rel: str, data: bytes) -> None:
    """Create or replace ws/rel without following any symlink at any component."""
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None or not {os.open, os.rename, os.stat, os.unlink} <= os.supports_dir_fd:
        raise OSError(0, "no O_NOFOLLOW / dir_fd support on this platform: refusing to write")
    parts = rel.split("/")
    fd = _open_dir_nofollow(ws, nofollow)
    try:
        for comp in parts[:-1]:
            try:
                nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(comp, 0o755, dir_fd=fd)
                nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
            os.close(fd)
            fd = nfd
        # a fresh temporary file renamed over the name: an existing inode (a hard link to a file outside the
        # workspace included) is replaced in this directory, never truncated or written in place (GPT review F3)
        tmp = f".{parts[-1]}.apply-{os.getpid()}-{os.urandom(8).hex()}"
        ffd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o644, dir_fd=fd)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(ffd, view):]
                os.fsync(ffd)
            finally:
                os.close(ffd)
            try:
                st = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                st = None
            if st is not None and not stat.S_ISREG(st.st_mode):
                raise OSError(0, "not a regular file")
            os.rename(tmp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=fd)
            except OSError:
                pass
            raise
    finally:
        os.close(fd)


def shown(text) -> str:
    """Model-reply text printed on one line: every non-printable character escaped (as brief_route.shown())."""
    return "".join("\\\\" if ch == "\\" else ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii")
                   for ch in str(text))


BINDING_SCHEMA = "holdshort.grok.reply-binding.v2"
MAX_BINDING_BYTES = 4096
MAX_REPLY_BYTES = 16 * 1024 * 1024
ATTEMPT_DIR = re.compile(r"dispatch-([0-9a-f]{32})")
HEX64 = re.compile(r"[0-9a-f]{64}")


def _read_nofollow(path: Path, limit: int) -> bytes:
    """At most limit bytes of a regular file opened without following a link; more is an error, never truncated."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path} is not a regular file")
        chunks, size = [], 0
        while size <= limit:
            chunk = os.read(fd, limit + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > limit:
        raise ValueError(f"{path} exceeds {limit} bytes")
    return b"".join(chunks)


def bound_reply(reply: Path, decision: Path, brief: dict):
    """(the reply's bytes, None) when it is a bundle dispatch.py published for a verified success of this decision:
    reply.txt in its attempt's dispatch-<nonce>/ directory, beside reply.txt.binding.json naming this decision's hash,
    that attempt, this brief's hash and the digest of exactly these bytes. Else (None, why). A file name alone is not
    evidence (GPT reviews of ee8183b and 7d7e519)."""
    br = _brief_route()
    m = ATTEMPT_DIR.fullmatch(reply.parent.name)
    if reply.name != "reply.txt" or m is None:
        return None, f"{reply} is not a published reply (dispatch-<attempt>/reply.txt)"
    try:
        want = json.loads(_read_nofollow(decision, 1024 * 1024)).get("decision-sha256")
        binding = json.loads(_read_nofollow(reply.with_name(reply.name + ".binding.json"), MAX_BINDING_BYTES))
        raw = _read_nofollow(reply, MAX_REPLY_BYTES)
    except (OSError, ValueError, AttributeError, RecursionError) as exc:
        return None, f"no readable reply, decision or binding ({type(exc).__name__}: {exc})"
    if not (isinstance(want, str) and HEX64.fullmatch(want)):
        return None, f"{decision} has no decision-sha256"
    if not isinstance(binding, dict) or binding.get("schema") != BINDING_SCHEMA:
        return None, f"{reply.name}.binding.json is not a reply binding"
    if binding.get("decision-sha256") != want:
        return None, f"{reply} is not the reply of decision {want} (its binding names {binding.get('decision-sha256')!r})"
    if binding.get("attempt") != m.group(1):
        return None, f"{reply}'s binding names attempt {binding.get('attempt')!r}, not its directory's"
    if binding.get("brief-sha256") != br.sha256_of(brief):
        return None, "the brief given is not the brief this reply was dispatched for (brief-sha256 differs)"
    if binding.get("content-sha256") != hashlib.sha256(raw).hexdigest():
        return None, f"{reply} does not match the digest in its binding (changed after the dispatch wrote it)"
    return raw, None


def _brief_route():
    import importlib.util
    spec = importlib.util.spec_from_file_location("grok_brief_route_apply", Path(__file__).resolve().parent / "brief_route.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # as route.py: a cp1252 console gets escapes, never an error mid-output
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", type=Path, required=True)
    ap.add_argument("--reply", type=Path, required=True)
    ap.add_argument("--decision", type=Path, required=True,
                    help="the decision the reply must belong to (its <reply>.binding.json must name it)")
    a = ap.parse_args()
    if ".INCOMPLETE." in a.reply.name or ".UNVERIFIED." in a.reply.name:
        # dispatch.py writes a reply cut off at max_tokens, or one not verified as the requested model's, under these
        # names: it is never applied, not even its complete blocks
        print(shown(f"refused: {a.reply.name} is an incomplete or unverified reply; nothing applied"), file=sys.stderr)
        return 3
    br = _brief_route()
    try:  # parsed once: the same brief is hashed against the binding and used to apply (GPT review of 7d7e519)
        brief = br.load_json_bounded(a.brief, "brief", br.BRIEF_MAX_BYTES)
    except br.BriefError as exc:
        print(shown(f"refused: {exc}; nothing applied"), file=sys.stderr)
        return 3
    raw, why = bound_reply(a.reply, a.decision, brief)
    if why:
        print(shown(f"refused: {why}; nothing applied"), file=sys.stderr)
        return 3
    written, discarded = apply(brief, raw.decode("utf-8"))
    for w in written:
        print(shown(f"written:   {w}"))
    for rel, why in discarded:
        print(shown(f"discarded: {rel} ({why})"))
    return 0 if written and not discarded else 1


if __name__ == "__main__":
    sys.exit(main())
