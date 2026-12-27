#!/usr/bin/env python3
"""Autonomous host supervisor with optional, explicitly requested HITL.

Default: run the command, allow one same-profile repair total (R01/R02/R03),
and stop with a redacted `blocked` package on timeouts, exhausted limits,
no progress, or safety violations. No approval question or human action menu
is emitted unless the host passes --human-requested from a user request.
A requested human gate does not waive permissions, budgets, or verification.

Exit codes: 0 command succeeded; 1 one repair granted; 2 terminal stop
(blocked by default, needs-human when requested); 3 invalid configuration.
A message that cannot be written (a closed pipe, a full disk) never changes them,
and no error does that this file does not expect: 3 when nothing was launched,
2 once the command may have run. 1 is only ever a repair grant.
The supervisor returns one attempt at a time; the host consumes the repair
grant, collects acceptance evidence, and supplies current cash/call totals.

One supervisor per task (ADR-0005): an invocation holds an OS lock on
<state>.lock for its whole run, and a second one for the same state exits 3
without launching. Before it launches, the supervisor records the attempt as
`in_flight` in the state, and clears it in the same write that records the
attempt's outcome. A state that still says `in_flight` when its lock is free
belongs to a supervisor that stopped mid-attempt (killed, crashed, a lost
machine): the attempt's outcome is unknown, so the task stops with a terminal
"supervisor interrupted" reason instead of running the command again.
"""
from __future__ import annotations

import argparse
import codecs
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
import traceback
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    try:
        from redact_text import redact
    except ImportError:
        from tools.redact_text import redact
    try:
        import host_execution
    except ImportError:
        from tools import host_execution
except Exception as _e:  # an incomplete copy of tools/: as a script never a traceback's exit 1, which grants a repair
    if __name__ != "__main__":
        raise
    try:
        os.write(2, f"host_watchdog: FAIL-CLOSED — an incomplete copy of tools/ ({_e}); nothing launched\n".encode())
    finally:
        os._exit(3)

REPAIR_ALLOWANCE_DEFAULT = 1  # plan R01/R02/R03, tightened HITL §9.1: one total
ACTIONS = ["Approve", "Guide", "Take over", "Abort"]


def sanitize(value):
    if isinstance(value, str):
        return redact(value)[0]
    if isinstance(value, dict):
        return {sanitize(k): sanitize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    return value


def _console_errors(err):
    """Encode error handler for a console line: a surrogate escape (U+DC80..U+DCFF, how Python on POSIX holds a byte of
    a path or argument that the locale cannot decode) becomes that byte again, and any other character the console
    cannot hold becomes a backslash escape (\\u2014)."""
    if not isinstance(err, UnicodeEncodeError):
        raise err
    ch = err.object[err.start]
    # POSIX only: Windows names files in UTF-16 (its filesystem errors are surrogatepass, PEP 529), so a lone
    # U+DC80..U+DCFF there is a code unit of the name, not an escaped byte, and is escaped like any other character
    if os.name != "nt" and 0xDC80 <= ord(ch) <= 0xDCFF:
        return bytes([ord(ch) - 0xDC00]), err.start + 1
    return ascii(ch)[1:-1], err.start + 1


codecs.register_error("host_watchdog.console", _console_errors)


def safe_print(value, *, file=None):
    """print() of a redacted line that cannot crash on the console's encoding and does not mangle what it is given.

    A line the stream can hold prints unchanged, so a UTF-8 console sees no change. Under an ASCII locale with Python's
    UTF-8 mode off (LC_ALL=C, PYTHONUTF8=0) stdout raised UnicodeEncodeError on an em dash, and stderr (Python's fixed
    backslashreplace) printed a non-ASCII path given on the command line as \\udcXX escapes, a name that is not the
    file's. Such a line is written to the stream's bytes: the path's own bytes, and backslash escapes for the rest.
    Whether the stream can hold the line is asked of its own encoding with errors="strict", so a lone surrogate never
    passes as printable, under UTF-8 either. The text layer is flushed before the bytes are written and the bytes after,
    so the lines stay in order on a pipe. A stream with an encoding but no bytes underneath (a wrapper) gets the line
    with backslash escapes for all it cannot hold; one with no encoding (StringIO) or none at all (sys.stdout is None
    under pythonw) is printed to as before."""
    stream = sys.stdout if file is None else file
    text = sanitize(str(value))
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, "strict")
        except (UnicodeEncodeError, LookupError):
            buffer = getattr(stream, "buffer", None)
            try:
                if buffer is not None:
                    line = text + "\n"
                    if os.name == "nt":  # what the text layer would have done: sys.stdout and sys.stderr write \r\n
                        line = line.replace("\n", os.linesep)
                    data = line.encode(encoding, "host_watchdog.console")
                    stream.flush()
                    buffer.write(data)
                    buffer.flush()
                    return
                text = text.encode(encoding, "backslashreplace").decode(encoding)
            except LookupError:  # an encoding Python does not know: ASCII escapes are safe for any console
                text = text.encode("ascii", "backslashreplace").decode("ascii")
    print(text, file=stream)


# ---------------------------------------------------------------- pure policy

def timed_out(*, started: float, now: float, limit_s: float) -> bool:
    """True when the wall-clock budget is exhausted. Equality expires (strictly-before)."""
    return (now - started) >= limit_s


def repair_allowed(*, repairs_used: int, allowance: int = REPAIR_ALLOWANCE_DEFAULT) -> bool:
    return 0 <= repairs_used < min(allowance, REPAIR_ALLOWANCE_DEFAULT)


def no_progress_reason(prev: dict[str, Any] | None, curr: dict[str, Any]) -> str | None:
    """Why `curr` shows no progress over `prev`, or None when progress exists.

    Both records may carry: failing_tests (list), diff_hash (str, "" = no changes),
    error (str, normalized error message). Any single signal fires — a loop that
    repeats the same failure in any dimension is still a loop.
    """
    if prev is None:
        return None
    if prev.get("failing_tests") and prev.get("failing_tests") == curr.get("failing_tests"):
        return "same failing tests after repair attempt"
    pe, ce = (prev.get("error") or ""), (curr.get("error") or "")
    if pe and pe == ce:
        return "repeated identical error message"
    pd, cd = (prev.get("diff_hash") or ""), (curr.get("diff_hash") or "")
    if pd and pd == cd:
        return "no meaningful file changes between attempts"
    if not cd:
        return "no meaningful file changes between attempts"
    return None


def decide(*, repairs_used: int, allowance: int, prev: dict | None, curr: dict,
           calls_used: int, calls_limit: int | None, cash_spent: float,
           cash_cap: float | None, gate_raised: bool = False,
           nongoal_violation: str = "", high_risk: str = "",
           human_requested: bool = False) -> tuple[str, str]:
    """(verdict, reason): repair, blocked, or explicitly requested needs-human.

    Called when the latest attempt FAILED. Success is recorded by the runner, not
    here. Order matters: safety signals first, then ceilings, then progress, then
    the repair allowance — a high-risk signal escalates even when a repair is free.
    """
    stop = "needs-human" if human_requested else "blocked"
    if high_risk:
        return stop, f"high-risk signal: {high_risk}"
    if nongoal_violation:
        return stop, f"non-goal/forbidden-path violation: {nongoal_violation}"
    if gate_raised:
        return stop, "Holdshort re-evaluation raised HumanGate"
    if calls_limit is not None and calls_used >= calls_limit:
        return stop, f"call limit exhausted: {calls_used}/{calls_limit}"
    if cash_cap is not None and cash_spent >= cash_cap:
        return stop, f"cash ceiling exhausted: {cash_spent} >= {cash_cap}"
    np_reason = no_progress_reason(prev, curr)
    if np_reason is not None:
        return stop, f"no progress: {np_reason}"
    if not repair_allowed(repairs_used=repairs_used, allowance=allowance):
        return stop, (
            f"repair allowance exhausted ({repairs_used}/{allowance} total per task; "
            "plan R01/R02/R03 — a further cycle needs a fresh authorized task)")
    return "repair", "one repair remains within the single-repair allowance"


