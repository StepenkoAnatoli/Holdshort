#!/usr/bin/env python3
"""Brief-aware Holdshort routing for the Grok host adapter (stdlib only, no network).

Reads one task brief and the host policy, walks Gates 1-5 in order for every
candidate profile (skills/holdshort/SKILL.md v3.0.0 decision flow; gates.md;
spec-v2.md §4-§9), and returns a decision. Where hosts/claude-code/route.mjs
already implements a gate, the same semantics are used (gate1, fingerprintProblem,
capabilities, gate3, gate4, gate5, evaluate, computeDecision).

A dispatchable decision carries a sha256 binding over brief + policy + decision
(gates.md "Qualification, freshness and pre-dispatch binding", item 2). Nothing
here sends anything; hosts/grok/dispatch.py does, and only to a loopback mock.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import posixpath
import re
import shlex
import shutil
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1] / "tools"

BRIEF_MAX_BYTES = 256 * 1024
# a decision embeds the brief (its JSON re-encoded, so up to 6 bytes per brief byte) plus the gate walk, which
# repeats policy text: route.py writes at most this and dispatch.py reads up to this (64 KiB refused a valid 70 KB
# brief's). decide() blocks at Gate 1 a decision whose written form would be larger (break test of 46fa979, H6: a
# valid 364 KB policy gave a delegate decision too large to write), so the two always agree.
DECISION_MAX_BYTES = 8 * BRIEF_MAX_BYTES
MAX_DEPTH = 32  # explicit: Python's recursion limit differs by version (3.10 crashed later at 990 levels)
MAX_INT_DIGITS = 4300  # explicit: Python 3.10.0-3.10.6 have no int-to-str limit (backported in 3.10.7); same as #184
DECISION_SCHEMA = "holdshort-grok-decision/1"
ISOLATION = ("none", "directory", "worktree+branch", "ephemeral-container")
HUMAN_GATES = ("none", "review-before-dispatch", "review-before-merge", "approval-required")
ALWAYS_FORBIDDEN = ("secrets", "vault-values", "local-only")
DEFAULT_FINGERPRINT_MAX_AGE_DAYS = 30
# fullmatch: "$" also matches before a trailing newline, and "task\n" then dodged excluded-tasks ["task"]
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")  # as route.mjs: at most 128 characters
GATE_NAMES = {1: "permissions/privacy", 2: "capabilities", 3: "verification",
              4: "affordability", 5: "economics"}

REQUIRED = {"taskId", "objective", "category", "workspace", "permittedEffects", "sources",
            "nonGoals", "dataClasses", "acceptanceChecks", "needsVision", "projectStop",
            "deadline", "now"}
OPTIONAL = {"unit", "estimatedTokens", "requiredTools", "requiredIsolation", "uncertainty",
            "allowDelegate", "allowDirect", "readOnly", "humanGate", "previousResult", "notes"}
# gates.md "Qualification" item 1: the identity tuple a fingerprint is for, as
# (key in the profile's qualified-identity, the profile field that declares it now)
IDENTITY = (("host-profile-id", "id"), ("harness", "harness"), ("provider", "provider"),
            ("model-id", "model"), ("revision", "revision"), ("config-revision", "config-revision"))
VERIFIER_KEYS = {"argv", "argv-prefix", "positional-pattern", "expect", "note"}


class BriefError(ValueError):
    """The brief is missing, malformed or contradictory (always Gate 1)."""


def _load_patterns():
    sys.path.insert(0, str(TOOLS))
    try:
        import check_secrets  # the audited pattern set (tools/check_secrets.py), reused, never copied
    finally:
        sys.path.pop(0)
    return check_secrets.PATTERNS


SECRET_PATTERNS = _load_patterns()


def shown(text) -> str:
    """Text safe to print on one line: every non-printable character (line and paragraph separators, CR,
    NEL, escape and other controls, lone surrogates) as its Python escape, so brief or policy text cannot
    forge an output line or drive the terminal."""
    # the backslash itself is doubled too (as route.shown()), so a literal "\\n" never reads like an escaped newline
    return "".join("\\\\" if ch == "\\" else ch if ch.isprintable()
                   else ch.encode("unicode_escape", "backslashreplace").decode("ascii") for ch in str(text))


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_of(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise BriefError(f"duplicate JSON key {k!r}")
        out[k] = v
    return out


def _bounded_int(text: str) -> int:
    # json.loads hands every integer literal here: refuse long ones before int() sees them, on every Python
    if len(text.lstrip("-")) > MAX_INT_DIGITS:
        raise BriefError(f"integer literal longer than {MAX_INT_DIGITS} digits")
    return int(text)


def _read_bounded(path: Path, what: str, max_bytes: int, size: int) -> bytes:
    """At most max_bytes + 1 bytes of the regular file at path, as route.load_host_policy reads the policy: the
    path may have been replaced since stat() (by a FIFO, whose open() would wait for a writer: O_NONBLOCK), so the
    descriptor's own fstat() decides, and stat()'s size may be stale or understated (procfs reports 0)."""
    fd, quiet = -1, True  # quiet: a failing close is ignored unless the read completed within the bound
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise BriefError(f"{what} is not a regular file: {path}")
        chunks, left = [], max_bytes + 1
        while left:
            chunk = os.read(fd, left)
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > max_bytes:
            raise BriefError(f"{what} exceeds {max_bytes} bytes: {path} (more than {max_bytes} bytes read; "
                             f"its size was given as {size})")
        quiet = False
        return raw
    except BlockingIOError:
        raise BriefError(f"{what} unreadable: {path}: the open or read would block") from None
    finally:
        if fd >= 0:
            if quiet:
                try:
                    os.close(fd)
                except OSError:
                    pass
            else:
                os.close(fd)  # after a full read a failing close is reported (unreadable), as for the policy


def load_json_bounded(path: Path, what: str, max_bytes: int):
    """Read a JSON object with a size cap, strict UTF-8, no duplicate keys, bounded depth."""
    # One stat(), not Path.is_file()/exists(): on 3.10-3.13 those return False for ENOENT/ENOTDIR/EBADF/ELOOP and
    # raise other OSErrors (ENAMETOOLONG), and from 3.14 return False for every OSError, so one unreadable path
    # (a symlink loop) would be "missing" on one Python and a traceback or "unreadable" on another (as route.py)
    try:
        st = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        raise BriefError(f"{what} missing: {path}") from None
    except OSError as exc:
        raise BriefError(f"{what} unreadable: {path}: {exc}") from None
    except ValueError:  # an embedded NUL
        raise BriefError(f"{what} missing: {path}") from None
    if not stat.S_ISREG(st.st_mode):  # it exists: a directory, a FIFO, a device, a socket
        raise BriefError(f"{what} is not a regular file: {path}")
    if st.st_size > max_bytes:
        raise BriefError(f"{what} exceeds {max_bytes} bytes: {path} ({st.st_size} bytes)")
    try:
        raw = _read_bounded(path, what, max_bytes, st.st_size)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_int=_bounded_int)
    except BriefError as exc:
        if str(exc).startswith("integer literal"):
            raise BriefError(f"{what} has an unusable value: {path}: {exc}") from None
        raise
    except OSError as exc:
        raise BriefError(f"{what} unreadable: {path}: {exc}") from None
    except UnicodeError as exc:
        raise BriefError(f"{what} is not valid UTF-8: {path}: {exc}") from None
    except RecursionError:
        raise BriefError(f"{what} is too deeply nested: {path}") from None
    except json.JSONDecodeError as exc:
        raise BriefError(f"{what} is not valid JSON: {path}: {exc}") from None
    except ValueError as exc:  # e.g. an integer longer than sys.get_int_max_str_digits()
        raise BriefError(f"{what} has an unusable value: {path}: {exc}") from None
    deepest, stack = 0, [(data, 1)]
    while stack:
        node, d = stack.pop()
        deepest = max(deepest, d)
        kids = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
        stack.extend((k, d + 1) for k in kids if isinstance(k, (dict, list)))
    if deepest > MAX_DEPTH:
        raise BriefError(f"{what} is too deeply nested (more than {MAX_DEPTH} levels): {path}")
    try:
        canonical(data).encode("utf-8")  # the binding hash must be computable
    except UnicodeEncodeError:
        raise BriefError(f"{what} contains a lone surrogate escape (not encodable as UTF-8): {path}") from None
    if not isinstance(data, dict):
        raise BriefError(f"{what} must be a JSON object: {path}")
    return data


def parse_iso(v):
    """ISO-8601 with an explicit zone, or a bare date read as 00:00Z (route.mjs isoMs/dayMs)."""
    if not isinstance(v, str):
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        v = v + "T00:00:00Z"
    else:
        m = re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.(\d+))?)?(?:Z|[+-]\d{2}:\d{2})", v)
        if not m:
            return None
        frac = m.group(1)
        if frac is not None:
            # Python 3.10's fromisoformat takes only 3 or 6 fraction digits, 3.11+ takes any: pad 1-6 digits to 6 and
            # refuse more (finer than a datetime holds), so every Python reads the same brief the same way
            if len(frac) > 6:
                return None
            v = v.replace("." + frac, "." + frac.ljust(6, "0"), 1)
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _strs(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def _num(v) -> bool:
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
    except OverflowError:  # an integer too large for a float
        return False


def validate_brief(b) -> None:
    """Shape and consistency checks. Any failure is a Gate 1 block (default deny)."""
    if not isinstance(b, dict):
        raise BriefError("brief must be a JSON object")
    missing = sorted(REQUIRED - b.keys())
    if missing:
        raise BriefError("brief lacks required fields: " + ", ".join(missing))
    unknown = sorted(b.keys() - REQUIRED - OPTIONAL)
    if unknown:
        raise BriefError("brief has unknown fields (default deny): " + ", ".join(unknown))
    if not isinstance(b["taskId"], str) or not TASK_ID.fullmatch(b["taskId"]):
        raise BriefError("taskId must match [A-Za-z0-9][A-Za-z0-9._-]{0,127} (1 to 128 characters)")
    for k in ("objective", "category", "workspace"):
        if not isinstance(b[k], str) or not b[k].strip():
            raise BriefError(f"{k} must be a non-empty string")
    for k in ("permittedEffects", "sources", "nonGoals", "dataClasses"):
        if not _strs(b[k]):
            raise BriefError(f"{k} must be an array of non-empty strings")
    if not b["dataClasses"]:
        raise BriefError("declare at least one data class (route.mjs validateRequest)")
    checks = b["acceptanceChecks"]
    if not isinstance(checks, list) or not all(
            isinstance(c, dict) and set(c) == {"command", "expect"}
            and all(isinstance(c[x], str) and c[x] for x in c) for c in checks):
        raise BriefError("acceptanceChecks must be [{command, expect}]")
    if not isinstance(b["needsVision"], bool):
        raise BriefError("needsVision must be boolean")
    ps = b["projectStop"]
    if not (isinstance(ps, dict) and set(ps) == {"redSuite", "gateOff", "researchGateFailing"}
            and all(isinstance(ps[k], bool) for k in ps)):
        raise BriefError("projectStop needs boolean redSuite, gateOff, researchGateFailing")
    for k in ("deadline", "now"):
        if parse_iso(b[k]) is None:
            raise BriefError(f"{k} must be ISO-8601 with a zone")
    if "estimatedTokens" in b and (not isinstance(b["estimatedTokens"], int)
                                   or isinstance(b["estimatedTokens"], bool) or b["estimatedTokens"] < 1):
        raise BriefError("estimatedTokens must be a positive integer")
    if "requiredTools" in b and not _strs(b["requiredTools"]):
        raise BriefError("requiredTools must be an array of strings")
    if "requiredIsolation" in b and b["requiredIsolation"] not in ISOLATION:
        raise BriefError("requiredIsolation must be one of " + ", ".join(ISOLATION))
    for k in ("allowDelegate", "allowDirect", "readOnly"):
        if k in b and not isinstance(b[k], bool):
            raise BriefError(f"{k} must be boolean")
    if b.get("previousResult") is not None:
        raise BriefError("previousResult re-routing is not supported by this adapter")
    if "humanGate" in b:
        hg = b["humanGate"]
        if not (isinstance(hg, dict) and set(hg) == {"value", "requested-by", "source"}
                and all(isinstance(hg[x], str) for x in hg)):
            raise BriefError("humanGate must be {value, requested-by, source} strings")
        # a gate that is written slightly wrong was read as "none", and the call was paid (review of 2026-12-24, A3)
        if hg["value"] not in HUMAN_GATES:
            raise BriefError(f"humanGate value {hg['value'][:40]!r} is not one of {', '.join(HUMAN_GATES)} (written exactly so)")
        if hg["value"] != "none" and hg["requested-by"] != "user":
            raise BriefError(f"humanGate {hg['value']} is requested by {hg['requested-by'][:40]!r}: only an explicit request of the "
                             'user\'s is one (requested-by "user"); say value "none" where the user asked for no gate')
        if hg["value"] != "none" and not hg["source"].strip():
            raise BriefError(f"humanGate {hg['value']} names no source of the user's request")
    # contradictions: a brief that says two incompatible things is not read either way
    if b.get("readOnly") is True and b["permittedEffects"]:
        raise BriefError("contradictory brief: readOnly is true but permittedEffects is not empty")
    clash = set(b["permittedEffects"]) & set(b["nonGoals"])
    if clash:
        raise BriefError("contradictory brief: listed both as permitted effect and non-goal: "
                         + ", ".join(sorted(clash)))


def human_gate_of(b: dict) -> str:
    """The gate of a brief that validate_brief() accepted. spec-v2.md §8.2 / §11 item 7: non-none only with an explicit user
    request and its source; validate_brief() refuses any other, so a gate is never dropped."""
    return b["humanGate"]["value"] if "humanGate" in b else "none"


def _strings_in(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings_in(v)


def secret_classes(b: dict) -> list[str]:
    found = []
    for s in _strings_in(b):
        for name, pat in SECRET_PATTERNS:
            if pat.search(s) and name not in found:
                found.append(name)
    return found


# a source is a file of the workspace, unless it is a URL or begins with this mark. Nothing is guessed from its form: a missing
# "project files/settings.properties" was taken for a phrase, and the call was paid (GPT on c30ac860, 3)
NOTE = "note: "
SOURCE_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+://\S+")  # C:// is a drive
# a URL with a login: anything before the @ of its host, but git@ and an image before its digest (docker://node:20@sha256:...). What only looks like one (bob:x@y) cannot be told from
# Talk:Foo@bar or log/10:20@main.txt, so it is not refused; source_label() shows no source that could hold one
URL_LOGIN = re.compile(r"://(?!git@[^\s/?#@]*(?:[\s/?#]|$))[^\s/?#]*@(?!sha256:)")


def names_no_file(s: str) -> bool:
    """Whether this source of a brief is declared as something else than a file: it is not sent, and the dispatcher says so."""
    return s.startswith(NOTE) and bool(s[len(NOTE):].strip()) or bool(SOURCE_URL.fullmatch(s))


def source_label(s: str, n: int) -> str:
    """The n-th source of a brief as it may be printed. A path is shown; a note, a URL but for its host, and any text with an
    @ or a :// are not, because each can hold a login, a key or a signature. The brief and the decision have them whole."""
    if names_no_file(s):
        host = re.match(r"([A-Za-z0-9.-]+)(?:[:/?#]|$)", s.partition("://")[2]) if not s.startswith(NOTE) and "@" not in s else None
        return f"number {n} (a {'note' if s.startswith(NOTE) else 'URL'}{', ' + host[1] if host else ''})"
    if "@" in s or "://" in s:
        return f"number {n} (not shown: it may hold a login)"
    end = min((i for i in (s.find("?"), s.find("#")) if i >= 0), default=len(s))
    shown_part = s[:end]
    for name, pat in SECRET_PATTERNS:
        shown_part = pat.sub(f"[REDACTED-{name}]", shown_part)
    return shown_part if end == len(s) else f"{shown_part}{s[end]}[...]"


