#!/usr/bin/env python3
"""Grok / xAI host adapter skeleton — wiring example, not a production router.

This module makes no model call. Real calls take the route of the decided
profile's provider. Grok profiles (provider xai) go through OpenRouter, routed
to xAI's endpoints (the owner's provider decision: no direct xAI API): task
dispatch through ``hosts/grok/dispatch.py --real-openrouter`` and calibration
runs through ``hosts/grok/calibrate66.py``. Claude profiles (provider
anthropic) go directly to Anthropic's API at https://api.anthropic.com, never
through OpenRouter (the owner's routing decision of 2026-12-06): task dispatch
only, through the same ``dispatch.py --real-openrouter`` (alias ``--real``) and
``hosts/claude-anthropic/claude_anthropic.py``. Keep the fail-closed posture:
refuse on missing qualification, unknown usage, or an exhausted budget.
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import importlib.util
import json
import math
import os
import secrets
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"
DEFAULT_POLICY = Path(__file__).resolve().parent / "host-policy.json"
POLICY_MAX_BYTES = 1024 * 1024

# Inputs the skill requires before any candidate can be eligible. This
# skeleton never invents them, and never treats a profile as eligible.
_AUTH_KEYS = ("authorization",)
_PRICE_KEYS = ("prices", "price-list", "price_list")
_ALLOWANCE_KEYS = (
    "usage-windows",
    "usage_windows",
    "remaining-allowances",
    "remaining_allowances",
    "allowances",
)
_FINGERPRINT_KEYS = (
    "evidence",
    "capability-fingerprints",
    "capability_fingerprints",
    "fingerprints",
)
_QUALIFIED_KEYS = (
    "qualified-for",
    "qualified_for",
    "qualified-at",
    "qualified_at",
)
_ISOLATION = frozenset({"none", "directory", "worktree+branch", "ephemeral-container"})


def run_policy_check() -> int:
    """Validate the canonical skill before any routing decision. A validator that cannot be started (an OSError from
    subprocess, such as EAGAIN from fork) is a failed check: an escaped diagnostic and status 1."""
    try:
        return subprocess.call([sys.executable, str(TOOLS / "validate_skills.py"), "--strict"])
    except OSError as exc:
        print(f"skill validation could not start: {shown(exc)}", flush=True)
        return 1


def supervise(command: list[str], task_id: str, state: Path, timeout: int = 30,
              repair_exit_codes: tuple[int, ...] = (), hold_fd: int | None = None) -> int:
    """Run a bounded command under the local supervisor (no model call). repair_exit_codes: opt in to the supervisor's
    --repair-exit-code, once per code (only those exits make a failed attempt repairable; host_watchdog.py). hold_fd: a
    descriptor the watchdog and its keeper keep open until the command's tree has ended (host_watchdog --hold-fd); the
    command never gets it."""
    if sys.stdout is not None:  # None with no stdout at all (pythonw, or fd 1 closed at start)
        sys.stdout.flush()  # the supervisor writes to the same stdout: what was printed before it must come out first
    hold = [] if hold_fd is None else ["--hold-fd", str(hold_fd)]
    return subprocess.call(
        [
            sys.executable,
            str(TOOLS / "host_watchdog.py"),
            "--task-id",
            task_id,
            "--state",
            str(state),
            "--timeout",
            str(timeout),
            "--cleanup-on-exit",
            *[arg for code in repair_exit_codes for arg in ("--repair-exit-code", str(code))],
            *hold,
            "--",
            *command,
        ],
        pass_fds=() if hold_fd is None else (hold_fd,),
    )


def _present(value: object) -> bool:
    # a bare boolean or number is not an authorization, fingerprint, price list or allowance, and a blank
    # string says nothing: all count as missing (fail-closed; break test of ccfa8ef, residual 3)
    if value is None or isinstance(value, (bool, int, float)):
        return False
    if isinstance(value, str) and not value.strip():
        return False
    if isinstance(value, (dict, list, tuple)) and len(value) == 0:
        return False
    return True


def _provided(value: object) -> bool:
    """A required host input: _present(), and an object or list counts only if something inside it does
    ({"x": null}, [null, " "] and {"a": {"b": false}} are missing). Inside one, a finite number is content."""
    if isinstance(value, dict):
        return any(_content(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_content(v) for v in value)
    return _present(value)


def _content(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return _provided(value)


def _has_any(obj: object, keys: tuple[str, ...]) -> bool:
    if not isinstance(obj, dict):
        return False
    return any(key in obj and _provided(obj[key]) for key in keys)


POLICY_MAX_DEPTH = 32
# Python 3.11+ (and 3.10.7+) refuse to convert integers over 4300 digits, but 3.10.0-3.10.6 have no limit:
# an explicit cap makes the loader behave the same on every supported Python. A lower limit the user sets
# (PYTHONINTMAXSTRDIGITS, -X int_max_str_digits, from 3.10.7) also applies: int() checks it after this cap, so it
# refuses shorter integers too (fail-closed).
POLICY_MAX_INT_DIGITS = 4300


class _AmbiguousJSON(ValueError):
    pass


class _UnusableValue(ValueError):
    pass


def _bounded_int(text: str) -> int:
    digits = len(text.lstrip("-"))
    if digits > POLICY_MAX_INT_DIGITS:
        raise _UnusableValue(f"an integer with {digits} digits (more than {POLICY_MAX_INT_DIGITS})")
    return int(text)


def _no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _AmbiguousJSON(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _depth(obj) -> int:
    """Nesting depth of decoded JSON, without recursion."""
    deepest, stack = 0, [(obj, 1)]
    while stack:
        node, d = stack.pop()
        deepest = max(deepest, d)
        children = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
        stack.extend((c, d + 1) for c in children if isinstance(c, (dict, list)))
    return deepest


def _close_quietly(fd: int) -> None:
    """Close fd, ignoring a failed close (the caller has a result or an exception that matters more)."""
    try:
        os.close(fd)
    except OSError:
        pass


def load_host_policy(path: Path) -> tuple[dict | None, str | None]:
    """Return (policy, None) on success, or (None, error) if unusable."""
    # One stat(), not Path.is_file(): on 3.10-3.13 is_file() returns False for ENOENT/ENOTDIR/EBADF/ELOOP and raises
    # other OSErrors (ENAMETOOLONG, EACCES on a parent), while from 3.14 it returns False for every OSError, so the
    # same unreadable path would be "unreadable" on one Python and "missing" on another.
    try:
        st = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None, f"host policy missing: {path}"
    except OSError as exc:
        return None, f"host policy unreadable: {path}: {exc}"
    except ValueError:  # an embedded NUL
        return None, f"host policy missing: {path}"
    if not stat.S_ISREG(st.st_mode):  # it exists: a directory, a device, a FIFO, a socket
        return None, f"host policy is not a regular file: {path}"
    size = st.st_size
    if size > POLICY_MAX_BYTES:
        return None, (
            f"host policy exceeds {POLICY_MAX_BYTES} bytes: {path} ({size} bytes)"
        )
    try:
        # No file object: this function alone owns fd, and the finally below is its one close, on every path. The
        # open is inside the try, so an exception or interrupt on any later line still reaches that close; fd stays
        # -1 until os.open() has returned, so nothing unacquired is closed. `quiet` says whether a failed close is
        # ignored: it is, unless the policy was read in full and within the bound, because an early result (not a
        # regular file, would block, too large) or an exception in flight matters more than a close that fails too
        # (EIO on a network or FUSE file system); after a full read, a failed close is reported (as unreadable,
        # below). Not closed: an interrupt handled between os.open() returning and the store into fd, or inside the
        # finally before its close runs, leaks the descriptor (pure Python cannot close those windows; the CLI exits
        # on the interrupt and the OS reclaims it).
        fd, quiet = -1, True
        try:
            # O_NONBLOCK: if the path became a FIFO after the checks above, open() must not wait for a writer. The
            # descriptor's own fstat() then decides whether this is a regular file.
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None, f"host policy is not a regular file: {path}"
            chunks, left = [], POLICY_MAX_BYTES + 1  # stat() above can be stale: never read past the bound
            while left:
                chunk = os.read(fd, left)
                if not chunk:
                    break
                chunks.append(chunk)
                left -= len(chunk)
            raw = b"".join(chunks)
            if len(raw) > POLICY_MAX_BYTES:  # grew past the bound after stat(): a refusal, like the early results
                return None, f"host policy exceeds {POLICY_MAX_BYTES} bytes: {path}"
            quiet = False
        except BlockingIOError:  # O_NONBLOCK: an open (Linux: a write lease held elsewhere) or a read (a FUSE or /proc
            # file) that would have to wait
            return None, f"host policy unreadable: {path}: the open or read would block"
        finally:
            if fd >= 0:
                if quiet:
                    _close_quietly(fd)
                else:
                    os.close(fd)
        policy = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys,
                            parse_int=_bounded_int)
    except OSError as exc:
        return None, f"host policy unreadable: {path}: {exc}"
    except UnicodeError as exc:
        return None, f"host policy is not valid UTF-8: {path}: {exc}"
    except RecursionError as exc:
        return None, f"host policy is too deeply nested: {path}: {exc}"
    except json.JSONDecodeError as exc:
        return None, f"host policy is not valid JSON: {path}: {exc}"
    except _AmbiguousJSON as exc:
        return None, f"host policy is ambiguous: {path}: {exc}"
    except ValueError as exc:  # e.g. an integer longer than sys.get_int_max_str_digits()
        return None, f"host policy has an unusable value: {path}: {exc}"
    if _depth(policy) > POLICY_MAX_DEPTH:
        return None, f"host policy is too deeply nested (more than {POLICY_MAX_DEPTH} levels): {path}"
    try:  # a lone surrogate escape ("\ud800") decodes, but cannot be printed or hashed as UTF-8 later
        json.dumps(policy, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return None, f"host policy has an unusable value: a lone surrogate escape (not encodable as UTF-8): {path}"
    if not isinstance(policy, dict):
        return None, f"host policy must be a JSON object: {path}"
    return policy, None


def missing_host_inputs(policy: dict) -> list[str]:
    """List required skill inputs this policy does not actually provide."""
    missing: list[str] = []
    if not _has_any(policy, _AUTH_KEYS):
        missing.append("authorization")
    if not _has_any(policy, _PRICE_KEYS):
        missing.append("prices")
    if not _has_any(policy, _ALLOWANCE_KEYS):
        missing.append("remaining allowances")
    profiles = policy.get("profiles")
    has_fingerprint = False
    if isinstance(profiles, list):
        for profile in profiles:
            if isinstance(profile, dict) and _has_any(profile, _FINGERPRINT_KEYS) and _has_any(profile, _QUALIFIED_KEYS):
                has_fingerprint = True
                break
    if not has_fingerprint:
        missing.append("capability fingerprints")
    return missing


def assess_policy(policy: dict) -> dict:
    """Fail-closed assessment. No profile is eligible in this skeleton."""
    missing = missing_host_inputs(policy)
    candidates = []
    raw_profiles = policy.get("profiles")
    profiles = raw_profiles if isinstance(raw_profiles, list) else []
    # profiles that are there but cannot be assessed are said to be there, not reported as "none listed"
    if "profiles" in policy and not isinstance(raw_profiles, list):  # an explicit null too: the policy names the field
        profile_problem = "profiles is not a list; not assessed"
    else:
        skipped = sum(1 for p in profiles if not isinstance(p, dict))
        profile_problem = (None if not skipped else "1 listed profile entry is not an object; not assessed"
                           if skipped == 1 else f"{skipped} listed profile entries are not objects; not assessed")
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        reasons = []
        if missing:
            reasons.append("missing required host inputs: " + ", ".join(missing))
        else:
            reasons.append(
                "this skeleton does not apply Gates 1-5 or authorize a dispatch"
            )
        notes = profile.get("notes")
        if _present(notes):
            reasons.append("profile notes: " + str(notes))
        candidates.append({
            # an id is reported as given (4 is an id); only a missing or blank one is unknown
            "id": str(profile["id"]) if profile.get("id") is not None and str(profile["id"]).strip() else "unknown",
            "eligible": False,
            "reason": "; ".join(reasons),
        })
    notes = policy.get("notes")
    isolation = policy.get("isolation_lower_bound")
    isolation_floor = isolation if isinstance(isolation, str) and isolation in _ISOLATION else None
    return {
        "host": policy.get("host"),
        "missing": missing,
        "template": isinstance(notes, str) and "template" in notes.lower(),
        "notes": notes,
        # This skeleton has no user-request provenance (spec-v2.md §8.2 / §11).
        "human_gate": "none",
        # Isolation is the decision's task minimum (spec-v2.md §6 / §9). There
        # is no brief and the route is blocked, so the decision value is none.
        # The host's configured floor is reported separately, not as Isolation.
        "isolation_lower_bound": "none",
        "isolation_floor": isolation_floor,
        "profile_problem": profile_problem,
        "candidates": candidates,
        "route": "blocked",
        "advisory": True,
        "first_failing_gate_line": first_failing_gate_line(policy, None),
    }



def shown(value: object) -> str:
    """A policy-controlled value as one inert line of text: every character that is not printable (newlines,
    tabs, terminal escape sequences, Unicode line or paragraph separators, format characters) is written as its
    escape, so policy content can never start a line of its own or forge a decision field."""
    text = str(value)
    # the backslash itself is escaped too, so a literal "\\n" in policy text never reads like an escaped newline
    return "".join("\\\\" if ch == "\\" else ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii")
                   for ch in text)


def quoted(value: object) -> str:
    """shown() in double quotes, with a double quote inside escaped: a policy-controlled name cannot run into the
    fixed text around it (an id "x is eligible. Dispatch to y" stays one visibly quoted name)."""
    return '"' + shown(value).replace('"', '\\"') + '"'


def ineligible_closing_line(profile_ids: list[str]) -> str:
    """Fail-closed closing line from the profiles actually assessed."""
    if not profile_ids:
        return "No dispatch. No profile is eligible."
    profile_ids = [quoted(pid) for pid in profile_ids]
    if len(profile_ids) == 1:
        return f"No dispatch. {profile_ids[0]} is not eligible."
    if len(profile_ids) == 2:
        return f"No dispatch. {profile_ids[0]} and {profile_ids[1]} are not eligible."
    return f"No dispatch. {', '.join(profile_ids[:-1])}, and {profile_ids[-1]} are not eligible."



def first_failing_gate_line(policy: dict | None, policy_error: str | None = None) -> str:
    """The first failing gate, only where this skeleton can establish it. It does not apply Gates 1-5.

    Spec order (SKILL.md / spec-v2.md §4) is Gate 1, then 2, then 3. A missing or invalid policy, or one with no
    authorization at all, fails Gate 1, and Gate 1 is first. Anything else cannot be placed: a present authorization
    or fingerprint is not shown to be valid (so Gates 1 and 2 are not established), and without a task brief there
    is no acceptance contract (Gate 3). The line then says the first failing gate is not determined, and names the
    gate that certainly fails: Gate 2 when no fingerprints are present, otherwise Gate 3. The missing inputs are
    listed in the "Host policy:" block, not on this line.
    There is no FirstFailingGate key in the §9 decision block; this is a reason line after it.
    """
    note = " (presence check only; this skeleton does not apply Gates 1-5)"
    if policy_error or policy is None:
        return "FirstFailingGate:  Gate 1 (permissions/privacy): host policy is missing or invalid" + note
    missing = missing_host_inputs(policy)
    if "authorization" in missing:
        return "FirstFailingGate:  Gate 1 (permissions/privacy): no authorization in host policy" + note
    head = "FirstFailingGate:  not determined (presence check only; this skeleton does not apply Gates 1-5): "
    if "capability fingerprints" in missing:
        return (head + "Gate 2 (capabilities) fails: no capability fingerprints in host policy; "
                "Gate 1 is not established (authorization is present but not validated)")
    return (head + "Gate 3 (verification) fails: no task brief, so no acceptance contract or verification "
            "check is defined before start; Gates 1-2 are not established (their inputs are present but not validated)")


def print_assessment(assessment: dict | None, policy_error: str | None) -> None:
    print("Host policy:")
    if policy_error:
        print(f"  error: {shown(policy_error)}")
        print("Difficulty:        high-or-ambiguous")
        print("Route:             blocked")
        print("Profile:           none — blocked")
        print("Isolation:         none")
        print("IsolationReason:   host policy is missing or invalid; isolation is unused")
        print("Owner:             none")
        print("HumanGate:         none")
        print("NestedAllowed:     no")
        print("MaxNestingDepth:   0")
        print("Reservations:      unknown/blocked")
        print("Calls:             unknown / unknown")
        print("Deadline:          unknown")
        print("Uncertainty:       host policy is missing or invalid; no task brief provided")
        print("Advisory: recommendation only — no dispatch performed or claimed")
        print(ineligible_closing_line([]))
        print(first_failing_gate_line(None, policy_error))
        print("Execution blocker: host policy is missing or invalid.")
        return

    assert assessment is not None
    print(f"  host: {shown(assessment.get('host'))}")
    if _present(assessment.get("notes")):
        print(f"  notes: {shown(assessment['notes'])}")
    missing = list(assessment["missing"])
    if missing:
        print("  missing required host inputs: " + ", ".join(missing))
    if assessment.get("template"):
        print("  this file is a template only")
    if assessment.get("isolation_floor"):
        print(f"  host isolation floor: {shown(assessment['isolation_floor'])}")
    for candidate in assessment["candidates"]:
        print(f"  candidate {quoted(candidate['id'])}: not eligible — {shown(candidate['reason'])}")
    if assessment.get("profile_problem"):
        print(f"  {assessment['profile_problem']}")
    if not assessment["candidates"]:
        print("  none are eligible" if assessment.get("profile_problem") else "  no profiles listed; none are eligible")

    print("Difficulty:        high-or-ambiguous")
    print("Route:             blocked")
    print("Profile:           none — blocked")
    print("Isolation:         none")
    print("IsolationReason:   no eligible candidate and no task brief; isolation is unused")
    print("Owner:             none")
    print("HumanGate:         none")
    print("NestedAllowed:     no")
    print("MaxNestingDepth:   0")
    print("Reservations:      unknown/blocked")
    print("Calls:             unknown / unknown")
    print("Deadline:          unknown")
    uncertainty = list(missing) if missing else [
        "this skeleton does not apply Gates 1-5 or authorize a dispatch"
    ]
    uncertainty.append("no task brief provided")
    print("Uncertainty:       " + "; ".join(uncertainty))
    print("Advisory: recommendation only — no dispatch performed or claimed")
    print(ineligible_closing_line([c["id"] for c in assessment["candidates"]]))
    print(assessment["first_failing_gate_line"])


def run_supervise_demo() -> int:
    print("Supervise demo (local host_watchdog only; not a model dispatch):")
    try:
        with tempfile.TemporaryDirectory(prefix="grok-supervise-demo-") as directory:
            state = Path(directory) / "state.json"
            rc = supervise(
                [sys.executable, "-c", "print('ok')"],
                "grok-supervise-demo",
                state,
                timeout=30,
            )
            if rc == 0:  # host_watchdog returns 0 for a completed command whatever its exit cleanup could verify
                print("  supervise rc=0 (the command completed; host_watchdog's \"after the command exited\" line "
                      "on stderr says whether its cleanup was verified)")
            else:
                print(f"  supervise rc={rc}")
            return rc
    except OSError as exc:  # no temporary directory (ENOSPC, unwritable), no supervisor process, or a failed cleanup
        print(f"  supervise demo could not run or clean up: {shown(exc)}")
        return 1


def _brief_module():
    spec = importlib.util.spec_from_file_location("grok_brief_route", Path(__file__).resolve().parent / "brief_route.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _keep(path: Path, data: bytes, made: list) -> str | None:
    """`data` in `path`, whole or not at all, for this user alone. What stands there already is never written over or
    through: it is that regular file, or the reason returned says that it is not. An OSError is the caller's."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        # not tempfile's: it makes the path absolute as text, where <link>/.. is another folder than the system's
        part = path.with_name(f".{secrets.token_hex(8)}.part")
        made.append((part, None))       # each before it is there, so that an interrupt finds it in `made`
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except OSError:
            made.pop()
            raise
        with open(fd, "wb") as f:
            if os.name != "nt":
                with contextlib.suppress(OSError):
                    os.fchmod(fd, 0o600)    # a umask of 0777 would shut it for the next run too
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if path.name != ".gitignore":
            made.append((path, os.lstat(part)))
        os.replace(part, path)          # another run at the same time puts the same content there
        made.remove((part, None))
        return None
    if stat.S_ISREG(st.st_mode) and st.st_size == len(data) and path.read_bytes() == data:
        return None
    return f"{path} is not the file that belongs there; it is left as it is: move it away, then decide again"