# ---------------------------------------------------------------- state + package

def _nonnegative_integer(value: Any) -> bool:
    return type(value) is int and value >= 0


def _nonnegative_finite(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def timeout_problem(timeout: Any) -> str | None:
    """The --timeout refusal: a duration that is not a finite, positive number, or one longer than the executor can
    wait out (host_execution.TIMEOUT_MAX_S). Shared with dispatchers that check before they commit to a run
    (hosts/grok/dispatch.py supervisor_problem)."""
    try:
        ok = math.isfinite(timeout) and timeout > 0
    except (TypeError, OverflowError):  # OverflowError: an int outside float range (main's own value is a float)
        ok = False
    if not ok:
        return "--timeout must be > 0"
    if timeout > host_execution.TIMEOUT_MAX_S:
        return (f"--timeout must be at most {host_execution.TIMEOUT_MAX_S} seconds (about 49.7 days): the longest wait "
                "the executor can make on every platform")
    return None


def repair_exhausted(state: dict, allowance: int) -> bool:
    """True when the last attempt failed and no repair is left or pending: the supervisor then stops without
    launching. Shared with dispatchers that check before they commit to a run."""
    return (bool(state.get("history")) and state["history"][-1].get("outcome") == "failed"
            and state["repairs_used"] >= allowance and not state.get("repair_pending", False))


def _validate_state(doc: Any, task_id: str) -> None:
    """Validate persisted authority before it can authorize another command.

    Older complete states may omit the optional terminal/repair flags. Missing
    identity or counters, including an existing empty object, are not a new task:
    their bytes must be preserved for host reconciliation rather than reset.
    """
    if not isinstance(doc, dict) or doc.get("task_id") != task_id:
        raise ValueError("state must identify the requested task (never reuse across tasks)")
    for field in ("attempts", "repairs_used"):
        if not _nonnegative_integer(doc.get(field)):
            raise ValueError(f"{field} must be a nonnegative integer")
    if doc["repairs_used"] > REPAIR_ALLOWANCE_DEFAULT:
        raise ValueError("repairs_used exceeds the single-repair allowance")
    history = doc.get("history")
    if not isinstance(history, list) or doc["attempts"] != len(history):
        raise ValueError("history must contain exactly one record per attempt")
    failed = 0
    for record in history:
        if not isinstance(record, dict) or record.get("outcome") not in ("success", "failed", "timeout"):
            raise ValueError("history contains an invalid attempt record")
        if not all(_nonnegative_finite(record.get(field)) for field in ("ts", "elapsed_s")):
            raise ValueError("history timestamps and durations must be finite and nonnegative")
        if not isinstance(record.get("log_tail"), str):
            raise ValueError("history log_tail must be a string")
        if record["outcome"] == "failed":
            failed += 1
            tests = record.get("failing_tests")
            if (not isinstance(tests, list) or not all(isinstance(test, str) for test in tests)
                    or not isinstance(record.get("diff_hash"), str)
                    or not isinstance(record.get("error"), str)):
                raise ValueError("failed history records must contain typed progress signals")
    if doc["repairs_used"] > failed:
        raise ValueError("repair counter is inconsistent with attempt history")
    if "repair_pending" in doc and type(doc["repair_pending"]) is not bool:
        raise ValueError("repair_pending must be a boolean")
    if "terminal_reason" in doc and (
            not isinstance(doc["terminal_reason"], str) or not doc["terminal_reason"].strip()):
        raise ValueError("terminal_reason must be a nonempty string")
    if failed and doc["repairs_used"] == 0 and (
            "terminal_reason" not in doc or history[-1]["outcome"] != "failed" or failed != 1):
        raise ValueError("failed attempts without a consumed repair must be terminal")
    if any(record["outcome"] == "timeout" for record in history) and (
            "terminal_reason" not in doc or history[-1]["outcome"] != "timeout"
            or any(record["outcome"] == "timeout" for record in history[:-1])):
        raise ValueError("a timeout must be the terminal attempt")
    if doc.get("repair_pending") and (
            doc["repairs_used"] != 1 or failed != 1 or not history or history[-1]["outcome"] != "failed"
            or "terminal_reason" in doc):
        raise ValueError("pending repair is inconsistent with counters or terminal state")
    if "in_flight" in doc:
        flight = doc["in_flight"]
        if (not isinstance(flight, dict) or set(flight) != {"started", "pid"}
                or not _nonnegative_finite(flight["started"]) or type(flight["pid"]) is not int or flight["pid"] < 1):
            raise ValueError("in_flight must be {started: a finite nonnegative time, pid: a positive integer}")
        if "terminal_reason" in doc or doc.get("repair_pending"):
            raise ValueError("an attempt in flight is inconsistent with a terminal or pending-repair state")


def _unique_state_object(pairs):
    doc = {}
    for key, value in pairs:
        if key in doc:
            raise ValueError(f"duplicate state field: {key}")
        doc[key] = value
    return doc


def _absent(e: OSError) -> bool:
    """Whether e says that nothing is at a path, and not only that the system could not look (EACCES, EIO, ESTALE)."""
    return (e.errno in (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG, errno.ELOOP)
            or getattr(e, "winerror", None) in (123, 1921))  # Windows: no valid name; a link that leads nowhere


def _may_exist(path) -> bool:
    """os.path.lexists, except that a path the system could not look up counts as there. lexists says no for it, and so
    does Path.exists from Python 3.14: a state would be taken for a new task's (the class of GPT's P2 on 013ccb1d)."""
    try:
        os.lstat(path)
    except OSError as e:
        return not _absent(e)
    return True


def load_state(path: Path, task_id: str) -> dict[str, Any]:
    if not _may_exist(path):
        return {"task_id": task_id, "attempts": 0, "repairs_used": 0, "history": []}
    try:
        doc = json.loads(_read_regular_text(path), object_pairs_hook=_unique_state_object)
        _validate_state(doc, task_id)
    except Exception as e:
        raise SystemExit(f"host_watchdog: FAIL-CLOSED — state file {path} invalid ({e}); "
                         "preserved for host reconciliation")
    return doc


def _read_regular_text(path, max_bytes: int | None = None) -> str:
    """The text of the regular file at path, as read_text reads it, but opened without blocking and checked through
    the descriptor it opened: a FIFO there is an OSError, not a wait for a writer (GPT on 1d5ac28, F3). A file larger than
    max_bytes is a ValueError, unread."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode):
            raise OSError(f"{path} is not a regular file")
        if max_bytes is not None and found.st_size > max_bytes:
            raise ValueError(f"{path} is larger than {max_bytes} bytes")
        f = os.fdopen(fd, "r", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with f:
        return f.read()


SIBLING_PREFIX, SIBLING_HEX, SIBLING_SUFFIX = ".hs-", 16, ".tmp"  # _new_sibling's names: prefix, 16 hex, suffix
NAME_MAX = 255  # bytes in one file name where the directory does not say (ext4, APFS; NTFS: 255 UTF-16 units)


def _attempt(step) -> BaseException | None:
    """Run one cleanup step once: what it raised, or None. Cleanups run in a row through this, each attempted whatever
    the others raised, and the caller raises what must not be swallowed after all of them (GPT on c5e4566, F6: a close
    that failed, or an interruption during a flush, skipped the removal after it)."""
    try:
        step()
    except BaseException as e:  # an interruption too: raised by the caller once every cleanup was attempted
        return e
    return None


def _sibling_name(path: Path) -> Path:
    return path.with_name(f"{SIBLING_PREFIX}{os.urandom(SIBLING_HEX // 2).hex()}{SIBLING_SUFFIX}")


def _open_windows(path: Path, access: int, disposition: int, attributes: int, fd_flags: int, *,
                  owner_only: bool = False) -> int:
    """Windows: CreateFileW, as a descriptor that no child inherits, for what os.open cannot ask for: opening a link
    itself (attributes), or, with owner_only, a security descriptor for a file this call creates. That one makes this
    process's user the owner and the only one with access, and inherits nothing from the directory. An OSError where
    anything fails: a file is never made without the descriptor asked for."""
    import ctypes
    import msvcrt
    from ctypes import wintypes as w
    k32, adv = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    ref, void = ctypes.byref, ctypes.c_void_p

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", void), ("inherit", w.BOOL)]

    k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(SecurityAttributes), w.DWORD, w.DWORD, w.HANDLE]
    k32.CreateFileW.restype = k32.GetCurrentProcess.restype = w.HANDLE
    k32.GetCurrentProcess.argtypes = []
    k32.CloseHandle.argtypes, k32.LocalFree.argtypes, k32.LocalFree.restype = [w.HANDLE], [void], void
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, void, w.DWORD, ctypes.POINTER(w.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [void, ctypes.POINTER(void)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(void), void]

    def failed() -> OSError:
        code = ctypes.get_last_error()
        return OSError(0, ctypes.FormatError(code).strip(), str(path), code)  # errno comes from the Windows code

    token, sid, descriptor, security = w.HANDLE(), void(), void(), None
    try:
        if owner_only:
            user, size = ctypes.create_string_buffer(256), w.DWORD()  # TOKEN_USER and its SID: at most 84 bytes
            if not (adv.OpenProcessToken(k32.GetCurrentProcess(), 0x8, ref(token))  # TOKEN_QUERY
                    and adv.GetTokenInformation(token, 1, user, len(user), ref(size))  # TokenUser
                    and adv.ConvertSidToStringSidW(void.from_buffer(user), ref(sid))):
                raise failed()
            me = ctypes.wstring_at(sid.value)
            if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(  # P: nothing inherited; FA: full access
                    f"O:{me}D:P(A;;FA;;;{me})", 1, ref(descriptor), None):
                raise failed()
            security = ref(SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False))
        handle = k32.CreateFileW(str(path), access, 0x3, security, disposition, attributes, None)  # shared read, write
        if handle in (None, void(-1).value):
            raise failed()
    finally:
        k32.LocalFree(descriptor)  # NULL: nothing to free
        k32.LocalFree(sid)
        if token:
            k32.CloseHandle(token)
    try:
        return msvcrt.open_osfhandle(handle, fd_flags)
    except BaseException:
        k32.CloseHandle(handle)
        raise


def _new_sibling(path: Path) -> tuple[int, Path]:
    """A new file in path's directory, created exclusively (O_EXCL, never through a link) and opened for writing: the
    descriptor and its name. No file that already exists, under any name, is opened (GPT on 1d5ac28, F1: the fixed
    <state>.tmp was opened with truncation, so a hard link there made a save overwrite another file, or the previous
    state in place before the rename). Its name is short and independent of path's (24 bytes), so it fits wherever
    path's own name fits (GPT on a723774, F3: the pid and 16 hex appended to a 240-byte state name exceeded the 255-byte
    limit of a name). It is created owner-only (0600, narrowed further by the umask), so what is written there is
    never readable by others, even before the rename (GPT on a723774, F1). On Windows it is created with a security
    descriptor that gives access to this process's user alone (_open_windows), which the rename keeps."""
    tmp = _sibling_name(path)
    if os.name == "nt":  # GENERIC_WRITE, CREATE_NEW, FILE_ATTRIBUTE_NORMAL
        return _open_windows(tmp, 0x40000000, 1, 0x80, os.O_WRONLY | os.O_BINARY, owner_only=True), tmp
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return os.open(tmp, flags, 0o600), tmp


