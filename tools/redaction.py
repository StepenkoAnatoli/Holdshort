#!/usr/bin/env python3
"""Transcript redaction layer — strip credential-shaped strings BEFORE any
content is written to a transcript-bound store.

Scope: protects the ledger and state writers wired here, plus explicit
filter callers. It cannot intercept application stores or guarantee that all
possible secret formats match the audited patterns.

Invariant: coverage is `check_secrets.PATTERNS`, which holds every class
of both audited scanners, so anything the gate would flag is stripped before it
can be written, and whole: past the pattern's match to the end of the token, of
the quoted value or of the private-key block (check_secrets.credential_spans()).
Where the end cannot be told, more is stripped rather than less. Overlapping
matches resolve to the most specific class (anthropic beats generic-sk). A
credential split over several strings of an object is not put together: a
private key held as a list of lines loses its header only.

Output discipline (same as the scanners): a match is replaced by
`[REDACTED:<class>:sha256=<first-16-hex>]` — class plus a digest, never the
value. Digests are safe to print; values are not. Redaction is idempotent:
the markers themselves never re-trigger any pattern.

Library:
    redact_text(text)   -> (redacted_text, findings)
    redact_bytes(data)  -> (redacted_bytes, findings)
    redact_obj(obj)     -> (redacted_obj, findings)   # dict/list/tuple/str
    findings entries are {"class": ..., "digest": sha256-hex of the value}

CLI (a pre-write filter for any pipeline):
    python tools/redaction.py [--in P] [--out P] [--fail-on-hit] [--quiet]

Exit codes:
    0  ran (redactions, if any, are reported on stderr as class+digest only)
    1  --fail-on-hit and at least one credential-shaped string was stripped
    2  I/O failure (fail-closed: unredacted content is never passed through)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, List, Tuple

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import check_secrets as cs  # noqa: E402  (audited pattern definitions)

# Every class the gate's scanners know. A redaction false positive costs a transcript a few characters; a missed class
# costs a live credential.
PATTERNS: List[Tuple[str, Any]] = cs.PATTERNS

MARKER = "[REDACTED:{cls}:sha256={digest}]"


def _digest(value: str, errors: str = "surrogatepass") -> str:
    # Of what tells the credential (check_secrets.credential_spans()): a key then has the digest that
    # check_app_db_secrets.py gives it. A private key's text can hold any character, a lone surrogate too.
    return hashlib.sha256(value.encode("utf-8", errors)).hexdigest()


def _stored_digests(text: str, names: set, errors: str) -> dict:
    """{(class, byte offset): digest} as check_app_db_secrets.py finds them in a store that holds `text`: it reads the bytes
    as latin-1, where a no-break space is two characters and no white space, so a private key can be told by other parts
    of it than in the text. What is replaced goes by the text; the digest by this reading. A class the store check does
    not look for (a value told by its name), and a credential it does not find at the same byte, keeps the digest of the
    bytes the text's own reading gives."""
    patterns = [p for p in PATTERNS if p[0] in names and p[0] not in cs._ASSIGNED]
    return {(name, start): hashlib.sha256(what.encode("latin-1")).hexdigest()
            for name, start, what in cs.credential_matches(text.encode("utf-8", errors).decode("latin-1"), patterns)}


def redact_text(text: str, errors: str = "surrogatepass") -> Tuple[str, List[dict]]:
    """Strip credential-shaped substrings, each whole to its end (check_secrets.credential_spans()); return
    (redacted, findings). `errors` is how a lone surrogate is written for a digest (redact_bytes())."""
    if not isinstance(text, str):
        raise TypeError(f"redact_text expects str, got {type(text).__name__}")
    matches = cs.credential_spans(text)
    if not matches:
        return text, []
    stored = {} if text.isascii() else _stored_digests(text, {name for _, _, name, _ in matches}, errors)
    out: List[str] = []
    findings: List[dict] = []
    pos = at = 0
    for start, end, name, matched in matches:
        if stored:
            at += len(text[pos:start].encode("utf-8", errors))
        digest = stored.get((name, at)) or _digest(matched, errors)
        if stored:
            at += len(text[start:end].encode("utf-8", errors))
        out.append(text[pos:start])
        out.append(MARKER.format(cls=name, digest=digest[:16]))
        findings.append({"class": name, "digest": digest})
        pos = end
    out.append(text[pos:])
    return "".join(out), findings