def _inside(base: str, path: str) -> bool:
    base = posixpath.normpath(base)
    path = posixpath.normpath(path)
    return path == base or path.startswith(base.rstrip("/") + "/")


def path_problem(workspace: str, p: str):
    """Lexical containment (route.mjs gate1: absolute or '..' paths are unknown paths, default deny)."""
    if p.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", p) or ".." in re.split(r"[\\/]", p) or p.startswith("~"):
        return f"path '{p}' is outside the declared workspace {workspace} (unknown path, default deny)"
    if not _inside(workspace, posixpath.join(workspace, p)):
        return f"path '{p}' is outside the declared workspace {workspace} (default deny)"
    return None


def _auth(policy):
    a = policy.get("authorization")
    return a if isinstance(a, dict) else None


def _list(d, k):
    v = d.get(k) if isinstance(d, dict) else None
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _category(policy, name):
    cats = policy.get("categories")
    c = cats.get(name) if isinstance(cats, dict) else None
    return c if isinstance(c, dict) else None


def required_isolation(b: dict, kind: str = "delegate", risk=None) -> str:
    # route.mjs requiredIsolation: an explicit requirement wins; direct on a low-risk category needs none;
    # otherwise worktree+branch
    if b.get("requiredIsolation"):
        return b["requiredIsolation"]
    return "none" if kind == "direct" and risk == "low" else "worktree+branch"


