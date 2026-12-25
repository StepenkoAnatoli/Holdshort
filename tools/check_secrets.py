#!/usr/bin/env python3
"""Secrets scan — fail the build if a credential-like token is committed.

Row-4 key-placement decision: the Anthropic key lives in a local, gitignored
`.env`. This tool is the second guard: it scans tracked files for
credential-shaped strings and for references to `.env` values leaking into
tracked artifacts.

Checked patterns (conservative; a hit names file:line):
  * Anthropic keys:      sk-ant-... (>= 20 chars after prefix)
  * generic API keys:    sk-[A-Za-z0-9_-]{16,}
  * OpenAI-style keys:   sk-proj-...
  * key assignment:      (api_?key|secret|token|password)\\s*[=:]\\s*["']?[A-Za-z0-9_\\-]{12,}
  * raw authorization headers with bearer tokens
  * PROVIDER_PATTERNS: keys told by their own prefix (GitHub, xAI, AWS key ids, private-key blocks, Google, Slack,
    GitLab, npm, PyPI, Hugging Face, Groq, Stripe)
  * NAMED_PATTERNS: an AWS secret or another opaque value, told by the name it is assigned to
A hit names the class and shows its line with the credential replaced, never the credential.

Scope: all git-tracked files via `git ls-files -z` (untracked local files are
out of scope — .env is untracked by design). Known-binary extensions (.png,
.zip, ...) are skipped.

Decoding policy (hardened): a skipped unreadable or undecodable file is an
UNSCANNED hole, not a pass. Decode chain attempts utf-8-sig, strict utf-8,
utf-16 (BOM-sniffing), utf-16-le and utf-16-be before giving up. Exit codes:
  0  clean
  1  credential-shaped hit (refuse commit)
  2  fail-closed: tracked-file listing failed, a text-class file was
     unreadable (permissions) or undecodable (NOT any known-binary ext) —
     the scan corpus is incomplete and a leak could be hiding in it.
Designed as a stop-the-line check, not advisory output.
"""
from __future__ import annotations