def _narrow_to(fd: int, path: Path) -> None:
    """Narrow the new file open at fd so that it allows no more than the regular file at path, which it is about to
    replace (a 0400 report stays 0400; the new file is already at most 0600). The mode is never widened. Not on
    Windows, whose files have no POSIX modes: there _new_sibling's descriptor lets nobody else in."""
    if not hasattr(os, "fchmod"):
        return
    try:
        old = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISREG(old.st_mode):
        mode = stat.S_IMODE(os.fstat(fd).st_mode)
        if mode & ~stat.S_IMODE(old.st_mode):
            os.fchmod(fd, mode & stat.S_IMODE(old.st_mode))


def _write_replacing(path: Path, text: str, *, durable: bool) -> None:
    """Write text (text mode, as write_text writes it) to a new sibling and rename it over path: path names the old
    file or the new one, never part of either, and whatever was at path (a link, a FIFO, a file with other names) is
    replaced, never opened. durable: the new file is flushed to disk before the rename and, on POSIX, the directory
    after it. The new file is owner-only (0600 at most) and no more open than the regular file it replaces (GPT on
    a723774, F1: an owner-only report became 0644 under umask 022); before, a save kept whatever mode the fixed
    temporary file was created with (the umask's), and the report kept its own. The sibling is removed if anything
    before the rename fails.
    On Windows the new file's access list names this process's user alone (_new_sibling), whatever the directory's
    or the replaced file's gave."""
    fd, tmp = _new_sibling(path)
    try:
        f = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:  # both cleanups attempted, then the original error (GPT on c5e4566, F6)
        _attempt(lambda: os.close(fd))
        _attempt(lambda: os.unlink(tmp))
        raise
    try:
        with f:
            f.write(text)
            _narrow_to(f.fileno(), path)
            if durable:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if durable and os.name != "nt":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def state_write_problem(path: Path) -> str | None:
    """Why save_state(path, ...) would fail, or None, checked without writing the state. Shared with dispatchers that
    check before they commit to a run (hosts/grok/dispatch.py supervisor_problem): the supervisor saves its state (the
    in_flight mark) before every launch, so a failure there comes after whatever the dispatcher committed.

    save_state creates a new sibling (_new_sibling), writes it, narrows its mode to the state's (_narrow_to), flushes
    it, renames it over the state and, on POSIX, flushes the directory. Checked here, with the same function where one
    exists: the directory exists; the state is not a directory (the rename would fail); in a sticky directory (POSIX,
    not root) the caller owns the directory or the state (the rename needs one of them); a new sibling is created as
    save_state creates it, narrowed as save_state narrows it (GPT on 26570ad, 4: fchmod can be denied), flushed and
    removed;
    and, on POSIX, the directory is opened and flushed (GPT on d081534, F2: a filesystem can refuse a directory
    fsync although the directory opens; an fsync changes no content). Like save_state, the check opens no file that
    already exists, so nothing at any path can block it or be written through. Not checked: the rename itself
    (performing it would replace the state), and the I/O limits of the write itself: the space it needs (a full disk
    or quota) and an I/O error while it is written or flushed still fail save_state."""
    return _replacing_problem(path, "state", durable=True)