def host_capability(policy) -> str:
    iso = policy.get("isolation")
    cap = iso.get("capability") if isinstance(iso, dict) else None
    return cap if cap in ISOLATION else "none"


def gate1(ctx, pr, kind="delegate"):
    b, policy = ctx["brief"], ctx["policy"]
    a = _auth(policy)
    forbidden = list(ALWAYS_FORBIDDEN) + [c for c in _list(a, "data-classes-forbidden") if c not in ALWAYS_FORBIDDEN]
    for c in b["dataClasses"]:
        if c in forbidden:
            return f"data class '{c}' is forbidden ({', '.join(forbidden)}); denied before any transmission"
    if a is None:
        return "no authorization in host policy (default deny)"
    prov = a.get("provenance")
    if not isinstance(prov, str) or not prov.strip() or not isinstance(a.get("actor"), str) or not a["actor"].strip():
        return "authorization has no actor or provenance (default deny)"
    for c in b["dataClasses"]:
        if c not in _list(a, "data-classes-permitted"):
            return f"data class '{c}' not covered by authorization (default deny)"
    scope = a.get("scope") if isinstance(a.get("scope"), dict) else {}
    if b["taskId"] in _list(scope, "excluded-tasks"):
        return f"task '{b['taskId']}' is excluded by the authorization scope"
    # exact task grants by default; a category-wide grant counts only with "allow-category-grants": true
    category_ok = scope.get("allow-category-grants") is True and b["category"] in _list(scope, "categories")
    if b["taskId"] not in _list(scope, "tasks") and not category_ok:
        return f"task '{b['taskId']}' (category '{b['category']}') is outside the authorization scope (default deny)"
    if not isinstance(pr, dict):
        return "unknown profile (default deny)"
    provider = pr.get("provider")
    if not isinstance(provider, str) or not any(
            d.split()[0].lower() == provider.lower() for d in _list(a, "destinations") if d.split()):
        return f"destination '{provider}' not covered by authorization"
    if _category(policy, b["category"]) is None:
        return f"unknown category '{b['category']}' (default deny)"
    ws = posixpath.normpath(b["workspace"])
    if not b["workspace"].startswith("/") or not any(
            w.startswith("/") and _inside(w, ws) for w in _list(scope, "workspaces")):
        return f"workspace '{b['workspace']}' is not inside an authorized workspace (default deny)"
    logins = [n for n, s in enumerate(b["sources"], 1) if URL_LOGIN.search(s)]
    if logins:
        return (f"secret-shaped value in the brief (a URL with a login in source number {', '.join(map(str, logins))}); denied "
                "before any transmission (value not shown)")
    for p in b["permittedEffects"]:
        prob = path_problem(ws, p)
        if prob:
            return prob
    for n, s in enumerate(b["sources"], 1):
        if not names_no_file(s) and path_problem(ws, s):
            return f"source '{source_label(s, n)}' is outside the declared workspace {ws} (unknown path, default deny)"
    found = secret_classes(b)
    if found:
        return ("secret-shaped value in the brief (" + ", ".join(found)
                + "); denied before any transmission (value not shown)")
    ps = b["projectStop"]
    for k in ("redSuite", "gateOff", "researchGateFailing"):
        if ps[k]:
            return f"project stop: {k}"
    need = required_isolation(b, kind, (_category(policy, b["category"]) or {}).get("risk"))
    cap = host_capability(policy)
    if ISOLATION.index(need) > ISOLATION.index(cap):
        return f"isolation {need} required; host provides at most {cap}"
    return None