def redact_bytes(data: bytes) -> Tuple[bytes, List[dict]]:
    """Redact byte text, including BOM and common BOM-less UTF-16 logs.

    NUL-containing ambiguous data is refused rather than passed through. This
    is a text filter, not a sanitizer for compressed or encrypted content.
    Other bytes are read as UTF-8 and as latin-1 (_redact_utf8()), and no
    character of UTF-8 is cut in two.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError(f"redact_bytes expects bytes, got {type(data).__name__}")
    data = bytes(data)
    prefix, body, encoding, errors = b"", data, "utf-8", "surrogateescape"
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        raise ValueError("UTF-32 text is unsupported")
    if data.startswith(b"\xff\xfe"):
        prefix, body, encoding, errors = data[:2], data[2:], "utf-16-le", "strict"
    elif data.startswith(b"\xfe\xff"):
        prefix, body, encoding, errors = data[:2], data[2:], "utf-16-be", "strict"
    elif b"\x00" in data:
        even, odd = data[::2].count(0), data[1::2].count(0)
        if len(data) % 2 or even == odd:
            raise ValueError("ambiguous NUL-containing text is unsupported")
        encoding, errors = "utf-16-le" if odd > even else "utf-16-be", "strict"
    if encoding == "utf-8":
        return _redact_utf8(data)
    redacted, findings = redact_text(body.decode(encoding, errors), errors)
    return prefix + redacted.encode(encoding, errors), findings


def _whole_characters(data: bytes, start: int, end: int) -> Tuple[int, int]:
    """`start` and `end` moved apart to where no UTF-8 character of `data` is cut."""
    def around(at: int) -> Tuple[int, int]:
        for lead in range(at - 1, max(at - 4, -1), -1):
            if data[lead] >= 0xC0:
                size = 2 + (data[lead] >= 0xE0) + (data[lead] >= 0xF0)
                try:
                    data[lead:lead + size].decode("utf-8")
                except UnicodeDecodeError:
                    break
                return (lead, lead + size) if lead + size > at else (at, at)
        return at, at
    return around(start)[0], around(end)[1]


def _redact_utf8(data: bytes) -> Tuple[bytes, List[dict]]:
    """redact_bytes() for text that is UTF-8, latin-1 or both: what either reading takes for a credential goes. The two
    bytes that are white space in latin-1 alone (0x85, 0xA0) end a value in both, where they are no part of a character."""
    errors = "surrogateescape"
    text, spans, at, pos = data.decode("utf-8", errors), [], 0, 0
    read = text.replace("\udc85", "\x85").replace("\udca0", "\xa0")
    for start, end, name, what in cs.credential_spans(read):
        if read.startswith(what, start):        # a digest is taken of the bytes there were
            what = text[start:start + len(what)]
        begin = at + len(text[pos:start].encode("utf-8", errors))
        at, pos = begin + len(text[start:end].encode("utf-8", errors)), end
        spans.append((begin, at, name, what.encode("utf-8", errors)))
    if not data.isascii():
        latin = data.decode("latin-1")      # the characters of UTF-8 that end a line do so here too
        read = re.sub("\xe2\x80[\xa8\xa9]", "\r\r\n", latin.replace("\xc2\x85", "\r\n"))
        for start, end, name, what in cs.credential_spans(read):
            what = latin[start:start + len(what)] if read.startswith(what, start) else what
            spans.append((*_whole_characters(data, start, end), name, what.encode("latin-1")))
    if not spans:
        return data, []
    stored = {} if data.isascii() else _stored_digests(text, {name for _, _, name, _ in spans}, errors)
    out: List[bytes] = []
    findings: List[dict] = []
    pos = 0
    for start, end, name, what in sorted(spans, key=lambda s: s[0]):    # stable: of two that begin together, the text's
        if start < pos:
            pos = max(pos, end)
            continue
        digest = stored.get((name, start)) or hashlib.sha256(what).hexdigest()
        out += [data[pos:start], MARKER.format(cls=name, digest=digest[:16]).encode()]
        findings.append({"class": name, "digest": digest})
        pos = end
    return b"".join(out) + data[pos:], findings


_PROBE = "A1b2C3d4E5F6g7H8i9J0"      # a value that every name of a credential makes one


def _redact_named(key: str, value: str, held: bool) -> Tuple[str, List[dict]]:
    """A value that is no credential by itself, but is one beside its key, as the scanner reads the two on one line of
    JSON (`"password": "..."`). Where the value `held` a credential already, the name alone decides: what stands around
    that one is the named value's too."""
    for judged in (value, _PROBE) if held else (value,):
        for start, end, name, matched in cs.credential_spans(f'"{key}": {json.dumps(judged)}'):
            if start <= len(key) + 1 and end > len(key) + 4:
                digest = _digest(matched if judged is value else value)
                return MARKER.format(cls=name, digest=digest[:16]), [{"class": name, "digest": digest}]
    return value, []