def take_back(made: list) -> list[str]:
    """Take away the inputs that this run kept for a decision that is not written, unless another run has put its own
    there since. Returns what could not be taken away. The folder and its .gitignore stay: they are not private, and
    another run may have seen them there and be about to put its inputs beside them."""
    left = []
    for path, mine in made:
        try:
            if mine is None or os.path.samestat(os.lstat(path), mine):
                path.unlink()
        except FileNotFoundError:
            pass
        except Exception as exc:        # whatever it is, the next file has its turn
            left.append(f"  error: {path} cannot be taken away again ({type(exc).__name__}: {getattr(exc, 'strerror', None) or exc}); "
                        "it may hold the brief and the policy: delete it")
    return left


def keep_inputs(br, brief: dict, policy: dict, dec: dict, decision_out: Path, made: list) -> str | None:
    """Keep what the decision was made from beside it, in <decision file>.inputs/<decision-sha256>.json: the decision
    holds only the hashes of its brief and policy, and brief_route.decide() on the two gives the same decision again.
    Returns why that failed, or None. The files it makes are added to `made`, for take_back().

    A brief can describe private work, so what is written is held closer than the decision file: the folder and the files
    are for this user alone (POSIX), and the folder's own .gitignore, which is there first, ignores all of it, itself
    included, so `git add -A` stages none of it wherever the decision file is."""
    folder = decision_out.with_name(decision_out.name + ".inputs")
    data = (br.canonical({"brief": brief, "policy": policy}) + "\n").encode("utf-8")
    try:
        with contextlib.suppress(FileExistsError):
            folder.mkdir(mode=0o700)
        mode = os.lstat(folder).st_mode
        if not stat.S_ISDIR(mode):
            return f"{folder} is a link or a file, not a folder; it is left as it is: move it away, then decide again"
        if os.name != "nt" and mode & 0o777 != 0o700:   # open to others, or shut for its owner too (a umask of 0177)
            with contextlib.suppress(OSError):      # a file system without such rights; the files are 0600 all the same
                os.chmod(folder, 0o700)
        return (_keep(folder / ".gitignore", b"*\n", made)
                or _keep(folder / f"{dec['decision-sha256']}.json", data, made))
    except OSError as exc:
        return f"{type(exc).__name__}: {exc.strerror or exc}"