def _tokens(ctx):
    b = ctx["brief"]
    if "estimatedTokens" in b:
        return b["estimatedTokens"]
    cat = _category(ctx["policy"], b["category"]) or {}
    t = cat.get("median-tokens")
    return t if isinstance(t, int) and not isinstance(t, bool) and t > 0 else None


def declared_identity(pr: dict):
    """The profile's current identity tuple, or None when any part is not a non-empty string."""
    ident = {k: pr.get(field) for k, field in IDENTITY}
    return ident if all(isinstance(v, str) and v.strip() for v in ident.values()) else None


def identity_problem(pr: dict):
    pid = pr.get("id", "?")
    ident = declared_identity(pr)
    if ident is None:
        return (f"profile identity incomplete on {pid}: id, harness, provider, model, revision and "
                "config-revision must all be declared (gates.md Qualification item 1)")
    if pr.get("qualified-identity") != ident:
        return (f"fingerprint is for a different identity: {pid}'s qualified-identity does not equal its "
                f"declared identity {canonical(ident)} (missing, or the profile changed since qualification)")
    return None


def gate2(ctx, pr, kind="delegate"):
    b, now = ctx["brief"], ctx["now"]
    pid = pr.get("id", "?")
    reasons = []
    ident = identity_problem(pr)
    if ident:
        reasons.append(ident)
    qa, ex = parse_iso(pr.get("qualified-at")), parse_iso(pr.get("expires"))
    max_age = ctx["policy"].get("fingerprint-max-age-days", DEFAULT_FINGERPRINT_MAX_AGE_DAYS)
    if not _num(max_age):
        max_age = DEFAULT_FINGERPRINT_MAX_AGE_DAYS
    ev = pr.get("evidence")
    if qa is None or ex is None or not ev:
        reasons.append("missing capability fingerprint (qualified-at, expires and evidence are required)")
    elif not (qa <= now < ex):
        reasons.append(f"stale capability fingerprint (qualified-at {pr['qualified-at']}, expires {pr['expires']})")
    elif (now - qa).total_seconds() > max_age * 86400:
        reasons.append(f"stale capability fingerprint: older than {max_age} days")
    if b["category"] not in _list(pr, "qualified-for"):
        reasons.append(f"{pid} not qualified for {b['category']}")
    tools = b.get("requiredTools", [])
    have = pr.get("tools")
    missing = [] if have is True else [t for t in tools if t not in (have if isinstance(have, list) else [])]
    if missing:
        reasons.append(f"required tools missing on {pid}: {', '.join(missing)}")
    if b["needsVision"] and pr.get("vision") is not True:
        reasons.append(f"vision required, {pid} lacks it")
    tokens, head = _tokens(ctx), pr.get("headroom-tested")
    if not isinstance(head, int) or isinstance(head, bool) or head < 1:
        reasons.append(f"context headroom untested on {pid}")
    elif tokens is not None and not tokens < head:
        reasons.append(f"context: {tokens} tokens not below headroom-tested {head} on {pid}")
    return "; ".join(reasons) or None


def _bare_runner(argv) -> bool:
    # a bare runner name, looked up on PATH; a path (relative or not) would depend on the cwd or the machine
    return bool(argv) and not re.search(r"[\\/=]", argv[0])