def redact_obj(obj: Any) -> Tuple[Any, List[dict]]:
    """Recursively redact strings inside dict/list/tuple structures."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        out = {}
        findings: List[dict] = []
        for k, v in obj.items():
            rk, fk = redact_text(k) if isinstance(k, str) else (k, [])
            rv, fv = redact_obj(v)
            # judged as it was given: what was stripped from it may be the start of the value its key names. A value
            # that is one credential and nothing else keeps that one's class
            if isinstance(k, str) and isinstance(v, str) and not re.fullmatch(r"\[REDACTED:[^\]]*\]", rv):
                named, fn = _redact_named(k, v, bool(fv))
                if fn:
                    rv, fv = named, fn + fv
            out[rk] = rv
            findings.extend(fk)
            findings.extend(fv)
        return out, findings
    if isinstance(obj, list):
        out_l: List[Any] = []
        findings_l: List[dict] = []
        for item in obj:
            ri, fi = redact_obj(item)
            out_l.append(ri)
            findings_l.extend(fi)
        return out_l, findings_l
    if isinstance(obj, tuple):
        out_t = []
        findings_t: List[dict] = []
        for item in obj:
            ri, fi = redact_obj(item)
            out_t.append(ri)
            findings_t.extend(fi)
        return tuple(out_t), findings_t
    return obj, []  # numbers, bools, None: nothing to strip


def parse_args(argv: List[str] | None = None):
    ap = argparse.ArgumentParser(
        description="Pre-write redaction filter: strip credential-shaped "
                    "strings before content reaches a transcript-bound store.")
    ap.add_argument("--in", dest="in_path", type=Path, default=None,
                    help="input file (default: stdin)")
    ap.add_argument("--out", dest="out_path", type=Path, default=None,
                    help="output file (default: stdout)")
    ap.add_argument("--fail-on-hit", action="store_true",
                    help="exit 1 when anything was stripped (gating mode)")
    ap.add_argument("--quiet", action="store_true",
                    help="suppress the stderr findings summary")
    return ap.parse_args(argv)


def run(args) -> int:
    try:
        raw = args.in_path.read_bytes() if args.in_path else sys.stdin.buffer.read()
    except OSError as e:
        print(f"redaction: FAIL-CLOSED — cannot read input ({e})", file=sys.stderr)
        return 2
    try:
        redacted, findings = redact_bytes(raw)
    except (ValueError, UnicodeError):
        print("redaction: FAIL-CLOSED — unsupported text encoding", file=sys.stderr)
        return 2
    try:
        if args.out_path:
            args.out_path.write_bytes(redacted)
        else:
            sys.stdout.buffer.write(redacted)
            sys.stdout.buffer.flush()
    except OSError as e:
        print(f"redaction: FAIL-CLOSED — cannot write output ({e})", file=sys.stderr)
        return 2
    if findings and not args.quiet:
        print(f"redaction: stripped {len(findings)} credential-shaped string(s); "
              f"classes: {sorted({f['class'] for f in findings})}", file=sys.stderr)
        for f in findings:
            print(f"  {f['class']} sha256={f['digest'][:16]}...", file=sys.stderr)
    if findings and args.fail_on_hit:
        return 1
    return 0


def main(argv: List[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