def why_nothing_beside(path: Path) -> str | None:
    """None where `path` is a file, or a file to be made, with a folder that something can be kept in; else why not. A
    descriptor (/dev/stdout, /dev/fd/3, /proc/self/fd/1) or a device is no such file, also where it is redirected to a
    file, or where a link of one's own leads to it: every link on the way is looked at, not only what the last one ends
    at. How many links may be followed is the system's to say (run_brief asks it first), so none are counted here."""
    seen = set()
    try:
        while path not in seen:         # else a circle
            seen.add(path)
            folder = os.path.realpath(path.parent)
            if folder.split(os.sep)[:2] in (["", "dev"], ["", "proc"]):
                return "the decision goes to a place under /dev or /proc"
            path = Path(folder, path.name)
            if not path.is_symlink():
                if path.is_file() or not os.path.lexists(path):
                    return None
                break
            path = Path(folder, os.readlink(path))
    except OSError as exc:              # the current folder was deleted, or one on the way may not be searched
        return f"the decision's folder cannot be worked out ({type(exc).__name__}: {exc.strerror or exc})"
    return "the decision does not go to an ordinary file"


def _is_whole(path: Path, data: bytes) -> bool:
    """Whether `path` holds `data`. It is asked after an interrupt, before the inputs are taken away, so it reads no more
    than it needs of what may be another, big file, and whatever goes wrong here means no: nothing may skip the rest. A
    file that may not be read, as one just written under a umask of 0777, is judged by its size."""
    try:
        try:
            with open(path, "rb") as f:
                return f.read(len(data) + 1) == data
        except PermissionError:
            return os.stat(path).st_size == len(data)
    except BaseException:
        return False