def verifier_contract(policy, name):
    """The policy's contract for a verification name, or None when it has no usable one.

    Exactly one of two forms, plus "expect" (and an optional "note"):
      {"argv": [[...], ...]}  the complete permitted invocations, token for token;
      {"argv-prefix": [...], "positional-pattern": "<regex>"}  the prefix, then only positional
          arguments (test module names) that each fully match the pattern; no option of any kind.
    A bare prefix is not a contract: arguments after it could filter the run down to nothing.
    """
    vs = policy.get("verifiers")
    c = vs.get(name) if isinstance(vs, dict) else None
    if not (isinstance(c, dict) and c.keys() <= VERIFIER_KEYS and isinstance(c.get("expect"), str) and c["expect"]):
        return None
    forms = [k for k in ("argv", "argv-prefix") if k in c]
    if forms == ["argv"] and "positional-pattern" not in c:
        alts = c["argv"]
        if isinstance(alts, list) and alts and all(_strs(x) and _bare_runner(x) for x in alts):
            return c
        return None
    if forms == ["argv-prefix"] and isinstance(c.get("positional-pattern"), str) and c["positional-pattern"]:
        try:
            re.compile(c["positional-pattern"])
        except re.error:
            return None
        return c if _strs(c["argv-prefix"]) and _bare_runner(c["argv-prefix"]) else None
    return None


def verifier_runners(contract) -> list[str]:
    alts = contract["argv"] if "argv" in contract else [contract["argv-prefix"]]
    return sorted({x[0] for x in alts})


# characters a shell would act on: a check holding one is not the plain invocation the contract allows
SHELL_META = set(";&|$`<>(){}[]*?!~#'\"\\\n\r\t")


def check_argv(command: str):
    """The check's argv, or None when it is not a plain invocation (shell syntax, env assignment)."""
    if any(ch in SHELL_META for ch in command):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv or any("=" in t for t in argv):  # X=1 python3 ..., or --opt=value smuggled in
        return None
    return argv


def satisfies(check: dict, contract: dict) -> bool:
    """A check satisfies a verifier only when it is exactly a permitted invocation and its expect equals the
    contract's: one of the listed argvs, or the prefix followed only by positional arguments matching the
    pattern. A mention, an extra option (-k, -p, --failfast, --), a filter or shell syntax satisfies nothing."""
    argv = check_argv(check["command"])
    if argv is None or check["expect"] != contract["expect"]:
        return False
    if "argv" in contract:
        return argv in contract["argv"]
    prefix = contract["argv-prefix"]
    rest = argv[len(prefix):]
    return argv[:len(prefix)] == prefix and all(
        not t.startswith("-") and re.fullmatch(contract["positional-pattern"], t) for t in rest)


def gate3(ctx, pr, kind="delegate"):
    b, policy = ctx["brief"], ctx["policy"]
    checks = b["acceptanceChecks"]
    if not checks:
        return "no acceptance contract defined before start (blocked before start)"
    cat = _category(policy, b["category"]) or {}
    names = _list(cat, "verification")
    contracts = {n: verifier_contract(policy, n) for n in names}
    uncontracted = [n for n in names if contracts[n] is None]
    if uncontracted:
        return ("no usable verifier contract in host policy for: " + ", ".join(uncontracted)
                + " (verifiers.<name> needs expect and either argv, the complete permitted invocations, or"
                  " argv-prefix with positional-pattern, each starting with a bare runner name; blocked before start)")
    missing = [n for n in names if not any(satisfies(c, contracts[n]) for c in checks)]
    if missing:
        return f"verification prerequisite missing: {', '.join(missing)} (blocked before start)"
    # gates.md fixture S15c: a verifier whose runner is unavailable blocks. Looked up on this machine's PATH
    # when deciding and again before sending, so the same brief and policy can decide differently elsewhere
    absent = [f"{n} needs '{r}'" for n in names for r in verifier_runners(contracts[n]) if shutil.which(r) is None]
    if absent:
        return "verifier runner unavailable on PATH: " + "; ".join(absent) + " (blocked before start)"
    return None


def rate_per_mtok(policy, pr):
    """route.mjs cost-bound rule: the higher of the two rates (output >= input). None when unpriced."""
    prices = policy.get("prices")
    p = prices.get(pr.get("model")) if isinstance(prices, dict) and isinstance(pr, dict) else None
    if not isinstance(p, dict):
        return None
    rin, rout = p.get("input-per-mtok"), p.get("output-per-mtok")
    return max(rin, rout) if _num(rin) and _num(rout) else None


def bound_usd(ctx, pr, kind="delegate"):
    rate, tokens = rate_per_mtok(ctx["policy"], pr), _tokens(ctx)
    if rate is None or tokens is None:
        return None
    if kind == "direct":  # the full direct bound: the lead's own work, no delegation overhead
        return round(tokens * rate / 1e6, 6)
    econ = ctx["policy"].get("economics")
    overhead = econ.get("delegate-overhead-usd", 0) if isinstance(econ, dict) else 0
    if not _num(overhead):
        return None
    # route.mjs cost-bound rule: tokens x the higher of the two rates (output >= input), plus delegate overhead
    return round(tokens * rate / 1e6 + overhead, 6)