def report_write_problem(path: Path, state: Path, brief: str = "", decision: str = "") -> str | None:
    """Why the report cannot go to path, an explicit --escalation-out, or None: asked before the command runs, since a
    report is written by renaming a new file over path (_write_replacing) and that must not be what fails, or does
    harm, once the task has stopped. Before this check (break test of 7c3fcb0c) a device there became a regular file
    (/dev/null, as root), a symbolic link was replaced and its target kept the old report, and a pipe (/dev/fd/N, the
    shell's >(...), /dev/stdout) or a directory without write permission raised, which exited 1: "one repair granted".
    Refused too: this task's own state or lock, under any name (the report replaced the state it had just saved), its
    --brief or --decision file, which the package is made from, and a directory that does not exist yet and could not
    be made (GPT on 2b4d9157).
    Accepted: a new name, a regular file (one with other names too: they keep their content), a FIFO (replaced, never
    opened), and a directory that _escalate can make. Not seen: what appears at path later, and a rename refused for
    another reason (a file that is itself a mount point); _escalate reports those."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        mode = None
    except OSError as e:
        return f"cannot inspect {path} ({e.strerror or e})"
    if mode is not None and not (stat.S_ISREG(mode) or stat.S_ISFIFO(mode)):
        kind = ("a symbolic link" if stat.S_ISLNK(mode) else "a directory" if stat.S_ISDIR(mode) else
                "a socket" if stat.S_ISSOCK(mode) else "a device")
        return f"{path} is {kind}; the report replaces what is there, so name a regular file or a new one"
    for own, name in ((state, "state file"), (_TaskLock(state).path, "lock"), (brief, "--brief file"),
                      (decision, "--decision file")):
        if own and _same_place(path, Path(own)):
            return f"{path} is, or may be, this task's own {name}, which the report would replace"
    for own, name in ((state, "state file"), (_TaskLock(state).path, "lock")):  # neither may exist yet
        if any(_same_place(path, p) for p in own.parents):
            return f"{path} is, or may be, the directory of this task's own {name}"
        if any(_same_place(p, own) for p in path.parents):
            return f"{path} lies under this task's own {name}, which is no directory"
    foreign = _supervisors_file(path)
    if foreign:
        return foreign
    # the first name on the way that does not exist: the report itself, or the directory _escalate makes in the nearest
    # one there is. The check tries such an entry there, and removes it
    entry, new = path, [path.name]
    while not _may_exist(entry.parent) and entry.parent != entry:
        entry = entry.parent
        new.append(entry.name)
    if ".." in new:
        return f"{path} has a '..' where there is no directory yet"
    if os.name != "nt" and max(len(os.fsencode(n)) for n in new) > _name_max(entry.parent):
        return f"{path} has a name longer than {entry.parent} allows"
    return _replacing_problem(entry, "report", durable=False, folder=entry != path)


LOCK_SUFFIX = ".lock"  # _TaskLock's name for <state>: <state>.lock, which stays in place after the run
# _supervisors_file parses no larger file: 1 GB took 2 GB of memory. A state holds the caller's texts of at most two failed
# attempts, a reason and the task's id: eight arguments of 128 KiB (Linux) at most, times eight as JSON, so 8 MiB. Each
# success adds up to 12 KB, and their number has no limit: a state that outgrows this has its lock beside it, seen first
STATE_MAX_BYTES = 16 * 1024 * 1024


def _file_name(name: str, windows: bool = os.name == "nt") -> str:
    """The name of the file that name opens: Windows drops dots and spaces at a name's end, so there "foo" and "foo."
    are one state, and need one lock."""
    return windows and name.rstrip(". ") or name


def _named_like_a_lock(path: Path) -> bool:
    """Whether path's name is reserved for a supervisor's lock, on Windows also with dots or spaces at its end."""
    return _folded(path.name).rstrip(". ").endswith(LOCK_SUFFIX)


def _lies_under_a_lock_or_state(path: Path) -> str | None:
    """Why making path's missing directories would keep another task from its lock or state, or None. A directory that is
    there is no task's file, whatever its name. For the report and for the state itself (fresh test of 4be74aab)."""
    for parent in path.parents:
        if not parent.name or os.path.isdir(parent):
            break
        if _named_like_a_lock(parent) or _may_exist(_TaskLock(parent).path):
            return f"{path} lies under {parent}, which is, or may be, a task's lock or state"
    return None


def _supervisors_file(path: Path) -> str | None:
    """Why path is, or may be, the lock or the state of any task, or None. A report renamed over another task's lock put
    a new file in its place, so a second supervisor could take the lock while the first still ran (GPT on e03523ec);
    renamed over a state, it lost that state. Only what the file holds shows that it is no state: any other failure of
    the check, such as no memory left, refuses (GPT on 013ccb1d, P2)."""
    if _named_like_a_lock(path):
        return f"{path} ends in {LOCK_SUFFIX}, a name reserved for the supervisors' locks"
    if _may_exist(_TaskLock(path).path):
        return f"{path} may be a task's state: a supervisor's lock is, or may be, beside it ({_TaskLock(path).path.name})"
    under = _lies_under_a_lock_or_state(path)
    if under:
        return under
    if not _may_exist(path):
        return None
    try:
        if stat.S_ISFIFO(os.lstat(path).st_mode):
            return None
        doc = json.loads(_read_regular_text(path, STATE_MAX_BYTES), object_pairs_hook=_unique_state_object)
        if not isinstance(doc, dict) or not isinstance(doc.get("task_id"), str):
            return None
        _validate_state(doc, doc["task_id"])
    except OSError as e:
        return f"{path} cannot be read, so it may be a task's state ({e.strerror or e})"
    except (ValueError, RecursionError):  # an older report, no JSON, nested too deeply, or larger than STATE_MAX_BYTES
        return None
    except Exception as e:
        doc, failed = None, type(e).__name__  # said below, when what was read is freed
    else:
        return f"{path} is the state of task {doc['task_id']}"
    return f"{path} cannot be checked, so it may be a task's state ({failed})"


def _folded(name) -> str:
    """name as a case-insensitive filesystem compares it: NFD normalized and case folded, also where the filesystem
    tells such names apart (a name too many is refused there, never one too few); on Windows as _file_name has it."""
    return unicodedata.normalize("NFD", _file_name(str(name))).casefold()


def _same_place(a: Path, b: Path) -> bool:
    """Whether a and b name the same file, or would: one file (a hard link, a link, another spelling), or one name in
    one directory, of which either may not exist yet. Yes, too, when the system cannot look one of them up. While a
    directory is absent, the two are one where the names below their nearest common directory are the same: realpath
    alone tells apart two paths of one directory that no link joins (a bind mount, macOS's /System/Volumes/Data). Two
    directories that are both there decide it: nothing above them is asked (Codex on 06ca1c49: another folder mounted
    on one of them)."""
    def one(x, y) -> bool | None:  # None: one of them is absent
        try:
            return os.path.samefile(x, y)
        except OSError as e:
            return None if _absent(e) else True
    if one(a, b):
        return True
    if _folded(a.name) != _folded(b.name):
        return False
    a, b = (Path(os.path.realpath(p.parent)) for p in (a, b))
    if _folded(a) == _folded(b):
        return True
    while (same := one(a, b)) is None:
        if _folded(a.name) != _folded(b.name) or a == a.parent or b == b.parent:
            return False
        a, b = a.parent, b.parent
    return same