def run_brief(policy: dict, brief_path: Path, decision_out: Path | None) -> int:
    """Brief-aware decision. A missing or malformed brief is blocked at Gate 1 and exits 1."""
    br = _brief_module()
    print("Task brief:")
    try:
        brief = br.load_brief(brief_path)
    except br.BriefError as exc:
        print(br.shown(f"  error: {exc}"))
        for line in br.decision_lines(br.blocked_for_brief_error(str(exc))):
            print(line)
        print(ineligible_closing_line([]))
        return 1
    print(br.shown(f"  task: {brief['taskId']} (category {brief['category']}), workspace {brief['workspace']}"))
    dec = br.decide(brief, policy)
    for line in br.decision_lines(dec):
        print(line)
    if dec["route"] == "blocked":
        print(ineligible_closing_line(list(dec["candidates"])))  # it escapes each id itself (shown once, not twice)
    elif decision_out is not None:
        # the bytes checked are the bytes written: write_text() would translate "\n" to "\r\n" on Windows
        data = br.decision_bytes(dec)
        if len(data) > br.DECISION_MAX_BYTES:  # unreachable: decide() blocks such a decision; kept as a backstop
            print(f"  error: the decision exceeds {br.DECISION_MAX_BYTES} bytes; not written")
            return 1
        try:
            os.stat(decision_out)
        except OSError as exc:
            if exc.errno == errno.ELOOP:    # a circle, or more links than the system follows: before anything is kept
                print(br.shown(f"  error: the decision cannot be written ({type(exc).__name__}: {exc.strerror}): {decision_out}"))
                return 1
        made: list = []
        refused, left = None, []
        try:
            try:
                nowhere = why_nothing_beside(decision_out)
                why = None if nowhere else keep_inputs(br, brief, policy, dec, decision_out, made)
                if why:
                    refused = f"the decision's inputs cannot be kept ({why}); the decision is not written"
                else:
                    decision_out.write_bytes(data)
            except OSError as exc:
                refused = f"the decision cannot be written ({type(exc).__name__}: {exc.strerror or exc}): {decision_out}"
            if refused:
                left = take_back(made)
        except BaseException:           # an interrupt: a decision that is there whole keeps its inputs, no part of them
            if made:
                whole = _is_whole(decision_out, data)
                left = take_back([(path, mine) for path, mine in made if mine is None or not whole])    # before a word is said
                with contextlib.suppress(Exception):
                    for line in left:
                        print(br.shown(line))
            raise
        if refused:
            for line in (f"  error: {refused}", *left):
                print(br.shown(line))
            return 1
        kept = (f"Inputs not kept: {nowhere}" if nowhere else
                f"Inputs kept: {decision_out}.inputs/{dec['decision-sha256']}.json (the brief and the policy)")
        print(f"Decision written: {decision_out}")
        print(br.shown(kept))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Grok / xAI host adapter skeleton (no model calls)."
    )
    parser.add_argument(
        "--policy",
        type=Path,
        default=DEFAULT_POLICY,
        help="path to host-policy.json (default: this adapter's host-policy.json)",
    )
    parser.add_argument(
        "--supervise-demo",
        action="store_true",
        help="run a harmless local command under tools/host_watchdog.py (no model call)",
    )
    parser.add_argument(
        "--brief",
        type=Path,
        help="task brief JSON: walk Gates 1-5 for this task (hosts/grok/brief_route.py)",
    )
    parser.add_argument(
        "--decision-out",
        type=Path,
        help="with --brief: write the bound decision JSON here, only when the route is not blocked",
    )
    args = parser.parse_args(argv)
    if args.decision_out is not None and args.brief is None:
        parser.error("--decision-out requires --brief")

    # Printed text can hold characters the stdout encoding lacks (a piped stdout on Windows without PYTHONUTF8 uses
    # the ANSI code page, such as cp1252 or cp932): write those as escapes instead of failing in the middle of the
    # decision block. That applies to the fixed text too: on cp932 the em dash in "none — blocked" prints as \u2014.
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="backslashreplace")

    print("Grok / xAI host adapter skeleton.", flush=True)
    print("No model call here; real calls: Grok through OpenRouter (dispatch.py --real-openrouter for tasks, "
          "calibrate66.py for calibration), Claude directly to api.anthropic.com (dispatch.py --real-openrouter).",
          flush=True)
    print("Policy check:", flush=True)
    check_rc = run_policy_check()

    policy, error = load_host_policy(args.policy)
    if policy is not None and args.brief is not None:
        policy_rc = run_brief(policy, args.brief, args.decision_out)
    elif policy is not None:
        print_assessment(assess_policy(policy), None)
        policy_rc = 0
    else:
        print_assessment(None, error)
        policy_rc = 1

    supervise_rc = 0
    if args.supervise_demo:
        supervise_rc = run_supervise_demo()

    if check_rc != 0:
        return check_rc
    if policy_rc != 0:
        return policy_rc
    if supervise_rc != 0:
        return supervise_rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