def gate4(ctx, pr, kind="delegate"):
    policy, b, now = ctx["policy"], ctx["brief"], ctx["now"]
    acc = policy.get("accounting")
    if not (isinstance(acc, dict) and acc.get("mode") == "strict"):
        return "no reliable host accounting (accounting.mode is not 'strict'): automatic dispatch blocked"
    al = policy.get("allowances")
    if not isinstance(al, dict):
        return "no remaining allowances in host policy"
    used, limit = al.get("calls-used"), al.get("calls-limit")
    cap, left = al.get("cash-cap-per-task-usd"), al.get("cash-remaining-usd")
    if not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in (used, limit)):
        return "call allowance unknown (calls-used / calls-limit)"
    if not (used + 1 <= limit):
        return f"call slots exhausted: {used} used + 1 > {limit}"
    if not (now < parse_iso(b["deadline"])):
        return f"deadline expired: now {now.strftime('%Y-%m-%dT%H:%M:%SZ')} not strictly before {b['deadline']}"
    if not (_num(cap) and _num(left)):
        return "cash cap or remaining allowance unknown"
    bound = bound_usd(ctx, pr, kind)
    if bound is None:
        return f"unknown price or token estimate for {pr.get('model')}: the bound cannot be computed (no silent zero)"
    if kind == "direct":
        ctx["direct-bound"] = bound
    else:
        ctx["bounds"][pr.get("id")] = bound
    if not bound <= cap:
        return f"bound ${bound:.6f} > strict per-task cap ${cap:.6f}"
    if not bound <= left:
        return f"bound ${bound:.6f} > remaining allowance ${left:.6f}"
    return None


def lead_of(policy):
    """(lead profile, direct-max-tokens, None) from economics, or (None, None, why it cannot compare)."""
    econ = policy.get("economics")
    lead_id = econ.get("lead-direct-profile") if isinstance(econ, dict) else None
    dmax = econ.get("direct-max-tokens") if isinstance(econ, dict) else None
    if not isinstance(lead_id, str) or not lead_id or not (isinstance(dmax, int) and not isinstance(dmax, bool)
                                                           and dmax >= 0):
        return None, None, "economics must name lead-direct-profile and a direct-max-tokens integer"
    lead = [p for p in _profiles(policy) if p["id"] == lead_id]
    if len(lead) != 1:
        return None, None, f"lead-direct-profile '{lead_id}' is not exactly one profile in the host policy"
    if rate_per_mtok(policy, lead[0]) is None:
        return None, None, f"the lead-direct profile {lead_id} ({lead[0].get('model')}) has no usable price"
    return lead[0], dmax, None


def direct_walk(ctx) -> dict:
    """Direct in the lead, walked once per decision as route.mjs walks kind "direct": suitability, then
    Gates 1-4 for the lead-direct profile (route.mjs's E3 exemption covers only its typed-evidence policy
    validator, which this adapter does not have, so the lead's Gate 2 is walked in full). Only a lead that
    passes Gates 1-4 takes part in the Gate 5 comparison.

    state: "unknown" (economics or the lead's price missing: Gate 5 fails), "unsuitable" or "unavailable"
    (a delegate may proceed; the reason is recorded), or "available" (with the full direct bound)."""
    if "direct" in ctx:
        return ctx["direct"]
    b, policy = ctx["brief"], ctx["policy"]
    lead, dmax, why = lead_of(policy)
    tokens = _tokens(ctx)
    if why:
        res = {"state": "unknown", "reason": f"cannot compare against direct: {why}"}
    elif b.get("allowDirect") is False:
        res = {"state": "unsuitable", "reason": "direct unsuitable: allowDirect is false"}
    elif tokens is None or tokens > dmax:
        res = {"state": "unsuitable", "reason": f"direct unsuitable: {tokens} tokens > direct-max-tokens {dmax}"}
    else:
        res = None
        for i, g in enumerate((gate1, gate2, gate3, gate4), start=1):
            r = g(ctx, lead, kind="direct")
            if r:
                res = {"state": "unavailable",
                       "reason": f"direct unavailable: {lead['id']} fails Gate {i} ({GATE_NAMES[i]}): {r}"}
                break
        if res is None:
            res = {"state": "available", "lead": lead["id"], "bound": ctx["direct-bound"], "dmax": dmax}
    ctx["direct"] = res
    return res


def gate5(ctx, pr, kind="delegate"):
    """gates.md Gate 5 as route.mjs applies it: prefer direct where suitable and available; a delegate passes
    only when its all-in bound is strictly below the full direct bound. This adapter never dispatches direct,
    so a route where direct wins is blocked here, with a reason saying so."""
    b = ctx["brief"]
    if b.get("allowDelegate") is False:
        return "delegation unsuitable: allowDelegate is false"
    d = direct_walk(ctx)
    if d["state"] == "unknown":
        return d["reason"]
    bound = ctx["bounds"][pr.get("id")]
    if d["state"] == "available":
        if not bound < d["bound"]:
            return (f"direct (in the lead, {d['lead']}) is cheaper: delegate all-in ${bound:.6f} is not below the "
                    f"full direct bound ${d['bound']:.6f} ({_tokens(ctx)} tokens <= direct-max-tokens {d['dmax']}); "
                    "this adapter does not dispatch direct")
        note = f"direct available in {d['lead']} at ${d['bound']:.6f}; delegate all-in ${bound:.6f} is below it"
    else:
        note = d["reason"]
    ctx["direct-notes"][pr.get("id")] = note
    return None


GATES = (gate1, gate2, gate3, gate4, gate5)


def evaluate(ctx, pr):
    walk = []
    for i, g in enumerate(GATES, start=1):
        reason = g(ctx, pr)
        if reason:
            walk.append({"gate": i, "result": "fail", "reason": reason})
            walk.extend({"gate": j, "result": "not-reached"} for j in range(i + 1, 6))
            return {"eligible": False, "first-failing-gate": i, "reason": reason, "walkthrough": walk}
        walk.append({"gate": i, "result": "pass"})
    return {"eligible": True, "walkthrough": walk, "bound": ctx["bounds"][pr.get("id")],
            "direct": ctx["direct-notes"][pr.get("id")]}