def _replacing_problem(path: Path, what: str, *, durable: bool, folder: bool = False) -> str | None:
    """Why _write_replacing(path, ..., durable=durable) would fail, or None, for the state or the report (what). What is
    checked, and what is not: state_write_problem's description. Without durable nothing is flushed, here as there.
    folder: path is a directory that does not exist yet and is to be made, so a new directory is tried beside it, not a
    file: a user may be allowed one and not the other (C:\\ on Windows)."""
    parent = path.parent
    try:
        st_dir = os.stat(parent)
        st_path = os.lstat(path) if _may_exist(path) else None
    except OSError as e:
        return f"cannot inspect {parent} ({e.strerror or e})"
    if not stat.S_ISDIR(st_dir.st_mode):
        return f"{parent} is not a directory"
    if st_path is not None and stat.S_ISDIR(st_path.st_mode):
        return f"{what} file {path} is a directory; the new {what} cannot be renamed over it"
    if (os.name != "nt" and os.geteuid() != 0 and st_dir.st_mode & stat.S_ISVTX and st_dir.st_uid != os.geteuid()
            and st_path is not None and st_path.st_uid != os.geteuid()):
        return f"{path} belongs to another user in the sticky directory {parent}; it cannot be replaced"
    if folder:
        tmp = _sibling_name(path)
        try:
            os.mkdir(tmp, 0o700)
        except OSError as e:
            return f"the directory {path} cannot be made ({e.strerror or e})"
        removed = _attempt(lambda: os.rmdir(tmp))
        if removed is not None and not isinstance(removed, OSError):
            raise removed
        return removed and f"{tmp} was created by this check and cannot be removed ({removed.strerror or removed})"
    try:
        fd, tmp = _new_sibling(path)
    except OSError as e:
        return f"a new file cannot be created beside {path} ({e.strerror or e})"
    unflushed, interrupted = None, None
    try:
        try:
            _narrow_to(fd, path)  # as save_state narrows its sibling to the state's mode (GPT on 26570ad, 4)
        except OSError as e:
            unflushed = f"a new file beside {path} cannot be given the {what}'s mode ({e.strerror or e})"
        else:
            try:
                if durable:
                    os.fsync(fd)
            except OSError as e:
                unflushed = f"a new file beside {path} cannot be flushed ({e.strerror or e})"
    except BaseException as e:  # an interruption: the close and the removal below still run (GPT on c5e4566, F6)
        interrupted = e
    # each attempted once, whatever happened above or to the other: after a close error the number may belong to
    # another file, and the removal is still attempted (GPT on cf46401, 7)
    closed = _attempt(lambda: os.close(fd))
    removed = _attempt(lambda: os.unlink(tmp))
    for e in (interrupted, closed, removed):  # the first that is not an I/O error is raised, after the cleanups
        if e is not None and not isinstance(e, OSError):
            raise e
    if removed is not None:
        return f"{tmp} was created by this check and cannot be removed ({removed.strerror or removed})"
    if closed is not None:
        unflushed = unflushed or f"a new file beside {path} cannot be closed ({closed.strerror or closed})"
    if unflushed:
        return unflushed
    if durable and os.name != "nt":
        try:
            fd = os.open(parent, os.O_RDONLY)
        except OSError as e:
            return f"{parent} cannot be opened to flush the state ({e.strerror or e})"
        problem = None
        try:
            try:
                os.fsync(fd)
            except OSError as e:
                problem = f"{parent} cannot be flushed ({e.strerror or e}); save_state flushes it after every write"
        finally:  # closed once, also when the flush is interrupted; the interruption still propagates (GPT on
            # bd4bff0, F11)
            try:
                os.close(fd)
            except OSError as e:
                problem = problem or f"{parent} cannot be closed after its flush ({e.strerror or e})"
        if problem:
            return problem
    return None