import bisect
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BASE_PATTERNS = [
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-style-key", re.compile(r"sk-proj-[A-Za-z0-9_\-]{16,}")),
    # Bounded by \b or a non-ASCII neighbour. Unicode \b counts a letter such as an e-acute as part of the word, so a
    # key written right after or before one was neither detected nor redacted (under the C locale host_execution
    # kept that letter as U+FFFD, a non-word character, until it kept the text). The lookbehind is that start in
    # one assertion (no ASCII word character before), so the literal "sk-" stays the prefix the watcher's
    # prefilter derives. re.ASCII would lose a boundary main has (after a final "-", before a non-ASCII letter).
    # ASCII-only text matches exactly as before.
    ("generic-sk-key", re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{24,}(?:\b|(?=[^\x00-\x7f]))")),
    ("key-assignment", re.compile(
        r"""(?i)\b(api_?key|secret|token|password)\b['"\s]*[=:]\s*["']?[A-Za-z0-9_\-]{12,}""")),
    ("bearer-token", re.compile(r"(?i)authorization['\"]?\s*[:=]\s*['\"]?bearer\s+[A-Za-z0-9_\-\.]{16,}")),
]
# Keys told by their own prefix. Each pattern begins with it, in one case: the watcher's prefilter is derived from it. None asks for a
# boundary before a prefix that is distinctive by itself: in JSON-escaped text a key after a line break follows the
# "n" of its "\n", a word character.
GITHUB_PATTERNS = [
    ("github-pat-fine-grained", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("github-pat-classic", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("github-oauth", re.compile(r"gho_[A-Za-z0-9]{36}")),
    ("github-user-to-server", re.compile(r"ghu_[A-Za-z0-9]{36}")),
    ("github-server-to-server", re.compile(r"ghs_[A-Za-z0-9]{36}")),
    ("github-refresh", re.compile(r"ghr_[A-Za-z0-9]{36}")),
]
PROVIDER_PATTERNS = GITHUB_PATTERNS + [
    # an installation token that is a JWT behind the app's id: its "_" ends the run of 36 above
    ("github-app-jwt", re.compile(r"ghs_[0-9]+_eyJ[A-Za-z0-9_\-]{20,}")),
    ("xai-key", re.compile(r"xai-[A-Za-z0-9]{40,}")),
    ("aws-access-key-id", re.compile(r"(?<![A-Z0-9])AKIA[A-Z2-7]{16}(?![A-Za-z0-9])")),
    ("aws-session-key-id", re.compile(r"(?<![A-Z0-9])ASIA[A-Z2-7]{16}(?![A-Za-z0-9])")),
    # the header line alone: scan() reads line by line, and the body is on the lines after it
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("google-api-key", re.compile(r"AIza[A-Za-z0-9_\-]{35}")),
    ("google-auth-key", re.compile(r"AQ\.Ab[A-Za-z0-9_\-]{40,}")),
    ("google-client-key", re.compile(r"GOCSPX-[A-Za-z0-9_\-]{28}")),
    ("google-oauth-access", re.compile(r"ya29\.[A-Za-z0-9_\-]{20,}")),
    ("slack-key", re.compile(r"xox[a-z]-[A-Za-z0-9\-]{10,}")),
    ("slack-app-key", re.compile(r"xapp-[0-9]-[A-Za-z0-9\-]{20,}")),
    ("slack-webhook", re.compile(r"hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/]{20,}")),
    ("gitlab-pat", re.compile(r"glpat-[A-Za-z0-9_\-]{20,}")),
    # a capital is asked for, as check_credential_hygiene.py does: a name such as hf_internationalbusinessmachines
    # has none
    ("npm-key", re.compile(r"npm_(?=[a-z0-9]*[A-Z])[A-Za-z0-9]{36}")),
    ("huggingface-key", re.compile(r"hf_(?=[a-z0-9]*[A-Z])[A-Za-z0-9]{30,}")),
    ("pypi-key", re.compile(r"pypi-[A-Za-z0-9_\-]{50,}")),
    ("groq-key", re.compile(r"gsk_[A-Za-z0-9]{40,}")),
    ("stripe-key", re.compile(r"sk_live_[A-Za-z0-9]{20,}")),
    ("stripe-restricted-key", re.compile(r"rk_live_[A-Za-z0-9]{20,}")),
]
# A value told by the name it is assigned to. The older key-assignment asks for a \b before the word, so OPENAI_API_KEY=
# and clientSecret: are not its. Not found: a name and a value on two lines or in two fields (`name:`, `value:`).
NAMED_PATTERNS = [
    # 40 characters of base64 are no shape by themselves: a git commit id has it. What separates the two is any run of
    # signs or white space (`["..."] =`, `=>`, `--secret-access-key ...`, `<SecretAccessKey>`)
    ("aws-secret-key", re.compile(
        r"""(?i)secret[_\-. ]?(?:access[_\-. ]?)?key[\\'"\]\s=:,>|\-]+[A-Za-z0-9/+]{40,}""")),
    # a digit is asked for: access_token=get_installation_token(...) is code
    ("named-secret", re.compile(
        r"""(?i)(?:[a-z0-9_\-](?:secret|token|password)|api[_\-]?keys?|secret[_\-]?key)[\\'"\]\s]*(?:=>|:=|[=:>]|['"],)"""
        r"""\s*[\\'"]*(?=[a-z_\-+]*[0-9])[a-z0-9_\-+]{20,}""")),
]
# hosts/claude-code/route.mjs holds a copy of this list, names, sources and order; its suite compares the two
PATTERNS = BASE_PATTERNS + PROVIDER_PATTERNS + NAMED_PATTERNS

# What a match may leave of its credential. A pattern says that a credential is there, not where it ends: its class or
# its count stops short of the end (`ghp_` and 36, a base64 value at its first "/", a password at its first "!"), and a
# private key's header stands before all of the key. credential_spans() reads on to the end.
_ASSIGNED = {"key-assignment", "bearer-token"} | {name for name, _ in NAMED_PATTERNS}
_TOKEN_REST = re.compile(r"[A-Za-z0-9_\-]*(?:[.+/~%][A-Za-z0-9_\-]+)*=*")
_ASSIGNED_VALUE = re.compile(r"[A-Za-z0-9_\-./+]+\Z")
_QUOTED_REST = {
    '"': re.compile(r"""(?:\\.|[^\\\n"])*(?=")"""),
    # YAML's and the shell's quote inside single quotes: '' and '\''
    "'": re.compile(r"""(?:\\.|[^\\\n']|'\\''|'')*(?=')"""),
}
_ESCAPED_QUOTED_REST = re.compile(r"""[^\\\n]*(?=\\+["'])""")      # \"...\" inside a string of JSON
# to white space or a quote; a backslash ends it only as the escape of one of these
_BARE_REST = re.compile(r"""(?:[^\s"'`\\]|\\[^\snrt"'`])*""")
_KEY_END = re.compile(r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_KEY_MAX = 1 << 16
_KEY_GAP = r"""(?:\s|\\[nrt]|["'`,+>|#*])*"""
_KEY_LINE = r"[A-Za-z0-9+/]{16,}=*(?![A-Za-z0-9_.\-])"
# a line may stand behind a number or a log's prefix (`cat -n`, `INFO `)
_KEY_LINES = re.compile(rf"(?:{_KEY_GAP}(?:{_KEY_LINE}|(?:Proc-Type|DEK-Info|Version|Comment|Hash): [^\n\\]*)"
                        rf"|(?:\n|\\n)[^\n\\]{{0,80}}[^A-Za-z0-9+/=\n\\][A-Za-z0-9+/]{{40,}}=*)+")
_KEY_LAST_LINE = re.compile(rf"{_KEY_GAP}[A-Za-z0-9+/]+=*")
_KEY_LAST_PREFIXED = re.compile(r"(?:\n|\\n)[^\n\\]{0,80}[^A-Za-z0-9+/=\n\\][A-Za-z0-9+/]+=*(?=\s|\\|\Z)")
_KEY_ONLY_LINE = re.compile(rf"{_KEY_GAP}[A-Za-z0-9+/]{{8,}}=*")


def _credential_end(name: str, m: re.Match[str], key_ends: list[tuple[int, int]]) -> int:
    """Where the credential that `m`, a match of the pattern `name`, begins ends in its text. Where that cannot be told
    more is taken rather than less."""
    text, end = m.string, m.end()
    if name == "private-key":
        at = bisect.bisect_left(key_ends, (end, 0))
        if at < len(key_ends) and key_ends[at][0] - end <= _KEY_MAX:
            return key_ends[at][1]
        lines = _KEY_LINES.match(text, end)     # cut off before its END line
        if lines and lines[0].endswith("="):    # the padding ends the body
            last = None
        elif lines:
            prefixed = re.search(r"[^\sA-Za-z0-9+/=\\\"'`,>|#*][^\n]*\Z|\d+[ \t:|]+[^\n]*\Z", lines[0])
            last = (_KEY_LAST_PREFIXED if prefixed else _KEY_LAST_LINE).match(text, lines.end())
        else:
            last = _KEY_ONLY_LINE.match(text, end)
        return last.end() if last else lines.end() if lines else end
    if name not in _ASSIGNED:
        return _TOKEN_REST.match(text, end).end()
    value = _ASSIGNED_VALUE.search(m[0])
    quote = m[0][value.start() - 1] if value and value.start() else ""
    rest = _QUOTED_REST.get(quote)
    if rest and m[0][:value.start() - 1].endswith("\\"):
        rest = _ESCAPED_QUOTED_REST
    closed = rest.match(text, end) if rest else None
    return (closed or _BARE_REST.match(text, end)).end()


def credential_spans(text: str, patterns=None) -> list[tuple[int, int, str, str]]:
    """(start, end, class, what the pattern matched) for each credential in `text`, in order and apart from each other,
    whole to its end. Of the matches that overlap, the first, longest and most specific gives the class, and the span
    covers them all."""
    found = []
    key_ends: list[tuple[int, int]] | None = None
    for rank, (name, pat) in enumerate(PATTERNS if patterns is None else patterns):
        end = -1
        for m in pat.finditer(text):
            if key_ends is None:
                key_ends = [e.span() for e in _KEY_END.finditer(text)]
            if m.end() > end:   # else inside the credential before it, which is read to its end once
                end = _credential_end(name, m, key_ends)
            found.append((m.start(), -m.end(), rank, end, name, m[0]))
    spans: list[tuple[int, int, str, str]] = []
    for start, _, _, end, name, matched in sorted(found):
        if spans and start < spans[-1][1]:
            first = spans[-1]
            spans[-1] = (first[0], max(first[1], end), *first[2:])
        else:
            spans.append((start, end, name, matched))
    return spans


def without_credentials(text: str) -> str:
    """`text` with each credential replaced by its class."""
    out, pos = [], 0
    for start, end, name, _ in credential_spans(text):
        out += [text[pos:start], f"[{name}]"]
        pos = end
    return "".join(out) + text[pos:]

_SKIP_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".zip", ".pdf", ".woff", ".woff2", ".ico"}
_SKIP_DIRS = (".git/", "__pycache__/")
# self-exclusions: this file's own pattern definitions must not self-trip
SELF_PATH = "tools/check_secrets.py".replace("\\", "/")

UTF8_FAMILY: tuple[str, ...] = ("utf-8-sig", "utf-8")
UTF16_FAMILY: tuple[str, ...] = ("utf-16", "utf-16-le", "utf-16-be")


class UnscannableError(Exception):
    """A tracked file that should be text could not be decoded or read."""


def is_mp4_container(path: Path) -> bool:
    """Recognize an ISO base-media ftyp header, not just a .mp4 filename."""
    try:
        with path.open('rb') as fh:
            header = fh.read(16)
    except OSError as exc:
        raise UnscannableError('MP4 header unreadable') from exc
    return (len(header) == 16 and header[4:8] == b'ftyp'
            and int.from_bytes(header[:4], 'big') >= 16
            and header[8:12] in (b'isom', b'iso2', b'avc1', b'mp41', b'mp42'))


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT,
                         capture_output=True, timeout=60)
    if out.returncode != 0:
        print(f"check_secrets: git ls-files failed: {out.stderr.decode(errors='replace')}",
              file=sys.stderr)
        raise SystemExit(2)
    # `ls-files -z` writes each name as the raw bytes the filesystem holds. os.fsdecode is how Python itself names
    # that file. Decoding as UTF-8 with "replace" named a file that does not exist whenever the bytes were not UTF-8,
    # and under an ASCII locale (LC_ALL=C with PYTHONUTF8=0) gave a non-ASCII name the filesystem encoding cannot
    # encode; is_file() then answered False and scan() skipped the file unscanned (fail-open). Only the empty record
    # after the last NUL is dropped: `if f.strip()` also dropped a tracked file whose whole name is whitespace (" "),
    # which was never scanned.
    return [os.fsdecode(f) for f in out.stdout.split(b"\x00") if f]


def _utf16_order_by_nul_parity(raw: bytes) -> str:
    """Little-endian utf-16 puts ASCII NULs at ODD byte offsets, big-endian
    at EVEN offsets; pick the dominant parity (ties → LE, the common case)."""
    even = sum(1 for i in range(0, len(raw) - 1, 2) if raw[i] == 0)
    odd = sum(1 for i in range(1, len(raw), 2) if raw[i] == 0)
    return "utf-16-be" if even > odd else "utf-16-le"


def decode_text(p: Path) -> str:
    """Decode a text-class tracked file via the BOM/utf-8/utf-16 chain.

    Acceptance rule: a decode is only ACCEPTED when it yields NUL-free
    text. utf-16-le/be bytes without a BOM are "valid" utf-8 with
    interleaved NULs, and searching that mangled string would silently
    miss real keys — so NUL-mixed utf-8 dispatches to utf-16 with the
    endianness chosen by NUL-byte parity (Python's BOM-less 'utf-16'
    defaults to LE and would mangle BE text into NUL-free garbage, which
    is exactly the false-clean trap). utf-8-garbled bytes without a BOM
    are unrecoverably ambiguous → UnscannableError (fail closed).
    """
    try:
        raw = p.read_bytes()
    except OSError as e:  # PermissionError and friends
        raise UnscannableError(f"unreadable ({e})") from e
    fallback: str | None = None
    for enc in UTF8_FAMILY:  # utf-8-sig then strict utf-8
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        except UnicodeError:
            continue
        if "\x00" not in text:
            return text
        if fallback is None:
            fallback = text  # NUL-mixed utf-8: real utf-16 without BOM
        break
    if fallback is not None:
        # BOM-less utf-16: decode with parity-chosen endianness; everything
        # else in that shape is mangled utf-8 text, still searchable
        try:
            ordered = raw.decode(_utf16_order_by_nul_parity(raw))
        except UnicodeDecodeError:
            ordered = None
        if ordered is not None and "\x00" not in ordered:
            return ordered
        return fallback  # mangled text beats skipping: a hit is still a hit
    # utf-8 family failed outright: only a BOM'd utf-16 file is trustworthy
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    raise UnscannableError(
        f"undecodable in any of {', '.join(UTF8_FAMILY + UTF16_FAMILY)}")


def scan() -> list[str]:
    hits: list[str] = []
    for rel in tracked_files():
        win_rel = rel.replace("/", "\\")
        if win_rel.startswith(_SKIP_DIRS) or rel.startswith(_SKIP_DIRS):
            continue
        p = ROOT / rel
        suffix = p.suffix.lower()
        if suffix in _SKIP_EXTENSIONS:
            continue
        if not p.is_file():
            continue
        # Genuine media cannot be decoded as text. Keep text disguised with
        # a .mp4 suffix in the scan corpus rather than adding a blanket skip.
        if suffix == '.mp4' and is_mp4_container(p):
            continue
        try:
            text = decode_text(p)
        except UnscannableError as e:
            raise UnscannableError(
                f"{rel} could not be scanned ({e}); fix or remove the file, "
                "or add its extension to _SKIP_EXTENSIONS if it is genuinely binary"
            ) from e
        for name, pat in PATTERNS:
            if not pat.search(text):    # what matches in a line matches in the text
                continue
            for i, line in enumerate(text.splitlines(), 1):
                # skip the scanner's own literal pattern definitions
                if SELF_PATH in rel and ("re.compile(r" in line or "re.compile(" in line):
                    continue
                if pat.search(line):
                    snippet = without_credentials(line).strip()
                    if len(snippet) > 120:
                        snippet = snippet[:117] + "..."
                    hits.append(f"{rel}:{i}: {name}: {snippet}")
    return hits


def _say(text: str = "", **kw) -> None:
    """print() that cannot crash on the console's encoding. Under an ASCII locale with Python's UTF-8 mode off
    (LC_ALL=C, PYTHONUTF8=0) stdout is ASCII, and a non-ASCII character raised UnicodeEncodeError out of print(),
    so the tool died with a traceback instead of returning its exit code. A line the stream can hold prints
    unchanged; one it cannot is written with backslash escapes for what it cannot hold."""
    stream = kw.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, getattr(stream, "errors", None) or "strict")
        except UnicodeEncodeError:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text, **kw)


def main() -> int:
    try:
        hits = scan()
    except UnscannableError as e:
        print(f"check_secrets: FAIL-CLOSED — {e}", file=sys.stderr)
        return 2
    if hits:
        _say(f"check_secrets: {len(hits)} hit(s) — DO NOT COMMIT; remove the credential:")
        for h in hits:
            _say("  " + h)
        return 1
    _say("check_secrets: clean (0 hits)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
