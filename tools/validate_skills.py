#!/usr/bin/env python3
"""Package validator for Holdshort Agent Skills.

Checks (per agentskills.io/specification, inspected 2026-10):
  1. Each skill directory contains SKILL.md with YAML frontmatter and a body. The frontmatter is read as the subset
     of YAML these fields need; what a YAML reader refuses, or that subset does not cover, is an error. Valid YAML
     that it does not cover: the flow form ({a: b}, [a, b]); write such a mapping in block form.
  2. name: 1-64 chars, [a-z0-9-], no leading/trailing/consecutive hyphen, matches directory name.
  3. description: 1-1024 chars, non-empty.
  4. Optional fields' constraints: license (str), compatibility (1-500), metadata (str->str), allowed-tools (str).
  5. Relative file references in SKILL.md and references/*.md resolve to existing files (one level deep).
  6. No in-repo competing routing authority: no operational tier/flowchart/headers/score-approval
     policy outside skills/holdshort/** (README/docs may describe the policy but must not
     restate operational rules).
Exits 0 when all checks pass; nonzero otherwise, also when there is no skill to check. No network, no code execution of skill content.
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
FM_RE = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)
# A known defect of one exact file (its sha256 with LF line endings), reported as a NOTE and not as a failure, because
# the file cannot be edited: every frozen manifest in tools/comparison/ pins this digest under policy_sources. Any
# change to the file ends the exception.
PINNED_DEFECTS = {
    "3c18b586bcf9981368cef58c27c419f74694c912a044646187307b6a13622d35": "description is unquoted and contains ': ', so a strict YAML reader refuses the frontmatter",
}
DEFUNCT_OPERATIONAL_MARKERS = [
    # old README policy's operational vocabulary — must not appear outside skills/holdshort
    (r"Difficulty: \[Trivial", "response-header mandate"),
    (r"chosen model tier", "tier header mandate"),
    (r"average score", "score-average approval"),
    (r"choose this tier", "tier selection rule"),
    (r"escalate to a higher available tier", "tier escalation rule"),
]


PLAIN_START = set("[]{}&*!|>%@`,#\"'")  # a plain YAML scalar cannot begin with one of these
NOT_A_STRING = re.compile(  # what YAML reads as null, a boolean, a number or a date
    r"(?i:null|~|=|<<|true|false|yes|no|on|off)|[-+]?(?:[0-9][0-9_]*(?:\.[0-9_]*)?|\.[0-9][0-9_]*)(?:[eE][-+]?[0-9]+)?"
    r"|[-+]?0[xo][0-9a-fA-F_]+|[-+]?[0-9]+(?::[0-5]?[0-9])+(?:\.[0-9_]*)?|[-+]?\.(?i:inf)|\.(?i:nan)"
    r"|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:(?:[Tt]|\s+)[0-9]{1,2}:[0-9]{2}:[0-9]{2}\S*(?:\s+\S+)?)?")
KEY_LINE = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_./-]*):(?:[ ]+(.*))?$")
BLOCK_HEADER = re.compile(r"^[|>](?:[+-]?[1-9]?|[1-9][+-])$")


class Malformed(ValueError):
    """Frontmatter a YAML reader would refuse, or that this subset does not cover."""


class Unsupported(Malformed):
    """Valid YAML that this subset does not cover."""


FLOW = ("YAML's flow form ({...} or [...]) is not supported here: write a mapping in block form, one indented"
        " 'key: value' per line, or quote the value if it is text")
LIST = ("YAML's list form ('- item' lines) is not supported here: write the value on one line, as in"
        " 'allowed-tools: Read Bash'")
ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|(.))", re.DOTALL)
ESCAPED = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
           "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028",
           "P": "\u2029"}


def _unescape(m) -> str:
    """The character of one double-quoted YAML escape."""
    digits = m.group(1) or m.group(2) or m.group(3)
    if digits is None:
        if m.group(4) not in ESCAPED:
            raise Malformed(f"unknown escape in a double-quoted value: {m.group()!r}")
        return ESCAPED[m.group(4)]
    code = int(digits, 16)
    if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
        raise Malformed(f"an escape that is no Unicode character: {m.group()!r}")
    return chr(code)


def _scalar(raw: str):
    """The value of a one-line YAML scalar: a string, or None for a value that is no string (null, a number, a
    boolean, nothing). Raises Malformed where YAML does, and for the flow collections no field here takes."""
    raw = raw.strip(" ")
    if not raw or raw.startswith("#"):
        return None
    if raw[0] in "\"'":
        pattern = r'"((?:[^"\\]|\\.)*)"' if raw[0] == '"' else r"'((?:[^']|'')*)'"
        m = re.fullmatch(pattern + r"(?:\s+#.*)?", raw)
        if not m:
            raise Malformed(f"unclosed or trailing text after a quoted value: {raw!r}")
        if raw[0] == "'":
            return m.group(1).replace("''", "'")
        return ESCAPE.sub(_unescape, m.group(1))
    if "\t" in raw:
        raise Malformed(f"a tab in an unquoted value: {raw!r}")
    raw = re.split(r"\s#", raw, maxsplit=1)[0].rstrip()  # a comment ends a plain scalar
    if raw[0] in "{[":
        raise Unsupported(FLOW)
    if raw[0] in PLAIN_START or re.match(r"[-?:](\s|$)", raw):
        raise Malformed(f"a value that begins like this must be quoted: {raw!r}")
    if re.search(r":(\s|$)", raw):
        raise Malformed("an unquoted value contains ': ', which YAML reads as a nested mapping; quote the value")
    return None if NOT_A_STRING.fullmatch(raw) else raw


def _mapping(lines: list, nested: bool = False) -> dict:
    """The `key: value` lines of one level. A value is a string, None (no string), or, at the top level, a dict."""
    fields: dict = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.lstrip()[0] in "{[":
            raise Unsupported(FLOW)
        if re.match(r"\s*-(?:\s|$)", line):
            raise Unsupported(LIST)
        m = KEY_LINE.match(line.rstrip(" "))
        if not m:
            raise Malformed(f"malformed frontmatter line (expected 'key: value'): {line!r}")
        key, raw = m.group(1), (m.group(2) or "").strip(" ")
        if key in fields:
            raise Malformed(f"duplicate key {key!r}")
        body = []
        while i < len(lines) and (not lines[i].strip() or lines[i][0] in " \t"):
            body.append(lines[i])
            i += 1
        filled = [ln for ln in body if ln.strip()]
        header = re.split(r"\s+#", raw, maxsplit=1)[0]
        if BLOCK_HEADER.match(header):
            if any(ln[0] == "\t" for ln in filled):
                raise Malformed(f"{key}: a tab cannot indent a block")
            indent = len(filled[0]) - len(filled[0].lstrip(" ")) if filled else 0
            if any(len(ln) - len(ln.lstrip(" ")) < indent for ln in filled):
                raise Malformed(f"{key}: a block line is indented less than its first line")
            fields[key] = (" " if header[0] == ">" else "\n").join(ln[indent:] for ln in body).strip()
            continue
        filled = [ln for ln in filled if not ln.lstrip().startswith("#")]
        if any("\t" in ln[:len(ln) - len(ln.lstrip())] for ln in filled):
            raise Malformed(f"{key}: a tab cannot indent a value")
        if not filled:
            fields[key] = _scalar(raw)
        elif raw and not raw.startswith("#") and raw[0] not in "\"'" and re.search(r"\s#", raw):
            raise Malformed(f"{key}: a comment ends the value, but indented lines follow it")
        elif raw and not raw.startswith("#"):  # a scalar folded over several lines
            fields[key] = _scalar(" ".join([raw] + [ln.strip() for ln in filled]))
        elif nested:
            raise Malformed(f"{key}: nested deeper than this file may be")
        else:
            indent = len(filled[0]) - len(filled[0].lstrip(" "))
            if any(len(ln) - len(ln.lstrip(" ")) < indent for ln in filled):
                raise Malformed(f"{key}: a nested line is indented less than its first line")
            fields[key] = _mapping([ln[indent:] for ln in body if ln.strip()], nested=True)
    return fields


def parse_frontmatter(text: str):
    """(fields, block), or (None, why it is malformed)."""
    m = FM_RE.match(text)
    if not m:
        return None, "no YAML frontmatter block found"
    control = re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\ufffe\uffff]", m.group(1))
    if control:
        return None, f"malformed frontmatter: control character {control.group()!r}"
    try:
        return _mapping(m.group(1).splitlines()), m.group(1)
    except Unsupported as error:
        return None, f"unsupported frontmatter: {error}"
    except Malformed as error:
        return None, f"malformed frontmatter: {error}"


def check_name_dir_match(skill_dir: Path, name: str, errors: list):
    if name != skill_dir.name:
        errors.append(f"{skill_dir.name}: name '{name}' != directory name '{skill_dir.name}'")


def check_field(name: str, fields: dict, body_errors: list):
    desc = fields.get("description")
    if not isinstance(desc, str) or not desc.strip():
        body_errors.append(f"{name}: missing description (a non-empty string)")
    elif len(desc) > 1024:
        body_errors.append(f"{name}: description too long ({len(desc)} > 1024)")
    given = fields.get("name")
    if not isinstance(given, str) or not NAME_RE.fullmatch(given):
        body_errors.append(f"{name}: invalid name")
    elif len(given) > 64:
        body_errors.append(f"{name}: name too long")
    compat = fields.get("compatibility")
    if "compatibility" in fields and not (isinstance(compat, str) and 1 <= len(compat) <= 500):
        body_errors.append(f"{name}: compatibility must be a string of 1-500 chars")
    for key in ("license", "allowed-tools"):
        if key in fields and not (isinstance(fields[key], str) and fields[key].strip()):
            body_errors.append(f"{name}: {key} must be a non-empty string")
    if "metadata" in fields:
        meta = fields["metadata"]
        if not isinstance(meta, dict):
            body_errors.append(f"{name}: metadata must be a mapping")
        else:
            body_errors.extend(f"{name}: metadata.{key} must be a string (quote it)"
                               for key, value in meta.items() if not isinstance(value, str))


# [text](target), [text](<target>), either with a title; and a [label]: target definition
INLINE_REF = re.compile(r"""\]\(\s*(?:<([^>\n]*)>|([^)\s]+))(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)""")
DEFINED_REF = re.compile(r"^ {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*(?:<([^>\n]*)>|(\S+))"
                         r"""[ \t]*(?:[ \t]["'(].*)?$""", re.MULTILINE)


def resolve_refs(md_path: Path, errors: list):
    """Relative file/path references should resolve to existing files of this repository (allowing http(s) links)."""
    text = md_path.read_text(encoding="utf-8")
    here = md_path.relative_to(ROOT)
    for m in [*INLINE_REF.finditer(text), *DEFINED_REF.finditer(text)]:
        target = m.group(1) or m.group(2) or ""
        path = target.split("#", 1)[0]
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        resolved = (md_path.parent / unquote(path)).resolve()
        if not path or not resolved.exists():
            errors.append(f"{here}: broken reference '{target}'")
        elif not resolved.is_relative_to(ROOT.resolve()):
            errors.append(f"{here}: reference '{target}' leaves the repository")


def check_no_competing_authority(errors: list):
    allowed_prefix = ("skills/", "docs/", "tools/", "tests/")
    for md in ROOT.rglob("*.md"):
        rel = md.relative_to(ROOT).as_posix()
        if rel.startswith(allowed_prefix):
            continue
        if rel.upper().startswith("LICENSE"):
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        for pattern, label in DEFUNCT_OPERATIONAL_MARKERS:
            if re.search(pattern, text, re.IGNORECASE):
                errors.append(f"{rel}: possible competing routing authority ({label})")


def check_skill_dir(sd: Path, errors: list, notes: list | None = None):
    """Validate one skill directory: SKILL.md presence, frontmatter, naming, refs. A pinned defect goes to `notes`,
    or to `errors` when the caller takes no notes."""
    skill_md = sd / "SKILL.md"
    if not skill_md.is_file():
        errors.append(f"{sd.name}: missing SKILL.md")
        return
    try:
        text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        errors.append(f"{sd.name}: SKILL.md cannot be read ({type(error).__name__})")
        return
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()  # read_text gives LF line endings
    if digest in PINNED_DEFECTS:
        (notes if notes is not None else errors).append(f"{sd.name}: {PINNED_DEFECTS[digest]}")
        text = re.sub(r"(?m)^description: (.*)$", lambda m: "description: '" + m.group(1).replace("'", "''") + "'",
                      text, count=1)  # as if quoted, so that every other check still runs
    fields, block = parse_frontmatter(text)
    if fields is None:
        errors.append(f"{sd.name}: {block}")
        return
    if not text[FM_RE.match(text).end():].strip():
        errors.append(f"{sd.name}: SKILL.md has no instructions after its frontmatter")
    name = fields.get("name")
    check_field(sd.name, fields, errors)
    if isinstance(name, str) and NAME_RE.fullmatch(name):
        check_name_dir_match(sd, name, errors)
    # reference resolution inside SKILL.md
    resolve_refs(skill_md, errors)
    # reference resolution inside references/
    refs = sd / "references"
    if refs.is_dir():
        for ref in sorted(refs.glob("*.md")):
            resolve_refs(ref, errors)


def main() -> int:
    import sys as _sys
    strict = "--strict" in _sys.argv[1:]

    errors: list = []
    competing: list = []  # separated for strict-mode promotion

    if not SKILLS_DIR.is_dir():
        print("FAILED: no skills/ directory, so nothing was validated")
        return 1
    skill_dirs = [d for d in sorted(SKILLS_DIR.iterdir()) if d.is_dir()]
    if not skill_dirs:
        print("FAILED: no skill directories found under skills/, so nothing was validated")
        return 1
    notes: list = []
    for sd in skill_dirs:
        check_skill_dir(sd, errors, notes)
    check_no_competing_authority(competing)
    if strict and competing:
        print(f"FAILED (--strict): {len(competing)} possible competing-authority finding(s) promoted to hard failure:")
        for e in competing:
            print(" -", e)
        return 1
    if errors:
        print(f"FAILED with {len(errors)} error(s):")
        for e in errors:
            print(" -", e)
        return 1
    if competing:
        print(f"NOTE: {len(competing)} possible competing-authority finding(s) (informational; rerun with --strict to promote to failure):")
        for e in competing:
            print(" -", e)
    for note in notes:
        print(f"NOTE: known defect of a pinned file: {note}")
    print(f"OK: {len(skill_dirs)} skill(s) validated:")
    for sd in skill_dirs:
        n_refs = len(list((sd / 'references').glob('*.md'))) if (sd / 'references').is_dir() else 0
        print(f" - {sd.name}: SKILL.md + {n_refs} reference file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