def save_state(path: Path, doc: dict) -> None:
    """Write the state atomically and durably: a new, exclusively created sibling is written and flushed to disk
    before it replaces the state, and on POSIX the directory too after the rename, so a mark such as `in_flight`
    survives a lost machine, not only a killed process (ADR-0005). Windows cannot open a directory to flush it; there
    NTFS's journal keeps the rename. No existing file is opened or truncated (GPT on 1d5ac28, F1)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_replacing(path, json.dumps(sanitize(doc), indent=2) + "\n", durable=True)


def diff_hash_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _tell(line: str, *, stdout: bool = False) -> None:
    """Every message of the supervisor: safe_print to stderr (or stdout), flushed. No message may change the
    exit code, which is what a host acts on: a stream that cannot be written (a closed pipe, a full disk) raised, and a
    traceback's exit 1 is a repair grant, for a success or a refusal too, and before the attempt was recorded
    (break tests of 7c3fcb0c and 2b4d9157). What the stream did not take is lost; script() sees to the flush at exit."""
    stream = sys.stdout if stdout else sys.stderr
    try:
        safe_print(line, file=stream)
        if hasattr(stream, "flush"):  # an importer's own stream need not have one
            stream.flush()
    except (OSError, ValueError):  # ValueError: a stream that this process has closed
        pass


def build_package(*, task_id: str, brief_path: str, decision_path: str, reason: str,
                  state: dict, diff_ref: str = "", pr_url: str = "",
                  log_tail: str = "", human_requested: bool = False) -> dict:
    """The HITL §6 escalation package (JSON-serializable). Values are operator-supplied;
    this function never reads secrets — it only assembles paths and history."""
    def _read_maybe(option: str, p: str):
        if not p:
            return None
        try:
            return json.loads(_read_regular_text(p))  # never blocks on a FIFO (GPT on 1d5ac28, F3)
        except Exception as e:
            why = str(e) if isinstance(e, OSError) else type(e).__name__  # never its content
            _tell(f"host_watchdog: note — {option} {p} could not be read as JSON ({why}); the package holds its path only")
            return {"_unparsed_path": p}
    return sanitize({
        "status": "needs-human" if human_requested else "blocked",
        "human_requested": human_requested,
        "task_id": task_id,
        "reason": reason,
        "brief": _read_maybe("--brief", brief_path),
        "decision": _read_maybe("--decision", decision_path),
        "attempt_history": state.get("history", []),
        "diff_ref": diff_ref,
        "pr_url": pr_url,
        "log_tail": sanitize(log_tail)[-4000:],
        "actions": ACTIONS if human_requested else [],
    })


# ---------------------------------------------------------------- runner

class _TaskLock:
    """An exclusive OS lock on <state>.lock, held for one invocation (ADR-0005).

    flock on POSIX, msvcrt.locking on Windows: the operating system releases it when the holder exits, however it
    exits, so a lock is never stale. Windows may release the lock of a killed process only after a delay ("depends upon
    available system resources", LockFile's documentation), so there a busy lock is tried again for WINDOWS_RETRY_S
    before it counts as another supervisor's. The descriptor is not inheritable (PEP 446), so a command never holds it.
    The file holds no data and stays in place (removing it would let two supervisors lock two different files). It is
    locked through a read-only descriptor, so a lock file another user created (and cannot be written here) still
    serves. It must be a regular file, opened without blocking and never through a link (see acquire)."""

    BUSY, OK, FAILED = "busy", "ok", "failed"
    WINDOWS_RETRY_S = 3.0

    def __init__(self, state: Path):
        self.path = state.with_name(_file_name(state.name) + LOCK_SUFFIX)
        self.error = ""
        self._file = None

    def acquire(self) -> str:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # opened without blocking and checked through its descriptor: a FIFO there must not stall the supervisor
            # or a dispatcher's preflight (GPT on 1d5ac28, F3). Never through a link (GPT on a723774, F4: O_CREAT
            # through a dangling symbolic link created its target): an lstat first, refusing a symbolic link or any
            # reparse point, and an open that never follows one made after it: O_NOFOLLOW, or on Windows
            # FILE_FLAG_OPEN_REPARSE_POINT, which opens the link itself, seen through its handle and refused.
            def refuse_link(st) -> None:
                if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise OSError(f"{self.path} is a link; the lock is never taken through one")
            with contextlib.suppress(FileNotFoundError):
                refuse_link(os.lstat(self.path))
            if os.name == "nt":  # GENERIC_READ, OPEN_ALWAYS, FILE_FLAG_OPEN_REPARSE_POINT
                fd = _open_windows(self.path, 0x80000000, 4, 0x00200000, os.O_RDONLY | os.O_BINARY)
            else:
                fd = os.open(self.path, os.O_RDONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW, 0o666)
            try:
                found = os.fstat(fd)
                refuse_link(found)
                if not stat.S_ISREG(found.st_mode):
                    raise OSError(f"{self.path} is not a regular file")
                f = os.fdopen(fd, "rb")
            except BaseException:
                os.close(fd)
                raise
        except OSError as e:
            self.error = str(e)
            return self.FAILED
        deadline = time.monotonic() + (self.WINDOWS_RETRY_S if os.name == "nt" else 0)
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                busy = isinstance(e, BlockingIOError) or (os.name == "nt" and e.errno in (13, 36))  # EACCES, EDEADLOCK
                if busy and time.monotonic() < deadline:
                    time.sleep(0.1)
                    continue
                f.close()
                self.error = str(e)
                return self.BUSY if busy else self.FAILED
            self._file = f
            return self.OK

    def release(self) -> None:
        if self._file is None:
            return
        if os.name == "nt":
            import msvcrt
            try:
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)  # at once, not when Windows gets to it
            except OSError:
                pass
        self._file.close()  # on POSIX, closing the descriptor releases the lock
        self._file = None


class _Parser(argparse.ArgumentParser):
    """A usage error is invalid configuration: exit 3, as the exit codes above say. argparse's own exit 2 is this tool's
    code for a terminal automatic stop, which a host reads as a blocked task with an escalation package."""

    def error(self, message):
        self.print_usage(sys.stderr)
        _tell(f"host_watchdog: FAIL-CLOSED — invalid arguments ({message})")
        sys.exit(3)

    def _print_message(self, message, file=None):  # the usage and --help
        if message:
            _tell(message.rstrip("\n"), stdout=file is sys.stdout)


def parse_args(argv: list[str] | None = None):
    ap = _Parser(description="Enforce HITL timeouts, repair caps, and no-progress escalation for one agent attempt.")
    ap.add_argument("--task-id", required=True)
    ap.add_argument("--state", type=Path, required=True, help="restart-proof counters file (JSON)")
    ap.add_argument("--brief", default="", help="path to the Brief JSON (embedded into escalation package)")
    ap.add_argument("--decision", default="", help="path to the Holdshort decision JSON")
    ap.add_argument("--timeout", type=float, required=True, help="wall-clock seconds for the command (equality expires)")
    ap.add_argument("--allowance", type=int, default=REPAIR_ALLOWANCE_DEFAULT, help="same-profile repairs allowed total (default 1)")
    ap.add_argument("--calls-used", type=int, default=0)
    ap.add_argument("--calls-limit", type=int, default=None)
    ap.add_argument("--cash-spent", type=float, default=0.0)
    ap.add_argument("--cash-cap", type=float, default=None)
    ap.add_argument("--failing-tests", default="", help="comma-separated failing test ids for no-progress check")
    ap.add_argument("--diff-hash", default="", help="hash of the working-tree diff after the attempt (\"\" = no changes)")
    ap.add_argument("--error", default="", help="normalized error message of this attempt")
    ap.add_argument("--diff-ref", default="", help="diff reference recorded into the escalation package")
    ap.add_argument("--pr-url", default="", help="PR URL recorded into the escalation package")
    ap.add_argument("--gate-raised", action="store_true")
    ap.add_argument("--human-requested", action="store_true",
                    help="enable HITL only when the user explicitly requested it")
    ap.add_argument("--nongoal-violation", default="")
    ap.add_argument("--high-risk", default="")
    ap.add_argument("--escalation-out", type=Path, default=None,
                    help="where to write the terminal JSON package: a new name or a regular file, which is replaced; not "
                         "a link, a device, a pipe such as /dev/stdout, or any task's state or lock; names ending in "
                         ".lock are reserved (exit 3 before anything runs)")
    ap.add_argument("--repair-exit-code", type=int, action="append", default=None,
                    help="opt in, once per code: an exit code (1-255) whose failure may be repaired; every other "
                         "failure is then terminal (owner decision 2026-12-08; hosts/grok/dispatch.py uses it). "
                         "Without it, any failure may be repaired as before")
    ap.add_argument("--cleanup-on-exit", action="store_true",
                    help="after the command exits normally, end what it left running and report what was found and "
                         "verified (ADR-0006; off by default, so background processes it starts keep running)")
    ap.add_argument("--hold-fd", type=int, action="append", default=[],
                    help="POSIX: an inherited descriptor (for example one holding a flock) that this process and the "
                         "command's keeper keep open until the keeper exits, after the command's tree has ended; the "
                         "command never inherits it")
    ap.add_argument("command", nargs=argparse.REMAINDER, help="command to run after -- (or without --)")
    return ap.parse_args(argv)


_launching = False  # whether this call of main() may have started the command: script()'s exit code for an unexpected error


def main(argv: list[str] | None = None) -> int:
    global _launching
    _launching = False
    args = parse_args(argv)
    cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not args.task_id.strip():
        _tell("host_watchdog: FAIL-CLOSED — --task-id must be nonempty")
        return 3
    for value in (args.state, args.escalation_out or "", args.brief, args.decision, *cmd):
        try:
            usable = b"\0" not in os.fsencode(value)
        except UnicodeError:
            usable = False
        if not usable:  # no path or argument can hold it: os calls raise ValueError, some only after the state was saved
            _tell(f"host_watchdog: FAIL-CLOSED — {str(value)!r} holds a NUL or a character that no path or argument can; "
                  "nothing launched")
            return 3
    timeout_refused = timeout_problem(args.timeout)
    if timeout_refused:
        _tell(f"host_watchdog: FAIL-CLOSED — {timeout_refused}")
        return 3
    for fd in args.hold_fd:  # before any state or descriptor of this process exists (GPT on 2211eb2)
        is_open = fd >= 3  # 0-2 are the command's stdin, stdout and stderr, never a held descriptor
        if is_open:
            try:
                os.fstat(fd)
            except (OSError, OverflowError):  # OverflowError: no descriptor has such a number (GPT on e03523ec)
                is_open = False
        if not is_open:
            _tell("host_watchdog: FAIL-CLOSED — --hold-fd must name a descriptor (3 or above) this process "
                       "inherited open")
            return 3
    if args.allowance not in (0, REPAIR_ALLOWANCE_DEFAULT):
        _tell("host_watchdog: FAIL-CLOSED — --allowance must be 0 or 1 (R01/R02/R03)")
        return 3
    if not _nonnegative_integer(args.calls_used) or (
            args.calls_limit is not None and not _nonnegative_integer(args.calls_limit)):
        _tell("host_watchdog: FAIL-CLOSED — call counters must be nonnegative integers")
        return 3
    if not _nonnegative_finite(args.cash_spent) or (
            args.cash_cap is not None and not _nonnegative_finite(args.cash_cap)):
        _tell("host_watchdog: FAIL-CLOSED — cash values must be finite and nonnegative")
        return 3
    name_refused = state_name_problem(args.state, default_reports=args.escalation_out is None)
    if name_refused:  # refused before the lock, so nothing is created
        _tell(f"host_watchdog: FAIL-CLOSED — {name_refused}; nothing launched")
        return 3
    if args.repair_exit_code is not None and not all(1 <= c <= 255 for c in args.repair_exit_code):
        _tell("host_watchdog: FAIL-CLOSED — --repair-exit-code must be 1 to 255")
        return 3
    if args.state.is_dir():  # refused before the lock, so nothing is created beside a directory
        _tell(f"host_watchdog: FAIL-CLOSED — state file {args.state} invalid (it is a directory); "
                   "preserved for host reconciliation")
        return 3
    if args.escalation_out is not None:  # before the lock and the command: nothing is created or launched
        report_refused = report_write_problem(args.escalation_out, args.state, args.brief, args.decision)
        if report_refused:
            _tell(f"host_watchdog: FAIL-CLOSED — --escalation-out: {report_refused}; nothing launched")
            return 3
    lock = _TaskLock(args.state)
    held = lock.acquire()
    if held == _TaskLock.BUSY:
        _tell(f"host_watchdog: FAIL-CLOSED — another supervisor is running this task ({lock.path} is locked); "
                   "nothing launched")
        return 3
    if held != _TaskLock.OK:
        _tell(f"host_watchdog: FAIL-CLOSED — cannot lock {lock.path} ({lock.error}); nothing launched")
        return 3
    try:
        return _run_locked(args, cmd)
    finally:
        lock.release()


def _interrupted_reason(flight: dict) -> str:
    try:
        started = datetime.fromtimestamp(flight["started"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        started = f"time {flight['started']}"
    return (f"supervisor interrupted: the attempt started at {started} by supervisor process {flight['pid']} was still "
            "in flight when that supervisor stopped; its outcome is unknown, so the task is not run again")


def _run_locked(args, cmd: list[str]) -> int:
    global _launching
    try:
        state = load_state(args.state, args.task_id)
    except SystemExit as e:
        _tell(str(e))
        return 3
    fresh = not _may_exist(args.state)

    if state.get("terminal_reason"):
        return _escalate(args, state, state["terminal_reason"])
    if "in_flight" in state:  # the lock is ours, so the supervisor that wrote this is gone
        return _escalate(args, state, _interrupted_reason(state.pop("in_flight")))

    # Pre-run ceilings escalate before spending another dispatch (HITL §9.2).
    if args.calls_limit is not None and args.calls_used >= args.calls_limit:
        reason = f"call limit exhausted: {args.calls_used}/{args.calls_limit}"
        return _escalate(args, state, reason)
    if args.cash_cap is not None and args.cash_spent >= args.cash_cap:
        reason = f"cash ceiling exhausted: {args.cash_spent} >= {args.cash_cap}"
        return _escalate(args, state, reason)
    if args.gate_raised:
        return _escalate(args, state, "Holdshort re-evaluation raised HumanGate")
    if args.nongoal_violation:
        return _escalate(args, state, f"non-goal/forbidden-path violation: {args.nongoal_violation}")
    if args.high_risk:
        return _escalate(args, state, f"high-risk signal: {args.high_risk}")
    if not cmd:
        _tell("host_watchdog: FAIL-CLOSED — no command to run")
        return 3

    # A repair grant is consumed once. Repeated invocations after a terminal
    # failure cannot launch another command under the original allowance.
    if repair_exhausted(state, args.allowance):
        return _escalate(args, state, "repair allowance exhausted (R01/R02/R03)")
    if state.get("repair_pending"):
        state["repair_pending"] = False
        save_state(args.state, state)

    # the attempt is in flight from here until the write that records its outcome, which clears the mark
    state["in_flight"] = {"started": time.time(), "pid": os.getpid()}
    save_state(args.state, state)

    # tools/host_execution.py runs the command: a hard deadline, the last TAIL_BYTES of each stream kept, and on
    # timeout the whole command tree terminated, with the cleanup it could verify reported (never assumed)
    try:
        hold = {"hold_fds": tuple(args.hold_fd)} if args.hold_fd else {}  # --hold-fd: kept open by the keeper too
        _launching = True
        result = host_execution.run(cmd, args.timeout, cleanup_on_exit=args.cleanup_on_exit, **hold)
    except host_execution.OutcomeUnknown as e:  # it may have run: never "nothing ran", never run again
        state.pop("in_flight")
        return _escalate(args, state, f"outcome unknown: {e}")
    except OSError as e:  # not found, not executable, or not containable: nothing ran, so no attempt is recorded
        _launching = False
        state.pop("in_flight")
        if fresh:
            args.state.unlink(missing_ok=True)
        else:
            save_state(args.state, state)
        what = "command not found" if isinstance(e, FileNotFoundError) else "command could not be launched"
        _tell(f"host_watchdog: FAIL-CLOSED — {what} ({e})")
        return 3
    state.pop("in_flight")
    if result.note:  # beside the outcome, never instead of it (Windows: kill-on-close could not be cleared)
        _tell(f"host_watchdog: note — {result.note}")
    if result.exit_cleanup:  # --cleanup-on-exit after a normal exit, beside the outcome (ADR-0006)
        _tell(f"host_watchdog: after the command exited — {result.exit_cleanup_summary()}")
    proc = subprocess.CompletedProcess(cmd, result.returncode, sanitize(result.stdout), sanitize(result.stderr))
    elapsed = result.elapsed

    if result.timed_out:
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-2000:]
        state["attempts"] += 1
        state["history"].append({"ts": time.time(), "outcome": "timeout", "cleanup": result.cleanup,
                                 "elapsed_s": round(elapsed, 2), "log_tail": tail[-1000:]})
        save_state(args.state, state)
        return _escalate(args, state, f"wall-clock timeout: {elapsed:.1f}s >= {args.timeout:g}s — {result.cleanup_summary()}",
                         log_tail=tail)

    if proc.returncode == 0:
        state["attempts"] += 1
        state["history"].append({"ts": time.time(), "outcome": "success", "exit_cleanup": result.exit_cleanup,
                                 "elapsed_s": round(elapsed, 2),
                                 "log_tail": ((proc.stdout or "")[-1000:])})
        save_state(args.state, state)
        _tell(f"host_watchdog: task {args.task_id} completed in {elapsed:.1f}s "
              f"(attempt {state['attempts']})", stdout=True)
        return 0

    # Failed attempt. Opted in (--repair-exit-code), only the named code shows the command sent nothing; any other
    # failure (another code, a signal, a crash) may have sent, so it is terminal: no repair (owner decision
    # 2026-12-08, option c). Without the option, the post-failure policy below applies as before.
    if args.repair_exit_code is not None and proc.returncode not in args.repair_exit_code:
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-2000:]
        state["attempts"] += 1
        # the cleanup it found, as every other attempt records it (break test of #188 at bd596b5, H3)
        state["history"].append({"ts": time.time(), "outcome": "failed", "exit_cleanup": result.exit_cleanup,
                                 "elapsed_s": round(elapsed, 2),
                                 "failing_tests": [s for s in args.failing_tests.split(",") if s],
                                 "diff_hash": args.diff_hash, "error": args.error, "log_tail": tail[-1000:]})
        save_state(args.state, state)
        codes = ", ".join(str(c) for c in sorted(set(args.repair_exit_code)))
        return _escalate(args, state, f"outcome unknown: the command exited {proc.returncode}, not {codes} (the exits "
                                      "the caller marked repairable); no repair",
                         log_tail=tail)
    # Apply the post-failure policy (progress, then the one-repair cap).
    curr = {"failing_tests": [s for s in args.failing_tests.split(",") if s],
            "diff_hash": args.diff_hash, "error": args.error}
    prev = state["history"][-1] if state["history"] else None
    prev_sig = None
    if isinstance(prev, dict) and any(k in prev for k in ("failing_tests", "diff_hash", "error")):
        prev_sig = prev
    verdict, reason = decide(repairs_used=state["repairs_used"], allowance=args.allowance,
                             prev=prev_sig, curr=curr, calls_used=args.calls_used,
                             calls_limit=args.calls_limit, cash_spent=args.cash_spent,
                             cash_cap=args.cash_cap, human_requested=args.human_requested)
    state["attempts"] += 1
    state["history"].append({"ts": time.time(), "outcome": "failed", "exit_cleanup": result.exit_cleanup,
                             "elapsed_s": round(elapsed, 2),
                             "failing_tests": curr["failing_tests"], "diff_hash": curr["diff_hash"],
                             "error": curr["error"],
                             "log_tail": ((proc.stdout or "") + (proc.stderr or ""))[-1000:]})
    if verdict in ("needs-human", "blocked"):
        save_state(args.state, state)
        return _escalate(args, state, reason,
                         log_tail=((proc.stdout or "") + (proc.stderr or ""))[-2000:])
    state["repairs_used"] += 1
    state["repair_pending"] = True
    save_state(args.state, state)
    # opted in, the grant is conditional: the caller's own record of the attempt decides (owner decision 2026-12-08;
    # hosts/grok/dispatch.py admits a repair only when its ledger holds a valid terminal outcome for the earlier nonce)
    conditional = ("; conditional: the caller admits the repair only if its own record holds a valid terminal outcome "
                   "for this attempt") if args.repair_exit_code is not None else ""
    _tell(f"host_watchdog: attempt failed ({reason}); repair "
          f"{state['repairs_used']}/{args.allowance} consumed — caller may retry once{conditional}")
    return 1


def _name_max(directory: Path) -> int:
    """The longest file name, in bytes, that directory allows: os.pathconf's PC_NAME_MAX for it (or for its nearest
    existing ancestor), else NAME_MAX where the platform does not report one (Windows has no pathconf)."""
    d = directory
    while True:
        try:
            limit = int(os.pathconf(d, "PC_NAME_MAX"))
        except FileNotFoundError:
            if d.parent == d:
                return NAME_MAX
            d = d.parent
            continue
        except (AttributeError, ValueError, OSError):
            return NAME_MAX
        return limit if limit > 0 else NAME_MAX


def package_path(state: Path, status: str) -> Path:
    """Where the escalation package goes without --escalation-out: beside the state, named
    "<stem>.<status>.<16 hex>.json", the hex being the sha256 of the state's full file name, so two distinct states
    never share a report (GPT on cf46401, 2: "work.json" and "work.state" shared one, and a long state's shortened name
    could be a shorter state's plain one; the later report replaced the earlier task's). The stem is shortened, a
    whole character at a time, until the name fits the directory's own limit (_name_max; GPT on cf46401, 6: a
    143-byte limit). Before this the name was "<stem>.<status>.json". A ValueError when even no stem fits (GPT on
    c5e4566, F5: at a 32-byte limit the needs-human suffix alone is 34 bytes); state_name_problem refuses such a
    directory before the supervisor runs anything."""
    tail = f".{status}.{hashlib.sha256(os.fsencode(state.name)).hexdigest()[:16]}.json"
    limit = _name_max(state.parent)
    if len(os.fsencode(tail)) > limit:
        raise ValueError(f"the {status} report's name needs {len(os.fsencode(tail))} bytes; {state.parent} allows "
                         f"{limit}")
    stem = state.stem
    while stem and len(os.fsencode(stem + tail)) > limit:
        stem = stem[:-1]
    return state.with_name(stem + tail)


REPORT_STATUSES = ("blocked", "needs-human")
_REPORT_TAIL = re.compile(r"\.(?:blocked|needs-human)\.[0-9a-f]{16}\.json\Z")  # package_path's suffix, case folded


def state_name_problem(state: Path, default_reports: bool = True) -> str | None:
    """Why the supervisor refuses this state's name, or None. Default reports are a reserved name space: every name
    package_path gives ends ".<status>.<16 hex>.json", and a state named so (compared after NFD normalization and case
    folding, as a case-insensitive filesystem compares names) is refused before its lock is taken, so a state is never
    a path another task's escalation replaces holding only its own lock (GPT on c5e4566, F4: "work.json"'s blocked
    report "work.blocked.c35b8a9e4d122e8c.json" was a valid state name). Shared with dispatchers that check before they
    commit to a run (hosts/grok/dispatch.py supervisor_problem).
    With default_reports (no --escalation-out), also a directory whose name limit cannot hold a default report of
    either status, even with no stem (package_path's ValueError): refused before the command runs, not after it,
    when the report is written (GPT on c5e4566, F5). The smallest limit accepted is 34 bytes, the length of
    ".needs-human.<16 hex>.json"; the state, its lock and the 24-byte sibling must fit too, and are checked where
    they are made. A name that ends in LOCK_SUFFIX is refused for the same reason: it may be another state's lock. So is a
    state in a directory that would first be made where another task's lock or state goes."""
    if _REPORT_TAIL.search(_folded(state.name)):
        return (f"state file {state} is named like a default escalation report (<stem>.<status>.<16 hex>.json, "
                "reserved for reports, which replace what is there): choose another name")
    if _named_like_a_lock(state):  # saved by a rename too, over what may be another state's lock
        return f"state file {state} ends in {LOCK_SUFFIX}, a name reserved for the supervisors' locks: choose another name"
    under = _lies_under_a_lock_or_state(state)
    if under:
        return f"state file {under}: choose another place"
    if default_reports:
        for status in REPORT_STATUSES:
            try:
                package_path(state, status)
            except ValueError as e:
                return (f"the directory of state file {state} is too short for its default escalation report ({e}); "
                        "use a directory that allows longer names, or --escalation-out")
    return None


def supervisor_paths(state: Path) -> list[Path]:
    """The fixed paths the supervisor creates or replaces for this state: the state, its lock and the default
    escalation packages (status "blocked" or "needs-human", named by package_path). Its other files are new siblings
    named SIBLING_PREFIX + SIBLING_HEX hex digits + SIBLING_SUFFIX in the state's directory, created exclusively.
    For a dispatcher that must keep its own files apart from these (hosts/grok/dispatch.py supervisor_problem; GPT
    on a723774, F2)."""
    return [state, _TaskLock(state).path, *(package_path(state, status) for status in REPORT_STATUSES)]


def _escalate(args, state: dict, reason: str, log_tail: str = "") -> int:
    """The terminal stop: the reason in the state, then the package. Always 2, whatever cannot be written: a traceback
    exits 1, and that is a repair grant (break test of 7c3fcb0c: a report that could not be written granted one on
    every call)."""
    state["terminal_reason"] = reason
    state["repair_pending"] = False
    try:
        save_state(args.state, state)
        kept = f"state file {args.state} holds the reason"
    except OSError as e:
        kept = f"state file {args.state} could not be saved either ({e}) and holds what the save before this one left"
        _tell(f"host_watchdog: the terminal reason could not be saved in {args.state} ({e})")
    status, out = "needs-human" if args.human_requested else "blocked", args.escalation_out
    try:
        pkg = build_package(task_id=args.task_id, brief_path=args.brief,
                            decision_path=args.decision, reason=reason, state=state,
                            diff_ref=args.diff_ref, pr_url=args.pr_url, log_tail=log_tail,
                            human_requested=args.human_requested)
        # again: the command, or another task, may have put something there since main() asked
        taken = args.escalation_out and report_write_problem(args.escalation_out, args.state, args.brief, args.decision)
        if taken:
            raise OSError(taken)
        out = out or package_path(args.state, pkg["status"])
        out.parent.mkdir(parents=True, exist_ok=True)
        # replaced, never opened: a FIFO there would block the write, a link would be written through (GPT on 1d5ac28)
        _write_replacing(out, json.dumps(pkg, indent=2) + "\n", durable=False)
    except Exception as e:  # an interruption still propagates
        _tell(f"host_watchdog: {status} — {reason} (NO PACKAGE: {out or 'the default report'} could not be written: "
              f"{type(e).__name__}: {e}; {kept})")
        return 2
    _tell(f"host_watchdog: {pkg['status']} — {reason} (package: {out}; actions: {', '.join(pkg['actions']) or 'none'})")
    return 2


def script(argv: list[str] | None = None) -> int:
    """main() as a command, this file's and the installed holdshort-watchdog (pyproject.toml): its code, or parse_args' (3; 0
    for --help; the only SystemExit that reaches this). Python flushes stdout and stderr once more at
    exit and turns a failure into exit 120, so a stream that still holds what it could not write ends in the null device."""
    try:
        code = main(argv)
    except SystemExit as e:
        code = e.code
    except Exception as e:  # not an interruption. Python's own exit code for it is 1, a repair grant
        code = 2 if _launching else 3
        with contextlib.suppress(Exception):  # such as no memory left to say it
            _tell(traceback.format_exc().rstrip("\n"))
            _tell(f"host_watchdog: {'blocked' if _launching else 'FAIL-CLOSED'} — unexpected error ({type(e).__name__}: {e}); "
                  + ("the command may have run, and its outcome may not be recorded: it is not to be run again" if _launching
                     else "nothing launched"))
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "flush"):
                stream.flush()
        except (OSError, ValueError):
            try:
                null = os.open(os.devnull, os.O_WRONLY)
                os.dup2(null, stream.fileno())
                os.close(null)
            except (OSError, ValueError):
                pass
    return code


if __name__ == "__main__":
    sys.exit(script())
