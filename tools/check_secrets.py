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
    GitLab, npm, PyPI, Hugging Face, Groq, Stripe, SendGrid, Azure, Telegram)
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
import stat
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
# Keys told by their own prefix. Each pattern begins with it, in one case, or with classes of characters and then
# a literal: the watcher's prefilter is derived from it. None asks for a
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
    # the header line alone: scan() reads line by line, and the body is on the lines after it. A URL writes its spaces
    # as "+" or %20, and one inside another URL as %2520
    ("private-key", re.compile(r"-----BEGIN(?: |\+|%(?:25)*20)(?:[A-Z0-9]+(?: |\+|%(?:25)*20))*"
                               r"PRIVATE(?: |\+|%(?:25)*20)KEY(?:(?: |\+|%(?:25)*20)BLOCK)?-----")),
    ("google-api-key", re.compile(r"AIza[A-Za-z0-9_\-]{35}")),
    ("google-auth-key", re.compile(r"AQ\.Ab[A-Za-z0-9_\-]{40,}")),
    ("google-client-key", re.compile(r"GOCSPX-[A-Za-z0-9_\-]{28}")),
    ("google-oauth-access", re.compile(r"ya29\.(?:[a-z]\.)?[A-Za-z0-9_\-]{20,}")),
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
    ("sendgrid-key", re.compile(r"SG\.[A-Za-z0-9_\-]{22}\.[A-Za-z0-9_\-]{43}")),
    # these two are told by what stands inside them; literal_prefix() steps over the characters before it
    ("azure-client-secret", re.compile(r"[A-Za-z0-9_~.\-]{3}[0-9]Q~[A-Za-z0-9_~.\-]{31,}")),
    ("telegram-bot-key", re.compile(r"(?<![0-9])[0-9]{8,12}:AA[A-Za-z0-9_\-]{33}")),
]
# A value told by the name it is assigned to. The older key-assignment asks for a \b before the word, so OPENAI_API_KEY=
# and clientSecret: are not its. The name can end in a number (API_KEY_1), and between the two can stand a type
# (`api_key: str = "..."`), the prefix of a literal (b"...") or, behind an option (`--api-key ...`), white space alone.
# Not found: a name and a value on two lines or in two fields (`name:`, `value:`).
NAMED_PATTERNS = [
    # 40 characters of base64 are no shape by themselves: a git commit id has it. What separates the two is any run of
    # signs or white space (`["..."] =`, `=>`, `--secret-access-key ...`, `<SecretAccessKey>`)
    ("aws-secret-key", re.compile(
        r"""(?i)secret[_\-. ]?(?:access[_\-. ]?)?key(?:[_\-]?[0-9]{1,3})?(?:['"\s]*:\s*[a-z][a-z0-9_.\[\]| ]{0,40}=)?"""
        r"""[\\'"\]\s=:,>|\-]+(?:[bru]{1,2}\\*['"]+)?[A-Za-z0-9/+]{40,}""")),
    # a digit is asked for, and a run of 16 letters and digits: get_installation_token(...), make_csrf_token_v2_for(...),
    # my-app-2024-prod-cert and a UUID are names
    ("named-secret", re.compile(
        r"""(?i)(?:(?:[a-z0-9_\-]?(?:secret|token|password)|api[_\-]?keys?|secret[_\-]?key)(?:[_\-]?[0-9]{1,3})?[\\'"\]\s]*"""
        r"""(?:=>|:=|:\s*[a-z][a-z0-9_.\[\]| ]{0,40}=|[=:>]|['"],)|--(?:[a-z0-9]{1,20}-){0,4}(?:secret|token|password|api-?key)\s)"""
        r"""\s*(?:[bru]{1,2}(?=\\*['"]))?[\\'"]*(?=[a-z_\-+]*[0-9])(?=[a-z0-9_\-+]*[a-z0-9]{16})[a-z0-9_\-+]{20,}""")),
    # random base64url with a "_" or "-" in every run of 16: small and capital letters and two digits
    ("named-secret-mixed", re.compile(
        r"""(?:(?:[A-Za-z0-9_\-]?(?:[Ss]ecret|SECRET|[Tt]oken|TOKEN|[Pp]assword|PASSWORD)|(?:[Aa]pi|API)[_\-]?(?:[Kk]eys?|KEYS?)"""
        r"""|(?:[Ss]ecret|SECRET)[_\-]?(?:[Kk]ey|KEY))(?:[_\-]?[0-9]{1,3})?[\\'"\]\s]*"""
        r"""(?:=>|:=|:\s*[A-Za-z][A-Za-z0-9_.\[\]| ]{0,40}=|[=:>]|['"],)|--(?:[a-z0-9]{1,20}-){0,4}(?:secret|token|password|api-?key)\s)"""
        r"""\s*(?:[BbRrUu]{1,2}(?=\\*['"]))?[\\'"]*(?=[A-Z0-9_\-+]*[a-z])"""
        r"""(?=[a-z0-9_\-+]*[A-Z])(?=(?:[A-Za-z_\-+]*[0-9]){2})[A-Za-z0-9_\-+]{20,}""")),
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
_KEY_BEGIN = dict(PROVIDER_PATTERNS)["private-key"]
_KEY_END = re.compile(_KEY_BEGIN.pattern.replace("BEGIN", "END"))
_KEY_MAX = 1 << 16
# no "+" here or in _KEY_BARE: it is a character of base64, and a run of it would be read in every way there is
_KEY_GAP = r"""(?:\s|\\[nrt]|["'`,>|#*])*"""
_KEY_LINE = r"[A-Za-z0-9+/]{16,}=*(?![A-Za-z0-9_.\-])"
_KEY_LINES = re.compile(rf"(?:{_KEY_GAP}(?:{_KEY_LINE}|(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset|MessageID): [^\n\\]*))+")
_KEY_LAST_LINE = re.compile(r"""(?:\s|\\[nrt]|["'`,>|#*\\])*[A-Za-z0-9+/]+=*""")
_KEY_LAST_PREFIXED = re.compile(r"(?:\n|\\n)+(?:\\+\")?[^\n\\]{0,80}[^A-Za-z0-9+/\n\\][A-Za-z0-9+/]+=*(?=\s|\\|\Z)")
# the same at the end of a string
_KEY_LAST_QUOTED = re.compile(r"""(?:\n|\\n)+\\*["']?[^\n\\"']{0,80}[^A-Za-z0-9+/\n\\"'][A-Za-z0-9+/]+=*(?=\\*["'])""")
_KEY_LAST_WORD = re.compile(r"[A-Za-z0-9+/]+=*(?![\w+/=.:(\-])")
_KEY_NAMED = re.compile(r"(?:=|(?<!\w)[A-Za-z_]\w*:)\Z")        # not a line's number, as grep writes it
_NAME = re.compile(r"[a-z]*(?:[A-Z][a-z]+)*[0-9]*")
_SHORT_KEY_MAX = 1 << 14        # characters of base64 in the largest key in use (RSA of 16,384 bits) and some more
_KEY_ONLY_LINE = re.compile(rf"{_KEY_GAP}[A-Za-z0-9+/]{{8,}}=*")
_KEY_BREAK = re.compile(r"\n|\\n")      # the two that _unescaped() leaves
_KEY_RUN = re.compile(r"[A-Za-z0-9+/]{40,}")
_HEX = re.compile(r"[0-9a-fA-F]+")
# a commit id or a digest, and a letter on either side of it: an SQLite record writes the length of a column right before it
_HEX_ID = re.compile(r"[A-Za-z0-9+/]{0,2}(?:[0-9a-f]{40,}|[0-9A-F]{40,})[A-Za-z0-9+/]{0,2}")
_KEY_BARE = re.compile(r"""[\s"'`,>|#*\\]*(?:[A-Za-z0-9+/]+=*[\s"'`,\\]*)?""")
_KEY_FIELD = r"(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset|MessageID): "


def _holds_key_text(line: str) -> bool:
    """A line of a key's body, whatever stands before or after it: 40 characters of base64 that are no hex digest."""
    return any(not _HEX.fullmatch(run[0]) for run in _KEY_RUN.finditer(line))


def _last_key_run(line: str) -> int:
    return max(run.end() for run in _KEY_RUN.finditer(line) if not _HEX.fullmatch(run[0]))


def _short_key_runs(line: str) -> list[str]:
    """The same where a key is wrapped short: 16 characters, with a small letter, a capital and a digit."""
    return [run[0] for run in re.finditer(r"[A-Za-z0-9+/]{16,}", line)
            if all(re.search(kind, run[0]) for kind in ("[a-z]", "[A-Z]", "[0-9]"))]


class _KeyMarks:
    """Where private keys begin and end in a text."""

    def __init__(self, text: str) -> None:
        self.begins = [m.start() for m in _KEY_BEGIN.finditer(text)]
        self.ends = [m.span() for m in _KEY_END.finditer(text)]


def _line_begin(text: str, begin: int, end: int, breaks=("\n", "\\n")) -> int:
    """Where the line of `text` that holds `end` begins, not before `begin`."""
    found = [(text.rfind(brk, begin, end), len(brk)) for brk in breaks]
    return max([begin, *(at + size for at, size in found if at >= 0)])


# lines behind the key text that hold a field, and no run of base64 alone as its value
_KEY_FIELD_LINES = re.compile(rf"""(?:(?:\n|\\n)+(?:\\+")?[^\n\\]{{0,80}}{_KEY_FIELD}(?![A-Za-z0-9+/]{{4,}}=*(?! \w|[\w.]))(?:[^\n\\]|\\(?!n))*(?=\n|\\n))+""")


def _key_last_line(text: str, begin: int, cut: int, stop: int) -> int:
    """Where the short last line ends that stands behind the lines of key text from `begin` to `cut`, or `cut`."""
    if text[cut - 1] == "=":        # the padding ends the body
        return cut
    fields = _KEY_FIELD_LINES.match(text, cut, stop)
    return max(_last_line_behind(text, begin, cut, at, stop) for at in {cut, fields.end() if fields else cut})


def _last_line_behind(text: str, begin: int, cut: int, at: int, stop: int) -> int:
    """_key_last_line() where the last line begins behind the line break at `at`."""
    brk = re.compile(r"(?:\n|\\n)+").match(text, at, stop)
    ends = [cut]
    # an escaped break inside a line that a real one ends is a part of it (a record of a log), or ends the line before it
    for begun in {_line_begin(text, begin, cut), _line_begin(text, begin, cut, ("\n",) if brk and brk[0][0] == "\n" else ("\n", "\\n"))}:
        plain = _KEY_BARE.fullmatch(text, begun, cut) or re.compile(_KEY_FIELD).match(text, begun, cut)
        # the furthest of what can be it: where the line before it is bare, what stands behind its end; the last word of the
        # next line; the word that stands under the run of the line before it; the one with the same behind it as that run
        ends += [m.end() for m in (plain and _KEY_LAST_LINE.match(text, at, stop), _KEY_LAST_PREFIXED.match(text, at, stop),
                                   _KEY_LAST_QUOTED.match(text, at, stop)) if m]
        under = max(re.finditer(r"[A-Za-z0-9+/]+=*", text[begun:cut]), key=lambda m: len(m[0]), default=None)
        if under and brk:
            field = re.search(_KEY_FIELD, text[begun:cut])      # the last line does not hold it
            words = [_KEY_LAST_WORD.match(text, near, stop) for place in {under.start(), under.start() - len(field[0] if field else "")}
                     for near in range(brk.end() + max(0, place - 2), min(brk.end() + place + 3, stop))
                     if near == brk.end() or not (re.match(r"[A-Za-z0-9+/]", text[near - 1]) or _KEY_BREAK.search(text, brk.end(), near + 1))]
            ends += [m.end() for m in words if m]
            tail, line_end = text[begun + under.end():cut].strip(), _KEY_BREAK.search(text, brk.end(), stop)
            word = tail and re.compile(rf"""(?<=[A-Za-z0-9+/=])\s?{re.escape(tail)}(?=\\*["']|\s*\Z)""").search(
                text, brk.end(), line_end.start() if line_end else stop)
            ends += [word.start()] if word else []
    return max(ends)


# A line break is any number of CR with at most one LF (or another character that ends a line) before, among or behind them,
# as they are or as JSON and URLs write them, escaped once or more often. An escape begins at the first of its backslashes, so a long run of them is read once
_CR = r"(?:(?<!\\)\\+(?:r|u000[dD])|%(?:25)*0[dD])"
_LF = r"(?:(?<!\\)\\+(?:[nvf]|u000[a-cA-C]|u0085|u202[89])|%(?:25)*0[a-cA-C])"
_LF_PLAIN = "[\n\v\f\x85\u2028\u2029]"
_BREAK = rf"{_CR}+(?:\r+(?:{_LF_PLAIN}\r*)?|{_LF_PLAIN}\r*|{_LF}{_CR}*)?|\r+(?:{_LF_PLAIN}\r*)?|{_LF_PLAIN}\r+|[\v\f\x85\u2028\u2029]|{_LF}{_CR}*"
# that, or a tab or a character of base64 that is escaped
_ESCAPED = re.compile(rf"(?P<brk>{_BREAK})|(?<!\\)\\(?:\\+t|\\*/|\\*u00(?:2[bfBF]|3[dD]))|%(?:25)*(?:2[0bfBF]|3[dD])")


def _unescaped(text: str) -> tuple[str, list[int], list[int]]:
    """`text` with each _ESCAPED as the character it stands for, a line break as "\\n" or, where a part of it is not
    escaped, as an LF; and where each of them ends in the result and in `text`."""
    out, ends, raw_ends, pos, size = [], [], [], 0, 0
    for m in _ESCAPED.finditer(text):
        if m["brk"]:
            char = "\\n" if m[0][-1].isalnum() else "\n"
        else:
            char = {"t": "\\t", "/": "/"}.get(m[0][-1]) or chr(int(m[0][-2:], 16))
        out += [text[pos:m.start()], char]
        size += m.start() - pos + len(char)
        pos = m.end()
        ends.append(size)
        raw_ends.append(pos)
    return "".join(out) + text[pos:], ends, raw_ends


def _without_break(line: str) -> str:
    """`line` without the white space and the backslashes it ends in, read from its end: in linear time."""
    return line[:len(line) - re.match(r"[\s\\]*", line[::-1]).end()]


def _short_lines_end(lines: list[tuple[int, str]], before: str) -> int | None:
    """Where the key text ends in `lines` (each with its place) when it is wrapped shorter than _KEY_RUN and stands behind
    a log's prefix. The lines follow a header that stands behind `before` in its own. One line of it is told by its place
    under the header or by a shorter one that ends the key under it, two by theirs under each other and their one length.
    What a log writes can look so too: values (`id=...`, `id:...`) are no key, unless the header stands behind that too,
    nor are paths that begin alike, nor names (`loadKeyFromFile2`) in each line. Other lines go, though no more than a key
    holds."""
    column = len(before)
    skip = 0
    for n, (_, line) in enumerate(lines):       # past the fields, and the two lines after one that may be empty but for a wrapper
        if re.search(_KEY_FIELD, line):
            skip = 2
        elif re.search(r"[A-Za-z0-9+/]{16}", line) or not skip and len(line.rstrip()) > min(column, 80):
            break
        else:
            skip = max(0, skip - 1)
    else:
        return None
    body = lines[n:]
    first = body[0][1]
    # the runs of each line by their place, read once: (size, what follows it, whether it looks random)
    runs = []
    for _, line in body:
        line = _without_break(line)     # the last line has no line break after it
        runs.append({m.start(): (len(m[0]), line[m.end():m.end() + 2], bool(_short_key_runs(m[0])))
                     for m in re.finditer(r"[A-Za-z0-9+/]+=*", line)})

    def under(n, start):        # those of a line that stand at `start`, or nearly
        return [(at, *runs[n][at]) for at in range(start - 2, start + 3) if at in runs[n]]

    def shorter(n, start, size, tail):      # the last one; it can stand at the end of a string of JSON
        return [r for r in under(n, start) if r[1] < size and (
                r[2] == tail or not tail and re.compile(r"[\s\\]{0,16}[\"']").match(body[n][1], r[0] + r[1]))]
    for start, (size, tail, mixed) in runs[0].items():
        named = _KEY_NAMED.search(first, max(0, start - 40), start)
        if size < 16 or named and not before.endswith(named[0]):
            continue
        # a line of 16 characters often lacks a digit: one of the first eight that looks random is enough
        same = [[r for r in under(n, start) if r[1] == size] for n in range(len(body[:8]))]
        ended = len(body) > 1 and any(8 <= r[1] < size and r[2] == tail and not _NAME.fullmatch(body[1][1], r[0], r[0] + r[1])
                                      for r in under(1, start))
        if not (mixed and (ended or abs(start - column) <= 2) or len(same) > 1 and same[1] and any(r[3] for x in same for r in x)):
            continue
        count = same.index([]) if [] in same else len(same)
        words = [body[n][1][same[n][0][0]:same[n][0][0] + size] for n in range(count)]
        if count < len(body):       # the last line can tell that the others are no names
            words += [body[count][1][at:at + length] for at, length, *_ in shorter(count, start, size, tail)]
        if len(words) > 1 and (re.match(r"(?=.{4})[^/]*/", os.path.commonprefix(words)) or all(map(_NAME.fullmatch, words))):
            continue
        left = _SHORT_KEY_MAX
        end = body[0][0] + start + size
        for n in range(1, len(body)):
            left -= size
            here = max([r for r in under(n, start) if r[1] == size] + shorter(n, start, size, tail), key=lambda r: r[1], default=None)
            if not here or left <= 0:
                break
            end = body[n][0] + here[0] + here[1]
            if here[1] < size:
                break
            start = here[0]
        return end
    return None


def _key_end(text: str, end: int, marks: _KeyMarks) -> int:
    """Where the private key whose header line ends at `end` ends. Its lines may stand behind a log's prefix, in quotes,
    in JSON or in markup, so what tells them is the base64 they hold. At its END line, where key text goes on from the
    header to it (up to 32 other lines before each line of it or its fields: a record of ten lines for each line of the key), or where
    nothing else stands between. Else after the last line of key text: the key is cut off, or a log quotes a header, and
    the lines after that are not the key's."""
    at = bisect.bisect_left(marks.begins, end)
    stop = marks.begins[at] if at < len(marks.begins) else len(text)
    at = bisect.bisect_left(marks.ends, (end, 0))
    closing = marks.ends[at] if at < len(marks.ends) and marks.ends[at][0] <= min(stop, end + _KEY_MAX) else None
    # what stands before it in its line, no further back than the header before it
    at = bisect.bisect_left(marks.begins, end) - 1
    before = _unescaped(text[marks.begins[at - 1] if at else 0:marks.begins[at]])[0]
    before = before[_line_begin(before, 0, len(before)):]
    plain, ends, raw_ends = _unescaped(text[end:stop])
    if not ends:
        return _plain_key_end(text, end, stop, closing, before)
    if closing:
        closing = tuple(len(_unescaped(text[end:at])[0]) for at in closing)
    cut = _plain_key_end(plain, 0, len(plain), closing, before)
    at = bisect.bisect_right(ends, cut)
    return end + (raw_ends[at - 1] + cut - ends[at - 1] if at else cut)


def _plain_key_end(text: str, end: int, stop: int, closing: tuple[int, int] | None, before: str) -> int:
    """_key_end() in a text whose escapes are read: the key's END line is at `closing`, and its header stands behind
    `before` in its line."""
    if closing:
        others, found, bare = 0, False, True
        for line in _KEY_BREAK.split(text[end:closing[0]]):
            bare = bare and bool(_KEY_BARE.fullmatch(line))
            if _holds_key_text(line) or _short_key_runs(line) or re.search(_KEY_FIELD, line):
                others, found = 0, True
            else:
                others += 1
                if others > 32 and not bare:
                    break
        else:
            if found or bare:
                return closing[1]
    lines = _KEY_LINES.match(text, end, stop)
    cut = lines.end() if lines else end
    # the same for lines that _KEY_LINES does not know: two others before each, five after a field. A key on one line
    # (JSON) is broken by "\\n"; elsewhere that belongs to the line it stands in
    line_end = text.find("\n", end, stop)
    breaks = _KEY_BREAK if line_end < 0 or _holds_key_text(text[end:line_end]) else re.compile(r"\n")
    pos, others, most = end, 0, 2
    while pos < stop and others <= most:
        brk = breaks.search(text, pos, stop)
        line = text[pos:brk.start() if brk else stop]
        if _holds_key_text(line):
            # what stands behind it in its line goes too: more of the key can be there. A record with more lines in it,
            # a string of JSON, goes only to the end of that one
            inner = [m.start() for m in _KEY_BREAK.finditer(line, _last_key_run(line))]
            cut, others, most = max(cut, pos + (inner[0] if len(inner) > 1 else len(line))), 0, 2
        else:
            others += pos > end
            if re.search(_KEY_FIELD, line):
                others, most = 0, 5
        pos = brk.end() if brk else stop
    fields = lines and re.compile(_KEY_FIELD).search(text, _line_begin(text, end, cut), cut)
    if cut == end or fields:
        rest = breaks.search(text, end, stop)       # what stands behind the header in its line is no line of the key
        near, at, most = [], rest.end() if rest else stop, min(stop, end + _KEY_MAX)
        while at < most:        # where a line begins; it is read to its own end
            brk = breaks.search(text, at, stop)
            if not brk or brk.start() > at:     # an empty line is none
                near.append((at, text[at:brk.start() if brk else stop]))
            at = brk.end() if brk else stop
        short = _short_lines_end(near, before)
        if not fields:
            last = None if short else _KEY_ONLY_LINE.match(text, end, stop)
            return short or (last.end() if last else end)
        cut = max(short or 0, cut)
    return max(_key_last_line(text, end, at, stop) for at in {cut, lines.end() if lines else cut})


def _credential_end(name: str, m: re.Match[str], marks: _KeyMarks) -> int:
    """Where the credential that `m`, a match of the pattern `name`, begins ends in its text. Where that cannot be told
    more is taken rather than less."""
    text, end = m.string, m.end()
    if name == "private-key":
        return _key_end(text, end, marks)
    if name not in _ASSIGNED:
        return _TOKEN_REST.match(text, end).end()
    value = _ASSIGNED_VALUE.search(m[0])
    quote = m[0][value.start() - 1] if value and value.start() else ""
    rest = _QUOTED_REST.get(quote)
    if rest and m[0][:value.start() - 1].endswith("\\"):
        rest = _ESCAPED_QUOTED_REST
    closed = rest.match(text, end) if rest else None
    return (closed or _BARE_REST.match(text, end)).end()


_JWT_REST = re.compile(r"[A-Za-z0-9_\-]*(?:\.[A-Za-z0-9_\-]+){0,2}")


def _cut_off_key_text(text: str, begin: int, stop: int) -> list[str]:
    """The runs of key text up to `stop` behind the header line, which ends at `begin`, of a key that is not told by all
    of its body (_is_body): of 16 characters in the lines of key text that follow the header directly, and of 40 that
    begin in the 1,024 behind it. Each holds a small letter, a capital, and a digit or a "+": a name, a path of words
    and a digest do not. In those lines a run of 40 counts without that too, but for a hex digest."""
    lines = _KEY_LINES.match(text, begin, stop)
    direct, window = lines.end() if lines else begin, min(begin + 1024, stop)
    # an escaped line break is read first, or its letter would begin the run
    runs = re.compile(r"\\[nrt]|[A-Za-z0-9+/]{16,}").finditer(text, begin, max(direct, min(window + 40, stop)))
    return [run[0] for run in runs if len(run[0]) >= 16
            and not _HEX_ID.fullmatch(run[0])
            and (len(run[0]) >= 40 and run.start() < direct and not _HEX.fullmatch(run[0])
                 or (run.start() < direct or len(run[0]) >= 40 and run.start() < window)
                 and all(re.search(kind, run[0]) for kind in ("[a-z]", "[A-Z]", "[0-9+]")))]


def _is_body(between: str) -> bool:
    """Is what stands between a header and an END line a key's body: a field, or one run of base64, in each line? Else
    a log or a store quotes the two apart from each other, or a wrapper stands around each line. The characters of
    base64 and the line breaks can be escaped, as JSON and URLs do it, and that more than once."""
    plain = re.sub(r"(?<!\\)\\+/|(?:(?<!\\)\\+u00|%(?:25)*)2[bfBF]", "/", between)
    plain = re.sub(r"(?:(?<!\\)\\+u00|%(?:25)*)3[dD]", "=", plain)
    lines = re.split(r"[\r\n]|(?<!\\)\\+(?:[rn]|u000[adAD])|%(?:25)*0[adAD]", plain)
    return all(not line or _KEY_BARE.fullmatch(line.lstrip(" >|=")) or re.match(_KEY_FIELD, line) for line in lines)


def _identity(name: str, m: re.Match[str], marks: _KeyMarks, end: int | None = None) -> str:
    """What tells the credential that `m`, a match of the pattern `name`, begins from every other: what a digest is taken
    of. That is the match, but where that can be the same for two credentials. A private key's is its header: the key is
    told by all up to its END line, where nothing but its body stands between. Else, as where it is cut off, by the
    header and _cut_off_key_text(), and a header with none of that stands for itself. An app token's goes no further
    than its JWT's header: it is told by all its parts. A value told by its name is told by the whole of it, to `end`."""
    text, begin = m.string, m.end()
    if name == "private-key":
        at = bisect.bisect_left(marks.begins, begin)
        stop = marks.begins[at] if at < len(marks.begins) else len(text)
        at = bisect.bisect_left(marks.ends, (begin, 0))
        if at < len(marks.ends) and marks.ends[at][0] <= min(stop, begin + _KEY_MAX) and _is_body(text[begin:marks.ends[at][0]]):
            return text[m.start():marks.ends[at][1]]
        return "\n".join([m[0], *_cut_off_key_text(text, begin, stop)])
    if name == "github-app-jwt":
        return text[m.start():_JWT_REST.match(text, begin).end()]
    return text[m.start():end] if name in _ASSIGNED and end is not None else m[0]


def credential_matches(text: str, patterns) -> list[tuple[str, int, str]]:
    """(class, start, _identity()) for every match in `text`, those that overlap too."""
    marks: _KeyMarks | None = None
    found = []
    for name, pat in patterns:
        for m in pat.finditer(text):
            marks = marks or _KeyMarks(text)
            found.append((name, m.start(), _identity(name, m, marks)))
    return found


def credential_spans(text: str, patterns=None) -> list[tuple[int, int, str, str]]:
    """(start, end, class, _identity()) for each credential in `text`, in order and apart from each other, whole to its
    end. Of the matches that overlap, the first, longest and most specific gives the class, and the span covers them
    all."""
    found = []
    marks: _KeyMarks | None = None
    for rank, (name, pat) in enumerate(PATTERNS if patterns is None else patterns):
        end = -1
        for m in pat.finditer(text):
            marks = marks or _KeyMarks(text)
            if m.end() > end:   # else inside the credential before it, which is read to its end once
                end = _credential_end(name, m, marks)
            found.append((m.start(), -m.end(), rank, end, name, m))
    spans: list[tuple[int, int, str, str]] = []
    for start, _, _, end, name, m in sorted(found, key=lambda f: f[:3]):
        if spans and start < spans[-1][1]:
            first = spans[-1]
            spans[-1] = (first[0], max(first[1], end), *first[2:])
        else:
            spans.append((start, end, name, _identity(name, m, marks, end)))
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
        try:
            if not stat.S_ISREG(p.stat().st_mode):
                continue
        except (FileNotFoundError, NotADirectoryError):     # deleted in the working tree
            continue
        except OSError as e:        # Path.is_file() says no for some of these, and the file went unscanned
            raise UnscannableError(f"{rel} cannot be looked up ({e.strerror})") from e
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