def _profiles(policy):
    ps = policy.get("profiles")
    if not isinstance(ps, list):
        return []
    return [p for p in ps if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"]]


def duplicate_profile_ids(policy) -> list[str]:
    """Profile ids listed more than once: which profile such an id names is ambiguous."""
    ids = [p["id"] for p in _profiles(policy)]
    return sorted({i for i in ids if ids.count(i) > 1})


def decide(brief: dict, policy: dict, now: datetime | None = None) -> dict:
    """Walk Gates 1-5 per candidate; return a decision dict. brief must already be validated.

    The gates read the clock from brief["now"] unless now is given. The decision itself
    (decided-at, the binding hash) always uses brief["now"], so it stays deterministic;
    hosts/grok/dispatch.py walks the gates again at the real time before it sends.
    """
    ctx = {"brief": brief, "policy": policy, "now": now or parse_iso(brief["now"]), "bounds": {},
           "direct-notes": {}}
    try:
        canonical(policy).encode("utf-8")  # the binding hash must be computable (a lone surrogate is not)
    except UnicodeEncodeError:
        return _blocked_policy(brief, "host policy contains a value not encodable as UTF-8 (a lone surrogate "
                                      "escape); default deny")
    econ = policy.get("economics")
    lead_id = econ.get("lead-direct-profile") if isinstance(econ, dict) else None
    # the lead-direct profile works direct only (route.mjs): it is never a delegated candidate
    profiles = [p for p in _profiles(policy) if p["id"] != lead_id]
    dups = duplicate_profile_ids(policy)
    if dups:  # results are keyed by id: two profiles with one id would mix one's gate walk with the other's model
        profiles = []
    results = {p["id"]: evaluate(ctx, p) for p in profiles}
    eligible = sorted((pid for pid, r in results.items() if r["eligible"]),
                      key=lambda pid: (results[pid]["bound"], pid))
    cat = _category(policy, brief["category"]) or {}
    risk = cat.get("risk")
    difficulty = ("high-or-ambiguous" if not cat or risk == "high" or brief.get("uncertainty") == "high"
                  else "trivial" if risk == "low" else "moderate")
    al = policy.get("allowances") if isinstance(policy.get("allowances"), dict) else {}
    dec = {
        "schema": DECISION_SCHEMA, "task-id": brief["taskId"], "difficulty": difficulty,
        "human-gate": human_gate_of(brief), "nested-allowed": False, "max-nesting-depth": 0,
        "decided-at": brief["now"], "deadline": brief["deadline"],
        "candidates": {pid: {k: v for k, v in r.items() if k != "walkthrough"} for pid, r in results.items()},
        "walkthrough": {pid: r["walkthrough"] for pid, r in results.items()},
    }
    if not eligible:
        first = None
        for p in profiles:
            r = results[p["id"]]
            if first is None or r["first-failing-gate"] < first[1]:
                first = (p["id"], r["first-failing-gate"], r["reason"])
        if dups:
            first = (None, 1, "duplicate profile id in host policy: " + ", ".join(dups) + " (ambiguous, default deny)")
        elif first is None:
            first = (None, 1, "no candidate profiles in host policy (default deny)")
        dec.update({"route": "blocked", "profile": None, "isolation": "none", "owner": "none",
                    "all-in-bound-usd": None, "calls": f"{al.get('calls-used', 'unknown')} / {al.get('calls-limit', 'unknown')}",
                    "first-failing-gate": {"gate": first[1], "name": GATE_NAMES[first[1]],
                                           "reason": first[2], "profile": first[0]}})
        return dec
    chosen = eligible[0]
    pr = next(p for p in profiles if p["id"] == chosen)
    dec.update({"route": "delegate", "profile": chosen,
                "profile-model": pr.get("model"), "profile-provider": pr.get("provider"),
                "isolation": required_isolation(brief), "owner": "worker",
                "all-in-bound-usd": results[chosen]["bound"],
                "calls": f"{al['calls-used']} / {al['calls-limit']}", "first-failing-gate": None,
                "brief-sha256": sha256_of(brief), "policy-sha256": sha256_of(policy)})
    sb = spec_brief(brief, dec, al["calls-limit"] - al["calls-used"])
    why = spec_brief_problem(sb, ctx["now"])
    if why:  # unreachable while Gates 3 and 4 hold; never emit an invalid Brief (spec-v2 §14)
        return _blocked_policy(brief, f"refusing to emit an invalid Brief (spec-v2 §10.1, §14): {why}")
    dec.update({"brief": sb, "brief-fingerprint": sha256_of(sb)})
    dec["decision-sha256"] = binding_hash(brief, policy, dec)
    size = len(decision_bytes(dec))
    if size > DECISION_MAX_BYTES:  # a delegate decision that cannot be written or read is no decision
        return _blocked_policy(brief, f"the decision would be {size} bytes, over the {DECISION_MAX_BYTES}-byte bound "
                                      "route.py writes and dispatch.py reads (the brief or policy text it repeats is "
                                      "too large); default deny")
    return dec


def _blocked_policy(brief: dict, reason: str) -> dict:
    dec = blocked_for_brief_error(reason)
    dec["first-failing-gate"]["reason"] = reason
    dec.update({"task-id": brief.get("taskId"), "decided-at": brief.get("now"), "deadline": brief.get("deadline")})
    return dec


def _slug(s) -> str:
    """route.mjs slug(): lower-case, runs of other characters to '-', at most 60 characters."""
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:60] or "unit"


def spec_brief(brief: dict, dec: dict, calls_left: int) -> dict:
    """The spec-v2 §10.1 Brief for a delegate decision, in route.mjs's shape.

    It is part of the bound decision (decision["brief"]), so decision-sha256 covers exactly what the
    worker is given, and dispatch.py's fresh-decision comparison refuses an edited Brief.
    """
    non_goals = list(brief["nonGoals"])
    if not any(re.search(r"nest|recursive", g, re.I) for g in non_goals):
        non_goals.append("no recursive delegation (nested-allowed: false)")
    deadline = brief["deadline"]
    return {
        "objective": brief["objective"],
        "acceptance": {"checks": [{"command": c["command"], "expect": c["expect"]} for c in brief["acceptanceChecks"]]},
        "sources": list(brief["sources"]),
        "permitted-effects": list(brief["permittedEffects"]),
        "non-goals": non_goals,
        "isolation": dec["isolation"],
        "branch-hint": f"build/{_slug(brief.get('unit') or brief['taskId'])}",
        "allowance": {"cash": dec["all-in-bound-usd"], "calls": calls_left, "deadline": deadline,
                      "cash-basis": "conservative bound under strict host accounting"},
        # one dispatch per decision (the replay ledger refuses a second); a repair needs a fresh decision
        "attempts": 1,
        "stop-triggers": [
            "verification failure -> outcome record, then a fresh decision (this decision authorizes one dispatch)",
            "replayed decision -> refused (one dispatch per decision hash)",
            f"call slots exhausted ({calls_left} left at decision time) -> blocked",
            f"deadline {deadline} reached -> blocked",
            "project stop rule -> blocked",
        ],
        "ownership": "worker",
        "nested-allowed": False,
        "max-nesting-depth": 1,
    }


def spec_brief_problem(sb: dict, now: datetime):
    """spec-v2 §14 emit-validation (route.mjs validateBrief): what is wrong with the Brief, or None."""
    checks = sb["acceptance"]["checks"]
    if not (isinstance(sb["objective"], str) and sb["objective"]):
        return "objective"
    if not checks or not all(isinstance(c.get("command"), str) and c["command"] and isinstance(c.get("expect"), str)
                             and c["expect"] for c in checks):
        return "acceptance.checks"
    for k in ("sources", "permitted-effects", "non-goals", "stop-triggers"):
        if not (isinstance(sb[k], list) and all(isinstance(x, str) and x for x in sb[k])):
            return k
    al = sb["allowance"]
    if sb["isolation"] not in ISOLATION:
        return "isolation"
    if not _num(al["cash"]):
        return "allowance.cash"
    if not (isinstance(al["calls"], int) and al["calls"] >= 1):
        return "allowance.calls"
    dl = parse_iso(al["deadline"])
    if dl is None or not now < dl:
        return "allowance.deadline"
    if sb["ownership"] != "worker" or sb["nested-allowed"] is not False or sb["max-nesting-depth"] != 1:
        return "ownership / nesting"
    return None


def decision_bytes(dec: dict) -> bytes:
    """The decision exactly as route.py writes it (and as dispatch.py then reads it)."""
    return (json.dumps(dec, indent=2, sort_keys=True) + "\n").encode("utf-8")


def binding_hash(brief: dict, policy: dict, dec: dict) -> str:
    body = {k: v for k, v in dec.items() if k != "decision-sha256"}
    return sha256_of({"brief": brief, "policy": policy, "decision": body})


def blocked_for_brief_error(error: str) -> dict:
    return {"schema": DECISION_SCHEMA, "task-id": None, "route": "blocked", "profile": None,
            "isolation": "none", "owner": "none", "human-gate": "none", "difficulty": "high-or-ambiguous",
            "all-in-bound-usd": None, "calls": "unknown / unknown", "candidates": {}, "walkthrough": {},
            "first-failing-gate": {"gate": 1, "name": GATE_NAMES[1], "reason": f"brief unusable: {error}",
                                   "profile": None}}


def decision_lines(dec: dict) -> list[str]:
    """The spec-v2.md §9 block, plus reason lines after it (no FirstFailingGate key exists in §9)."""
    route = dec["route"]
    profile = (f"{dec['profile']} ({dec.get('profile-provider')}/{dec.get('profile-model')})"
               if route != "blocked" else "none — blocked")
    iso_reason = ("blocked: nothing is dispatched, nothing to isolate" if route == "blocked" else
                  f"Gate 1: concurrent workers never share a tree; Gate 5: the delegated unit owns its {dec['isolation']}")
    res = ("unknown/blocked" if dec["all-in-bound-usd"] is None
           else f"${dec['all-in-bound-usd']:.6f} conservative all-in bound (tokens x max rate + delegate overhead)")
    unc = ["direct is compared at Gate 5 but never dispatched by this adapter; speculative and nested routes "
           "are not modeled",
           "fingerprints, prices and allowances come from the host policy as given"]
    rows = [("Difficulty", dec["difficulty"]), ("Route", route), ("Profile", profile),
            ("Isolation", dec["isolation"]), ("IsolationReason", iso_reason), ("Owner", dec["owner"]),
            ("HumanGate", dec["human-gate"]), ("NestedAllowed", "no"), ("MaxNestingDepth", "0"),
            ("Reservations", res), ("Calls", dec["calls"]),
            ("Deadline", f"open until {dec['deadline']}" if dec.get("deadline") else "unknown"),
            ("Uncertainty", "; ".join(unc))]
    lines = [f"{k + ':':<19}{v}" for k, v in rows]
    if route == "blocked":
        f = dec["first-failing-gate"]
        lines.append("Advisory: recommendation only — no dispatch performed or claimed")
        lines.append(f"FirstFailingGate:  Gate {f['gate']} ({f['name']}): {f['reason']}"
                     + (f" [{f['profile']}]" if f.get("profile") else ""))
    else:
        lines.append(f"Decision:          {dec['decision-sha256']} (route.py sends nothing; "
                     "hosts/grok/dispatch.py sends only on this decision: the loopback mock by default, "
                     "OpenRouter only with --real-openrouter)")
    if dec["candidates"]:
        lines.append("Gate walk:")
        for pid, r in dec["candidates"].items():
            lines.append(f"  {pid}: " + (f"eligible, all-in ${r['bound']:.6f}" if r["eligible"]
                                         else f"gate {r['first-failing-gate']}: {r['reason']}"))
    out = [shown(x) for x in lines]  # brief- and policy-derived text, one line each
    if dec.get("brief"):
        out.append("Brief (spec-v2 §10.1):")
        # ASCII JSON, inert by itself and parsing back unchanged: ensure_ascii escapes every control character
        # (DEL included, as \u007f) and every non-ASCII one. Not passed through shown(): doubling its backslashes
        # would break the JSON (break test of 993e637). A source is printed as source_label() shows it; the decision has it whole
        brief = {**dec["brief"], "sources": [source_label(s, n) for n, s in enumerate(dec["brief"]["sources"], 1)]}
        out.extend(json.dumps(brief, indent=2, ensure_ascii=True).splitlines())
    return out


def load_brief(path: Path) -> dict:
    b = load_json_bounded(path, "brief", BRIEF_MAX_BYTES)
    validate_brief(b)
    return b


if __name__ == "__main__":
    raise SystemExit("import this module; run hosts/grok/route.py --brief <file>")
